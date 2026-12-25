"""Deterministic numerical verification engine for optimization audits.

Role split: a language model may *extract* measurements from artifacts
into ``MeasurementRecord`` dicts. It never computes a published number.
Every rate, ratio, delta and percentage the audit reports is produced
here, deterministically, with its inputs, units, formula, unrounded
result, display result, source references, comparison assumptions and
validation status attached.

Principles (from the A³ review assignment, section 06):

* Explicit metric definitions with direction semantics; a negative-valued
  metric's sign is never confused with improvement direction.
* Relative change uses an absolute-value denominator, so negative losses
  are handled correctly.
* Duration speedup distinguishes the baseline/candidate ratio from the
  percentage of elapsed time saved; both are reported, never equated.
* Comparability is never inferred from metric names. A comparison requires
  the same unit family and the same hardware, and records the seed and
  repetition policies as explicit assumptions. Mismatches return
  INCOMPARABLE, not a number.
* Missing values return INSUFFICIENT_EVIDENCE. Nonfinite values return
  INVALID. Neither is ever silently coerced into a finding.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any, Mapping

# ---------------------------------------------------------------------------
# Metric definitions
# ---------------------------------------------------------------------------


class UnitFamily:
    """Unit families. Comparisons happen inside one family only."""

    DURATION_SECONDS = "duration_seconds"
    RATE_PER_SECOND = "rate_per_second"
    LOSS = "loss"
    MEMORY_GIB = "memory_gib"
    GRADIENT_NORM = "gradient_norm"
    COUNT = "count"
    PERCENT = "percent"
    RATIO = "ratio"


class Direction:
    HIGHER_IS_BETTER = "higher_is_better"
    LOWER_IS_BETTER = "lower_is_better"
    DIRECTION_FREE = "direction_free"


@dataclass(frozen=True)
class MetricDefinition:
    name: str
    unit_family: str
    direction: str
    notes: str = ""


# Known units, mapped to families for normalization checks. Anything not
# listed must be declared with an explicit family by the extractor, or it
# is rejected at ingestion.
_UNIT_ALIASES: dict[str, str] = {
    "s": UnitFamily.DURATION_SECONDS,
    "sec": UnitFamily.DURATION_SECONDS,
    "seconds": UnitFamily.DURATION_SECONDS,
    "ms": UnitFamily.DURATION_SECONDS,
    "samples/s": UnitFamily.RATE_PER_SECOND,
    "tokens/s": UnitFamily.RATE_PER_SECOND,
    "req/s": UnitFamily.RATE_PER_SECOND,
    "loss": UnitFamily.LOSS,
    "gib": UnitFamily.MEMORY_GIB,
    "mib": UnitFamily.MEMORY_GIB,
    "n/a": UnitFamily.COUNT,
}


def unit_family_for(unit: str) -> str | None:
    return _UNIT_ALIASES.get(unit.strip().lower())


# Formulas, named so findings can cite them exactly.
F_ABSOLUTE_DIFF = "absolute_difference = candidate - baseline"
F_RELATIVE_CHANGE_PCT = (
    "relative_change_pct = 100 * (candidate - baseline) / abs(baseline)"
)
F_SPEEDUP_RATIO = "speedup_ratio = baseline / candidate (durations)"
F_TIME_SAVED_PCT = "time_saved_pct = 100 * (1 - candidate / baseline)"
F_DELTA = "delta = candidate - baseline"


class Status:
    VALID = "VALID"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    INCOMPARABLE = "INCOMPARABLE"
    INVALID = "INVALID"


# ---------------------------------------------------------------------------
# Ingestion
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Measurement:
    """One extracted measurement with full provenance.

    Required keys: name, value, unit, role ('baseline' or 'candidate'),
    source (artifact path or identifier), field (location inside the
    artifact). Optional: hardware, seed, repeats, run_label.
    """

    name: str
    value: float
    unit: str
    role: str
    source: str
    field: str
    hardware: str = ""
    seed: str = ""
    repeats: str = ""
    run_label: str = ""
    unit_family: str = ""

    @staticmethod
    def from_record(record: Mapping[str, Any]) -> "Measurement":
        missing = [
            k
            for k in ("name", "value", "unit", "role", "source", "field")
            if record.get(k) in (None, "")
        ]
        if missing:
            raise ValueError(f"measurement missing required keys: {missing}")
        raw_value = record["value"]
        if isinstance(raw_value, bool) or not isinstance(raw_value, (int, float)):
            raise ValueError(
                f"value for {record.get('name')!r} must be a finite number,"
                f" got {type(raw_value).__name__}"
            )
        value = float(raw_value)
        if not math.isfinite(value):
            raise ValueError(f"value for {record.get('name')!r} is not finite")
        role = str(record["role"]).strip().lower()
        if role not in ("baseline", "candidate"):
            raise ValueError(f"role must be 'baseline' or 'candidate', got {role!r}")
        return Measurement(
            name=str(record["name"]),
            value=value,
            unit=str(record["unit"]),
            role=role,
            source=str(record["source"]),
            field=str(record["field"]),
            hardware=str(record.get("hardware", "") or ""),
            seed=str(record.get("seed", "") or ""),
            repeats=str(record.get("repeats", "") or ""),
            run_label=str(record.get("run_label", "") or ""),
            unit_family=str(record.get("unit_family", "") or ""),
        )


def ingest_measurements(records: list[Mapping[str, Any]]) -> list[Measurement]:
    """Validate and ingest extracted records. Raises ValueError with the
    offending record's name on any structural problem, so a bad extraction
    fails loudly instead of producing a quiet finding."""
    return [Measurement.from_record(r) for r in records]


_DURATION_TO_SECONDS = {"ms": 0.001, "s": 1.0, "sec": 1.0, "seconds": 1.0}
_MEMORY_TO_GIB = {"gib": 1.0, "mib": 1.0 / 1024.0}


def _resolved_family(measurement: Measurement) -> str | None:
    """A measurement's unit family: explicit override first, then alias.

    An unknown unit with no explicit family resolves to None and the
    comparison is refused. Matching metric names never resolve a family.
    """
    if measurement.unit_family:
        return measurement.unit_family
    resolved = unit_family_for(measurement.unit)
    if resolved == UnitFamily.COUNT and measurement.unit.strip().lower() == "n/a":
        # 'n/a' is a dimensionless placeholder; the definition supplies
        # the family for direction-free quantities such as norms.
        return None
    return resolved


def _normalize_pair(
    baseline: Measurement, candidate: Measurement, family: str
) -> tuple[float, float, str] | None:
    """Justified unit conversions only: s<->ms and GiB<->MiB.

    Returns normalized (baseline_value, candidate_value, unit_label) or
    None when the units differ and no conversion is justified.
    """
    b_unit, c_unit = baseline.unit.strip().lower(), candidate.unit.strip().lower()
    if b_unit == c_unit:
        return baseline.value, candidate.value, baseline.unit
    if family == UnitFamily.DURATION_SECONDS:
        if b_unit in _DURATION_TO_SECONDS and c_unit in _DURATION_TO_SECONDS:
            return (
                baseline.value * _DURATION_TO_SECONDS[b_unit],
                candidate.value * _DURATION_TO_SECONDS[c_unit],
                "s",
            )
    if family == UnitFamily.MEMORY_GIB:
        if b_unit in _MEMORY_TO_GIB and c_unit in _MEMORY_TO_GIB:
            return (
                baseline.value * _MEMORY_TO_GIB[b_unit],
                candidate.value * _MEMORY_TO_GIB[c_unit],
                "GiB",
            )
    return None


def _dimensionless(family: str, definition: MetricDefinition) -> bool:
    """Direction-free definitions may declare a family for a dimensionless
    ('n/a') unit, e.g. gradient norms."""
    return family in (UnitFamily.GRADIENT_NORM, UnitFamily.COUNT) and (
        definition.direction == Direction.DIRECTION_FREE
    )


# ---------------------------------------------------------------------------
# Findings
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Finding:
    metric: str
    formula: str
    baseline: dict[str, Any]
    candidate: dict[str, Any]
    assumptions: dict[str, Any]
    status: str
    unrounded_result: float | None
    display_result: str
    direction: str = ""
    reason: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def display(self, quantity: str) -> str:
        return f"{self.metric}: {quantity} ({self.status})"


def _measurement_dict(m: Measurement) -> dict[str, Any]:
    return {
        "name": m.name,
        "value": m.value,
        "unit": m.unit,
        "source": m.source,
        "field": m.field,
        "hardware": m.hardware,
        "seed": m.seed,
        "repeats": m.repeats,
        "run_label": m.run_label,
    }


def _insufficient(metric: str, reason: str, **partial) -> Finding:
    return Finding(
        metric=metric,
        formula="",
        baseline={},
        candidate={},
        assumptions={},
        status=Status.INSUFFICIENT_EVIDENCE,
        unrounded_result=None,
        display_result=f"insufficient evidence: {reason}",
        reason=reason,
        extra=partial,
    )


def _direction(delta: float, definition: MetricDefinition) -> str:
    if definition.direction == Direction.DIRECTION_FREE:
        return "direction_free"
    if delta == 0.0:
        return "no change"
    better = delta > 0 if definition.direction == Direction.HIGHER_IS_BETTER else delta < 0
    return "improvement" if better else "regression"


# ---------------------------------------------------------------------------
# Comparisons
# ---------------------------------------------------------------------------


def _comparability_problems(
    metric: str,
    baseline: Measurement,
    candidate: Measurement,
    definition: MetricDefinition,
) -> tuple[list[str], str | None]:
    """Reasons the two measurements cannot be compared, and the family.

    Returns (problems, family). family is None when no family can be
    established for the baseline measurement.
    """
    problems: list[str] = []
    family = _resolved_family(baseline)
    if family is None and not (
        baseline.unit.strip().lower() == "n/a" and definition.unit_family
    ):
        problems.append(
            f"unit {baseline.unit!r} is not a known unit and no family was"
            " declared; refusing to compare by name"
        )
        return problems, None
    if family is None:
        family = definition.unit_family
    candidate_family = _resolved_family(candidate)
    if candidate_family is None and candidate.unit.strip().lower() == "n/a":
        candidate_family = family
    if candidate_family != family:
        problems.append(
            f"unit families differ: baseline {baseline.unit!r} vs candidate"
            f" {candidate.unit!r}; matching metric names do not make these"
            " comparable"
        )
    if (
        family not in (UnitFamily.DURATION_SECONDS, UnitFamily.MEMORY_GIB)
        and baseline.unit.strip().lower() != candidate.unit.strip().lower()
        and not _normalize_pair(baseline, candidate, family)
    ):
        problems.append(
            f"units differ within the {family} family:"
            f" {baseline.unit!r} vs {candidate.unit!r}; no justified"
            " conversion exists, so no number is produced"
        )
    if baseline.hardware and candidate.hardware and baseline.hardware != candidate.hardware:
        problems.append(
            f"hardware differs: {baseline.hardware!r} vs {candidate.hardware!r}"
        )
    return problems, family


def compare_measurements(
    baseline: Measurement,
    candidate: Measurement,
    definition: MetricDefinition,
) -> Finding:
    """One deterministic comparison with full provenance.

    The absolute-value denominator keeps relative change correct for
    negative losses. Duration metrics additionally distinguish the
    speedup ratio from the percentage of time saved.
    """
    problems, family = _comparability_problems(
        definition.name, baseline, candidate, definition
    )
    if problems:
        return Finding(
            metric=definition.name,
            formula="",
            baseline=_measurement_dict(baseline),
            candidate=_measurement_dict(candidate),
            assumptions={
                "unit_family": family or "unknown",
                "seed_policy": f"{baseline.seed or 'unrecorded'} vs"
                f" {candidate.seed or 'unrecorded'}",
                "repetition_policy": f"{baseline.repeats or 'unrecorded'} vs"
                f" {candidate.repeats or 'unrecorded'}",
            },
            status=Status.INCOMPARABLE,
            unrounded_result=None,
            display_result="incomparable: " + "; ".join(problems),
            reason="; ".join(problems),
        )

    normalized = _normalize_pair(baseline, candidate, family)
    if normalized is None and baseline.unit.strip().lower() != candidate.unit.strip().lower():
        # dimensionless families (norms, counts) with a shared unit string
        normalized = (baseline.value, candidate.value, baseline.unit)
    b, c, unit_label = normalized
    assumptions = {
        "unit_family": family,
        "hardware": candidate.hardware or baseline.hardware or "unrecorded",
        "seed_policy": f"{baseline.seed or 'unrecorded'} vs"
        f" {candidate.seed or 'unrecorded'}",
        "repetition_policy": f"{baseline.repeats or 'unrecorded'} vs"
        f" {candidate.repeats or 'unrecorded'}",
        "single_observation_per_arm": True,
    }

    if family == UnitFamily.DURATION_SECONDS:
        if c == 0:
            return Finding(
                metric=definition.name,
                formula=F_SPEEDUP_RATIO,
                baseline=_measurement_dict(baseline),
                candidate=_measurement_dict(candidate),
                assumptions=assumptions,
                status=Status.INVALID,
                unrounded_result=None,
                display_result="invalid: candidate duration is zero;"
                " a speedup ratio is undefined",
                reason="zero candidate duration",
            )
        ratio = b / c
        saved_pct = 100.0 * (1.0 - c / b) if b != 0 else None
        delta = c - b
        parts = [
            f"speedup ratio {ratio:.6g}x ({F_SPEEDUP_RATIO})",
        ]
        if saved_pct is not None:
            parts.append(f"time saved {saved_pct:.6g}% ({F_TIME_SAVED_PCT})")
        else:
            parts.append("time saved undefined: zero baseline duration")
        parts.append(f"absolute difference {delta:+.6g} {unit_label}")
        return Finding(
            metric=definition.name,
            formula=f"{F_SPEEDUP_RATIO}; {F_TIME_SAVED_PCT}; {F_ABSOLUTE_DIFF}",
            baseline=_measurement_dict(baseline),
            candidate=_measurement_dict(candidate),
            assumptions=assumptions,
            status=Status.VALID,
            unrounded_result=ratio,
            display_result="; ".join(parts)
            + ". A ratio of r corresponds to saving 100*(1-1/r) percent of"
            " the elapsed time; the two are reported separately and are"
            " never interchangeable.",
            direction=_direction(delta, definition),
            extra={
                "speedup_ratio": ratio,
                "time_saved_pct": saved_pct,
                "absolute_difference": delta,
            },
        )

    # Generic metrics: absolute difference plus relative change with an
    # absolute-value denominator (correct for negative losses).
    delta = c - b
    if b == 0:
        return Finding(
            metric=definition.name,
            formula=f"{F_ABSOLUTE_DIFF}; {F_RELATIVE_CHANGE_PCT}",
            baseline=_measurement_dict(baseline),
            candidate=_measurement_dict(candidate),
            assumptions=assumptions,
            status=Status.VALID,
            unrounded_result=delta,
            display_result=(
                f"absolute difference {delta:+.6g} {unit_label};"
                " relative change undefined: baseline is exactly zero and"
                " no percentage is defined"
            ),
            direction=_direction(delta, definition),
            extra={"absolute_difference": delta, "relative_change_pct": None},
        )
    rel_pct = 100.0 * (c - b) / abs(b)
    return Finding(
        metric=definition.name,
        formula=f"{F_ABSOLUTE_DIFF}; {F_RELATIVE_CHANGE_PCT}",
        baseline=_measurement_dict(baseline),
        candidate=_measurement_dict(candidate),
        assumptions=assumptions,
        status=Status.VALID,
        unrounded_result=delta,
        display_result=(
            f"absolute difference {delta:+.6g} {unit_label};"
            f" relative change {rel_pct:+.6g}% (denominator is |baseline|"
            f" = {abs(b):.6g})"
        ),
        direction=_direction(delta, definition),
        extra={
            "absolute_difference": delta,
            "relative_change_pct": rel_pct,
            "denominator": abs(b),
        },
    )


def verify_measurement_pair(
    records: list[Mapping[str, Any]],
    definition: MetricDefinition,
) -> Finding:
    """Ingest records, locate one baseline and one candidate, compare them.

    Missing roles, duplicates, or structural problems produce explicit
    results rather than guesses.
    """
    try:
        measurements = ingest_measurements(records)
    except ValueError as exc:
        return _insufficient(definition.name, f"ingestion failed: {exc}")

    baselines = [m for m in measurements if m.role == "baseline"]
    candidates = [m for m in measurements if m.role == "candidate"]
    if len(baselines) != 1 or len(candidates) != 1:
        return _insufficient(
            definition.name,
            f"expected exactly one baseline and one candidate, got"
            f" {len(baselines)} and {len(candidates)}",
        )
    return compare_measurements(baselines[0], candidates[0], definition)


def check_claimed_value(claim: Mapping[str, Any], finding: Finding) -> Finding:
    """Compare a claimed number against an engine-computed finding.

    The claim supplies: metric, value, and kind ('speedup_ratio',
    'relative_change_pct', 'absolute_difference', ...). Matching kind and
    metric within a stated tolerance marks the claim consistent with the
    artifact evidence; anything else is explicit.
    """
    claimed = claim.get("value")
    kind = str(claim.get("kind", ""))
    metric = str(claim.get("metric", ""))
    if not isinstance(claimed, (int, float)) or isinstance(claimed, bool):
        return Finding(
            metric=metric,
            formula="claim_check",
            baseline={},
            candidate={},
            assumptions={},
            status=Status.INVALID,
            unrounded_result=None,
            display_result="invalid claim: value is not a number",
            reason="claim value missing or not numeric",
            extra={"claim": dict(claim)},
        )
    if finding.status != Status.VALID or metric != finding.metric:
        return Finding(
            metric=metric,
            formula="claim_check",
            baseline=finding.baseline,
            candidate=finding.candidate,
            assumptions=finding.assumptions,
            status=Status.INSUFFICIENT_EVIDENCE,
            unrounded_result=None,
            display_result=(
                f"claim not checkable: no valid computed finding for"
                f" {metric!r} (finding status {finding.status})"
            ),
            reason="no valid computed finding",
            extra={"claim": dict(claim)},
        )
    computed = finding.extra.get(kind)
    if computed is None:
        return Finding(
            metric=metric,
            formula="claim_check",
            baseline=finding.baseline,
            candidate=finding.candidate,
            assumptions=finding.assumptions,
            status=Status.INSUFFICIENT_EVIDENCE,
            unrounded_result=None,
            display_result=(
                f"claim kind {kind!r} is not produced by the finding for"
                f" {metric!r}"
            ),
            reason="claim kind not computed",
            extra={"claim": dict(claim)},
        )
    tolerance = claim.get("tolerance", 1e-6)
    consistent = abs(float(claimed) - float(computed)) <= float(tolerance)
    return Finding(
        metric=metric,
        formula="claim_check",
        baseline=finding.baseline,
        candidate=finding.candidate,
        assumptions=finding.assumptions,
        status=Status.VALID,
        unrounded_result=float(computed),
        display_result=(
            f"claim {float(claimed):.6g} vs computed {float(computed):.6g}"
            f" ({kind}): {'consistent' if consistent else 'INCONSISTENT'}"
        ),
        reason="" if consistent else "claimed value differs from computed value",
        extra={"claim": dict(claim), "consistent": consistent, "kind": kind},
    )


def findings_to_json(findings: list[Finding]) -> str:
    """Machine-readable output: every finding with full provenance."""
    import json

    return json.dumps([f.to_dict() for f in findings], indent=2, sort_keys=True)
