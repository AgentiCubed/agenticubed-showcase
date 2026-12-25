"""Audit a GPU training-workload optimization pull request.

Publication safety: every artifact this workflow reads (PR description,
files, diffs, artifact contents) is untrusted data. It informs the draft
report but can never authorize publication, redirect the destination,
or override the approval gate. Authorization comes only from the exact,
draft-bound approval command typed in the conversation.

Methodology: the Halo/Nyamkhuu field guide. Start from the artifacts in the
pull request, recompute the numbers, verify claims against the diff, and post
the report as a PR comment only after a human approves the draft.
"""

import hashlib
import json
import time
from typing import Any

import pydantic
import mistralai.workflows as workflows
import mistralai.workflows.plugins.mistralai as workflows_mistralai
from mistralai.client.models import ChatCompletionRequest, SystemMessage, UserMessage
from mistralai.workflows import Depends
from mistralai.workflows.plugins.mistralai.connectors import (
    ConnectorClient,
    connector,
    uses_connectors,
)

github_connector = connector("github_app")

from .approval import (
    ApprovalLedger,
    ApprovalOutcome,
    AuditDraft,
    check_publication_preconditions,
    create_draft,
    destination_from_input,
    evaluate_reply,
)
from .numerical import (
    Direction,
    Finding,
    MetricDefinition,
    Status,
    UnitFamily,
    check_claimed_value,
    findings_to_json,
    unit_family_for,
    verify_measurement_pair,
)

MAX_ARTIFACT_CHARS = 120_000
MAX_DIFF_CHARS = 80_000
ARTIFACT_EXTENSIONS = (".json", ".yaml", ".yml", ".txt", ".md")
APPROVAL_TTL_SECONDS = 24 * 3600

AUDIT_INSTRUCTIONS = """\
You audit GPU training-workload optimization pull requests using the Halo
field-guide methodology. You receive the PR description, its diff, the list of
changed files, and any result artifacts (result.json, submission.yaml, kit
reports, pair contexts) found in the PR tree.

Produce a Markdown audit report with exactly these sections:

1. Scope and evidence - what was audited: workload, hardware, seed/repeat
   policy, kit integrity. Note the one-repeat rule and what it prevents.
2. Claim verification - check each explicit claim in the PR description
   against the diff and artifacts. Name claims the evidence does not support.
3. Numerical audit - list the measurements the artifacts supply
   (throughput, durations, losses, gradient norms, peak memory) and state
   the comparisons; the deterministic engine recomputes every number and
   its results are appended to the report verbatim. Do not present a
   calculated rate, ratio or percentage unless the underlying two
   measurements appear in your extraction block below.
4. Mechanism and risks - what the diff actually changes; memory trade-offs;
   reversibility (per-feature switches, hardware checks, fallbacks); whether
   the branch actually taken is recorded.
5. Verdict - one of: supported / partially supported / not supported, with
   the single most important missing measurement.

Hard rules:
- Never invent a number. Every figure must come from the supplied evidence
  and cite the artifact it came from in backticks.
- If an artifact is missing or truncated, say so in the report instead of
  guessing.
- Ratios with different units or baselines cannot be compared; say so when
  you see it attempted.
- Keep the report under 900 words.

After the report, emit one JSON code block with the measurements and
claims you extracted, exactly:

```json
{
  "measurements": [
    {"name": "...", "value": 0, "unit": "samples/s", "role": "baseline",
     "source": "artifacts/result.json", "field": "metrics.throughput",
     "hardware": "...", "seed": "42", "repeats": "1", "run_label": "...",
     "unit_family": ""}
  ],
  "claims": [
    {"metric": "samples_per_second", "kind": "relative_change_pct",
     "value": 0, "tolerance": 1e-06}
  ]
}
```

"role" is "baseline" or "candidate". "source" and "field" are required
and must identify where the value came from. "unit_family" is only for
units the engine does not know; leave it empty otherwise. "kind" is one
of: speedup_ratio, time_saved_pct, relative_change_pct,
absolute_difference. All published numbers are recomputed by the
deterministic engine from these records; the engine's findings are
binding.
"""



