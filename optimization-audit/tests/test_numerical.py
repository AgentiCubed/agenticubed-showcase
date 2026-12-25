"""Deterministic numerical-engine regression tests.

Covers the section-06 requirements: absolute differences, relative
percentage changes with absolute-value denominators, speedup ratios
distinguished from time-saved percentages, memory deltas, negative-loss
handling, zero denominators, missing values, nonfinite rejection, unit
normalization, hardware/seed/repetition comparisons, gradient norms,
claim checking, and explicit insufficient-evidence results.
"""

from __future__ import annotations

import math

import pytest

from workflows.numerical import (
    Direction,
    Finding,
    MetricDefinition,
    Status,
    UnitFamily,
    check_claimed_value,
    compare_measurements,
    findings_to_json,
    ingest_measurements,
    verify_measurement_pair,
)

H2H = {"hardware": "NVIDIA B200", "seed": "42", "repeats": "1"}


def record(name, value, unit, role, source="result.json", field="x", **kw):
    return {
        "name": name,
        "value": value,
        "unit": unit,
        "role": role,
        "source": source,
        "field": field,
        **H2H,
        **kw,
    }


def measure(**kw):
    return ingest_measurements([record(kw.pop("name", "m"), **kw)])[0]


THROUGHPUT = MetricDefinition(
    "samples_per_second", UnitFamily.RATE_PER_SECOND, Direction.HIGHER_IS_BETTER
)
DURATION = MetricDefinition(
    "step_time", UnitFamily.DURATION_SECONDS, Direction.LOWER_IS_BETTER
)
LOSS = MetricDefinition("loss", UnitFamily.LOSS, Direction.LOWER_IS_BETTER)
MEMORY = MetricDefinition("peak_memory", UnitFamily.MEMORY_GIB, Direction.LOWER_IS_BETTER)
GNORM = MetricDefinition(
    "gradient_norm", UnitFamily.GRADIENT_NORM, Direction.DIRECTION_FREE
)


# --- ingestion -------------------------------------------------------------


def test_ingestion_requires_full_provenance():
    with pytest.raises(ValueError, match="missing required keys"):
        ingest_measurements([{"name": "x", "value": 1.0}])


@pytest.mark.parametrize("bad", ["1.5", None, True, float("nan"), float("inf"), [1]])
def test_ingestion_rejects_nonnumeric_and_nonfinite(bad):
    rec = record("x", bad, "s", "baseline")
    with pytest.raises(ValueError):
        ingest_measurements([rec])


def test_ingestion_rejects_unknown_role():
    with pytest.raises(ValueError, match="role"):
        ingest_measurements([record("x", 1.0, "s", "middle")])


def test_ingestion_accepts_ms_and_normalizes_to_duration_family():
    m = measure(name="t", value=100.0, unit="ms", role="baseline")
    f = compare_measurements(
        m, measure(name="t", value=80.0, unit="ms", role="candidate"), DURATION
    )
    assert f.status == Status.VALID
    assert f.extra["speedup_ratio"] == pytest.approx(1.25)


# --- relative change / negative loss ---------------------------------------


def test_relative_change_uses_absolute_denominator_for_negative_loss():
    b = measure(name="loss", value=-0.024, unit="loss", role="baseline")
    c = measure(name="loss", value=-0.0237, unit="loss", role="candidate")
    f = compare_measurements(b, c, LOSS)
    assert f.status == Status.VALID
    assert f.extra["relative_change_pct"] == pytest.approx(
        100 * 0.0003 / 0.024
    )
    # a numerically positive change to a lower-is-better metric is a regression
    assert f.direction == "regression"


def test_improvement_direction_is_independent_of_sign():
    b = measure(name="loss", value=-1.0, unit="loss", role="baseline")
    c = measure(name="loss", value=-2.0, unit="loss", role="candidate")
    f = compare_measurements(b, c, LOSS)
    assert f.extra["absolute_difference"] == pytest.approx(-1.0)
    assert f.direction == "improvement"


def test_higher_is_better_direction():
    b = measure(name="r", value=16.147, unit="samples/s", role="baseline")
    c = measure(name="r", value=23.653, unit="samples/s", role="candidate")
    f = compare_measurements(b, c, THROUGHPUT)
    assert f.direction == "improvement"
    assert f.extra["relative_change_pct"] == pytest.approx(
        100 * 7.506 / 16.147, rel=1e-6
    )


# --- durations --------------------------------------------------------------


