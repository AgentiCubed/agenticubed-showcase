# MISTRAL Decision Requests — Senior Engineer 1

Open decisions reserved to James (all others remain governed by the
Founder and VP decision registers; nothing here authorizes work).

| # | Decision | Context | Default if unaddressed |
|---|---|---|---|
| 1 | Redeploy the optimization-audit worker | Deployed worker still serves pre-remediation `main` @ b01ea79 [REPORTED]; remediated code (decimal engine, exact approval gate, oracle) is merged on `main` | Worker remains pre-remediation; no audit run is represented as using the remediated engine |
| 2 | SCE-04 buildout (gate-1 completeness) | Branch binding, idempotency key, independent opportunity-log reconciliation, checkpoint-head comparison are [MISSING] | Gates stay partial; plan documents the gaps |
| 3 | AUDIT-02b wiring | Workflow records base_revision but does not fetch the base SHA | Field stays empty; no claim depends on it |
| 4 | Provider receipt-chain work (D4 prerequisite) | Required before any terminal-effect claim | Terminal-effect claims remain abstained |
| 5 | Inkling rights clearance (recorded) | Synthetic-oracle policy in effect per Founder instruction; attribution package drafted, ships only with numbers post-clearance | No third-party-derived rows in any public fixture |
| 6 | NNF-Core 7 review exceptions | Interface proposal (R1–R6) merged; exceptions still [UNKNOWN] pending review artifacts re-share to a future session | No integration proposed |
| 7 | Gates 3–7 build order after OA review slot | VP decision register priority 3 (OA first, read-only) | No buildout without a new assignment |

Recorded decisions (no action needed):

- Merge queue of 2026-12-25: Founder approved and merged showcase #3,
  #4, #5, #6 and SCE #1, #2, #3.
- Inkling policy: synthetic public oracle now; Inkling rows
  post-clearance (Founder, this session).
- SCE work proceeds in the AgentiCubed org fork (Founder, this
  session).
