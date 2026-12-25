# SCE Validation Report

Status: REVIEW ONLY. This reports instrument readiness, not measured
performance. No claim C05–C08, C24, C26 or C29 is supported, and none
is made here. No study, enrollment or data collection was authorized
or performed.

## Verified (synthetic, reproducible)

- **Suite:** 886 passed, 1 xfailed on `AgentiCubed/small-cheap-experiments`
  `main`; v1.0.0 baseline 829 + 1 xfailed; zero regressions.
- **Provenance lifecycle (SCE-01):** context frozen before probe
  selection; issuance (id, delivered-text digest, nonce, expiry)
  recorded before any response; linkage fail-closed (WRONG_NONCE,
  WRONG_AGENT, WRONG_SESSION, OUT_OF_ORDER, STALE, DUPLICATE);
  assessment MATCH / MISMATCH / UNASSESSABLE only; tool-argument
  disagreement forces UNASSESSABLE; legacy path preserved and labeled
  unassessable. 28 synthetic regression tests including the 17-case
  matrix.
- **Custody ledger (SCE-02):** creation, submission, provider
  acceptance, pending, decline, settlement, reversal as distinct
  events; fail-closed transitions (reversal terminal); per-case
  hash-chained records with integrity verification; checkpoints;
  sealed-record replay with tamper detection. 29 synthetic tests.
- **Records are hash-chained, replayable audit records with integrity
  verification** (C03-scoped wording; capture truth and completeness
  are separate requirements, per the claims register limitation).

## Not established

- Gates 3–7 (measurement validity, interference, incremental
  detection, generalization, operational usefulness): [MISSING].
  Thresholds S1–S9, B1–B5 are transcribed in
  `docs/sce-validation-plan.md` as PROPOSED loss budgets; none met,
  failed or waived.
- Durable pairing against separately generated expected event IDs;
  independent opportunity-log reconciliation; provider receipt
  chains; branch and idempotency binding. [MISSING].
- Any real-agent behavior, false-positive rate, noninterference or
  yield. [UNKNOWN]. A chosen threshold is not an observed rate (C07).

## Eligibility consequence

Per the acceptance framework, SCE is eligible only for development and
regression controls. All public-facing use remains WITHHOLD
(C05–C08) or NEVER_AS_WRITTEN (C09–C11).