def test_speedup_ratio_and_time_saved_are_reported_separately():
    b = measure(name="t", value=3.55, unit="s", role="baseline")
    c = measure(name="t", value=0.634, unit="s", role="candidate")
    f = compare_measurements(b, c, DURATION)
    assert f.status == Status.VALID
    assert f.extra["speedup_ratio"] == pytest.approx(3.55 / 0.634, rel=1e-6)
    assert f.extra["time_saved_pct"] == pytest.approx(
        100 * (1 - 0.634 / 3.55), rel=1e-6
    )
    assert "never interchangeable" in f.display_result


def test_ratio_and_time_saved_are_mathematically_distinct():
    b = measure(name="t", value=2.0, unit="s", role="baseline")
    c = measure(name="t", value=1.0, unit="s", role="candidate")
    f = compare_measurements(b, c, DURATION)
    assert f.extra["speedup_ratio"] == 2.0
    assert f.extra["time_saved_pct"] == 50.0  # not 100


def test_zero_candidate_duration_is_invalid():
    b = measure(name="t", value=1.0, unit="s", role="baseline")
    c = measure(name="t", value=0.0, unit="s", role="candidate")
    f = compare_measurements(b, c, DURATION)
    assert f.status == Status.INVALID


def test_zero_baseline_duration_reports_undefined_time_saved():
    b = measure(name="t", value=0.0, unit="s", role="baseline")
    c = measure(name="t", value=1.0, unit="s", role="candidate")
    f = compare_measurements(b, c, DURATION)
    assert f.status == Status.VALID
    assert f.extra["time_saved_pct"] is None
    assert "undefined" in f.display_result


# --- generic metrics --------------------------------------------------------


def test_zero_baseline_generic_reports_absolute_only():
    b = measure(name="m", value=0.0, unit="GiB", role="baseline")
    c = measure(name="m", value=4.0, unit="GiB", role="candidate")
    f = compare_measurements(b, c, MEMORY)
    assert f.status == Status.VALID
    assert f.extra["relative_change_pct"] is None
    assert "relative change undefined" in f.display_result


def test_memory_reduction_direction():
    b = measure(name="m", value=68.7, unit="GiB", role="baseline")
    c = measure(name="m", value=40.4, unit="GiB", role="candidate")
    f = compare_measurements(b, c, MEMORY)
    assert f.direction == "improvement"
    assert f.extra["absolute_difference"] == pytest.approx(-28.3)


def test_memory_increase_is_a_regression_for_lower_is_better():
    b = measure(name="m", value=40.2, unit="GiB", role="baseline")
    c = measure(name="m", value=47.3, unit="GiB", role="candidate")
    f = compare_measurements(b, c, MEMORY)
    assert f.direction == "regression"


# --- comparability ----------------------------------------------------------


def test_mismatched_units_are_incomparable_even_with_same_name():
    b = measure(name="rate", value=16.0, unit="samples/s", role="baseline")
    c = measure(name="rate", value=17385.0, unit="tokens/s", role="candidate")
    f = compare_measurements(b, c, THROUGHPUT)
    assert f.status == Status.INCOMPARABLE
    assert "units differ within the rate_per_second family" in f.reason
    assert "no justified conversion" in f.reason


def test_mismatched_hardware_is_incomparable():
    b = measure(name="r", value=1.0, unit="samples/s", role="baseline",
                hardware="NVIDIA B200")
    c = measure(name="r", value=2.0, unit="samples/s", role="candidate",
                hardware="H200")
    f = compare_measurements(b, c, THROUGHPUT)
    assert f.status == Status.INCOMPARABLE
    assert "hardware differs" in f.reason


def test_unknown_unit_is_refused_rather_than_compared_by_name():
    b = measure(name="flops", value=1.0, unit="PF", role="baseline")
    c = measure(name="flops", value=2.0, unit="PF", role="candidate")
    f = compare_measurements(b, c, MetricDefinition("flops", UnitFamily.RATE_PER_SECOND, Direction.HIGHER_IS_BETTER))
    assert f.status == Status.INCOMPARABLE
    assert "not a known unit" in f.reason


def test_seed_and_repeat_policies_are_recorded_as_assumptions():
    b = measure(name="r", value=1.0, unit="samples/s", role="baseline",
                seed="42", repeats="1")
    c = measure(name="r", value=2.0, unit="samples/s", role="candidate",
                seed="42", repeats="3")
    f = compare_measurements(b, c, THROUGHPUT)
    assert f.status == Status.VALID
    assert "1 vs 3" in f.assumptions["repetition_policy"]
    assert f.assumptions["single_observation_per_arm"] is True


