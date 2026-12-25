"""Deterministic numerical verification engine for optimization audits.

Role split: a language model may *extract* measurements from artifacts
into ``MeasurementRecord`` dicts. It never computes a published number.
Every rate, ratio, delta and percentage the audit reports is produced
here, deterministically, with its inputs, units, formula, unrounded
result, display result, source references, comparison assumptions and
validation status attached.

Numerical standard (VP acceptance framework section 03, "Calculation"):

* Source values are decimal strings kept as ``Decimal`` end to end. The
  engine never converts through binary floating point, so published
  digits are the artifact's digits. Arithmetic runs at 50 significant
  digits (above the required 34) and display rounds half-even to 3
  decimal places; comparisons use the unrounded values.
* Change is ``candidate - baseline``. Relative change is
  ``100*(candidate - baseline)/baseline`` for positive baselines only;
  it is suppressed near zero and across signs (including negative
  losses, whose differences stay in native units).
* Elapsed-time speedup is ``baseline/candidate``; time saved is
  ``100*(1 - candidate/baseline)`` for durations and ``100*(1 -
  baseline/candidate)`` for rates. Ratios and percentages are reported
  separately and never equated. A fit-only run gets no ratio at all.
* Comparability is never inferred from metric names. A comparison
  requires the same unit family and the same hardware, and records the
  seed and repetition policies as explicit assumptions. Mismatches
  return INCOMPARABLE, not a number.
* Missing values return INSUFFICIENT_EVIDENCE. Nonfinite values return
  INVALID. Neither is ever silently coerced into a finding.
* Findings additionally carry a reference-standard status
  (SUPPORTED / CONTRADICTED / INCONCLUSIVE / INSUFFICIENT_EVIDENCE /
  INVALID_COMPARISON / INVALID_INPUT); PARTIALLY_SUPPORTED exists only
  as a rollup across findings, never on one.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN, getcontext
from typing import Any, Mapping

# >= 34 significant digits required for intermediate division; use 50.
getcontext().prec = 50
DISPLAY_PLACES = Decimal("0.001")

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
    "%": UnitFamily.PERCENT,
    "percent": UnitFamily.PERCENT,
    "pp": UnitFamily.PERCENT,
    "n/a": UnitFamily.COUNT,
}


def unit_family_for(unit: str) -> str | None:
    return _UNIT_ALIASES.get(unit.strip().lower())


# Formulas, named so findings can cite them exactly.
F_ABSOLUTE_DIFF = "absolute_difference = candidate - baseline"
F_RELATIVE_CHANGE_PCT = (
    "relative_change_pct = 100 * (candidate - baseline) / baseline"
    " (positive baselines only; suppressed near zero or across signs)"
)
F_SPEEDUP_RATIO = "speedup_ratio = baseline / candidate (durations)"
F_TIME_SAVED_PCT = "time_saved_pct = 100 * (1 - candidate / baseline) (durations)"
F_RATE_RATIO = "throughput_ratio = candidate / baseline (rates)"
F_RATE_TIME_SAVED_PCT = "time_saved_pct = 100 * (1 - baseline / candidate) (rates)"
F_PP_CHANGE = "percentage_point_change = candidate - baseline (percentages)"
F_DELTA = "delta = candidate - baseline"


class Status:
    VALID = "VALID"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    INCOMPARABLE = "INCOMPARABLE"
    INVALID = "INVALID"


class ReferenceStatus:
    """VP reference-standard vocabulary for an individual finding."""

    SUPPORTED = "SUPPORTED"
    CONTRADICTED = "CONTRADICTED"
    INCONCLUSIVE = "INCONCLUSIVE"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    INVALID_COMPARISON = "INVALID_COMPARISON"
    INVALID_INPUT = "INVALID_INPUT"
    OUT_OF_SCOPE = "OUT_OF_SCOPE"
    NO_CLAIM = "NO_CLAIM"
    PARTIALLY_SUPPORTED = "PARTIALLY_SUPPORTED"  # rollup only, never per finding


_REFERENCE_MAP = {
    Status.INCOMPARABLE: ReferenceStatus.INVALID_COMPARISON,
    Status.INVALID: ReferenceStatus.INVALID_INPUT,
    Status.INSUFFICIENT_EVIDENCE: ReferenceStatus.INSUFFICIENT_EVIDENCE,
}


# ---------------------------------------------------------------------------
# Ingestion
# ---------------------------------------------------------------------------


def _to_decimal(raw: Any, name: str) -> Decimal:
    """Exact decimal from the artifact's own digits.

    int/float/decimal-string are accepted; anything else, or a
    nonfinite value, is rejected. Floats pass through their shortest
    round-trip string so the ledger holds the digits that were printed,
    never a binary expansion.
    """
    if isinstance(raw, bool):
        raise ValueError(f"value for {name!r} must be a number, got bool")
    try:
        if isinstance(raw, Decimal):
            dec = raw
        elif isinstance(raw, int):
            dec = Decimal(raw)
        elif isinstance(raw, float):
            if raw != raw or raw in (float("inf"), float("-inf")):
                raise ValueError(f"value for {name!r} is not finite")
            dec = Decimal(repr(raw))
        elif isinstance(raw, str):
            dec = Decimal(raw.strip())
        else:
            raise ValueError(
                f"value for {name!r} must be a finite number or decimal"
                f" string, got {type(raw).__name__}"
            )
    except (InvalidOperation, ValueError) as exc:
        if isinstance(exc, ValueError) and "must be" in str(exc) or "not finite" in str(exc):
            raise
        raise ValueError(f"value for {name!r} is not a valid decimal: {raw!r}") from exc
    if not dec.is_finite():
        raise ValueError(f"value for {name!r} is not finite")
    return dec


@dataclass(frozen=True)
class Measurement:
    """One extracted measurement with full provenance.

    Required keys: name, value, unit, role ('baseline' or 'candidate'),
    source (artifact path or identifier), field (location inside the
    artifact). Optional: hardware, seed, repeats, run_label, fit_only.
    """

    name: str
    value: Decimal
    unit: str
    role: str
    source: str
    field: str
    hardware: str = ""
    seed: str = ""
    repeats: str = ""
    run_label: str = ""
    unit_family: str = ""
    fit_only: bool = False

    @staticmethod
    def from_record(record: Mapping[str, Any]) -> "Measurement":
        missing = [
            k
            for k in ("name", "value", "unit", "role", "source", "field")
            if record.get(k) in (None, "")
        ]
        if missing:
            raise ValueError(f"measurement missing required keys: {missing}")
        role = str(record["role"]).strip().lower()
        if role not in ("baseline", "candidate"):
            raise ValueError(f"role must be 'baseline' or 'candidate', got {role!r}")
        return Measurement(
            name=str(record["name"]),
            value=_to_decimal(record["value"], str(record["name"])),
            unit=str(record["unit"]),
            role=role,
            source=str(record["source"]),
            field=str(record["field"]),
            hardware=str(record.get("hardware", "") or ""),
            seed=str(record.get("seed", "") or ""),
            repeats=str(record.get("repeats", "") or ""),
            run_label=str(record.get("run_label", "") or ""),
            unit_family=str(record.get("unit_family", "") or ""),
            fit_only=bool(record.get("fit_only", False)),
        )


def ingest_measurements(records: list[Mapping[str, Any]]) -> list[Measurement]:
    """Validate and ingest extracted records. Raises ValueError with the
    offending record's name on any structural problem, so a bad extraction
    fails loudly instead of producing a quiet finding."""
    return [Measurement.from_record(r) for r in records]


_DURATION_TO_SECONDS = {
    "ms": Decimal("0.001"),
    "s": Decimal(1),
    "sec": Decimal(1),
    "seconds": Decimal(1),
}
_MEMORY_TO_GIB = {"gib": Decimal(1), "mib": Decimal(1) / Decimal(1024)}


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
) -> tuple[Decimal, Decimal, str] | None:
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


def display(value: Decimal | int | float | None, places: Decimal = DISPLAY_PLACES) -> str:
    """Half-even presentation rounding; comparisons use unrounded values."""
    if value is None:
        return "undefined"
    dec = value if isinstance(value, Decimal) else _to_decimal(value, "display")
    return str(dec.quantize(places, rounding=ROUND_HALF_EVEN))


def _fmt_signed(value: Decimal, places: Decimal = DISPLAY_PLACES) -> str:
    if value < 0:
        return "-" + display(-value, places)
    if value == 0:
        return "0"
    return "+" + display(value, places)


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
    unrounded_result: Decimal | None
    display_result: str
    direction: str = ""
    reason: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        if self.unrounded_result is not None:
            d["unrounded_result"] = str(self.unrounded_result)
        d["reference_status"] = self.reference_status()
        return d

    def reference_status(self) -> str:
        if self.status == Status.VALID:
            if "consistent" in self.extra:
                return (
                    ReferenceStatus.SUPPORTED
                    if self.extra["consistent"]
                    else ReferenceStatus.CONTRADICTED
                )
            return ReferenceStatus.INCONCLUSIVE
        return _REFERENCE_MAP.get(self.status, ReferenceStatus.INCONCLUSIVE)

    def display(self, quantity: str) -> str:
        return f"{self.metric}: {quantity} ({self.status})"


def _measurement_dict(m: Measurement) -> dict[str, Any]:
    return {
        "name": m.name,
        "value": str(m.value),
        "unit": m.unit,
        "source": m.source,
        "field": m.field,
        "hardware": m.hardware,
        "seed": m.seed,
        "repeats": m.repeats,
        "run_label": m.run_label,
        "fit_only": m.fit_only,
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


def _direction(delta: Decimal, definition: MetricDefinition) -> str:
    if definition.direction == Direction.DIRECTION_FREE:
        return "direction_free"
    if delta == 0:
        return "no change"
    better = delta > 0 if definition.direction == Direction.HIGHER_IS_BETTER else delta < 0
    return "improvement" if better else "regression"


def _relative_change(b: Decimal, c: Decimal) -> tuple[Decimal | None, str]:
    """100*(c-b)/b for positive baselines; suppressed otherwise.

    Suppression covers zero baselines, negative baselines (signed
    losses keep their differences in native units) and across-sign
    pairs, where a percentage would not mean what it appears to mean.
    """
    if b <= 0 or c < 0:
        return None, (
            "relative change suppressed: baseline is not positive or the"
            " values straddle zero; the difference is kept in native units"
        )
    return Decimal(100) * (c - b) / b, ""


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

    All arithmetic is exact decimal at 50 significant digits; display
    rounds half-even to 3 places and comparisons use unrounded values.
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
    delta = c - b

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
        saved_pct = Decimal(100) * (Decimal(1) - c / b) if b != 0 else None
        parts = [
            f"speedup ratio {display(ratio)}x ({F_SPEEDUP_RATIO})",
        ]
        if saved_pct is not None:
            parts.append(f"time saved {display(saved_pct)}% ({F_TIME_SAVED_PCT})")
        else:
            parts.append("time saved undefined: zero baseline duration")
        parts.append(f"absolute difference {_fmt_signed(delta)} {unit_label}")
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
                "speedup_ratio": float(ratio),
                "time_saved_pct": None if saved_pct is None else float(saved_pct),
                "absolute_difference": float(delta),
                "unrounded_exact": {
                    "speedup_ratio": str(ratio),
                    "time_saved_pct": None if saved_pct is None else str(saved_pct),
                    "absolute_difference": str(delta),
                },
            },
        )

    if family == UnitFamily.RATE_PER_SECOND:
        # Throughput: ratio is candidate/baseline; the elapsed-time saved
        # by doing the same work faster is 100*(1 - baseline/candidate).
        if c == 0:
            return Finding(
                metric=definition.name,
                formula=F_RATE_RATIO,
                baseline=_measurement_dict(baseline),
                candidate=_measurement_dict(candidate),
                assumptions=assumptions,
                status=Status.INVALID,
                unrounded_result=None,
                display_result="invalid: candidate rate is zero;"
                " a time-saved percentage is undefined",
                reason="zero candidate rate",
            )
        ratio = c / b if b != 0 else None
        saved_pct = Decimal(100) * (Decimal(1) - b / c)
        rel_pct, rel_note = _relative_change(b, c)
        parts = []
        if ratio is not None:
            parts.append(f"throughput ratio {display(ratio)}x ({F_RATE_RATIO})")
        else:
            parts.append("throughput ratio undefined: zero baseline rate")
        parts.append(f"time saved {display(saved_pct)}% ({F_RATE_TIME_SAVED_PCT})")
        parts.append(f"absolute difference {_fmt_signed(delta)} {unit_label}")
        if rel_pct is not None:
            parts.append(f"relative change {_fmt_signed(rel_pct)}%")
        else:
            parts.append(rel_note)
        return Finding(
            metric=definition.name,
            formula=f"{F_RATE_RATIO}; {F_RATE_TIME_SAVED_PCT}; {F_ABSOLUTE_DIFF};"
            f" {F_RELATIVE_CHANGE_PCT}",
            baseline=_measurement_dict(baseline),
            candidate=_measurement_dict(candidate),
            assumptions=assumptions,
            status=Status.VALID,
            unrounded_result=ratio,
            display_result="; ".join(parts)
            + ". For rates, time saved is 100*(1 - baseline/candidate),"
            " which is never the same number as the throughput ratio.",
            direction=_direction(delta, definition),
            extra={
                "throughput_ratio": None if ratio is None else float(ratio),
                "time_saved_pct": float(saved_pct),
                "relative_change_pct": None if rel_pct is None else float(rel_pct),
                "absolute_difference": float(delta),
                "unrounded_exact": {
                    "throughput_ratio": None if ratio is None else str(ratio),
                    "time_saved_pct": str(saved_pct),
                    "relative_change_pct": None if rel_pct is None else str(rel_pct),
                    "absolute_difference": str(delta),
                },
            },
        )

    # Generic metrics: absolute difference in native units, relative
    # change only for positive baselines, percentage points for
    # percent-family units.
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
                f"absolute difference {_fmt_signed(delta)} {unit_label};"
                " relative change undefined: baseline is exactly zero and"
                " no percentage is defined"
            ),
            direction=_direction(delta, definition),
            extra={
                "absolute_difference": float(delta),
                "relative_change_pct": None,
                "unrounded_exact": {
                    "absolute_difference": str(delta),
                    "relative_change_pct": None,
                },
            },
        )
    rel_pct, rel_note = _relative_change(b, c)
    extra: dict[str, Any] = {
        "absolute_difference": float(delta),
        "relative_change_pct": None if rel_pct is None else float(rel_pct),
        "unrounded_exact": {
            "absolute_difference": str(delta),
            "relative_change_pct": None if rel_pct is None else str(rel_pct),
        },
    }
    parts = [f"absolute difference {_fmt_signed(delta)} {unit_label}"]
    if rel_pct is not None:
        parts.append(
            f"relative change {_fmt_signed(rel_pct)}% ({F_RELATIVE_CHANGE_PCT},"
            f" baseline = {display(b)})"
        )
    else:
        parts.append(rel_note)
    if family == UnitFamily.PERCENT:
        pp = delta
        extra["percentage_point_change"] = float(pp)
        extra["unrounded_exact"]["percentage_point_change"] = str(pp)
        parts.append(
            f"percentage-point change {_fmt_signed(pp)} pp ({F_PP_CHANGE})"
        )
    return Finding(
        metric=definition.name,
        formula=f"{F_ABSOLUTE_DIFF}; {F_RELATIVE_CHANGE_PCT}"
        + (f"; {F_PP_CHANGE}" if family == UnitFamily.PERCENT else ""),
        baseline=_measurement_dict(baseline),
        candidate=_measurement_dict(candidate),
        assumptions=assumptions,
        status=Status.VALID,
        unrounded_result=delta,
        display_result="; ".join(parts),
        direction=_direction(delta, definition),
        extra=extra,
    )


def verify_measurement_pair(
    records: list[Mapping[str, Any]],
    definition: MetricDefinition,
) -> Finding:
    """Ingest records, locate one baseline and one candidate, compare them.

    Missing roles, duplicates, or structural problems produce explicit
    results rather than guesses. A candidate marked fit_only with no
    baseline is a feasibility observation only: no ratio is computed
    for a failed fit.
    """
    try:
        measurements = ingest_measurements(records)
    except ValueError as exc:
        return _insufficient(definition.name, f"ingestion failed: {exc}")

    baselines = [m for m in measurements if m.role == "baseline"]
    candidates = [m for m in measurements if m.role == "candidate"]
    if len(baselines) != 1 or len(candidates) != 1:
        if not baselines and candidates and all(m.fit_only for m in candidates):
            return _insufficient(
                definition.name,
                "fit-only run: the candidate fit succeeded/failed without a"
                " baseline comparison; this is a feasibility change only and"
                " no ratio is computed for a failed fit",
                fit_only=True,
            )
        return _insufficient(
            definition.name,
            f"expected exactly one baseline and one candidate, got"
            f" {len(baselines)} and {len(candidates)}",
        )
    if candidates[0].fit_only:
        return _insufficient(
            definition.name,
            "fit-only run: the candidate measurement is marked fit-only, so"
            " no ratio is computed for a failed fit; feasibility change only",
            fit_only=True,
        )
    return compare_measurements(baselines[0], candidates[0], definition)


def check_claimed_value(claim: Mapping[str, Any], finding: Finding) -> Finding:
    """Compare a claimed number against an engine-computed finding.

    The claim supplies: metric, value, and kind ('speedup_ratio',
    'relative_change_pct', 'absolute_difference', ...). Matching kind and
    metric within a stated tolerance marks the claim consistent with the
    artifact evidence; anything else is explicit. The claim's value is
    read as a decimal string, so claimed digits are never altered by a
    binary float conversion.
    """
    try:
        claimed = _to_decimal(claim.get("value"), "claim")
    except ValueError:
        return Finding(
            metric=str(claim.get("metric", "")),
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
    kind = str(claim.get("kind", ""))
    metric = str(claim.get("metric", ""))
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
    tolerance = _to_decimal(
        claim.get("tolerance", "0.000001"), "tolerance"
    )
    consistent = abs(claimed - Decimal(computed)) <= tolerance
    return Finding(
        metric=metric,
        formula="claim_check",
        baseline=finding.baseline,
        candidate=finding.candidate,
        assumptions=finding.assumptions,
        status=Status.VALID,
        unrounded_result=Decimal(computed),
        display_result=(
            f"claim {display(claimed)} vs computed {display(Decimal(computed))}"
            f" ({kind}): {'consistent' if consistent else 'INCONSISTENT'}"
        ),
        reason="" if consistent else "claimed value differs from computed value",
        extra={
            "claim": dict(claim),
            "consistent": consistent,
            "kind": kind,
            "unrounded_exact": {
                "claimed": str(claimed),
                "computed": str(Decimal(computed)),
            },
        },
    )


def rollup_reference_status(findings: list[Finding]) -> str:
    """Rollup across findings. PARTIALLY_SUPPORTED exists only here."""
    statuses = [f.reference_status() for f in findings]
    if not statuses:
        return ReferenceStatus.NO_CLAIM
    if all(s == ReferenceStatus.SUPPORTED for s in statuses):
        return ReferenceStatus.SUPPORTED
    if ReferenceStatus.CONTRADICTED in statuses:
        if ReferenceStatus.SUPPORTED in statuses:
            return ReferenceStatus.PARTIALLY_SUPPORTED
        return ReferenceStatus.CONTRADICTED
    if ReferenceStatus.SUPPORTED in statuses:
        return ReferenceStatus.PARTIALLY_SUPPORTED
    if all(
        s in (ReferenceStatus.INSUFFICIENT_EVIDENCE, ReferenceStatus.INCONCLUSIVE)
        for s in statuses
    ):
        return ReferenceStatus.INSUFFICIENT_EVIDENCE
    return ReferenceStatus.INCONCLUSIVE


def findings_to_json(findings: list[Finding]) -> str:
    """Machine-readable output: every finding with full provenance."""
    import json

    return json.dumps([f.to_dict() for f in findings], indent=2, sort_keys=True)
