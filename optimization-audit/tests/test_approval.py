"""Approval-gate regression tests. Mocked interfaces only; nothing posts.

Covers the Priority-0 human-approval safeguard requirements: exact
confirmation, binding to the draft, destination and audited revision,
invalidation on change, fail-closed ambiguity, duplicate-post refusal and
draft-edit/publication separation.
"""

from __future__ import annotations

import pytest

from workflows.approval import (
    create_draft,
    ApprovalLedger,
    ApprovalOutcome,
    AuditDraft,
    check_publication_preconditions,
    destination_from_input,
    evaluate_reply,
)


def make_draft(report_text="REPORT-A", owner="org", repo="r", pr=1, rev="aa111"):
    return AuditDraft(
        report_text=report_text,
        destination=destination_from_input(owner, repo, pr),
        source_revision=rev,
    )


def test_draft_id_binds_to_the_exact_report_text():
    assert make_draft("REPORT-A").draft_id == make_draft("REPORT-A").draft_id
    assert make_draft("REPORT-A").draft_id != make_draft("REPORT-B").draft_id


def test_exact_command_approves():
    draft = make_draft()
    outcome, _, _ = evaluate_reply(draft.approval_command(), draft)
    assert outcome is ApprovalOutcome.APPROVED


@pytest.mark.parametrize(
    "reply",
    [
        "post",
        "POST",
        "post please",
        "APPROVE",
        "APPROVE deadbeef1234",
        "approve 012345678901",  # wrong id, right shape
        "approved",
        "yes",
        "y",
        "looks good, post it",
        "publish",
        "",
        "   ",
    ],
)
def test_prefixes_prose_and_wrong_ids_fail_closed(reply):
    draft = make_draft()
    outcome, _, _ = evaluate_reply(reply, draft)
    assert outcome is ApprovalOutcome.AMBIGUOUS


def test_command_case_insensitive_but_id_exact():
    draft = make_draft()
    assert evaluate_reply(draft.approval_command().upper(), draft)[0] is ApprovalOutcome.APPROVED
    assert evaluate_reply(draft.approval_command().lower(), draft)[0] is ApprovalOutcome.APPROVED
    # a draft whose id contains a hex letter: letter-case changes must fail
    idx = 0
    while "a" not in make_draft(f"report-{idx}").draft_id and idx < 1000:
        idx += 1
    lettered = make_draft(f"report-{idx}")
    assert any(c.isalpha() for c in lettered.draft_id)
    wrong = "APPROVE " + lettered.draft_id.upper()
    assert evaluate_reply(wrong, lettered)[0] is ApprovalOutcome.AMBIGUOUS
    # whitespace inside the id never approves
    assert (
        evaluate_reply(f"APPROVE {lettered.draft_id[:6]} {lettered.draft_id[6:]}", lettered)[0]
        is ApprovalOutcome.AMBIGUOUS
    )


def test_reject_cancels():
    draft = make_draft()
    outcome, _, _ = evaluate_reply("REJECT", draft)
    assert outcome is ApprovalOutcome.REJECTED
    outcome, _, _ = evaluate_reply("reject the draft please", draft)
    assert outcome is ApprovalOutcome.AMBIGUOUS  # not an exact command


def test_edit_replaces_draft_and_clears_prior_approval():
    draft = make_draft("REPORT-A")
    outcome, edited, _ = evaluate_reply("EDIT REPORT-B body", draft)
    assert outcome is ApprovalOutcome.EDIT
    assert edited == "REPORT-B body"
    replacement = make_draft("REPORT-B body", rev=draft.source_revision)
    # the old approval command does not authorize the replacement
    assert evaluate_reply(draft.approval_command(), replacement)[0] is ApprovalOutcome.AMBIGUOUS


def test_edit_without_body_is_ambiguous():
    draft = make_draft()
    assert evaluate_reply("EDIT", draft)[0] is ApprovalOutcome.AMBIGUOUS
    assert evaluate_reply("EDIT    ", draft)[0] is ApprovalOutcome.AMBIGUOUS


def test_publication_allowed_when_nothing_changed():
    draft = make_draft()
    ledger = ApprovalLedger()
    assert check_publication_preconditions(
        draft, ledger, current_revision=draft.source_revision,
        current_destination=draft.destination,
    ) == []


def test_publication_refused_when_head_revision_moves():
    draft = make_draft(rev="aa111")
    problems = check_publication_preconditions(
        draft, ApprovalLedger(), current_revision="bb222",
        current_destination=draft.destination,
    )
    assert any("revision changed" in p for p in problems)


def test_publication_refused_when_destination_differs():
    draft = make_draft(owner="org", repo="r", pr=1)
    other = destination_from_input("org", "r", 2)
    problems = check_publication_preconditions(
        draft, ApprovalLedger(), current_revision=draft.source_revision,
        current_destination=other,
    )
    assert any("destination changed" in p for p in problems)


