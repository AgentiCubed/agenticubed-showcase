"""Audit a GPU training-workload optimization pull request.

Methodology: the Halo/Nyamkhuu field guide. Start from the artifacts in the
pull request, recompute the numbers, verify claims against the diff, and post
the report as a PR comment only after a human approves the draft.
"""

import json
from typing import Any

import pydantic
import mistralai.workflows as workflows
import mistralai.workflows.plugins.mistralai as workflows_mistralai
from mistralai.workflows import Depends
from mistralai.workflows.plugins.mistralai.connectors import (
    ConnectorClient,
    connector,
    uses_connectors,
)

github_connector = connector("github_app")

MAX_ARTIFACT_CHARS = 120_000
MAX_DIFF_CHARS = 80_000
ARTIFACT_EXTENSIONS = (".json", ".yaml", ".yml", ".txt", ".md")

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
3. Numerical audit - recompute every rate, ratio and percentage change you
   report as 100 x (optimized - baseline) / |baseline|, and note why the
   absolute-value denominator matters for negative losses. Report first loss,
   first and median gradient norms, and peak memory where the artifacts
   supply them.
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
    if isinstance(result, list):
        texts = []
        for item in result:
            text = _extract_text(item)
            if text:
                texts.append(text)
        return "\n".join(texts)
    if isinstance(result, dict):
        for key in ("content", "text", "output", "message"):
            if key in result:
                text = _extract_text(result[key])
                if text:
                    return text
        return _as_text(result)
    for attr in ("content", "text", "output"):
        value = getattr(result, attr, None)
        if value is not None:
            text = _extract_text(value)
            if text:
                return text
    return _as_text(result)


@workflows.activity(name="run-audit")
async def run_audit(evidence: dict[str, Any]) -> str:
    auditor = workflows_mistralai.Agent(
        model="mistral-small-latest",
        name="optimization-auditor",
        description="Audits optimization PRs with the Halo field-guide methodology",
        instructions=AUDIT_INSTRUCTIONS,
    )
    result = await workflows_mistralai.Runner.run(
        agent=auditor,
        inputs=_evidence_block(evidence),
        session=workflows_mistralai.RemoteSession(),
    )
    report = _extract_text(result).strip()
    if not report:
        raise workflows.WorkflowError("The auditor returned an empty report")
    return report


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
        report = await run_audit(evidence)

        await workflows_mistralai.send_assistant_message(
            f"Draft audit report for {request.owner}/{request.repo}"
            f"#{request.pull_number}:\n\n{report}\n\n"
            "Reply **post** to publish it as a PR comment, **reject** to "
            "discard it, or send the edited report text to replace the draft."
        )

        report_to_post = report
        while True:
            decision = await self.wait_for_input(
                workflows_mistralai.ChatInput(
                    "Post the audit report to the pull request?",
                    suggestions=[
                        [workflows_mistralai.TextChunk(text="post")],
                        [workflows_mistralai.TextChunk(text="reject")],
                    ],
                )
            )
            answer = (decision.message[0].text if decision.message else "").strip()
            normalized = answer.lower()
            if normalized.startswith("reject"):
                return workflows_mistralai.ChatAssistantWorkflowOutput(
                    content=[
                        workflows_mistralai.TextOutput(
                            text="Rejected. Nothing was posted to the pull request."
                        )
                    ]
                )
            if normalized.startswith("post"):
                break
            report_to_post = answer
            await workflows_mistralai.send_assistant_message(
                "Draft replaced with your text. Reply **post** to publish it "
                "or **reject** to discard."
            )

        post_result = await post_pr_comment(
            request.owner,
            request.repo,
            request.pull_number,
            report_to_post,
        )
        return workflows_mistralai.ChatAssistantWorkflowOutput(
            content=[
                workflows_mistralai.TextOutput(
                    text=f"Audit report posted.\n\n{post_result}"
                )
            ]
        )
