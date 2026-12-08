"""Read selection and stored provenance for one report on a caller's snapshot."""

from __future__ import annotations

from collections.abc import Iterator, Set
from contextlib import closing, contextmanager
from dataclasses import dataclass
import json
import math
import sqlite3
from typing import Literal


SourceValueState = Literal["valid", "missing", "invalid"]
_SOURCE_VALUE_STATES: dict[str, SourceValueState] = {
    "valid": "valid", "missing": "missing", "invalid": "invalid",
}


@dataclass(frozen=True)
class ReportMeasurementSelection:
    report_id: int
    measurement_id: int
    source_identity: str
    sample_number: str | None
    header: str | None
    axis: str | None
    page_number: int | None
    row_order: int
    exclusion_reason: Literal["outside_selection"] | None
    source_value_state: SourceValueState | None
    source_unit: str | None
    current_value: float | None
    tolerance_status: str

    @property
    def selected(self) -> bool:
        return self.exclusion_reason is None


_REPORT_MEASUREMENTS = """
    SELECT m.id AS measurement_id, s.sha256 AS source_identity, r.sample_number,
           m.header, m.ax, m.page_number, m.row_order, m.meas, m.status_code,
           m.raw_measurement_json
    FROM main.report_measurements AS m
    JOIN main.parsed_reports AS p ON p.id = m.report_id
    JOIN main.source_files AS s ON s.id = p.source_file_id
    LEFT JOIN main.report_metadata AS r ON r.report_id = p.id
    WHERE m.report_id = ?
    ORDER BY m.row_order, m.id
"""


def _source_evidence(raw: str | None) -> tuple[SourceValueState | None, str | None]:
    if not isinstance(raw, str):
        return None, None
    try:
        evidence = json.loads(raw)
    except (ValueError, RecursionError):
        return None, None
    if not isinstance(evidence, dict):
        return None, None
    state, unit = evidence.get("source_value_state"), evidence.get("source_unit")
    return (
        _SOURCE_VALUE_STATES.get(state) if isinstance(state, str) else None,
        unit if isinstance(unit, str) and unit.strip() else None,
    )


def _project_rows(
    rows: Iterator[sqlite3.Row], report_id: int, selected_measurement_ids: Set[int],
) -> Iterator[ReportMeasurementSelection]:
    for row in rows:
        measurement_id = row["measurement_id"]
        state, unit = _source_evidence(row["raw_measurement_json"])
        value = row["meas"]
        yield ReportMeasurementSelection(
            report_id=report_id,
            measurement_id=measurement_id,
            source_identity=row["source_identity"],
            sample_number=row["sample_number"],
            header=row["header"],
            axis=row["ax"],
            page_number=row["page_number"],
            row_order=row["row_order"],
            exclusion_reason=None if measurement_id in selected_measurement_ids else "outside_selection",
            source_value_state=state,
            source_unit=unit,
            current_value=float(value) if isinstance(value, (int, float)) and math.isfinite(value) else None,
            tolerance_status=row["status_code"],
        )


@contextmanager
def report_measurement_selection_scope(
    connection: sqlite3.Connection, report_id: int, *, selected_measurement_ids: Set[int],
) -> Iterator[Iterator[ReportMeasurementSelection]]:
    """Stream one report's rows while the caller owns the selection transaction.

    Supply the existing Reports query's ``MEASUREMENT_ID`` values from this
    connection and transaction. A report-only query's ``REPORT_ID`` values do
    not establish measurement membership. Keep the ID set stable until the
    iterator is consumed. The caller owns transaction and connection cleanup.
    """
    if not connection.in_transaction:
        raise ValueError("Report measurement selection requires an active read transaction.")
    with closing(connection.execute(_REPORT_MEASUREMENTS, (report_id,))) as cursor:
        cursor.row_factory = sqlite3.Row
        yield _project_rows(cursor, report_id, selected_measurement_ids)
