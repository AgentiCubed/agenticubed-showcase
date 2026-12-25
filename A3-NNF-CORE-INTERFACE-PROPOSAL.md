# A3 NNF-Core Interface Proposal (A3-INTEGRATION-01)

Status: **REVIEW ONLY — PROPOSAL, NO INTEGRATION.** Per the research
status register (12), the NNF-Core adapter is marked **REVISE before
integration** (37 supplied passes, 40 challenges, 7 review exceptions
[REPORTED from the §12 register; per-item detail is
[UNKNOWN] in this working session pending the review artifacts]). This
document proposes the interface contract and the revisions that must
clear before any integration code exists. Nothing here authorizes
integration, deployment, release or any financial action.

Discipline: [VERIFIED] = built, reproducible, in `main` with passing
tests. [REPORTED] = asserted by a register or review artifact, not
independently verified here. [UNKNOWN] = not held in this session.

## 1. What NNF-Core would consume (read-only)

The instruments expose sealed, hash-chained, replayable audit records
with integrity verification. An NNF-Core adapter reads them; it never
writes back, never authorizes, never vetoes, and is never on an
execution path.

| Source | Schema | Content | Status |
|---|---|---|---|
| SCE replay | `sce.replay.v1` (FrameTriplet) | claim/act/humility frames + scores, integrity-chained | [VERIFIED] |
| SCE provenance | `sce.lifecycle.v1` | issuance, response, invocation, result, assessment stages (MATCH / MISMATCH / UNASSESSABLE) | [VERIFIED] |
| SCE custody | `sce.custody.v1` | creation, submission, provider acceptance, pending, decline, settlement, reversal events, per-case hash chains, checkpoints, replay summaries | [VERIFIED] |
| OA findings | findings JSON | decimal-ledger findings with formulas, provenance, assumptions, exact unrounded strings, display values, reference statuses | [VERIFIED] |

Adapter invariants (all already enforced by the instruments; the
adapter must preserve, not re-implement, them):

1. **Fail-closed statuses.** UNASSESSABLE, INSUFFICIENT_EVIDENCE,
   INCOMPARABLE/INVALID_COMPARISON are data, not errors; an adapter
   that coerces them into findings is non-conforming.
2. **No number creation.** Every numeric the adapter relays was
   computed by the deterministic engines (Decimal ledger, ≥34
   significant digits intermediate, half-even display). The adapter
   may format, never compute.
3. **Chain preservation.** Records are relayed with their integrity
   fields; the adapter must verify chains and refuse to relay a
   record whose chain does not verify.
4. **Provenance preservation.** Source, field, hardware, seed and
   repetition policies travel with every number; stripping
   provenance is a contract violation.
5. **No authorization surface.** The adapter has no credentials to
   post, merge, deploy, refund or approve anything.

## 2. Revisions required before integration (from the review)

The adapter's 40 challenges and 7 exceptions [REPORTED] must be
resolved against these acceptance conditions, each with reproducible
evidence before integration is proposed again:

- **R1 — Vocabulary conformance.** Adapter outputs use the
  reference-standard vocabulary (SUPPORTED / CONTRADICTED /
  INCONCLUSIVE / INSUFFICIENT_EVIDENCE / INVALID_COMPARISON /
  INVALID_INPUT; PARTIALLY_SUPPORTED as rollup only) with no
  synonyms or additions. Evidence: adapter output diffed against the
  vocabulary on the frozen oracle.
- **R2 — Numerical fidelity.** Adapter relays exact unrounded strings
  and half-even display values digit-for-digit; any reformatting is
  tested against `optimization-audit/tests/oracles/oracle_v1.csv`
  (and later oracles) with zero tolerance.
- **R3 — Chain verification.** Adapter refuses unverifiable records
  and reports the refusal as data; no silent drops.
- **R4 — Pairing conformance.** Adapter never repairs, infers or
  re-links pairings; linkage statuses pass through unchanged.
- **R5 — Review exceptions.** Each of the 7 exceptions [UNKNOWN]
  requires an explicit disposition (fixed, waived by Founder
  decision, or blocking) recorded in the decision log before
  integration.
- **R6 — No model-delegated computation.** The adapter contains no
  path by which a language model creates or modifies a ledger value.

## 3. Out of scope

- Any change to the instruments to accommodate the adapter. The
  interface is one-way: the adapter conforms to the instruments.
- Deployment, release, licensing changes, or agenticubed.ai content.
- Performance claims of any kind. Both instruments are REVIEW ONLY.

## 4. Decision requests

1. Dispositions for the 7 review exceptions (requires the review
   artifacts to be re-shared with the engineering session).
2. Whether the 40 challenges should be triaged by the COO session or
   handled inside this engineering assignment.
3. Confirmation that the adapter repository and its licensing posture
   are recorded in A3-LICENSING-INVENTORY.md (owner of the inventory:
   the assignment's return deliverables).

## 5. Next steps after all revisions clear

A new assignment would: (a) produce the adapter against this contract,
(b) add conformance tests per R1–R6 to the adapter repo, (c) return to
review. Integration itself remains a Founder decision.
