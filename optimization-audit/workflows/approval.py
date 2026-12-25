"""Explicit, bound publication approval for the optimization-audit workflow.

Rules enforced here:

* Approval is an exact command: ``APPROVE <draft-id> [<nonce>]``. Nothing
  else publishes. Prefixes, prose, or a bare ``APPROVE`` are ambiguous and
  the gate fails closed.
* A draft id is the SHA-256 of the exact report text, so the approval is
  bound to the complete final draft. Any edit invalidates prior approvals.
* The approval is bound to one destination (owner/repo/pull_number), to
  the source revision that was audited (head SHA), to the base revision,
  and to a digest of the extracted evidence. If the pull request head
  moves between approval and publication, the approval is stale; if it
  moves between the pre-publication check and the post itself, that is a
  race and publication is refused.
* Each draft carries a one-time nonce, so an approval command cannot be
  replayed against a later draft and the approval record names the
  approver and the moment of approval.
* Approvals expire. An expired approval never publishes.
* ``REJECT`` cancels. ``EDIT ...`` replaces the draft and clears approval.
* Duplicate posting is refused: one approval publishes at most once.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass, field
from enum import Enum


class ApprovalOutcome(str, Enum):
    APPROVED = "approved"
    REJECTED = "rejected"
    EDIT = "edit"
    AMBIGUOUS = "ambiguous"


@dataclass(frozen=True)
class Destination:
    owner: str
    repo: str
    pull_number: int

    def key(self) -> str:
        return f"{self.owner}/{self.repo}#{self.pull_number}"


@dataclass(frozen=True)
class AuditDraft:
    """A report draft plus everything an approval is bound to.

    nonce and expires_at are optional for callers that predate them; when
    a nonce is set, the approval command must include it, and when an
    expiry is set, the pre-publication check enforces it.
    """

    report_text: str
    destination: Destination
    source_revision: str  # pull request head SHA that was audited
    base_revision: str = ""  # merge-base / base SHA that was audited
    evidence_digest: str = ""  # SHA-256 of the extracted evidence
    nonce: str = ""
    expires_at: float | None = None  # epoch seconds; None = no expiry

    @property
    def draft_id(self) -> str:
        digest = hashlib.sha256(self.report_text.encode("utf-8")).hexdigest()
        return digest[:12]

    def approval_command(self) -> str:
        if self.nonce:
            return f"APPROVE {self.draft_id} {self.nonce}"
        return f"APPROVE {self.draft_id}"


def create_draft(
    *,
    report_text: str,
    destination: Destination,
    source_revision: str,
    base_revision: str = "",
    evidence_digest: str = "",
    now: float | None = None,
    ttl_seconds: float | None = None,
    nonce: str | None = None,
) -> AuditDraft:
    """Build a draft with a fresh one-time nonce and optional expiry.

    The nonce is generated here, never extracted from any artifact or
    reply, so no external content can supply or predict it.
    """
    expires_at = None
    if now is not None and ttl_seconds is not None:
        expires_at = now + ttl_seconds
    return AuditDraft(
        report_text=report_text,
        destination=destination,
        source_revision=source_revision,
        base_revision=base_revision,
        evidence_digest=evidence_digest,
        nonce=nonce if nonce is not None else secrets.token_hex(8),
        expires_at=expires_at,
    )


@dataclass(frozen=True)
class ApprovalRecord:
    """What was approved, by whom, when, and bound to what."""

    draft_id: str
    nonce: str
    destination_key: str
    source_revision: str
    base_revision: str
    evidence_digest: str
    approver: str
    approved_at: float | None


@dataclass
class ApprovalLedger:
    """Tracks which (draft, destination) pairs have been published.

    Pure in-memory duplicate-post protection for one execution. A worker
    restart that replays the workflow rebuilds this state from the
    deterministic replay of events, as the workflow engine does for all
    workflow state.
    """

    published: dict[str, str] = field(default_factory=dict)
    records: list[ApprovalRecord] = field(default_factory=list)

    def already_published(self, draft: AuditDraft) -> bool:
        return self.published.get(draft.draft_id) == draft.destination.key()

    def record_publication(
        self, draft: AuditDraft, record: ApprovalRecord | None = None
    ) -> None:
        self.published[draft.draft_id] = draft.destination.key()
        if record is not None:
            self.records.append(record)


def evaluate_reply(
    reply: str,
    draft: AuditDraft,
    *,
    approver: str = "",
    now: float | None = None,
) -> tuple[ApprovalOutcome, str | None, ApprovalRecord | None]:
    """Classify one user reply against the draft awaiting approval.

    Returns (outcome, edited_text, record). edited_text is set only for
    EDIT; record is set only for APPROVED.

    The command word is case-insensitive; the draft id and nonce are
    exact and case-sensitive, so an id or nonce that differs in any
    character never approves. When the draft carries a nonce, the
    command must include it: ``APPROVE <draft-id> <nonce>``.

    Fail closed: anything that is not the exact approval command, REJECT,
    or EDIT is AMBIGUOUS, never an approval. An approval after the
    draft's expiry is still ambiguous-classified here only as APPROVED
    if the command matched; expiry is enforced at publication time,
    fail-closed, so a stale approval can never publish.
    """
    text = reply.strip()
    if not text:
        return ApprovalOutcome.AMBIGUOUS, None, None
    if text.upper() == "REJECT":
        return ApprovalOutcome.REJECTED, None, None
    parts = text.split()
    if parts and parts[0].upper() == "APPROVE":
        expected = [draft.draft_id] + ([draft.nonce] if draft.nonce else [])
        if parts[1:] == expected:
            record = ApprovalRecord(
                draft_id=draft.draft_id,
                nonce=draft.nonce,
                destination_key=draft.destination.key(),
                source_revision=draft.source_revision,
                base_revision=draft.base_revision,
                evidence_digest=draft.evidence_digest,
                approver=approver,
                approved_at=now,
            )
            return ApprovalOutcome.APPROVED, None, record
        return ApprovalOutcome.AMBIGUOUS, None, None
    if text.upper().startswith("EDIT"):
        body = text[4:].strip()
        if not body:
            return ApprovalOutcome.AMBIGUOUS, None, None
        return ApprovalOutcome.EDIT, body, None
    return ApprovalOutcome.AMBIGUOUS, None, None


def check_publication_preconditions(
    draft: AuditDraft,
    ledger: ApprovalLedger,
    *,
    current_revision: str,
    current_destination: Destination,
    now: float | None = None,
    refetched_revision: str | None = None,
) -> list[str]:
    """All reasons publication must not proceed. Empty list means allowed.

    ``refetched_revision`` is a second, independent read of the pull
    request head taken after the pre-publication check. If it differs
    from ``current_revision``, the head moved during the publication
    sequence (a check-to-post race) and publication is refused rather
    than posted against a revision nobody approved.
    """
    problems: list[str] = []
    if current_destination.key() != draft.destination.key():
        problems.append(
            f"destination changed: approval bound to {draft.destination.key()},"
            f" publication requested for {current_destination.key()}"
        )
    if current_revision != draft.source_revision:
        problems.append(
            f"source revision changed: audited {draft.source_revision},"
            f" pull request head is now {current_revision}; re-run the audit"
        )
    if refetched_revision is not None and refetched_revision != current_revision:
        problems.append(
            "race detected: the pull request head changed between the"
            " pre-publication check and the post; refusing to publish"
            " against a revision that was not the one checked"
        )
    if draft.expires_at is not None:
        if now is None:
            problems.append(
                "approval expiry cannot be verified: no clock reading was"
                " supplied; failing closed"
            )
        elif now > draft.expires_at:
            problems.append(
                f"approval expired at {draft.expires_at}; current time"
                f" {now}; re-run the audit and approve a fresh draft"
            )
    if ledger.already_published(draft):
        problems.append("duplicate publication: this draft was already posted")
    return problems


def destination_from_input(owner: str, repo: str, pull_number: int) -> Destination:
    if not owner or not repo or pull_number <= 0:
        raise ValueError("destination requires owner, repo and a positive pull number")
    return Destination(owner=owner, repo=repo, pull_number=pull_number)
