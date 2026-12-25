"""Frozen-oracle regression tests (AUDIT-03).

The oracle is a versioned CSV of cases with exact expected display
values. The engine must reproduce every expected display string exactly
at half-even 3-place rounding, and every expected status exactly.

Provenance policy: rows in the shipped public oracle are synthetic,
with cleared provenance. Third-party-derived rows (07-Inkling-points)
are added only after the rights-clearance decision is recorded; until
then they are held internally and never distributed.
"""

from __future__ import annotations

import csv
from decimal import Decimal
from pathlib import Path

import pytest

from workflows.numerical import (
    Direction,
    MetricDefinition,
    Status,
    UnitFamily,
    display,
    verify_measurement_pair,
)

ORACLE_DIR = Path(__file__).resolve().parent / "oracles"

_DEFINITIONS = {
    "step_time": MetricDefinition(
        "step_time", UnitFamily.DURATION_SECONDS, Direction.LOWER_IS_BETTER
    ),
    "samples_per_second": MetricDefinition(
        "samples_per_second", UnitFamily.RATE_PER_SECOND, Direction.HIGHER_IS_BETTER
    ),
    "loss": MetricDefinition("loss", UnitFamily.LOSS, Direction.LOWER_IS_BETTER),
    "peak_memory": MetricDefinition(
        "peak_memory", UnitFamily.MEMORY_GIB, Direction.LOWER_IS_BETTER
    ),
    "accuracy": MetricDefinition(
        "accuracy", UnitFamily.PERCENT, Direction.HIGHER_IS_BETTER
    ),
}


def load_rows(name: str) -> list[dict[str, str]]:
    path = ORACLE_DIR / name
    with path.open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def build_records(row: dict[str, str]) -> list[dict]:
    common = {
        "source": f"oracle:{row['case_id']}",
        "field": "value",
        "seed": row["seed"],
        "repeats": row["repeats"],
    }
    records = []
    if row["baseline"]:
        records.append(
            {**common, "name": row["definition_name"], "value": row["baseline"],
             "unit": row["unit"], "role": "baseline", "hardware": row["hardware"]}
        )
    if row["candidate"]:
        records.append(
            {**common, "name": row["definition_name"], "value": row["candidate"],
             "unit": row["unit"], "role": "candidate",
             "hardware": row["hardware_candidate"]}
        )
    return records


@pytest.mark.parametrize("row", load_rows("oracle_v1.csv"), ids=lambda r: r["case_id"])
def test_frozen_oracle_v1(row):
    definition = _DEFINITIONS[row["definition_name"]]
    finding = verify_measurement_pair(build_records(row), definition)
    assert finding.status == row["expected_status"], finding.display_result
    if row["expected_field"]:
        value = finding.extra.get(row["expected_field"])
        assert value is not None, finding.display_result
        assert display(Decimal(str(value))) == row["expected_display"], (
            finding.display_result
        )


def test_oracle_file_is_frozen_and_complete():
    rows = load_rows("oracle_v1.csv")
    required = {
        "case_id", "definition_name", "unit", "hardware", "seed", "repeats",
        "baseline", "candidate", "expected_status", "expected_field",
        "expected_display",
    }
    assert rows, "oracle must not be empty"
    for row in rows:
        assert required <= set(row), row
        assert row["expected_status"] in (
            Status.VALID, Status.INVALID, Status.INCOMPARABLE,
            Status.INSUFFICIENT_EVIDENCE,
        )
        if row["expected_field"]:
            assert row["expected_display"], row["case_id"]
