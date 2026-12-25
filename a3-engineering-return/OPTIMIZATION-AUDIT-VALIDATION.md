# Optimization Audit Validation

Status: REVIEW ONLY. This reports verification of the remediated
workflow code on `main`. No workload was audited by the remediated
workflow; no C16, C17, C22, C25 or C27 claim is supported, and none
is made here.

## Verified (synthetic, reproducible)

- **Suite:** 89 passed in `optimization-audit/` on `main`
  (56 pre-assignment; +33).
- **Numerical engine (AUDIT-01/01a):** model does extraction only; all
  published numbers computed deterministically — exact Decimal ledger,
  50 significant digits, half-even 3-place display, unrounded
  comparison and exact-string export; relative change `100(c−b)/b` for
  positive baselines with suppression near zero/across signs; signed
  losses keep native-unit differences; duration speedup `b/c` and
  time saved `100(1−c/b)` reported separately; rate throughput `c/b`
  and time saved `100(1−b/c)` never equated; zero denominators →
  undefined/INVALID, never infinity or a fabricated zero; hardware or
  unit-family mismatch → INCOMPARABLE; missing → INSUFFICIENT_EVIDENCE;
  fit-only runs produce no ratio.
- **Frozen oracle (AUDIT-03):** 11 synthetic public rows must be
  reproduced digit-for-digit (statuses and half-even display);
  provenance: all shipped rows synthetic with cleared provenance.
- **Approval gate (AUDIT-02/02a):** exact `APPROVE <draft-id> <nonce>`
  only; prefix matching removed; binding to destination, head SHA,
  evidence digest; nonce, expiry, approval record; duplicate-post
  refusal; check-to-post race rejection. 32 tests.
- Reference-status vocabulary on every finding (SUPPORTED /
  CONTRADICTED / INCONCLUSIVE / INSUFFICIENT_EVIDENCE /
  INVALID_COMPARISON / INVALID_INPUT; PARTIALLY_SUPPORTED rollup only).

## Supersedes

The prefix-matching defect recorded as claim C13 described the
reviewed legacy version at b01ea79; the remediation above is the
successor state and does not retroactively validate the historical
workflow (per the register's version-scoping rule).

## Not established

- Independent human-verified challenge sets, blinded comparisons,
  review-time effects, deployment economics: [UNKNOWN]/[MISSING].
- The deployed worker still serves pre-remediation `main` @ b01ea79
  [REPORTED]; redeployment is a Founder decision.
- Archived Halo/Inkling numbers are development evidence only
  (C14/C21 scoped: one repeat, 1024x1, no workflow credit).