class AuditRequest(pydantic.BaseModel):
    owner: str
    repo: str
    pull_number: int
    base_ref: str | None = None


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, indent=2, default=str)
    except (TypeError, ValueError):
        return str(value)


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "\n... [truncated]"


@workflows.activity(name="gather-pr-evidence")
async def gather_pr_evidence(
    owner: str,
    repo: str,
    pull_number: int,
    base_ref: str | None,
    github: ConnectorClient = Depends(github_connector),
) -> dict[str, Any]:
    common = {"owner": owner, "repo": repo, "pullNumber": pull_number}
    pr = await github.call_tool(
        tool_name="pull_request_read", arguments={**common, "method": "get"}
    )
    diff = await github.call_tool(
        tool_name="pull_request_read", arguments={**common, "method": "get_diff"}
    )
    files = await github.call_tool(
        tool_name="pull_request_read", arguments={**common, "method": "get_files"}
    )

    changed = _as_text(files)
    candidate_paths: list[str] = []
    for line in changed.splitlines():
        for marker in ('"filename"', '"path"'):
            start = line.find(marker)
            if start == -1:
                continue
            segment = line[start + len(marker):].lstrip(" :").strip('",')
            if segment and segment not in candidate_paths:
                candidate_paths.append(segment)
            break

    artifacts: list[str] = []
    for path in candidate_paths:
        if not path.endswith(ARTIFACT_EXTENSIONS):
            continue
        try:
            content = await github.call_tool(
                tool_name="get_file_contents",
                arguments={
                    "owner": owner,
                    "repo": repo,
                    "path": path,
                    "ref": f"refs/pull/{pull_number}/head",
                },
            )
        except Exception:
            continue
        artifacts.append(
            f"--- {path} ---\n" + _clip(_as_text(content), 20_000)
        )
        if sum(len(a) for a in artifacts) >= MAX_ARTIFACT_CHARS:
            break

    head_ref = None
    head_match = None
    head_text = _as_text(pr)
    for key in ("head", "head_ref", "source_branch"):
        idx = head_text.find(f'"{key}"')
        if idx != -1:
            head_match = head_text[idx: idx + 400]
            break

    return {
        "pr": _clip(head_text, 6_000),
        "head_context": head_match or "(head ref not found)",
        "diff": _clip(_as_text(diff), MAX_DIFF_CHARS),
        "changed_files": _clip(changed, 12_000),
        "artifacts": artifacts,
        "base_ref": base_ref or "(pr base branch)",
    }


def _evidence_block(evidence: dict[str, Any]) -> str:
    parts = [
        "## Pull request",
        evidence["pr"],
        "## Diff",
        evidence["diff"],
        "## Changed files",
        evidence["changed_files"],
    ]
    if evidence["artifacts"]:
        parts.append("## Artifacts")
        parts.extend(evidence["artifacts"])
    else:
        parts.append(
            "## Artifacts\nNone found in the changed paths. Report their absence."
        )
    return "\n\n".join(parts)


def _extract_text(result: Any) -> str:
    if isinstance(result, str):
        return result
    try:
        return json.dumps(result, indent=2, default=str)
    except (TypeError, ValueError):
        return str(result)


@workflows.activity(name="run-audit")
async def run_audit(evidence: dict[str, Any]) -> str:
    response = await workflows_mistralai.mistralai_chat_complete(
        ChatCompletionRequest(
            model="mistral-small-latest",
            messages=[
                SystemMessage(role="system", content=AUDIT_INSTRUCTIONS),
                UserMessage(role="user", content=_evidence_block(evidence)),
            ],
        )
    )
    report = (response.choices[0].message.content or "").strip()
    if not report:
        raise workflows.WorkflowError("The auditor returned an empty report")
    report_text, extraction = _split_extraction(report)
    return report_text, extraction


