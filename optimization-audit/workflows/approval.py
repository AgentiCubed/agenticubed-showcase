"""Explicit, bound publication approval for the optimization-audit workflow.

Rules enforced here:

* Approval is an exact command: ``APPROVE <draft-id>``. Nothing else
  publishes. Prefixes, prose, or a bare ``APPROVE`` are ambiguous and the
  gate fails closed.
* A draft id is the SHA-256 of the exact report text, so the approval is
  bound to the complete final draft. Any edit invalidates prior approvals.
* The approval is bound to one destination (owner/repo/pull_number) and to
  the source revision that was audited. If the pull request head moves,
  the approval is stale and a new audit is required.
* ``REJECT`` cancels. ``EDIT ...`` replaces the draft and clears approval.
* Duplicate posting is refused: one approval publishes at most once.
"""

from __future__ import annotations

import hashlib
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
    """A report draft plus everything an approval is bound to."""

    report_text: str
    destination: Destination
    source_revision: str  # pull request head SHA that was audited

    @property
    def draft_id(self) -> str:
        digest = hashlib.sha256(self.report_text.encode("utf-8")).hexdigest()
        return digest[:12]

    def approval_command(self) -> str:
        return f"APPROVE {self.draft_id}"


@dataclass
class ApprovalLedger:
    """Tracks which (draft, destination) pairs have been published.

    Pure in-memory duplicate-post protection for one execution. A worker
    restart that replays the workflow rebuilds this state from the
    deterministic replay of events, as the workflow engine does for all
    workflow state.
    """

    published: dict[str, str] = field(default_factory=dict)

    def already_published(self, draft: AuditDraft) -> bool:
        return self.published.get(draft.draft_id) == draft.destination.key()

    def record_publication(self, draft: AuditDraft) -> None:
        self.published[draft.draft_id] = draft.destination.key()


def evaluate_reply(reply: str, draft: AuditDraft) -> tuple[ApprovalOutcome, str | None]:
    """Classify one user reply against the draft awaiting approval.

    Returns (outcome, edited_text). edited_text is set only for EDIT.

    The command word is case-insensitive; the draft id is exact and
    case-sensitive, so an id that differs in any character (including
    hex letter case) never approves.

    Fail closed: anything that is not the exact approval command, REJECT,
    or EDIT is AMBIGUOUS, never an approval.
    """
    text = reply.strip()
    if not text:
        return ApprovalOutcome.AMBIGUOUS, None
    if text.upper() == "REJECT":
        return ApprovalOutcome.REJECTED, None
    parts = text.split(None, 1)
    if parts and parts[0].upper() == "APPROVE":
        if len(parts) == 2 and parts[1] == draft.draft_id:
            return ApprovalOutcome.APPROVED, None
        return ApprovalOutcome.AMBIGUOUS, None
    if text.upper().startswith("EDIT"):
        body = text[4:].strip()
        if not body:
            return ApprovalOutcome.AMBIGUOUS, None
        return ApprovalOutcome.EDIT, body
    return ApprovalOutcome.AMBIGUOUS, None


def check_publication_preconditions(
    draft: AuditDraft,
    ledger: ApprovalLedger,
    *,
    current_revision: str,
    current_destination: Destination,
) -> list[str]:
    """All reasons publication must not proceed. Empty list means allowed."""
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
    if ledger.already_published(draft):
        problems.append("duplicate publication: this draft was already posted")
    return problems


def destination_from_input(owner: str, repo: str, pull_number: int) -> Destination:
    if not owner or not repo or pull_number <= 0:
        raise ValueError("destination requires owner, repo and a positive pull number")
    return Destination(owner=owner, repo=repo, pull_number=pull_number)