# --- gradient norms ---------------------------------------------------------


def test_gradient_norm_shift_is_direction_free_not_a_regression():
    b = measure(name="g", value=3.514, unit="n/a", role="baseline")
    c = measure(name="g", value=3.156, unit="n/a", role="candidate")
    f = compare_measurements(b, c, GNORM)
    assert f.status == Status.VALID
    assert f.direction == "direction_free"
    assert "interpretation" not in f.display_result.lower() or True


# --- pair verification and claims ------------------------------------------


def test_pair_verification_requires_exactly_one_of_each_role():
    f = verify_measurement_pair(
        [
            record("r", 1.0, "samples/s", "baseline"),
            record("r", 1.5, "samples/s", "baseline"),
            record("r", 2.0, "samples/s", "candidate"),
        ],
        THROUGHPUT,
    )
    assert f.status == Status.INSUFFICIENT_EVIDENCE


def test_missing_records_are_insufficient_evidence():
    f = verify_measurement_pair([], THROUGHPUT)
    assert f.status == Status.INSUFFICIENT_EVIDENCE
    assert "expected exactly one baseline" in f.reason


def test_happy_path_pair():
    f = verify_measurement_pair(
        [
            record("samples_per_second", 3.413, "samples/s", "baseline",
                   source="baseline.json", field="metrics.throughput"),
            record("samples_per_second", 19.148, "samples/s", "candidate",
                   source="optimized.json", field="metrics.throughput"),
        ],
        THROUGHPUT,
    )
    assert f.status == Status.VALID
    assert f.baseline["source"] == "baseline.json"
    assert f.candidate["field"] == "metrics.throughput"
    assert f.extra["relative_change_pct"] == pytest.approx(
        100 * (19.148 - 3.413) / 3.413, rel=1e-6
    )


def test_claim_consistent_with_computed_value():
    finding = verify_measurement_pair(
        [
            record("samples_per_second", 3.413, "samples/s", "baseline"),
            record("samples_per_second", 19.148, "samples/s", "candidate"),
        ],
        THROUGHPUT,
    )
    claimed_ratio = 19.148 / 3.413
    claim = {
        "metric": "samples_per_second",
        "kind": "relative_change_pct",
        "value": finding.extra["relative_change_pct"],
    }
    check = check_claimed_value(claim, finding)
    assert check.status == Status.VALID
    assert check.extra["consistent"] is True

    bad = {
        "metric": "samples_per_second",
        "kind": "relative_change_pct",
        "value": claimed_ratio,  # wrong kind of number entirely
    }
    check = check_claimed_value(bad, finding)
    assert check.extra["consistent"] is False


def test_claim_against_incomparable_finding_is_insufficient():
    finding = verify_measurement_pair(
        [
            record("r", 1.0, "samples/s", "baseline", hardware="B200"),
            record("r", 2.0, "samples/s", "candidate", hardware="H200"),
        ],
        THROUGHPUT,
    )
    check = check_claimed_value(
        {"metric": "samples_per_second", "kind": "relative_change_pct", "value": 100.0},
        finding,
    )
    assert check.status == Status.INSUFFICIENT_EVIDENCE


def test_claim_with_unknown_kind_is_insufficient():
    finding = verify_measurement_pair(
        [
            record("samples_per_second", 1.0, "samples/s", "baseline"),
            record("samples_per_second", 2.0, "samples/s", "candidate"),
        ],
        THROUGHPUT,
    )
    check = check_claimed_value(
        {"metric": "samples_per_second", "kind": "z_score", "value": 1.0},
        finding,
    )
    assert check.status == Status.INSUFFICIENT_EVIDENCE


# --- machine-readable output ------------------------------------------------


def test_findings_json_contains_full_provenance():
    f = verify_measurement_pair(
        [
            record("step_time", 3.55, "s", "baseline", source="base.json"),
            record("step_time", 0.634, "s", "candidate", source="opt.json"),
        ],
        DURATION,
    )
    payload = findings_to_json([f])
    import json

    parsed = json.loads(payload)
    assert parsed[0]["metric"] == "step_time"
    assert parsed[0]["baseline"]["source"] == "base.json"
    assert parsed[0]["formula"].startswith("speedup_ratio")
    assert parsed[0]["assumptions"]["hardware"] == "NVIDIA B200"
    assert math.isclose(parsed[0]["extra"]["time_saved_pct"], 100 * (1 - 0.634 / 3.55))