def test_publication_refused_for_duplicates():
    draft = make_draft()
    ledger = ApprovalLedger()
    ledger.record_publication(draft)
    problems = check_publication_preconditions(
        draft, ledger, current_revision=draft.source_revision,
        current_destination=draft.destination,
    )
    assert any("duplicate" in p for p in problems)


def test_invalid_destination_input_is_rejected():
    with pytest.raises(ValueError):
        destination_from_input("", "r", 1)
    with pytest.raises(ValueError):
        destination_from_input("o", "", 1)
    with pytest.raises(ValueError):
        destination_from_input("o", "r", 0)


def test_ledger_separates_destinations():
    draft = make_draft(pr=1)
    ledger = ApprovalLedger()
    ledger.record_publication(draft)
    same_text_elsewhere = make_draft(pr=2)
    assert not ledger.already_published(same_text_elsewhere)


# --- AUDIT-02a: nonce, expiry, race, approval record ------------------------


def make_bound_draft(**kw):
    return create_draft(
        report_text=kw.pop("report_text", "REPORT-A"),
        destination=destination_from_input("org", "r", 1),
        source_revision=kw.pop("rev", "aa111"),
        **kw,
    )


def test_nonce_is_required_when_present_and_exact():
    draft = make_bound_draft(now=1000.0, ttl_seconds=60.0)
    assert draft.nonce
    assert draft.expires_at == 1060.0
    command = draft.approval_command()
    assert command.startswith("APPROVE ")
    # exact id + exact nonce approves
    outcome, _, record = evaluate_reply(command, draft, now=1001.0)
    assert outcome is ApprovalOutcome.APPROVED
    assert record is not None
    # missing nonce fails closed
    assert evaluate_reply(f"APPROVE {draft.draft_id}", draft)[0] is ApprovalOutcome.AMBIGUOUS
    # wrong nonce fails closed
    assert (
        evaluate_reply(f"APPROVE {draft.draft_id} deadbeefdeadbeef", draft)[0]
        is ApprovalOutcome.AMBIGUOUS
    )
    # extra tokens fail closed
    assert (
        evaluate_reply(command + " please", draft)[0] is ApprovalOutcome.AMBIGUOUS
    )


def test_nonces_differ_between_drafts_so_replay_fails():
    a = make_bound_draft()
    b = make_bound_draft()
    assert a.nonce != b.nonce
    # a's approval command never approves b
    assert evaluate_reply(a.approval_command(), b)[0] is ApprovalOutcome.AMBIGUOUS


def test_approval_record_captures_the_full_binding():
    draft = make_bound_draft(
        base_revision="bb000", evidence_digest="e" * 64, now=1000.0, ttl_seconds=60.0
    )
    _, _, record = evaluate_reply(
        draft.approval_command(), draft, approver="james", now=1002.0
    )
    assert record.draft_id == draft.draft_id
    assert record.nonce == draft.nonce
    assert record.destination_key == draft.destination.key()
    assert record.source_revision == "aa111"
    assert record.base_revision == "bb000"
    assert record.evidence_digest == "e" * 64
    assert record.approver == "james"
    assert record.approved_at == 1002.0
    ledger = ApprovalLedger()
    ledger.record_publication(draft, record)
    assert ledger.records == [record]


def test_expired_approval_never_publishes():
    draft = make_bound_draft(now=1000.0, ttl_seconds=60.0)
    ledger = ApprovalLedger()
    # approved within the window, but publication attempted after expiry
    outcome, _, _ = evaluate_reply(draft.approval_command(), draft, now=1010.0)
    assert outcome is ApprovalOutcome.APPROVED
    problems = check_publication_preconditions(
        draft, ledger,
        current_revision=draft.source_revision,
        current_destination=draft.destination,
        now=1061.0,
    )
    assert any("expired" in p for p in problems)


def test_expiry_check_fails_closed_without_a_clock():
    draft = make_bound_draft(now=1000.0, ttl_seconds=60.0)
    problems = check_publication_preconditions(
        draft, ApprovalLedger(),
        current_revision=draft.source_revision,
        current_destination=draft.destination,
        now=None,
    )
    assert any("expiry cannot be verified" in p for p in problems)


def test_check_to_post_race_is_refused():
    draft = make_draft()
    problems = check_publication_preconditions(
        draft, ApprovalLedger(),
        current_revision="aa111",
        current_destination=draft.destination,
        refetched_revision="cc333",  # head moved between check and post
    )
    assert any("race detected" in p for p in problems)
    # identical refetch publishes
    assert check_publication_preconditions(
        draft, ApprovalLedger(),
        current_revision="aa111",
        current_destination=draft.destination,
        refetched_revision="aa111",
    ) == []


def test_legacy_draft_without_nonce_still_uses_id_only_command():
    draft = make_draft()  # no nonce, no expiry
    assert draft.approval_command() == f"APPROVE {draft.draft_id}"
    assert evaluate_reply(draft.approval_command(), draft)[0] is ApprovalOutcome.APPROVED