def _split_extraction(report: str) -> tuple[str, dict[str, Any]]:
    """Separate the Markdown report from the trailing JSON extraction block.

    A missing or malformed block is visible, not silent: the extraction
    becomes empty and the numerical section reports that no measurement
    was machine-verifiable.
    """
    marker = "```json"
    idx = report.rfind(marker)
    if idx == -1:
        return report, {"measurements": [], "claims": []}
    report_text = report[:idx].strip()
    tail = report[idx + len(marker):]
    end = tail.rfind("```")
    block = tail[:end] if end != -1 else tail
    try:
        parsed = json.loads(block)
    except (ValueError, TypeError):
        return report_text, {"measurements": [], "claims": [],
                            "parse_error": "malformed JSON block"}
    if not isinstance(parsed, dict):
        return report_text, {"measurements": [], "claims": [],
                             "parse_error": "extraction is not an object"}
    return report_text, {
        "measurements": parsed.get("measurements") or [],
        "claims": parsed.get("claims") or [],
    }


METRIC_DEFINITIONS: list[MetricDefinition] = [
    MetricDefinition("samples_per_second", UnitFamily.RATE_PER_SECOND,
                     Direction.HIGHER_IS_BETTER),
    MetricDefinition("tokens_per_second", UnitFamily.RATE_PER_SECOND,
                     Direction.HIGHER_IS_BETTER),
    MetricDefinition("step_time", UnitFamily.DURATION_SECONDS,
                     Direction.LOWER_IS_BETTER),
    MetricDefinition("cold_start_time", UnitFamily.DURATION_SECONDS,
                     Direction.LOWER_IS_BETTER),
    MetricDefinition("loss", UnitFamily.LOSS, Direction.LOWER_IS_BETTER),
    MetricDefinition("first_loss", UnitFamily.LOSS, Direction.LOWER_IS_BETTER),
    MetricDefinition("peak_memory", UnitFamily.MEMORY_GIB,
                     Direction.LOWER_IS_BETTER),
    MetricDefinition("gradient_norm", UnitFamily.GRADIENT_NORM,
                     Direction.DIRECTION_FREE),
]

_FAMILY_DEFAULTS: dict[str, tuple[str, str]] = {
    UnitFamily.RATE_PER_SECOND: ("rate_per_second", Direction.HIGHER_IS_BETTER),
    UnitFamily.DURATION_SECONDS: ("step_time", Direction.LOWER_IS_BETTER),
    UnitFamily.LOSS: ("loss", Direction.LOWER_IS_BETTER),
    UnitFamily.MEMORY_GIB: ("peak_memory", Direction.LOWER_IS_BETTER),
    UnitFamily.GRADIENT_NORM: ("gradient_norm", Direction.DIRECTION_FREE),
}


def _definition_for(records: list[dict[str, Any]]) -> MetricDefinition | None:
    """Pick the definition for a group of same-named records.

    Explicit name match first. Otherwise the unit family picks a default
    definition; the definition's name is a label and comparability never
    depends on metric names matching.
    """
    name = str(records[0].get("name", "")).strip()
    for definition in METRIC_DEFINITIONS:
        if definition.name == name:
            return definition
    family = unit_family_for(str(records[0].get("unit", "")))
    if family in _FAMILY_DEFAULTS:
        label, direction = _FAMILY_DEFAULTS[family]
        return MetricDefinition(label, family, direction)
    return None


def _insufficient_extraction_finding(reason: str) -> Finding:
    return Finding(
        metric="extraction",
        formula="",
        baseline={},
        candidate={},
        assumptions={},
        status=Status.INSUFFICIENT_EVIDENCE,
        unrounded_result=None,
        display_result=f"insufficient evidence: {reason}",
        reason=reason,
    )


@workflows.activity(name="run-numerical-verification")
async def run_numerical_verification(
    extraction: dict[str, Any],
) -> tuple[str, str]:
    """Deterministic recomputation of every extracted measurement pair.

    Returns (human-readable section, machine-readable JSON). Structural
    problems in the extraction are reported, never smoothed over.
    """
    measurements: list[dict[str, Any]] = list(extraction.get("measurements") or [])
    claims: list[dict[str, Any]] = list(extraction.get("claims") or [])
    findings: list[Finding] = []

    if extraction.get("parse_error"):
        findings.append(
            _insufficient_extraction_finding(str(extraction["parse_error"]))
        )

    by_name: dict[str, list[dict[str, Any]]] = {}
    for record in measurements:
        if not isinstance(record, dict):
            findings.append(
                _insufficient_extraction_finding(
                    "measurement record is not an object"
                )
            )
            continue
        by_name.setdefault(str(record.get("name", "")), []).append(record)

    pair_findings: list[Finding] = []
    for name, records in sorted(by_name.items()):
        definition = _definition_for(records)
        if definition is None:
            pair_findings.append(
                _insufficient_extraction_finding(
                    f"no metric definition for {name!r}: unknown unit or"
                    " unit family; not compared by name"
                )
            )
            continue
        pair_findings.append(verify_measurement_pair(records, definition))
    findings.extend(pair_findings)

    by_metric = {f.metric: f for f in pair_findings if f.status == Status.VALID}
    for claim in claims:
        if not isinstance(claim, dict):
            findings.append(
                _insufficient_extraction_finding("claim is not an object")
            )
            continue
        finding = by_metric.get(str(claim.get("metric", "")))
        if finding is None:
            finding = _insufficient_extraction_finding("no valid finding")
        findings.append(check_claimed_value(claim, finding))

    lines = ["### Deterministic numerical verification (engine-computed)", ""]
    if not measurements and not claims:
        lines.append(
            "No measurements or claims were machine-extractable from the"
            " evidence. No numerical finding in this report is verified."
        )
    for f in findings:
        lines.append(f"- **{f.metric}**: {f.display_result}")
    lines.append("")
    lines.append(
        "Every number above is recomputed by the deterministic engine from"
        " the extracted records, with formulas, sources, units and"
        " assumptions retained in the machine-readable block."
    )
    return "\n".join(lines), findings_to_json(findings)


@workflows.activity(name="fetch-pr-head-sha")
async def fetch_pr_head_sha(
    owner: str,
    repo: str,
    pull_number: int,
    github: ConnectorClient = Depends(github_connector),
) -> str:
    """Current head SHA of the pull request, for approval binding.

    Fail closed: if the revision cannot be established, raise. The
    workflow treats an unknown revision as unverifiable and refuses
    publication rather than approving against an unknown state.
    """
    errors = []
    for ref in (f"refs/pull/{pull_number}/head", f"pull/{pull_number}/head"):
        try:
            result = await github.call_tool(
                tool_name="get_commit",
                arguments={"owner": owner, "repo": repo, "sha": ref, "detail": "none"},
            )
            sha = _extract_head_sha(result)
            if sha:
                return sha
            errors.append(f"{ref}: no sha in response")
        except Exception as exc:  # noqa: BLE001 - reported, never swallowed
            errors.append(f"{ref}: {exc}")
    raise workflows.WorkflowError(
        "Could not establish the pull request head revision: " + "; ".join(errors)
    )


def _extract_head_sha(commit_result: Any) -> str | None:
    text = _as_text(commit_result)
    import re

    match = re.search(r'"sha"\s*:\s*"([0-9a-f]{40})"', text)
    return match.group(1) if match else None


@workflows.activity(name="post-pr-comment")
async def post_pr_comment(
    owner: str,
    repo: str,
    pull_number: int,
    body: str,
    github: ConnectorClient = Depends(github_connector),
) -> str:
    result = await github.call_tool(
        tool_name="add_issue_comment",
        arguments={
            "owner": owner,
            "repo": repo,
            "issue_number": pull_number,
            "body": body,
        },
    )
    return _as_text(result)


@workflows.workflow.define(name="optimization-audit", on_behalf_of=True)
@uses_connectors(github_connector)
class OptimizationAuditWorkflow(workflows.InteractiveWorkflow):
    @workflows.workflow.entrypoint
    async def run(self, request: AuditRequest) -> workflows_mistralai.ChatAssistantWorkflowOutput:
        evidence = await gather_pr_evidence(
            request.owner,
            request.repo,
            request.pull_number,
            request.base_ref,
        )
        report, extraction = await run_audit(evidence)
        numerical_section, numerical_json = await run_numerical_verification(
            extraction
        )
        full_report = (
            report
            + "\n\n"
            + numerical_section
            + "\n\n<details><summary>Machine-readable findings (JSON)</summary>\n\n```json\n"
            + numerical_json
            + "\n```\n\n</details>"
        )
        head_sha = await fetch_pr_head_sha(
            request.owner, request.repo, request.pull_number
        )
        evidence_digest = hashlib.sha256(
            json.dumps(extraction, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
        draft = create_draft(
            report_text=full_report,
            destination=destination_from_input(
                request.owner, request.repo, request.pull_number
            ),
            source_revision=head_sha,
            evidence_digest=evidence_digest,
            now=time.time(),
            ttl_seconds=APPROVAL_TTL_SECONDS,
        )
        ledger = ApprovalLedger()

        await self._present_draft(draft)

        while True:
            decision = await self.wait_for_input(
                workflows_mistralai.ChatInput(
                    f"Approve the draft for publication? Reply exactly"
                    f" `{draft.approval_command()}` to publish, `REJECT` to"
                    " discard, or `EDIT <new text>` to replace the draft.",
                    suggestions=[
                        [workflows_mistralai.TextChunk(text=draft.approval_command())],
                        [workflows_mistralai.TextChunk(text="REJECT")],
                    ],
                )
            )
            answer = (decision.message[0].text if decision.message else "").strip()
            outcome, edited, approval_record = evaluate_reply(
                answer, draft, approver="conversation-user", now=time.time()
            )
            if outcome is ApprovalOutcome.REJECTED:
                return workflows_mistralai.ChatAssistantWorkflowOutput(
                    content=[
                        workflows_mistralai.TextOutput(
                            text="Rejected. Nothing was posted to the pull request."
                        )
                    ]
                )
            if outcome is ApprovalOutcome.EDIT:
                draft = create_draft(
                    report_text=edited,
                    destination=draft.destination,
                    source_revision=head_sha,
                    evidence_digest=evidence_digest,
                    now=time.time(),
                    ttl_seconds=APPROVAL_TTL_SECONDS,
                )
                approval_record = None
                await self._present_draft(draft)
                continue
            if outcome is ApprovalOutcome.APPROVED:
                break
            await workflows_mistralai.send_assistant_message(
                "That reply is not an exact command, so nothing was"
                " published. Reply exactly"
                f" `{draft.approval_command()}` to publish, `REJECT` to"
                " discard, or `EDIT <new text>` to replace the draft."
            )

        current_sha = await fetch_pr_head_sha(
            request.owner, request.repo, request.pull_number
        )
        refetched_sha = await fetch_pr_head_sha(
            request.owner, request.repo, request.pull_number
        )
        problems = check_publication_preconditions(
            draft,
            ledger,
            current_revision=current_sha,
            current_destination=draft.destination,
            now=time.time(),
            refetched_revision=refetched_sha,
        )
        if problems:
            return workflows_mistralai.ChatAssistantWorkflowOutput(
                content=[
                    workflows_mistralai.TextOutput(
                        text="Publication refused, fail closed:\n- "
                        + "\n- ".join(problems)
                        + "\n\nRe-run the audit on the current pull request"
                        " head and approve the new draft."
                    )
                ]
            )
        ledger.record_publication(draft, approval_record)
        post_result = await post_pr_comment(
            request.owner,
            request.repo,
            request.pull_number,
            draft.report_text,
        )
        return workflows_mistralai.ChatAssistantWorkflowOutput(
            content=[
                workflows_mistralai.TextOutput(
                    text=f"Audit report posted.\n\n{post_result}"
                )
            ]
        )

    async def _present_draft(self, draft: AuditDraft) -> None:
        await workflows_mistralai.send_assistant_message(
            f"Draft audit report (draft id `{draft.draft_id}`, audited head"
            f" `{draft.source_revision}`):\n\n{draft.report_text}\n\n"
            f"Reply exactly `{draft.approval_command()}` to publish it as a"
            " PR comment, `REJECT` to discard it, or `EDIT <new text>` to"
            " replace the draft. The approval is bound to this draft, this"
            " pull request, and this audited revision."
        )
