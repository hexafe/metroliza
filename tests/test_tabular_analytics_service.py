from __future__ import annotations

import base64
from contextlib import closing, contextmanager
from datetime import datetime
import os
from pathlib import Path
import sqlite3
import warnings
import zipfile

import pandas as pd
import pytest

import metroliza.tabular.tabular_analytics_service as canonical_tabular_service
from metroliza.shared.grouping_filter_core import MembershipFilterSpec
from tests.numeric_filter_cases import PRECISION_CASES, PRECISION_VALUES, PROBE_CASES, PROBE_VALUES


from metroliza.shared.grouping_filter_core import (
    NumberFilterSpec,
    TextFilterSpec,
    apply_filter_specs,
    parse_filter_expression,
)
from metroliza.industrial.industrial_analytics_dashboard import build_production_dashboard_manifest
from metroliza.industrial.industrial_analytics_service import (
    ProductionGroupstatsResult,
    aggregate_production_frame,
    analyze_production_groupstats,
)
from metroliza.industrial.industrial_analytics_state import (
    ProductionAggregationState,
    ProductionChartSelection,
    ProductionMetricSelection,
)
from metroliza.tabular.tabular_analytics_service import (
    TABULAR_DEFAULT_GROUP,
    TABULAR_GROUP_COLUMN,
    TabularAnalyticsLoadResult,
    TabularColumnFilter,
    TabularLoadCancelled,
    TabularSourceSnapshot,
    TabularSqliteFilterExpression,
    apply_tabular_row_filter,
    apply_tabular_grouping,
    build_tabular_file_grouping_dataframe,
    build_tabular_grouping_dataframe,
    cleanup_tabular_load_result,
    compile_tabular_sqlite_grouping_filter,
    count_tabular_materialized_rows,
    export_tabular_analytics_workbook,
    load_tabular_analytics_file,
    load_tabular_analytics_files,
    materialize_tabular_dataframe,
    materialize_tabular_rows,
)


_GENUINE_XLS_DATE_WORKBOOK = "0M8R4KGxGuEAAAAAAAAAAAAAAAAAAAAAOwADAP7/CQAGAAAAAAAAAAAAAAABAAAACAAAAAAAAAAAEAAAAgAAAAEAAAD+////AAAAAAAAAAD////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////9//////////7///8EAAAABQAAAAYAAAAHAAAA/v///wkAAAD+/////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////1IAbwBvAHQAIABFAG4AdAByAHkAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAWAAUA////////////////AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA/v///wAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAD///////////////8AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAD+////AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAP///////////////wAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAP7///8AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA////////////////AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA/v///wAAAAAAAAAAAQAAAAIAAAADAAAABAAAAAUAAAAGAAAABwAAAAgAAAAJAAAACgAAAAsAAAAMAAAADQAAAA4AAAAPAAAAEAAAABEAAAASAAAAEwAAABQAAAAVAAAAFgAAABcAAAAYAAAAGQAAABoAAAD+////HAAAAP7////+////HwAAACAAAAAhAAAA/v///yMAAAAkAAAA/v////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////8JCBAAAAYFALsNzAcAAAAABgAAAOEAAgCwBMEAAgAAAOIAAABcAHAABAAAQ2FsYyAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgIEIAAgCwBGEBAgAAAMABAAA9AQIAAQCcAAIADgCvAQIAAAC8AQIAAAA9ABIAAAAAAABAACA4AAAAAAABAFgCQAACAAAAjQACAAAAIgACAAAADgACAAEAtwECAAAA2gACAAAAMQAeANwAAAAIAJABAAAAAgEABwFDAGEAbABpAGIAcgBpADEAGgDIAAAA/3+QAQAAAAAAAAUBQQByAGkAYQBsADEAGgDIAAAA/3+QAQAAAAAAAAUBQQByAGkAYQBsADEAGgDIAAAA/3+QAQAAAAAAAAUBQQByAGkAYQBsAB4EDACkAAcAAEdlbmVyYWweBBsApQAWAAB5eXl5XC1tbVwtZGRcIGhoOm1tOnNz4AAUAAAApAD1/yAAAAAAAAAAAAAAAMAg4AAUAAEAAAD1/yAAAPQAAAAAAAAAAMAg4AAUAAEAAAD1/yAAAPQAAAAAAAAAAMAg4AAUAAIAAAD1/yAAAPQAAAAAAAAAAMAg4AAUAAIAAAD1/yAAAPQAAAAAAAAAAMAg4AAUAAAAAAD1/yAAAPQAAAAAAAAAAMAg4AAUAAAAAAD1/yAAAPQAAAAAAAAAAMAg4AAUAAAAAAD1/yAAAPQAAAAAAAAAAMAg4AAUAAAAAAD1/yAAAPQAAAAAAAAAAMAg4AAUAAAAAAD1/yAAAPQAAAAAAAAAAMAg4AAUAAAAAAD1/yAAAPQAAAAAAAAAAMAg4AAUAAAAAAD1/yAAAPQAAAAAAAAAAMAg4AAUAAAAAAD1/yAAAPQAAAAAAAAAAMAg4AAUAAAAAAD1/yAAAPQAAAAAAAAAAMAg4AAUAAAAAAD1/yAAAPQAAAAAAAAAAMAg4AAUAAAApAABACAAAAAAAAAAAAAAAMAg4AAUAAEAKwD1/yAAAPAAAAAAAAAAAMAg4AAUAAEAKQD1/yAAAPAAAAAAAAAAAMAg4AAUAAEALAD1/yAAAPAAAAAAAAAAAMAg4AAUAAEAKgD1/yAAAPAAAAAAAAAAAMAg4AAUAAEACQD1/yAAAPAAAAAAAAAAAMAg4AAUAAAApQABACAAAAQAAAAAAAAAAMAgkwIEAACAAP+TAgQAEIAD/5MCBAARgAb/kwIEABKABP+TAgQAE4AH/5MCBAAUgAX/YAECAAAAhQAMALQEAAAAAAQARGF0YYwABAABAAEAwQEIAMEBAABUjQEA6wBaAA8AAPBSAAAAAAAG8BgAAAAABAAAAgAAAAEAAAABAAAAAQAAAAEAAAAzAAvwEgAAAL8ACAAIAIEBCQAACMABQAAACEAAHvEQAAAADQAACAwAAAgXAAAI9wAAEPwAGAACAAAAAgAAAAQAAFdoZW4GAABNZXRyaWP/AAoACAB5BAAADAAAAGMIFQBjCAAAAAAAAAAAAAAVAAAAAAAAAAIKAAAACQgQAAAGEAC7DcwHAAAAAAYAAAAMAAIAZAAPAAIAAQARAAIAAAAQAAgALUMc6+I2Gj9fAAIAAQCAAAgAAAAAAAAAAAAlAgQAAAAsAYEAAgDBBCoAAgAAACsAAgAAAIIAAgABABQAAAAVAAAAgwACAAAAhAACAAAAJgAIAAAAAAAAAOg/JwAIAAAAAAAAAOg/KAAIAAAAAAAAAPA/KQAIAAAAAAAAAPA/oQAiAAkAZAAAAAEAAQACACwBLAEYDAaDwWDgPxgMBoPBYOA/AQBVAAIACAB9AAwAAAAAAZ4IDwAAAAAAAAIOAAAAAAACAAAAAAACAAAACAIQAAAAAAACACwBAAAAAAABDwAIAhAAAQAAAAIALAEAAAAAAAEPAP0ACgAAAAAADwAAAAAA/QAKAAAAAQAPAAEAAAADAg4AAQAAABUAVFVVVZId5kB+AgoAAQABAA8AFgAAAOwAUAAPAALwSAAAABAACPAIAAAAAQAAAAAEAAAPAAPwMAAAAA8ABPAoAAAAAQAJ8BAAAAAAAAAAAAAAAAAAAAAAAAAAAgAK8AgAAAAABAAABQAAAD4CEgC2BgAAAABAAAAAPABkAAAAAAAdAA8AAwAAAAAAAAEAAAAAAAAAZwgXAGcIAAAAAAAAAAAAAAIAAf////8AAAAACgAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAABAP7/AwoAAP////8QCAIAAAAAAMAAAAAAAABGGwAAAE1pY3Jvc29mdCBFeGNlbCA5Ny1UYWJlbGxlAAYAAABCaWZmOAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAEAAAIAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAD+/wAAAQACAAAAAAAAAAAAAAAAAAAAAAABAAAA4IWf8vlPaBCrkQgAKyez2TAAAACYAAAABwAAAAEAAABAAAAABAAAAEgAAAAJAAAAXAAAAAoAAABoAAAACwAAAHQAAAAMAAAAgAAAAA0AAACMAAAAAgAAAOn9AAAeAAAACQAAAG9wZW5weXhsAAAAAB4AAAACAAAAMAAAAEAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAEAAAAAA1rSwkxXdAUAAAAAA1rSwkxXdAQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA/v8AAAEAAgAAAAAAAAAAAAAAAAAAAAAAAgAAAALVzdWcLhsQk5cIACss+a5EAAAABdXN1ZwuGxCTlwgAKyz5rlwAAAAYAAAAAQAAAAEAAAAQAAAAAgAAAOn9AABMAAAAAwAAAAAAAAAgAAAAAQAAADgAAAACAAAAQAAAAAEAAAACAAAACwAAAEFwcFZlcnNpb24AAAIAAADp/QAAHgAAAAQAAAAzLjEAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAUgBvAG8AdAAgAEUAbgB0AHIAeQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAABYABQD//////////wEAAAAQCAIAAAAAAMAAAAAAAABGAAAAAAAAAAAAAAAAAAAAAAAAAAADAAAAQAkAAAAAAABXAG8AcgBrAGIAbwBvAGsAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAEgACAAIAAAAEAAAA/////wAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAACqBgAAAAAAAAEAQwBvAG0AcABPAGIAagAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAASAAIAAwAAAP//////////AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAGwAAAEkAAAAAAAAAAQBPAGwAZQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAoAAgD///////////////8AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAdAAAAFAAAAAAAAAAFAFMAdQBtAG0AYQByAHkASQBuAGYAbwByAG0AYQB0AGkAbwBuAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAKAACAP////8FAAAA/////wAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAB4AAADIAAAAAAAAAAUARABvAGMAdQBtAGUAbgB0AFMAdQBtAG0AYQByAHkASQBuAGYAbwByAG0AYQB0AGkAbwBuAAAAAAAAAAAAAAA4AAIA////////////////AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAIgAAAKgAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAD///////////////8AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAD+////AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAP///////////////wAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAP7///8AAAAAAAAAAA=="


@pytest.mark.parametrize("spec, expected_ids, source_values", [
    *[(spec, ids, PROBE_VALUES) for spec, ids in PROBE_CASES],
    *[(spec, ids, PRECISION_VALUES) for spec, ids in PRECISION_CASES],
])
@pytest.mark.parametrize("mapped", [False, True])
def test_sqlite_finite_numeric_shared_spec_probe(spec, expected_ids, source_values, mapped):
    compiled = canonical_tabular_service.compile_tabular_sqlite_grouping_filter(
        ("reference",), (spec,), numeric_filter_columns={"reference": "numeric_reference"} if mapped else None,
    )
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE probe (row_id INTEGER PRIMARY KEY, reference, numeric_reference)")
        conn.executemany(
            "INSERT INTO probe VALUES (?, ?, ?)",
            [(row_id, value, value) for row_id, value in enumerate(source_values, start=1)],
        )
        rows = conn.execute(
            f"SELECT row_id FROM probe WHERE {compiled.clause} ORDER BY row_id", compiled.params,
        )
        assert [row[0] for row in rows] == expected_ids


@pytest.mark.parametrize("negate", [False, True])
def test_sqlite_finite_numeric_large_membership(negate):
    spec = MembershipFilterSpec("reference", (*range(1100), 2**63), negate=negate)
    compiled = canonical_tabular_service.compile_tabular_sqlite_grouping_filter(("reference",), (spec,))
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE probe (reference)")
        conn.executemany("INSERT INTO probe VALUES (?)", [
            (499,), (1200,), ("bad",), (None,), ("9223372036854775808",), ("9223372036854775809",), ("499.0",), ("1100.0",),
        ])
        rows = conn.execute(
            f"SELECT rowid FROM probe WHERE {compiled.clause} ORDER BY rowid", compiled.params,
        ).fetchall()
        assert rows == ([(2,), (3,), (4,), (6,), (8,)] if negate else [(1,), (5,), (7,)])


def test_sqlite_finite_numeric_quotes_identifiers_and_rejects_injected_values():
    column = 'value"; DROP TABLE sentinel; --'
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute('CREATE TABLE sentinel ("value""; DROP TABLE sentinel; --")')
        conn.execute("INSERT INTO sentinel VALUES (1)")
        for spec in (NumberFilterSpec(column, "eq", 1), MembershipFilterSpec(column, (1,))):
            compiled = canonical_tabular_service.compile_tabular_sqlite_grouping_filter((column,), (spec,))
            assert compiled.params == (1,)
            assert conn.execute(f"SELECT rowid FROM sentinel WHERE {compiled.clause}", compiled.params).fetchall() == [(1,)]
        for value in ("0); DROP TABLE sentinel; --", "1 OR 1=1", "1; SELECT 1"):
            with pytest.raises(ValueError, match="numeric"):
                canonical_tabular_service.compile_tabular_sqlite_grouping_filter(
                    (column,), (NumberFilterSpec(column, "eq", value),),
                )
        assert conn.execute("SELECT count(*) FROM sentinel").fetchone() == (1,)


def _sample_table() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=6, freq="12h"),
            "Reference ID": ["R1", "R1", "R2", "R2", "R3", "R3"],
            "Line": ["L1", "L1", "L2", "L2", "L1", "L2"],
            "Length mm": [10.0, 10.1, 10.2, 10.4, 10.3, 10.5],
            "Width mm": [5.0, 5.1, 5.2, 5.4, 5.3, 5.5],
            "Comment": ["ok", "ok", "review", "ok", "ok", "review"],
        }
    )


def _sqlite_index_names(store) -> set[str]:
    with closing(sqlite3.connect(store.path)) as connection:
        return {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = ?",
                (store.table_name,),
            ).fetchall()
        }


def test_tabular_load_result_preserves_existing_positional_field_order() -> None:
    diagnostics = ("legacy diagnostic",)

    result = TabularAnalyticsLoadResult(None, (), diagnostics)

    assert result.diagnostics == diagnostics
    assert result.row_table is None


def test_load_tabular_analytics_file_detects_csv_metrics_and_contract_columns(tmp_path) -> None:
    input_file = tmp_path / "table.csv"
    _sample_table().to_csv(input_file, index=False)

    result = load_tabular_analytics_file(input_file)
    by_name = {candidate.field_name: candidate for candidate in result.metric_candidates}

    assert {"length_mm", "width_mm"}.issubset(by_name)
    assert "comment" not in by_name
    assert "process_datetime" in result.dataframe.columns
    assert "reference" in result.dataframe.columns
    assert set(result.dataframe["reference"]) == {"R1", "R2", "R3"}
    assert result.csv_config["delimiter"] == ","


def test_load_tabular_analytics_file_preserves_identifier_lexemes_and_large_integers(
    tmp_path,
) -> None:
    input_file = tmp_path / "identifier_values.csv"
    input_file.write_text(
        "Code,Metric\n00123,1.5\n00001,2.5\n12345678901234567890,3.5\n",
        encoding="utf-8",
    )

    result = load_tabular_analytics_file(input_file)
    try:
        assert result.dataframe["code"].tolist() == [
            "00123",
            "00001",
            "12345678901234567890",
        ]
        assert result.dataframe["metric"].tolist() == [1.5, 2.5, 3.5]
        assert {candidate.field_name for candidate in result.metric_candidates} == {"metric"}
        with closing(sqlite3.connect(result.sqlite_store.path)) as connection:
            stored = connection.execute(
                "SELECT code, typeof(code) FROM tabular_rows ORDER BY source_row_number"
            ).fetchall()
        assert stored == [
            ("00123", "text"),
            ("00001", "text"),
            ("12345678901234567890", "text"),
        ]
    finally:
        cleanup_tabular_load_result(result)


@pytest.mark.parametrize("suffix", ["csv", "xlsx"])
def test_type_overrides_preserve_codes_and_report_number_conversion_failures(tmp_path, suffix):
    from metroliza.tabular.column_types import column_conversion_examples

    rows = [("00123", "1.2"), ("45", "bad"), ("56", "3.4"), ("67", "bad"), ("78", "5.6")]
    path = tmp_path / f"types.{suffix}"
    source = pd.DataFrame(rows, columns=["Batch code", "Reading"])
    if suffix == "csv":
        source.to_csv(path, index=False)
    else:
        source.to_excel(path, sheet_name="Pomiar", index=False)
    loaded = load_tabular_analytics_file(path, sheet_name="Pomiar" if suffix == "xlsx" else None,
        column_types={("Batch code", 1): "text", ("Reading", 1): "number"})
    try:
        assert set(loaded.inferred_metric_columns) == {"batch_code"}
        assert {item.field_name for item in loaded.metric_candidates} == {"reading"}
        assert loaded.dataframe["batch_code"].tolist() == [code for code, _ in rows]
        assert loaded.dataframe["reading"].dropna().tolist() == [1.2, 3.4, 5.6]
        examples = column_conversion_examples(loaded, ("Reading", 1), "number")
        assert examples[:2] == (("1.2", 1.2), ("bad", None))
        assert loaded.invalid_numeric_counts["reading"] == 2
        assert any(note.code == "tabular_number_override_invalid_values" for note in loaded.diagnostics)
    finally:
        cleanup_tabular_load_result(loaded)


def test_tabular_numeric_shadows_preserve_decimal_comma_analytics(tmp_path) -> None:
    input_file = tmp_path / "decimal_comma.csv"
    input_file.write_text(
        "Code;Metric\n00123;1,5\n00001;2,5\n",
        encoding="utf-8",
    )

    result = load_tabular_analytics_file(input_file)
    try:
        assert result.dataframe[["code", "metric"]].to_dict("records") == [
            {"code": "00123", "metric": 1.5},
            {"code": "00001", "metric": 2.5},
        ]
        assert result.sqlite_store.row_ids(
            grouping_filter_expression="Metric IN (1.5)"
        ) == [1]
        assert result.sqlite_store.aggregate_numeric_columns(("metric",)) == [
            {
                "metric": "metric",
                "n": 2,
                "mean": 2.0,
                "min": 1.5,
                "max": 2.5,
                "stddev": pytest.approx(2**-0.5),
            }
        ]
    finally:
        cleanup_tabular_load_result(result)


def test_build_tabular_file_grouping_dataframe_assigns_custom_file_groups_only() -> None:
    frame = pd.DataFrame(
        {
            "source_row_number": [1, 2, 3, 4],
            "source_file": ["dataset1.csv", "dataset1.csv", "supplier1.csv", "test123.csv"],
            "length_mm": [10.0, 10.2, 10.4, 10.6],
        }
    )

    grouping = build_tabular_file_grouping_dataframe(frame)
    grouped = apply_tabular_grouping(frame, grouping)

    assert grouping.to_dict("list") == {
        "REPORT_ID": [1, 2, 3, 4],
        "GROUP": ["dataset1", "dataset1", "supplier1", "test123"],
    }
    assert grouped.applied is True
    assert grouped.custom_group_count == 3
    assert TABULAR_DEFAULT_GROUP not in set(grouped.dataframe[TABULAR_GROUP_COLUMN])


def test_build_tabular_file_grouping_dataframe_disambiguates_duplicate_and_reserved_stems() -> None:
    snapshots = (
        TabularSourceSnapshot(
            path="/tmp/first/dataset.csv",
            name="dataset.csv",
            size=10,
            mtime_ns=1,
            row_count=2,
        ),
        TabularSourceSnapshot(
            path="/tmp/second/dataset.csv",
            name="dataset.csv",
            size=10,
            mtime_ns=2,
            row_count=1,
        ),
        TabularSourceSnapshot(
            path="/tmp/third/POPULATION.csv",
            name="POPULATION.csv",
            size=10,
            mtime_ns=3,
            row_count=1,
        ),
    )

    grouping = build_tabular_file_grouping_dataframe(source_snapshots=snapshots)

    assert grouping.to_dict("list") == {
        "REPORT_ID": [1, 2, 3, 4],
        "GROUP": ["dataset", "dataset", "dataset 2", "POPULATION file"],
    }


def test_load_tabular_analytics_file_uses_explicit_time_and_reference_columns(tmp_path) -> None:
    input_file = tmp_path / "table.csv"
    pd.DataFrame(
        {
            "Created At": pd.date_range("2026-05-10 08:00", periods=4, freq="h"),
            "Batch Number": [1001, 1001, 1002, 1002],
            "Numeric ID": [1, 2, 3, 4],
            "Length mm": [10.0, 10.2, 10.1, 10.4],
        }
    ).to_csv(input_file, index=False)

    result = load_tabular_analytics_file(
        input_file,
        timestamp_column="Created At",
        reference_column="Batch Number",
    )

    assert result.timestamp_column == "created_at"
    assert result.reference_column == "batch_number"
    assert set(result.dataframe["reference"]) == {"1001", "1002"}
    assert result.dataframe["process_datetime"].notna().all()
    assert "batch_number" not in {candidate.field_name for candidate in result.metric_candidates}


def test_load_tabular_analytics_file_does_not_steal_cycle_time_as_timestamp(tmp_path) -> None:
    input_file = tmp_path / "cycle_times.csv"
    pd.DataFrame(
        {
            "Reference ID": ["R1", "R2", "R3"],
            "Update Count": [1, 2, 3],
            "Cycle Time S": [38.1, 39.4, 37.9],
            "Result": ["ok", "ok", "review"],
        }
    ).to_csv(input_file, index=False)

    result = load_tabular_analytics_file(input_file)

    assert result.timestamp_column is None
    assert result.dataframe["process_datetime"].isna().all()
    metric_names = {candidate.field_name for candidate in result.metric_candidates}
    assert "update_count" in metric_names
    assert "cycle_time_s" in metric_names
    assert "tabular_timestamp_not_selected" in {
        diagnostic.code for diagnostic in result.diagnostics
    }


def test_load_tabular_analytics_file_preserves_source_columns_that_match_internal_names(
    tmp_path,
) -> None:
    input_file = tmp_path / "internal_names.csv"
    pd.DataFrame(
        {
            "source_row_number": [9001, 9002],
            "source_file": ["operator-a.csv", "operator-b.csv"],
            "reference": ["R1", "R2"],
            "GROUP": ["Shift A", "Shift B"],
            "Length mm": [10.0, 10.2],
        }
    ).to_csv(input_file, index=False)

    result = load_tabular_analytics_file(input_file)

    assert result.dataframe["source_row_number"].tolist() == [1, 2]
    assert result.dataframe["source_file"].tolist() == ["internal_names.csv", "internal_names.csv"]
    assert result.dataframe["reference"].tolist() == ["R1", "R2"]
    assert result.dataframe["input_source_row_number"].tolist() == [9001, 9002]
    assert result.dataframe["input_source_file"].tolist() == ["operator-a.csv", "operator-b.csv"]
    assert result.dataframe["input_group"].tolist() == ["Shift A", "Shift B"]
    assert result.column_mapping["source_row_number"] == "input_source_row_number"
    assert result.column_mapping["GROUP"] == "input_group"


def test_load_tabular_analytics_files_combines_multiple_csvs_in_sqlite(tmp_path) -> None:
    first_file = tmp_path / "line_a.csv"
    second_file = tmp_path / "line_b.csv"
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=3, freq="h"),
            "Line": ["A", "A", "B"],
            "Length mm": [10.0, 10.2, 10.4],
        }
    ).to_csv(first_file, index=False)
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-11 08:00", periods=2, freq="h"),
            "Line": ["B", "A"],
            "Length mm": [10.6, 10.8],
        }
    ).to_csv(second_file, index=False)

    result = load_tabular_analytics_files((first_file, second_file))
    sqlite_path = Path(result.sqlite_store.path)
    try:
        assert result.storage_mode == "sqlite"
        assert sqlite_path.exists()
        assert result.row_count == 5
        assert result.source_files == (str(first_file), str(second_file))
        assert [snapshot.row_count for snapshot in result.source_snapshots] == [3, 2]
        assert result.dataframe["source_row_number"].tolist() == [1, 2, 3, 4, 5]
        assert result.dataframe["source_file"].tolist() == [
            "line_a.csv",
            "line_a.csv",
            "line_a.csv",
            "line_b.csv",
            "line_b.csv",
        ]
        assert {candidate.field_name for candidate in result.metric_candidates} == {"length_mm"}

        filtered = materialize_tabular_dataframe(
            result,
            column_filters=(TabularColumnFilter("line", selected_values=("A",)),),
            required_columns=("source_row_number", "length_mm"),
        )

        assert filtered.applied is True
        assert filtered.input_row_count == 5
        assert filtered.output_row_count == 3
        assert count_tabular_materialized_rows(
            result,
            column_filters=(TabularColumnFilter("line", selected_values=("A",)),),
        ) == 3
        assert filtered.dataframe.columns.tolist() == ["source_row_number", "length_mm"]
        assert filtered.dataframe["source_row_number"].tolist() == [1, 2, 5]
    finally:
        cleanup_tabular_load_result(result)
    assert not sqlite_path.exists()


def test_multi_csv_preserves_override_identity_and_invalid_numbers(tmp_path):
    first = tmp_path / "line_a.csv"
    first.write_text("Batch code,Reading\n0001,1.25\n0002,bad\n", encoding="utf-8")
    second = tmp_path / "line_b.csv"
    second.write_text("Reading,Batch code\n3.5,0003\ninvalid,0004\n", encoding="utf-8")
    types = {("Batch code", 1): "text", ("Reading", 1): "number"}

    result = load_tabular_analytics_files((first, second), column_types=types)
    try:
        assert result.column_types == types
        assert result.dataframe["batch_code"].tolist() == ["0001", "0002", "0003", "0004"]
        assert result.dataframe["reading"].dropna().tolist() == [1.25, 3.5]
        assert result.invalid_numeric_counts["reading"] == 2
        filtered = materialize_tabular_dataframe(
            result, column_filters=(TabularColumnFilter("batch_code", selected_values=("0003",)),),
            required_columns=("batch_code", "reading"),
        )
        assert filtered.dataframe.to_dict("records") == [{"batch_code": "0003", "reading": 3.5}]
    finally:
        cleanup_tabular_load_result(result)


def test_mixed_sources_preserve_origin_sheet_order_and_raw_header_occurrences(tmp_path):
    from openpyxl import Workbook

    def write_workbook(path, title, rows):
        path.parent.mkdir(exist_ok=True)
        workbook = Workbook()
        first = workbook.active
        first.title = title
        for row in rows:
            first.append(row)
        later = workbook.create_sheet("Unused Data")
        later.append(["Reading mm"])
        later.append([9999])
        workbook.save(path)
        workbook.close()

    csv_file = tmp_path / "batch.csv"
    csv_file.write_text("Reading mm,Reading-mm,Reading mm\n1,11,001\n2,12,002\n", encoding="utf-8")
    first = tmp_path / "first" / "batch.xlsx"
    second = tmp_path / "second" / "batch.xlsx"
    distractor = tmp_path / "batch (2).xlsx"
    write_workbook(first, "Overview", [("Reading mm", "Reading-mm", "Reading mm"), (3, 13, "003")])
    write_workbook(second, "Data", [("Reading-mm", "Reading mm", "Reading mm"), (14, 4, "004")])
    write_workbook(distractor, "Inspection", [("Reading mm",), (5,)])
    paths = (csv_file, first, second, distractor)
    types = {("Reading mm", 2): "text", ("Reading-mm", 1): "number"}

    result = load_tabular_analytics_files(paths, column_types=types)
    try:
        assert result.storage_mode == "sqlite" and result.row_count == 5 and result.sheet_name is None
        assert result.column_types == types
        assert result.source_files == tuple(map(str, paths))
        assert [item.sheet_name for item in result.source_snapshots] == [None, "Overview", "Data", "Inspection"]
        assert [item.display_name for item in result.source_snapshots] == [
            "batch.csv", "batch.xlsx", "batch (3).xlsx", "batch (2).xlsx",
        ]
        frame = materialize_tabular_dataframe(result).dataframe
        assert frame["source_file"].tolist() == [
            "batch.csv", "batch.csv", "batch.xlsx", "batch (3).xlsx", "batch (2).xlsx",
        ]
        assert frame["source_sheet"].fillna("").tolist() == ["", "", "Overview", "Data", "Inspection"]
        columns = result.source_column_identities
        assert len({columns[("Reading mm", 1)], columns[("Reading mm", 2)], columns[("Reading-mm", 1)]}) == 3
        assert frame[columns[("Reading mm", 1)]].tolist() == [1, 2, 3, 4, 5]
        assert frame[columns[("Reading-mm", 1)]].dropna().tolist() == [11, 12, 13, 14]
        assert frame[columns[("Reading mm", 2)]].dropna().tolist() == ["001", "002", "003", "004"]
        for options in ({"source_snapshots": result.source_snapshots}, {"source_files": result.source_files}):
            grouping = build_tabular_file_grouping_dataframe(frame, **options)
            assert grouping["GROUP"].tolist() == ["batch", "batch", "batch 2", "batch 3", "batch (2)"]
    finally:
        cleanup_tabular_load_result(result)

    with pytest.raises(ValueError, match="single Excel workbook"):
        load_tabular_analytics_files(paths, sheet_name="Data")
    single = load_tabular_analytics_files((second,), sheet_name="Unused Data", min_numeric_count=1)
    try:
        assert single.sheet_name == single.source_snapshots[0].sheet_name == "Unused Data"
        assert single.dataframe["reading_mm"].tolist() == [9999]
    finally:
        cleanup_tabular_load_result(single)


def test_multiple_excel_inputs_include_genuine_xls_and_xlsx(tmp_path):
    legacy = tmp_path / "legacy.xls"
    modern = tmp_path / "modern.xlsx"
    legacy.write_bytes(base64.b64decode(_GENUINE_XLS_DATE_WORKBOOK))
    pd.DataFrame({"Metric": [5, 6]}).to_excel(modern, sheet_name="Inspection", index=False)

    result = load_tabular_analytics_files((legacy, modern), min_numeric_count=1)
    try:
        assert result.sheet_name is None
        assert [(item.name, item.sheet_name, item.row_count) for item in result.source_snapshots] == [
            ("legacy.xls", "Data", 1), ("modern.xlsx", "Inspection", 2),
        ]
        assert result.dataframe["source_sheet"].tolist() == ["Data", "Inspection", "Inspection"]
    finally:
        cleanup_tabular_load_result(result)


def test_mixed_source_cancellation_cleans_the_incomplete_store(tmp_path, monkeypatch):
    csv_file = tmp_path / "line.csv"
    csv_file.write_text("Metric\n1\n2\n", encoding="utf-8")
    excel_file = tmp_path / "line.xlsx"
    pd.DataFrame({"Metric": [3, 4]}).to_excel(excel_file, index=False)
    monkeypatch.setattr(canonical_tabular_service.tempfile, "tempdir", str(tmp_path))
    progress = []

    def cancel_second_file():
        return any(event["stage"] == "loading_file" and event["file_index"] == 2 for event in progress)

    with pytest.raises(TabularLoadCancelled):
        load_tabular_analytics_files((csv_file, excel_file), progress_callback=progress.append,
                                    cancel_check=cancel_second_file)
    assert any(event["stage"] == "chunk_loaded" and event["rows_loaded"] == 2 for event in progress)
    assert cancel_second_file()
    assert not list(tmp_path.glob("metroliza_csv_summary_*.sqlite*"))


def test_multi_csv_sqlite_uses_global_header_mapping_for_sanitized_collisions(tmp_path) -> None:
    first_file = tmp_path / "line_a.csv"
    second_file = tmp_path / "line_b.csv"
    pd.DataFrame({"A": ["first-a"], "A!": ["first-bang"]}).to_csv(first_file, index=False)
    pd.DataFrame({"A!": ["second-bang"]}).to_csv(second_file, index=False)

    result = load_tabular_analytics_files((first_file, second_file))
    try:
        materialized = materialize_tabular_dataframe(
            result,
            required_columns=("source_file", "a", "a_2"),
        ).dataframe

        assert result.storage_mode == "sqlite"
        assert result.column_mapping["A"] == "a"
        assert result.column_mapping["A!"] == "a_2"
        assert materialized["a"].iloc[0] == "first-a"
        assert pd.isna(materialized["a"].iloc[1])
        assert materialized["a_2"].tolist() == ["first-bang", "second-bang"]
    finally:
        cleanup_tabular_load_result(result)


def test_duplicate_headers_are_preserved_positionally_with_sanitized_collision(tmp_path) -> None:
    input_file = tmp_path / "duplicate_headers.csv"
    input_file.write_text(
        "Metric,Metric,Metric_2,Part\n1,2,3,A\n4,5,6,B\n",
        encoding="utf-8",
    )

    result = load_tabular_analytics_file(input_file)
    try:
        assert result.sqlite_store.source_columns == (
            "metric",
            "metric_2",
            "metric_2_2",
            "part",
        )
        assert result.column_mapping == {
            "Metric": "metric",
            "Metric_2": "metric_2_2",
            "Part": "part",
        }
        materialized = materialize_tabular_dataframe(
            result,
            required_columns=("metric", "metric_2", "metric_2_2"),
        ).dataframe
        assert materialized.to_dict("records") == [
            {"metric": 1.0, "metric_2": 2.0, "metric_2_2": 3.0},
            {"metric": 4.0, "metric_2": 5.0, "metric_2_2": 6.0},
        ]
        assert result.sqlite_store.row_ids(
            grouping_filter_expression="Metric_2 = 3",
            grouping_filter_aliases=result.column_mapping,
        ) == [1]
        assert result.sqlite_store.row_ids(
            grouping_filter_expression="metric_2 = 2",
            grouping_filter_aliases=result.column_mapping,
        ) == [1]
    finally:
        cleanup_tabular_load_result(result)


def test_duplicate_header_occurrences_align_across_multiple_csv_files(tmp_path) -> None:
    first_file = tmp_path / "first.csv"
    second_file = tmp_path / "second.csv"
    first_file.write_text("Metric,Metric\n1,2\n", encoding="utf-8")
    second_file.write_text("Metric,Metric,Metric_2\n4,5,6\n", encoding="utf-8")

    result = load_tabular_analytics_files((first_file, second_file), min_numeric_count=1)
    try:
        materialized = materialize_tabular_dataframe(
            result,
            required_columns=("source_file", "metric", "metric_2", "metric_2_2"),
        ).dataframe
        assert materialized.loc[0, ["source_file", "metric", "metric_2"]].tolist() == [
            "first.csv",
            1.0,
            2.0,
        ]
        assert pd.isna(materialized.loc[0, "metric_2_2"])
        assert materialized.loc[1].to_dict() == {
            "source_file": "second.csv",
            "metric": 4.0,
            "metric_2": 5.0,
            "metric_2_2": 6.0,
        }
    finally:
        cleanup_tabular_load_result(result)


def test_load_tabular_analytics_file_can_use_sqlite_for_single_csv_filters(tmp_path) -> None:
    input_file = tmp_path / "single_large_path.csv"
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=5, freq="D"),
            "Station": ["A", "B", "A", "A", "B"],
            "Length mm": [10.0, 10.1, 10.2, 10.3, 10.4],
        }
    ).to_csv(input_file, index=False)

    result = load_tabular_analytics_file(input_file, force_sqlite=True)
    try:
        assert result.storage_mode == "sqlite"
        assert result.row_count == 5
        assert result.source_snapshots[0].row_count == 5

        filtered = materialize_tabular_dataframe(
            result,
            column_filters=(
                TabularColumnFilter("station", selected_values=("A",)),
                TabularColumnFilter(
                    "time_stamp",
                    date_mode="between",
                    date_from="2026-05-11",
                    date_to="2026-05-13",
                ),
            ),
        )

        assert filtered.output_row_count == 2
        assert filtered.dataframe["station"].tolist() == ["A", "A"]
        assert pd.to_datetime(filtered.dataframe["time_stamp"]).dt.strftime("%Y-%m-%d").tolist() == [
            "2026-05-12",
            "2026-05-13",
        ]
    finally:
        cleanup_tabular_load_result(result)


def test_tabular_sqlite_store_streams_batches_and_aggregates_without_materialization(tmp_path) -> None:
    input_file = tmp_path / "aggregate.csv"
    pd.DataFrame(
        {
            "Line": ["A", "A", "B", "B"],
            "Length mm": [10.0, 12.0, 20.0, 24.0],
            "Width mm": [1.0, 3.0, 5.0, "bad"],
        }
    ).to_csv(input_file, index=False)

    result = load_tabular_analytics_file(input_file, reference_column="Line", force_sqlite=True)
    try:
        assert result.sqlite_store is not None
        store = result.sqlite_store

        query_result = store.read_query_result(columns=("source_row_number", "line"))
        batches = list(store.iter_row_batches(columns=("source_row_number", "line"), batch_size=2))
        aggregates = store.aggregate_numeric_columns(("length_mm", "width_mm"), group_columns=("line",))

        assert query_result.columns == ("source_row_number", "line")
        assert query_result.rows == ((1, "A"), (2, "A"), (3, "B"), (4, "B"))
        assert [batch.row_count for batch in batches] == [2, 2]
        assert batches[0].as_dicts() == [
            {"source_row_number": 1, "line": "A"},
            {"source_row_number": 2, "line": "A"},
        ]

        by_key = {(row["line"], row["metric"]): row for row in aggregates}
        assert by_key[("A", "length_mm")]["n"] == 2
        assert by_key[("A", "length_mm")]["mean"] == 11.0
        assert by_key[("B", "length_mm")]["max"] == 24.0
        assert by_key[("A", "width_mm")]["stddev"] == pytest.approx(2**0.5)
        assert by_key[("B", "width_mm")]["n"] == 1
        assert by_key[("B", "width_mm")]["stddev"] is None
    finally:
        cleanup_tabular_load_result(result)


def test_sqlite_csv_loading_reports_progress(tmp_path) -> None:
    input_file = tmp_path / "progress.csv"
    pd.DataFrame(
        {
            "Station": ["A", "B", "A"],
            "Length mm": [10.0, 10.1, 10.2],
        }
    ).to_csv(input_file, index=False)
    progress_events: list[dict[str, object]] = []

    result = load_tabular_analytics_file(
        input_file,
        force_sqlite=True,
        progress_callback=progress_events.append,
    )
    try:
        stages = [event["stage"] for event in progress_events]

        assert "sampling" in stages
        assert "chunk_loaded" in stages
        assert "indexing" in stages
        assert progress_events[-1]["stage"] == "complete"
        assert progress_events[-1]["rows_loaded"] == 3
    finally:
        cleanup_tabular_load_result(result)


def test_sqlite_csv_loading_can_cancel_between_chunks(tmp_path, monkeypatch) -> None:
    input_file = tmp_path / "cancel.csv"
    pd.DataFrame(
        {
            "Station": ["A", "B", "C", "D", "E"],
            "Length mm": [10.0, 10.1, 10.2, 10.3, 10.4],
        }
    ).to_csv(input_file, index=False)
    progress_events: list[dict[str, object]] = []
    monkeypatch.setattr(
        "metroliza.tabular.tabular_analytics_service.TABULAR_SQLITE_CHUNK_ROWS",
        2,
    )

    def cancel_after_first_chunk() -> bool:
        return any(event.get("stage") == "chunk_loaded" for event in progress_events)

    with pytest.raises(TabularLoadCancelled):
        load_tabular_analytics_file(
            input_file,
            force_sqlite=True,
            progress_callback=progress_events.append,
            cancel_check=cancel_after_first_chunk,
        )

    assert [event["stage"] for event in progress_events].count("chunk_loaded") == 1


def test_tabular_load_rejects_replacement_after_final_chunk_and_keeps_previous_store(tmp_path, monkeypatch):
    source = tmp_path / "measurements.csv"
    replacement = tmp_path / "replacement.csv"
    source.write_text("Part,Length\nA,10\nB,20\n", encoding="utf-8")
    replacement.write_text("Part,Length\nB,20\nA,10\n", encoding="utf-8")
    source_stat = source.stat()
    os.utime(replacement, ns=(source_stat.st_atime_ns, source_stat.st_mtime_ns))
    monkeypatch.setattr(canonical_tabular_service.tempfile, "tempdir", str(tmp_path))
    previous = load_tabular_analytics_file(source)
    fresh = None
    seen = []

    def replace_after_last_rows(event):
        if event["stage"] == "chunk_loaded":
            replacement.replace(source)
            seen.append(event["rows_loaded"])

    try:
        with pytest.raises(ValueError, match="source changed while loading"):
            load_tabular_analytics_file(source, progress_callback=replace_after_last_rows)
        assert seen == [2]
        assert set(tmp_path.glob("metroliza_csv_summary_*.sqlite*")) == {Path(previous.sqlite_store.path)}
        assert tuple(previous.sqlite_store.read_row_table()["part"]) == ("A", "B")
        fresh = load_tabular_analytics_file(source)
        assert tuple(fresh.sqlite_store.read_row_table()["part"]) == ("B", "A")
        assert fresh.source_snapshots != previous.source_snapshots
    finally:
        cleanup_tabular_load_result(previous)
        cleanup_tabular_load_result(fresh)


def test_sqlite_group_preview_and_selection_respect_column_filters(tmp_path) -> None:
    input_file = tmp_path / "group_preview.csv"
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=5, freq="D"),
            "Line": ["L1", "L1", "L2", "L1", "L2"],
            "Station": ["A", "B", "A", "A", "B"],
            "Length mm": [10.0, 10.1, 10.2, 10.3, 10.4],
        }
    ).to_csv(input_file, index=False)

    result = load_tabular_analytics_file(input_file, force_sqlite=True)
    try:
        filters = (
            TabularColumnFilter("line", selected_values=("L1",)),
            TabularColumnFilter("time_stamp", date_mode="from", date_from="2026-05-13"),
        )

        rows, total = result.sqlite_store.preview_group_rows(
            ("station",),
            column_filters=filters,
            limit=20,
        )
        searched_rows, searched_total = result.sqlite_store.preview_group_rows(
            ("station",),
            column_filters=(TabularColumnFilter("line", selected_values=("L1",)),),
            search_text="b",
            limit=20,
        )

        assert total == 1
        assert rows == [{"key": ("A",), "label": "A", "row_count": 1}]
        assert searched_total == 1
        assert searched_rows == [{"key": ("B",), "label": "B", "row_count": 1}]
        assert result.sqlite_store.row_ids_for_group_keys(
            ("station",),
            {("A",)},
            column_filters=filters,
        ) == [4]
        assert result.sqlite_store.count_rows_for_group_keys(
            ("station",),
            {("A",)},
            column_filters=filters,
        ) == 1
        assert result.sqlite_store.count_source_row_numbers(
            [1, 4],
            column_filters=filters,
        ) == 1
    finally:
        cleanup_tabular_load_result(result)


def test_sqlite_load_defers_source_column_indexes_until_preview_filter(tmp_path) -> None:
    input_file = tmp_path / "lazy_indexes.csv"
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=5, freq="D"),
            "Reference ID": ["R1", "R1", "R2", "R2", "R3"],
            "Line": ["L1", "L1", "L2", "L1", "L2"],
            "Station": ["A", "B", "A", "A", "B"],
            "Length mm": [10.0, 10.1, 10.2, 10.3, 10.4],
        }
    ).to_csv(input_file, index=False)

    result = load_tabular_analytics_file(input_file, force_sqlite=True)
    assert result.sqlite_store is not None
    store = result.sqlite_store

    try:
        initial_indexes = _sqlite_index_names(store)
        load_timings = result.load_timings_s

        assert load_timings["total"] > 0.0
        assert load_timings["sampling"] >= 0.0
        assert load_timings["chunk_read"] >= 0.0
        assert load_timings["chunk_normalize"] >= 0.0
        assert load_timings["chunk_build_rows"] >= 0.0
        assert load_timings["metric_stats"] >= 0.0
        assert load_timings["sqlite_write"] >= 0.0
        assert load_timings["indexing"] >= 0.0
        assert load_timings["metric_candidates"] >= 0.0
        assert load_timings["preview"] >= 0.0
        assert {
            "idx_tabular_rows_source_row_number",
            "idx_tabular_rows_source_file",
            "idx_tabular_rows_process_datetime",
            "idx_tabular_rows_reference",
            "idx_tabular_rows_date_filter_time_stamp",
            "idx_tabular_rows_time_stamp",
            "idx_tabular_rows_reference_id",
        }.issubset(initial_indexes)
        assert "idx_tabular_rows_line" not in initial_indexes
        assert "idx_tabular_rows_station" not in initial_indexes
        assert "idx_tabular_rows_length_mm" not in initial_indexes
        assert "idx_tabular_rows_group_line" not in initial_indexes
        assert "idx_tabular_rows_group_station" not in initial_indexes

        rows, total = store.preview_group_rows(
            ("station",),
            column_filters=(TabularColumnFilter("line", selected_values=("L1",)),),
            limit=20,
        )
        lazy_indexes = _sqlite_index_names(store)

        assert total == 2
        assert rows == [
            {"key": ("A",), "label": "A", "row_count": 2},
            {"key": ("B",), "label": "B", "row_count": 1},
        ]
        assert "idx_tabular_rows_group_line" in lazy_indexes
        assert "idx_tabular_rows_group_station" in lazy_indexes
        assert "idx_tabular_rows_line" not in lazy_indexes
        assert "idx_tabular_rows_station" not in lazy_indexes
        assert "idx_tabular_rows_length_mm" not in lazy_indexes
    finally:
        cleanup_tabular_load_result(result)


def test_sqlite_group_preview_search_treats_wildcards_literally(tmp_path) -> None:
    input_file = tmp_path / "wildcards.csv"
    pd.DataFrame(
        {
            "Station": ["100%", "1000", "A_1", "AB1"],
            "Length mm": [10.0, 10.1, 10.2, 10.3],
        }
    ).to_csv(input_file, index=False)

    result = load_tabular_analytics_file(input_file, force_sqlite=True)
    try:
        percent_rows, percent_total = result.sqlite_store.preview_group_rows(
            ("station",),
            search_text="100%",
            limit=20,
        )
        underscore_rows, underscore_total = result.sqlite_store.preview_group_rows(
            ("station",),
            search_text="A_",
            limit=20,
        )

        assert percent_total == 1
        assert percent_rows == [{"key": ("100%",), "label": "100%", "row_count": 1}]
        assert underscore_total == 1
        assert underscore_rows == [{"key": ("A_1",), "label": "A_1", "row_count": 1}]
    finally:
        cleanup_tabular_load_result(result)


def test_sqlite_grouping_preview_survives_locked_optional_optimization(tmp_path, monkeypatch):
    path = tmp_path / "preview.db"
    store = canonical_tabular_service.TabularSqliteStore(
        str(path), "tabular_rows", ("station",), ("station",), 400,
    )
    optimize_errors = []

    with closing(sqlite3.connect(path, isolation_level=None)) as writer:
        writer.execute("PRAGMA journal_mode=WAL").close()
        writer.execute("CREATE TABLE tabular_rows (station TEXT)").close()
        writer.executemany("INSERT INTO tabular_rows VALUES (?)", [(" A ",), ("B",)] * 200).close()

        class CompetingWriterConnection(sqlite3.Connection):
            def execute(self, sql, parameters=()):
                if sql != "PRAGMA optimize":
                    return super().execute(sql, parameters)
                # Mark the new expression index as useful to this connection's query planner.
                super().execute(
                    "SELECT COUNT(*) FROM tabular_rows "
                    "WHERE COALESCE(NULLIF(TRIM(CAST(station AS TEXT)), ''), '(blank)') = ?",
                    ("A",),
                ).close()
                writer.execute("BEGIN IMMEDIATE").close()
                try:
                    return super().execute(sql)
                except sqlite3.OperationalError as exc:
                    optimize_errors.append(exc.sqlite_errorcode & 0xff)
                    raise
                finally:
                    writer.rollback()

        @contextmanager
        def competing_scope(database):
            with closing(sqlite3.connect(database, timeout=0.01, factory=CompetingWriterConnection)) as connection:
                yield connection

        with monkeypatch.context() as patch:
            patch.setattr(canonical_tabular_service, "sqlite_connection_scope", competing_scope)
            store._ensure_grouping_column_indexes(("station",))

        assert optimize_errors == [sqlite3.SQLITE_BUSY]
        assert writer.execute("PRAGMA quick_check").fetchone() == ("ok",)
        indexes = writer.execute("PRAGMA index_list(tabular_rows)").fetchall()
        assert [index[1] for index in indexes] == ["idx_tabular_rows_group_station"]
    rows, total = store.preview_value_rows("station", limit=2)
    assert total == 2
    assert rows == [
        {"key": ("A",), "label": "A", "row_count": 200},
        {"key": ("B",), "label": "B", "row_count": 200},
    ]


def test_sqlite_value_preview_uses_window_total_without_extra_group_count(
    tmp_path,
    monkeypatch,
) -> None:
    input_file = tmp_path / "value_preview_total.csv"
    pd.DataFrame(
        {
            "Station": ["A", "A", "B", "C"],
            "Length mm": [10.0, 10.1, 10.2, 10.3],
        }
    ).to_csv(input_file, index=False)

    result = load_tabular_analytics_file(input_file, force_sqlite=True)
    assert result.sqlite_store is not None
    store = result.sqlite_store
    store._ensure_grouping_column_indexes(("station",))
    executed_sql: list[str] = []

    class CountingConnection:
        def __init__(self, connection):
            self.connection = connection

        def execute(self, sql, params=()):
            executed_sql.append(str(sql))
            return self.connection.execute(sql, params)

    @contextmanager
    def counting_scope(path):
        connection = sqlite3.connect(path)
        try:
            yield CountingConnection(connection)
        finally:
            connection.close()

    monkeypatch.setattr(
        "metroliza.tabular.tabular_analytics_service.sqlite_connection_scope",
        counting_scope,
    )
    try:
        rows, total = store.preview_value_rows("station", limit=1)

        assert total == 3
        assert rows == [{"key": ("A",), "label": "A", "row_count": 2}]
        assert len(executed_sql) == 1
        assert "COUNT(*) OVER ()" in executed_sql[0]
    finally:
        cleanup_tabular_load_result(result)


def test_sqlite_grouping_filter_expression_applies_to_preview_count_and_row_ids(
    tmp_path,
) -> None:
    input_file = tmp_path / "sqlite_expression_filters.csv"
    pd.DataFrame(
        {
            "Line": ["L1", "L1", "L2", "L1", "L2", "L1"],
            "Station": ["A", "B", "A", "A", "B", "B"],
            "Part": ["body-pre", "cap", "body-side", "body-front", "cap", "body-back"],
            "TimeStamp": [
                "2026-04-30",
                "2026-05-02",
                "2026-05-03",
                "2026-05-04",
                "2026-05-05",
                "2026-05-06",
            ],
            "Length mm": [10.0, 10.1, 10.2, 10.3, 10.4, 10.5],
        }
    ).to_csv(input_file, index=False)

    result = load_tabular_analytics_file(input_file, force_sqlite=True)
    try:
        aliases = {"Part": "part", "TimeStamp": "timestamp", "Length": "length_mm"}
        expression = "(Part=body* AND TimeStamp>=2026-05-01) OR (Part=cap AND Length<10.2)"

        rows, total = result.sqlite_store.preview_group_rows(
            ("station",),
            grouping_filter_expression=expression,
            grouping_filter_aliases=aliases,
            limit=20,
        )

        assert total == 2
        assert rows == [
            {"key": ("A",), "label": "A", "row_count": 2},
            {"key": ("B",), "label": "B", "row_count": 2},
        ]
        assert result.sqlite_store.count_rows(
            grouping_filter_expression=expression,
            grouping_filter_aliases=aliases,
        ) == 4
        assert result.sqlite_store.row_ids(
            grouping_filter_expression=expression,
            grouping_filter_aliases=aliases,
        ) == [2, 3, 4, 6]
        assert result.sqlite_store.row_ids(
            grouping_filter_expression="TimeStamp >= 'May 3 2026'",
            grouping_filter_aliases=aliases,
        ) == [3, 4, 5, 6]
        for literal in (
            "2026/05/03",
            "2026.05.03",
            "03-May-2026",
            "2026-05-03 1:45 PM",
            "05/03/26",
        ):
            assert result.sqlite_store.row_ids(
                grouping_filter_expression=f"TimeStamp = '{literal}'",
                grouping_filter_aliases=aliases,
            ) == [3]
        value_rows, value_total = result.sqlite_store.preview_value_rows(
            "station",
            grouping_filter_expression=expression,
            grouping_filter_aliases=aliases,
            limit=20,
        )
        assert value_total == 2
        assert value_rows == [
            {"key": ("A",), "label": "A", "row_count": 2},
            {"key": ("B",), "label": "B", "row_count": 2},
        ]
        parsed = parse_filter_expression(
            "(part=body* AND timestamp>=2026-05-01) OR (part=cap AND length_mm<10.2)",
            result.sqlite_store.columns,
        )
        assert result.sqlite_store.row_ids(grouping_filter=parsed) == [2, 3, 4, 6]
        assert result.sqlite_store.row_ids_for_group_keys(
            ("station",),
            {("A",)},
            grouping_filter_expression=expression,
            grouping_filter_aliases=aliases,
        ) == [3, 4]
        assert result.sqlite_store.count_rows_for_group_keys(
            ("station",),
            {("A",)},
            grouping_filter_expression=expression,
            grouping_filter_aliases=aliases,
        ) == 2
    finally:
        cleanup_tabular_load_result(result)


def test_sqlite_grouping_filter_expression_supports_membership_lists(tmp_path) -> None:
    input_file = tmp_path / "sqlite_membership_filters.csv"
    pd.DataFrame(
        {
            "Station": ["A", "B", "A", "B", "A", "B"],
            "Part": ["body-pre", "cap", "nut", "body-side", "gear shaft", None],
            "TimeStamp": [
                "2026-05-01",
                "2026-05-02",
                "2026-05-03",
                "2026-05-04",
                "2026-05-05",
                "",
            ],
            "Length mm": [10.0, 10.1, 10.2, 10.3, 10.4, 10.5],
        }
    ).to_csv(input_file, index=False)

    result = load_tabular_analytics_file(input_file, force_sqlite=True)
    try:
        aliases = {"Part": "part", "Length": "length_mm", "Time": "timestamp"}
        expression = 'Part IN (body*, "gear shaft") AND Length IN (10, 10.3, 10.4)'
        parsed = parse_filter_expression(
            'part IN (body*, "gear shaft") AND length_mm IN (10, 10.3, 10.4)',
            result.sqlite_store.columns,
        )
        expected_ids = result.dataframe.loc[parsed.mask(result.dataframe), "source_row_number"].tolist()

        assert expected_ids == [1, 4, 5]
        assert result.sqlite_store.row_ids(
            grouping_filter_expression=expression,
            grouping_filter_aliases=aliases,
        ) == expected_ids
        assert result.sqlite_store.count_rows(
            grouping_filter_expression=expression,
            grouping_filter_aliases=aliases,
        ) == 3
        rows, total = result.sqlite_store.preview_group_rows(
            ("station",),
            grouping_filter_expression=expression,
            grouping_filter_aliases=aliases,
            limit=20,
        )
        assert total == 2
        assert rows == [
            {"key": ("A",), "label": "A", "row_count": 2},
            {"key": ("B",), "label": "B", "row_count": 1},
        ]
        assert result.sqlite_store.row_ids_for_group_keys(
            ("station",),
            {("A",)},
            grouping_filter_expression=expression,
            grouping_filter_aliases=aliases,
        ) == [1, 5]

        assert result.sqlite_store.row_ids(
            grouping_filter_expression="Part NOT IN (body*, cap)",
            grouping_filter_aliases=aliases,
        ) == [3, 5, 6]
        assert result.sqlite_store.row_ids(
            grouping_filter_expression="Time IN (2026-05-02, 2026-05-05)",
            grouping_filter_aliases=aliases,
        ) == [2, 5]
        assert result.sqlite_store.row_ids(
            grouping_filter_expression="Time IN (03-May-26)",
            grouping_filter_aliases=aliases,
        ) == [3]
    finally:
        cleanup_tabular_load_result(result)


def test_sqlite_grouping_filter_expression_does_not_warn_for_mixed_date_values() -> None:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        scalar_filter = compile_tabular_sqlite_grouping_filter(
            ("timestamp",),
            grouping_filter_expression="timestamp >= 13.05.2026",
        )
        membership_filter = compile_tabular_sqlite_grouping_filter(
            ("timestamp",),
            grouping_filter_expression="timestamp IN (13.05.2026, 15.05.2026)",
        )

    assert not any("Could not infer format" in str(warning.message) for warning in caught)
    assert scalar_filter.params == ("2026-05-13",)
    assert membership_filter.params == ("2026-05-13", "2026-05-15")


def test_sqlite_membership_filter_escapes_wildcard_like_metacharacters(tmp_path) -> None:
    input_file = tmp_path / "sqlite_membership_escape.csv"
    pd.DataFrame(
        {
            "Station": ["A_%", "Axx_%", "Axx12", "A%2", "Alpha"],
            "Length mm": [10.0, 10.1, 10.2, 10.3, 10.4],
        }
    ).to_csv(input_file, index=False)

    result = load_tabular_analytics_file(input_file, force_sqlite=True)
    try:
        parsed = parse_filter_expression("station IN (A*_%, A%2)", result.sqlite_store.columns)
        expected_ids = result.dataframe.loc[parsed.mask(result.dataframe), "source_row_number"].tolist()

        assert expected_ids == [1, 2, 4]
        assert result.sqlite_store.row_ids(grouping_filter=parsed) == expected_ids
        rows, total = result.sqlite_store.preview_group_rows(
            ("station",),
            grouping_filter_expression="station IN (A*_%, A%2)",
            limit=20,
        )
        assert total == 3
        assert rows == [
            {"key": ("A%2",), "label": "A%2", "row_count": 1},
            {"key": ("A_%",), "label": "A_%", "row_count": 1},
            {"key": ("Axx_%",), "label": "Axx_%", "row_count": 1},
        ]
    finally:
        cleanup_tabular_load_result(result)


def test_sqlite_membership_filter_chunks_large_value_lists(tmp_path) -> None:
    input_file = tmp_path / "sqlite_membership_large_list.csv"
    pd.DataFrame(
        {
            "Code": ["P-000", "P-904", "P-999"],
            "Length mm": [10.0, 10.1, 10.2],
        }
    ).to_csv(input_file, index=False)
    expression = "Code IN (" + ", ".join(f"P-{index:03d}" for index in range(905)) + ")"

    result = load_tabular_analytics_file(input_file, force_sqlite=True)
    try:
        assert result.sqlite_store.row_ids(grouping_filter_expression=expression) == [1, 2]
        assert result.sqlite_store.count_rows(grouping_filter_expression=expression) == 2
    finally:
        cleanup_tabular_load_result(result)


def test_sqlite_shared_filter_specs_match_pandas_and_escape_like_wildcards(tmp_path) -> None:
    input_file = tmp_path / "sqlite_shared_specs.csv"
    pd.DataFrame(
        {
            "Station": ["A_%", "A_1", "A%2", "Alpha", "Beta"],
            "Length mm": [10.0, 10.1, 10.2, 10.3, 10.4],
        }
    ).to_csv(input_file, index=False)

    result = load_tabular_analytics_file(input_file, force_sqlite=True)
    try:
        specs = (
            TextFilterSpec("station", "contains", "A_%"),
            NumberFilterSpec("length_mm", "gte", 10),
        )
        expected_ids = apply_filter_specs(
            result.dataframe,
            specs,
            match_mode="and",
        )["source_row_number"].astype(int).tolist()
        compiled = compile_tabular_sqlite_grouping_filter(result.sqlite_store.columns, specs)

        rows, total = result.sqlite_store.preview_group_rows(
            ("station",),
            grouping_filter=compiled,
            limit=20,
        )

        assert expected_ids == [1]
        assert result.sqlite_store.row_ids(grouping_filter=specs) == expected_ids
        assert result.sqlite_store.count_rows(grouping_filter=compiled) == len(expected_ids)
        assert total == 1
        assert rows == [{"key": ("A_%",), "label": "A_%", "row_count": 1}]
    finally:
        cleanup_tabular_load_result(result)


@pytest.mark.parametrize(
    ("grouping_filter", "expected_params", "expected_ids"),
    [
        (TextFilterSpec("label", "equals", "sAMPLE"), ("sample",), [1, 2]),
        (TextFilterSpec("label", "equals", "Sample", case_sensitive=True), ("Sample",), [1]),
        (TextFilterSpec("label", "not_equals", "sAMPLE"), ("sample",), [3, 4, 5, 6, 7]),
        (TextFilterSpec("label", "contains", r"\_%"), (r"%\\\_\%%",), [5]),
        (MembershipFilterSpec("label", ("other", "Sample*_%")), ("other", r"sample%\_\%"), [3, 5, 6]),
        (
            MembershipFilterSpec("label", ("other", "Sample*_%"), negate=True),
            ("other", r"sample%\_\%"), [1, 2, 4, 7],
        ),
        ('label = "sAMPLE" OR label IN ("Other")', ("sample", "other"), [1, 2, 6]),
    ],
)
def test_public_sqlite_grouping_filter_runs_on_plain_connection(grouping_filter, expected_params, expected_ids):
    labels = ["Sample", "sample", "Sample_%", "Samplexx", r"Sample\_%", "Other", None]
    compiled = compile_tabular_sqlite_grouping_filter(("label",), grouping_filter)
    assert compiled.params == expected_params
    assert compiled.columns == ("label",)

    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE probe (label TEXT)")
        conn.executemany("INSERT INTO probe VALUES (?)", [(label,) for label in labels])
        rows = conn.execute(
            f"SELECT rowid FROM probe WHERE {compiled.clause} ORDER BY rowid", compiled.params,
        ).fetchall()
    assert [row_id for (row_id,) in rows] == expected_ids


def test_tabular_unicode_text_filters_select_same_rows_in_both_backends(tmp_path) -> None:
    labels = ["Straße", "STRASSE", "strasse", "xStraße_%", "Straße_%", "_%Straße",
              "ŁÓDŹ", "LODZ", None]
    input_file = tmp_path / "unicode_filters.csv"
    pd.DataFrame({"Label": labels, "Metric": range(len(labels))}).to_csv(input_file, index=False)
    memory = TabularAnalyticsLoadResult(
        dataframe=pd.DataFrame({"label": labels, "source_row_number": range(1, len(labels) + 1)}),
        metric_candidates=(),
        column_mapping={"Label": "label"},
    )
    cached = load_tabular_analytics_file(input_file, force_sqlite=True)
    try:
        assert memory.storage_mode == "dataframe" and memory.sqlite_store is None
        assert cached.storage_mode == "sqlite" and cached.sqlite_store is not None
        for expression, expected in (
            ('Label = "strasse"', [1, 2, 3]),
            ('Label != "strasse"', [4, 5, 6, 7, 8, 9]),
            ('Label = "łódź"', [7]),
            ('Label = "strasse*"', [1, 2, 3, 5]),
            ('Label IN ("strasse", "łódź")', [1, 2, 3, 7]),
            ('Label NOT IN ("strasse*", "łódź")', [4, 6, 8, 9]),
            ('Label = "strasse" OR Label IN ("łódź")', [1, 2, 3, 7]),
        ):
            for loaded in (memory, cached):
                result = materialize_tabular_dataframe(
                    loaded, row_filter_expression=expression, required_columns=("source_row_number",),
                )
                assert result.dataframe["source_row_number"].tolist() == expected, (
                    loaded.storage_mode, expression
                )

        for spec, expected in (
            (TextFilterSpec("label", "contains", "strasse_%"), [4, 5]),
            (TextFilterSpec("label", "not_contains", "strasse_%"), [1, 2, 3, 6, 7, 8, 9]),
            (TextFilterSpec("label", "starts_with", "strasse"), [1, 2, 3, 5]),
            (TextFilterSpec("label", "ends_with", "strasse"), [1, 2, 3, 6]),
            (TextFilterSpec("label", "equals", "Straße", case_sensitive=True), [1]),
            (TextFilterSpec("label", "is_blank"), [9]),
            (MembershipFilterSpec("label", ("strasse", "łódź")), [1, 2, 3, 7]),
        ):
            assert memory.dataframe.loc[spec.mask(memory.dataframe), "source_row_number"].tolist() == expected
            assert cached.sqlite_store.row_ids(grouping_filter=(spec,)) == expected, spec

        expression = 'Label = "strasse" OR Label IN ("łódź")'
        assert cached.sqlite_store.row_ids(grouping_filter=expression) == [1, 2, 3, 7]
        compiled = compile_tabular_sqlite_grouping_filter(
            cached.sqlite_store.columns, expression, unicode_casefold=True,
        )
        assert cached.sqlite_store.row_ids(grouping_filter=compiled) == [1, 2, 3, 7]

        scope = {"grouping_filter_expression": 'Label = "strasse"', "columns": ("source_row_number",)}
        assert sorted(cached.sqlite_store.read_query_result(**scope).column("source_row_number")) == [1, 2, 3]
        batches = cached.sqlite_store.iter_row_batches(batch_size=2, **scope)
        assert sorted(row_id for batch in batches for (row_id,) in batch.rows) == [1, 2, 3]
    finally:
        cleanup_tabular_load_result(cached)


def test_sqlite_grouping_filter_rejects_unknown_columns_before_execution(tmp_path) -> None:
    input_file = tmp_path / "sqlite_unknown_filter_column.csv"
    pd.DataFrame({"Station": ["A", "B"], "Length mm": [10.0, 10.1]}).to_csv(
        input_file,
        index=False,
    )

    result = load_tabular_analytics_file(input_file, force_sqlite=True)
    try:
        with pytest.raises(KeyError, match="not allowed"):
            result.sqlite_store.count_rows(
                grouping_filter=(TextFilterSpec("missing_column", "contains", "A"),),
            )
        with pytest.raises(KeyError, match="not allowed"):
            result.sqlite_store.row_ids(
                grouping_filter_expression="Bad Alias = A",
                grouping_filter_aliases={"Bad Alias": "missing_column"},
            )
        with pytest.raises(ValueError, match="bound parameters"):
            result.sqlite_store.count_rows(
                grouping_filter=TabularSqliteFilterExpression(
                    clause='"station" = ?',
                    columns=("station",),
                ),
            )
    finally:
        cleanup_tabular_load_result(result)


def test_sqlite_tabular_date_filter_matches_pandas_for_non_iso_dates(tmp_path) -> None:
    input_file = tmp_path / "non_iso_dates.csv"
    pd.DataFrame(
        {
            "Time Stamp": ["05/10/2026", "05/11/2026", "05/12/2026"],
            "Station": ["A", "B", "A"],
            "Length mm": [10.0, 10.1, 10.2],
        }
    ).to_csv(input_file, index=False)

    result = load_tabular_analytics_file(input_file, force_sqlite=True)
    try:
        filtered = materialize_tabular_dataframe(
            result,
            column_filters=(
                TabularColumnFilter(
                    "time_stamp",
                    date_mode="between",
                    date_from="2026-05-11",
                    date_to="2026-05-12",
                ),
            ),
        )

        assert filtered.output_row_count == 2
        assert filtered.dataframe["time_stamp"].tolist() == ["05/11/2026", "05/12/2026"]
        assert not any(str(column).startswith("__date_filter_") for column in filtered.dataframe.columns)
        assert result.sqlite_store.date_bounds("time_stamp") == (
            pd.Timestamp("2026-05-10").date(),
            pd.Timestamp("2026-05-12").date(),
        )
    finally:
        cleanup_tabular_load_result(result)


def test_load_tabular_analytics_file_detects_excel_metrics(tmp_path) -> None:
    input_file = tmp_path / "table.xlsx"
    _sample_table().to_excel(input_file, index=False, sheet_name="Measurements")

    result = load_tabular_analytics_file(input_file, sheet_name="Measurements")
    metric_names = {candidate.field_name for candidate in result.metric_candidates}

    assert {"length_mm", "width_mm"}.issubset(metric_names)
    assert result.sheet_name == "Measurements"
    assert result.dataframe["process_datetime"].notna().all()


def test_xlsx_duplicate_headers_preserve_each_position_and_sanitized_collision(tmp_path) -> None:
    from openpyxl import Workbook

    input_file = tmp_path / "duplicate_headers.xlsx"
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "Measurements"
    worksheet.append(["Metric", "Metric", "Metric_2"])
    worksheet.append([1, 2, 3])
    worksheet.append([4, 5, 6])
    workbook.save(input_file)

    result = load_tabular_analytics_file(input_file, sheet_name="Measurements")
    try:
        assert result.sqlite_store.source_columns == ("metric", "metric_2", "metric_2_2")
        assert result.column_mapping == {"Metric": "metric", "Metric_2": "metric_2_2"}
        assert materialize_tabular_dataframe(
            result,
            required_columns=("metric", "metric_2", "metric_2_2"),
        ).dataframe.to_dict("records") == [
            {"metric": 1.0, "metric_2": 2.0, "metric_2_2": 3.0},
            {"metric": 4.0, "metric_2": 5.0, "metric_2_2": 6.0},
        ]
    finally:
        cleanup_tabular_load_result(result)


def test_load_genuine_xls_converts_typed_date_cells_with_workbook_epoch(tmp_path) -> None:
    input_file = tmp_path / "typed_date.xls"
    workbook_bytes = base64.b64decode(_GENUINE_XLS_DATE_WORKBOOK).replace(b"When", b"Date", 1)
    input_file.write_bytes(workbook_bytes)

    result = load_tabular_analytics_file(
        input_file,
        sheet_name="Data",
        min_numeric_count=1,
    )
    try:
        assert result.timestamp_column == "date"
        assert result.row_table is not None
        assert result.row_table["date"].tolist() == ["2024-01-01 13:45:00"]
        assert result.row_table["process_datetime"].tolist() == [
            pd.Timestamp("2024-01-01 13:45:00").to_pydatetime()
        ]
        assert result.row_table["metric"].tolist() == [5.0]
        filtered = materialize_tabular_rows(
            result,
            column_filters=(
                TabularColumnFilter(
                    "date",
                    date_operator="=",
                    date_value="2024-01-01",
                ),
            ),
        )
        assert filtered.dataframe["source_row_number"].tolist() == [1]
        assert materialize_tabular_rows(
            result,
            column_filters=(
                TabularColumnFilter(
                    "date",
                    date_operator="=",
                    date_value="2024-01-02",
                ),
            ),
        ).dataframe.empty
    finally:
        cleanup_tabular_load_result(result)


def test_xlrd_date_display_passes_workbook_datemode_to_converter() -> None:
    calls: list[tuple[float, int]] = []

    class FakeXlrd:
        XL_CELL_DATE = 3

        @staticmethod
        def xldate_as_datetime(value, datemode):
            calls.append((value, datemode))
            return datetime(2026, 7, 17, 8, 30)

    class FakeSheet:
        name = "Measurements"

        @staticmethod
        def cell(_row, _column):
            return type("Cell", (), {"ctype": 3, "value": 123.5})()

    value = canonical_tabular_service._display_xlrd_cell(
        FakeXlrd,
        type("Workbook", (), {"datemode": 1})(),
        FakeSheet(),
        path=Path("epoch.xls"),
        row_index=2,
        column_index=4,
    )

    assert calls == [(123.5, 1)]
    assert value == "2026-07-17 08:30:00"


def test_tabular_reference_inference_does_not_treat_width_as_id(tmp_path) -> None:
    input_file = tmp_path / "width_only.xlsx"
    pd.DataFrame({"Width mm": [5.0, 5.2]}).to_excel(
        input_file,
        index=False,
        sheet_name="Measurements",
    )

    result = load_tabular_analytics_file(input_file, sheet_name="Measurements")

    assert result.reference_column is None
    assert {candidate.field_name for candidate in result.metric_candidates} == {"width_mm"}


def test_tabular_grouping_dataframe_builds_source_row_identity_rows(tmp_path) -> None:
    input_file = tmp_path / "table.csv"
    _sample_table().to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file)

    grouping_frame = build_tabular_grouping_dataframe(loaded.dataframe)

    assert grouping_frame["REPORT_ID"].tolist() == [1, 2, 3, 4, 5, 6]
    assert set(grouping_frame["REFERENCE"]) == {"R1", "R2", "R3"}
    assert grouping_frame["SAMPLE_NUMBER"].tolist() == ["1", "2", "3", "4", "5", "6"]
    assert grouping_frame["FILENAME"].str.contains("table.csv").all()


def test_tabular_grouping_dataframe_uses_user_selector_columns_independent_of_reference(
    tmp_path,
) -> None:
    input_file = tmp_path / "tracecodes.csv"
    pd.DataFrame(
        {
            "Batch": ["B1", "B1", "B2"],
            "TraceCode": ["TC-001", "TC-002", "TC-003"],
            "Cavity": ["C1", "C2", "C1"],
            "Length mm": [10.0, 10.1, 10.2],
        }
    ).to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file, reference_column="Batch")

    grouping_frame = build_tabular_grouping_dataframe(
        loaded.dataframe,
        selector_columns=("tracecode", "cavity"),
    )

    assert loaded.reference_column == "batch"
    assert grouping_frame["REFERENCE"].tolist() == [
        "TC-001 | C1",
        "TC-002 | C2",
        "TC-003 | C1",
    ]
    assert grouping_frame["PART_NAME"].tolist() == grouping_frame["REFERENCE"].tolist()


def test_apply_tabular_row_filter_uses_selected_column_keys(tmp_path) -> None:
    input_file = tmp_path / "tracecodes.csv"
    pd.DataFrame(
        {
            "Reference": ["R1", "R2", "R3"],
            "TraceCode": ["TC-001", "TC-002", "TC-003"],
            "Length mm": [10.0, 10.2, 10.4],
        }
    ).to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file)

    filtered = apply_tabular_row_filter(
        loaded.dataframe,
        filter_columns=("tracecode",),
        selected_filter_keys=(("TC-001",), ("TC-003",)),
    )

    assert filtered.applied is True
    assert filtered.input_row_count == 3
    assert filtered.output_row_count == 2
    assert filtered.dataframe["tracecode"].tolist() == ["TC-001", "TC-003"]
    assert [diagnostic.code for diagnostic in filtered.diagnostics] == ["tabular_filters_applied"]


def test_apply_tabular_row_filter_combines_column_scoped_filters_and_date_bounds(tmp_path) -> None:
    input_file = tmp_path / "column_filters.csv"
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=5, freq="D"),
            "Line": ["L1", "L1", "L2", "L1", "L2"],
            "Station": ["A", "B", "A", "A", "B"],
            "Length mm": [10.0, 10.1, 10.2, 10.3, 10.4],
        }
    ).to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file)

    filtered = apply_tabular_row_filter(
        loaded.dataframe,
        column_filters=(
            TabularColumnFilter("line", selected_values=("L1",)),
            TabularColumnFilter("station", selected_values=("A",)),
            TabularColumnFilter(
                "time_stamp",
                date_mode="between",
                date_from="2026-05-11",
                date_to="2026-05-13",
            ),
        ),
    )

    assert filtered.applied is True
    assert filtered.output_row_count == 1
    assert filtered.dataframe["line"].tolist() == ["L1"]
    assert filtered.dataframe["station"].tolist() == ["A"]
    assert pd.to_datetime(filtered.dataframe["time_stamp"]).dt.strftime("%Y-%m-%d").tolist() == [
        "2026-05-13"
    ]
    assert filtered.diagnostics[0].context["column_filters"][2]["date_mode"] == "between"


def test_apply_tabular_row_filter_supports_numeric_comparisons_and_ignores_non_numeric_values(
    tmp_path,
) -> None:
    input_file = tmp_path / "numeric_filters.csv"
    pd.DataFrame(
        {
            "Value": [1, "1", "2", "x", None],
            "Value2": [0, 2, 2, "x", 2],
            "TraceCode": ["TC-001", "TC-002", "TC-003", "TC-004", "TC-005"],
        }
    ).to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file)

    filtered = apply_tabular_row_filter(
        loaded.dataframe,
        column_filters=(
            TabularColumnFilter("value", numeric_operator="=", numeric_value="1"),
            TabularColumnFilter("value2", numeric_operator=">", numeric_value="1"),
        ),
    )

    assert filtered.applied is True
    assert filtered.output_row_count == 1
    assert filtered.dataframe["source_row_number"].tolist() == [2]
    assert filtered.diagnostics[0].context["column_filters"][0]["numeric_operator"] == "="
    assert filtered.diagnostics[0].context["column_filters"][1]["numeric_operator"] == ">"


def test_apply_tabular_row_filter_supports_magic_expression_integer_and_range_shorthand(
    tmp_path,
) -> None:
    input_file = tmp_path / "expression_filters.csv"
    pd.DataFrame(
        {
            "Param1": [3999, 4000, 4000.0, 4500, 5000, 5001, "text"],
            "TraceCode": ["TC-001", "TC-002", "TC-003", "TC-004", "TC-005", "TC-006", "TC-007"],
        }
    ).to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file)

    integer_result = apply_tabular_row_filter(
        loaded.dataframe,
        row_filter_expression="Param1 > 4000",
    )
    decimal_result = apply_tabular_row_filter(
        loaded.dataframe,
        row_filter_expression="Param1 > 4000.0",
    )
    range_result = apply_tabular_row_filter(
        loaded.dataframe,
        row_filter_expression="Param1 > 4000 and < 5000",
    )
    lower_field_contradiction = apply_tabular_row_filter(
        loaded.dataframe,
        row_filter_expression="param1 > 200 and < 150.2",
    )
    mixed_case_operators = apply_tabular_row_filter(
        loaded.dataframe,
        row_filter_expression="tracecode in (tc-004, TC-006) oR PARAM1 < 4000",
    )

    assert integer_result.dataframe["tracecode"].tolist() == decimal_result.dataframe["tracecode"].tolist()
    assert integer_result.dataframe["tracecode"].tolist() == ["TC-004", "TC-005", "TC-006"]
    assert range_result.dataframe["tracecode"].tolist() == ["TC-004"]
    assert lower_field_contradiction.dataframe["tracecode"].tolist() == []
    assert mixed_case_operators.dataframe["tracecode"].tolist() == ["TC-001", "TC-004", "TC-006"]
    assert range_result.diagnostics[0].context["row_filter_expression"] == "Param1 > 4000 and < 5000"


def test_sqlite_tabular_numeric_filters_match_expected_rows(tmp_path) -> None:
    input_file = tmp_path / "numeric_filters_sqlite.csv"
    pd.DataFrame(
        {
            "Value": [1, "1", "2", "x", None],
            "Value2": [0, 2, 2, "x", 2],
            "TraceCode": ["TC-001", "TC-002", "TC-003", "TC-004", "TC-005"],
        }
    ).to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file, force_sqlite=True)
    try:
        equals_and_gt = materialize_tabular_dataframe(
            loaded,
            column_filters=(
                TabularColumnFilter("value", numeric_operator="=", numeric_value="1"),
                TabularColumnFilter("value2", numeric_operator=">", numeric_value="1"),
            ),
        )
        gt_only = materialize_tabular_dataframe(
            loaded,
            column_filters=(TabularColumnFilter("value2", numeric_operator=">", numeric_value="1"),),
        )

        assert equals_and_gt.output_row_count == 1
        assert equals_and_gt.dataframe["source_row_number"].tolist() == [2]
        assert gt_only.output_row_count == 3
        assert gt_only.dataframe["source_row_number"].tolist() == [2, 3, 5]
        assert count_tabular_materialized_rows(
            loaded,
            column_filters=(TabularColumnFilter("value2", numeric_operator=">", numeric_value="1"),),
        ) == 3
    finally:
        cleanup_tabular_load_result(loaded)


def test_sqlite_tabular_row_filter_expression_matches_integer_decimal_and_shorthand(
    tmp_path,
) -> None:
    input_file = tmp_path / "numeric_expression_sqlite.csv"
    pd.DataFrame(
        {
            "Param1": [3999, 4000, 4000.0, 4500, 5000, 5001, "text"],
            "TraceCode": ["TC-001", "TC-002", "TC-003", "TC-004", "TC-005", "TC-006", "TC-007"],
        }
    ).to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file, force_sqlite=True)
    try:
        integer_result = materialize_tabular_dataframe(
            loaded,
            row_filter_expression="Param1 > 4000",
        )
        decimal_result = materialize_tabular_dataframe(
            loaded,
            row_filter_expression="Param1 > 4000.0",
        )
        range_result = materialize_tabular_dataframe(
            loaded,
            row_filter_expression="Param1 > 4000 and < 5000",
        )
        lower_field_contradiction = materialize_tabular_dataframe(
            loaded,
            row_filter_expression="param1 > 200 and < 150.2",
        )
        mixed_case_operators = materialize_tabular_dataframe(
            loaded,
            row_filter_expression="tracecode in (tc-004, TC-006) oR PARAM1 < 4000",
        )

        assert integer_result.dataframe["tracecode"].tolist() == decimal_result.dataframe["tracecode"].tolist()
        assert integer_result.dataframe["tracecode"].tolist() == ["TC-004", "TC-005", "TC-006"]
        assert range_result.dataframe["tracecode"].tolist() == ["TC-004"]
        assert lower_field_contradiction.dataframe["tracecode"].tolist() == []
        assert mixed_case_operators.dataframe["tracecode"].tolist() == ["TC-001", "TC-004", "TC-006"]
        assert count_tabular_materialized_rows(
            loaded,
            row_filter_expression="Param1 > 4000 and < 5000",
        ) == 1
        assert count_tabular_materialized_rows(
            loaded,
            row_filter_expression="param1 > 200 and < 150.2",
        ) == 0
        assert range_result.diagnostics[0].context["row_filter_expression"] == "Param1 > 4000 and < 5000"
    finally:
        cleanup_tabular_load_result(loaded)


def test_tabular_not_equal_filters_exclude_invalid_values_in_pandas_and_sqlite(tmp_path) -> None:
    input_file = tmp_path / "not_equal_filter_parity.csv"
    pd.DataFrame(
        {
            "Event Date": ["2026-01-01", "bad-date", "", "2026-01-02"],
            "Value": ["1", "x", "", "2"],
            "TraceCode": ["TC-001", "TC-002", "TC-003", "TC-004"],
        }
    ).to_csv(input_file, index=False)
    pandas_loaded = load_tabular_analytics_file(input_file)
    sqlite_loaded = load_tabular_analytics_file(input_file, force_sqlite=True)
    try:
        for loaded in (pandas_loaded, sqlite_loaded):
            numeric_result = materialize_tabular_dataframe(
                loaded,
                column_filters=(TabularColumnFilter("value", numeric_operator="!=", numeric_value="1"),),
                required_columns=("source_row_number",),
            )
            date_result = materialize_tabular_dataframe(
                loaded,
                column_filters=(
                    TabularColumnFilter(
                        "event_date",
                        date_operator="!=",
                        date_value="2026-01-01",
                    ),
                ),
                required_columns=("source_row_number",),
            )

            assert numeric_result.dataframe["source_row_number"].tolist() == [4]
            assert date_result.dataframe["source_row_number"].tolist() == [4]
    finally:
        cleanup_tabular_load_result(pandas_loaded)
        cleanup_tabular_load_result(sqlite_loaded)


def test_sqlite_materialization_projects_columns_and_count_uses_pushdown(
    tmp_path,
    monkeypatch,
) -> None:
    input_file = tmp_path / "wide_sqlite_projection.csv"
    row_count = 20000
    dataframe = pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=row_count, freq="min"),
            "Line": [f"L{index % 6}" for index in range(row_count)],
            "Station": [f"S{index % 4}" for index in range(row_count)],
            "Length mm": [10.0 + (index % 10) * 0.01 for index in range(row_count)],
            "Width mm": [5.0 + (index % 8) * 0.01 for index in range(row_count)],
            "Meta A": [f"A{index % 100}" for index in range(row_count)],
            "Meta B": [f"B{index % 80}" for index in range(row_count)],
            "Meta C": [f"C{index % 60}" for index in range(row_count)],
            "Meta D": [f"D{index % 40}" for index in range(row_count)],
        }
    )
    dataframe.to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file, force_sqlite=True)
    assert loaded.sqlite_store is not None

    requested_columns: list[tuple[str, ...] | None] = []
    store_type = type(loaded.sqlite_store)
    original_read_dataframe = store_type.read_dataframe

    def capture_read_dataframe(self, *args, **kwargs):
        columns = kwargs.get("columns")
        requested_columns.append(tuple(columns) if columns is not None else None)
        return original_read_dataframe(self, *args, **kwargs)

    monkeypatch.setattr(store_type, "read_dataframe", capture_read_dataframe)
    try:
        filtered = materialize_tabular_dataframe(
            loaded,
            column_filters=(TabularColumnFilter("line", selected_values=("L1", "L2")),),
            required_columns=("source_row_number", "line", "length_mm"),
        )

        assert filtered.applied is True
        assert filtered.input_row_count == row_count
        assert filtered.output_row_count > 0
        assert filtered.dataframe.columns.tolist() == ["source_row_number", "line", "length_mm"]
        assert requested_columns == [("source_row_number", "line", "length_mm")]

        monkeypatch.setattr(
            store_type,
            "read_dataframe",
            lambda self, *args, **kwargs: (_ for _ in ()).throw(
                AssertionError("count should use sqlite count pushdown, not read_dataframe")
            ),
        )
        assert count_tabular_materialized_rows(
            loaded,
            column_filters=(TabularColumnFilter("line", selected_values=("L1", "L2")),),
        ) == filtered.output_row_count
    finally:
        cleanup_tabular_load_result(loaded)


def test_sqlite_metric_detection_preserves_chunked_numeric_candidates(
    tmp_path,
    monkeypatch,
) -> None:
    input_file = tmp_path / "chunked_metrics.csv"
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=5, freq="h"),
            "Reference ID": ["R1", "R1", "R2", "R2", "R3"],
            "Line": ["L1", "L1", "L2", "L2", "L3"],
            "Length mm": [10.0, 10.1, 10.2, 10.3, 10.4],
            "Width mm": ["5.0", "5.1", "5.2", "bad", "5.4"],
            "Comment": ["ok", "ok", "review", "ok", "hold"],
        }
    ).to_csv(input_file, index=False)
    monkeypatch.setattr("metroliza.tabular.tabular_analytics_service.TABULAR_SQLITE_CHUNK_ROWS", 2)

    loaded = load_tabular_analytics_file(input_file, force_sqlite=True)
    try:
        by_name = {candidate.field_name: candidate for candidate in loaded.metric_candidates}

        assert {"length_mm", "width_mm"}.issubset(by_name)
        assert "line" not in by_name
        assert "time_stamp" not in by_name
        assert "reference_id" not in by_name
        assert by_name["width_mm"].numeric_count == 4
        assert by_name["width_mm"].warning_flags == ("contains_non_numeric_values",)
    finally:
        cleanup_tabular_load_result(loaded)


def test_sqlite_metric_detection_preserves_counts_warnings_and_samples(
    tmp_path,
    monkeypatch,
) -> None:
    input_file = tmp_path / "metric_contracts.csv"
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=8, freq="h"),
            "Reference ID": [f"R{index}" for index in range(8)],
            "Pure mm": [1.0, 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7],
            "Mixed mm": ["1", "2", "bad", "3", "4", "", None, " "],
            "Blank mm": ["1", " ", "", "2", None, "   ", "3", "4"],
            "Sample mm": [10, 11, 12, 13, 14, 15, 16, 17],
        }
    ).to_csv(input_file, index=False)
    monkeypatch.setattr("metroliza.tabular.tabular_analytics_service.TABULAR_SQLITE_CHUNK_ROWS", 3)

    loaded = load_tabular_analytics_file(input_file, force_sqlite=True)
    try:
        by_name = {candidate.field_name: candidate for candidate in loaded.metric_candidates}

        assert {"pure_mm", "mixed_mm", "blank_mm", "sample_mm"}.issubset(by_name)
        assert by_name["pure_mm"].non_null_count == 8
        assert by_name["pure_mm"].numeric_count == 8
        assert by_name["mixed_mm"].non_null_count == 5
        assert by_name["mixed_mm"].numeric_count == 4
        assert by_name["mixed_mm"].numeric_ratio == 0.8
        assert by_name["mixed_mm"].warning_flags == ("contains_non_numeric_values",)
        assert by_name["blank_mm"].non_null_count == 4
        assert by_name["blank_mm"].numeric_count == 4
        assert by_name["blank_mm"].warning_flags == ()
        assert len(by_name["sample_mm"].sample_values) == 5
    finally:
        cleanup_tabular_load_result(loaded)


def test_sqlite_group_search_counts_and_row_ids_stay_in_sql(tmp_path) -> None:
    input_file = tmp_path / "group_search_sqlite.csv"
    pd.DataFrame(
        {
            "Line": ["L1", "L1", "L2", "L2", "L1"],
            "Station": ["A", "B", "A", "A", "A"],
            "Length mm": [10.0, 10.1, 10.2, 10.3, 10.4],
        }
    ).to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file, force_sqlite=True)
    assert loaded.sqlite_store is not None
    store = loaded.sqlite_store

    try:
        assert store.count_rows_for_group_search(("line",), search_text="L1") == 3
        assert store.has_rows_for_group_search(("line",), search_text="L1")
        assert store.row_ids_for_group_search(("line",), search_text="L1") == [1, 2, 5]

        filtered_count = store.count_rows_for_group_search(
            ("line",),
            search_text="L1",
            column_filters=(TabularColumnFilter("station", selected_values=("A",)),),
        )
        filtered_row_ids = store.row_ids_for_group_search(
            ("line",),
            search_text="L1",
            column_filters=(TabularColumnFilter("station", selected_values=("A",)),),
        )

        assert filtered_count == 2
        assert filtered_row_ids == [1, 5]
        assert not store.has_rows_for_group_search(("line",), search_text="missing")
        assert store.count_rows_for_group_search(("line",), search_text="missing") == 0
    finally:
        cleanup_tabular_load_result(loaded)


def test_apply_tabular_grouping_keeps_unassigned_rows_in_population(tmp_path) -> None:
    input_file = tmp_path / "table.csv"
    _sample_table().to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file)
    grouping_frame = build_tabular_grouping_dataframe(loaded.dataframe)
    grouping_frame["GROUP"] = "POPULATION"
    grouping_frame.loc[grouping_frame["REPORT_ID"].isin([1, 2]), "GROUP"] = "Selected"

    grouped = apply_tabular_grouping(loaded.dataframe, grouping_frame)

    assert grouped.applied
    assert grouped.group_count == 2
    assert grouped.custom_group_count == 1
    assert grouped.dataframe[TABULAR_GROUP_COLUMN].tolist() == [
        "Selected",
        "Selected",
        "POPULATION",
        "POPULATION",
        "POPULATION",
        "POPULATION",
    ]
    assert [diagnostic.code for diagnostic in grouped.diagnostics] == ["tabular_grouping_applied"]
    context = grouped.diagnostics[0].context
    assert context["selected_row_count"] == 6
    assert context["custom_group_row_count"] == 2
    assert context["default_group_row_count"] == 4


def test_apply_tabular_grouping_omits_population_when_all_rows_are_assigned(tmp_path) -> None:
    input_file = tmp_path / "table.csv"
    _sample_table().to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file)
    grouping_frame = build_tabular_grouping_dataframe(loaded.dataframe)
    grouping_frame["GROUP"] = ["A", "A", "B", "B", "C", "C"]

    grouped = apply_tabular_grouping(loaded.dataframe, grouping_frame)

    assert set(grouped.dataframe[TABULAR_GROUP_COLUMN]) == {"A", "B", "C"}
    assert grouped.diagnostics[0].context["default_group_present"] is False
    assert grouped.diagnostics[0].message.startswith("Manual grouping applied: 3 custom group(s).")
    assert grouped.diagnostics[0].context["custom_group_row_count"] == 6
    assert grouped.diagnostics[0].context["default_group_row_count"] == 0

    empty = apply_tabular_grouping(loaded.dataframe.iloc[:0], grouping_frame)
    assert empty.group_count == 0
    assert empty.diagnostics[0].context["selected_row_count"] == 0
    assert empty.diagnostics[0].context["default_group_row_count"] == 0
    assert "no selected rows" in empty.diagnostics[0].message


def test_tabular_data_reuses_dashboard_and_aggregation_path(tmp_path) -> None:
    input_file = tmp_path / "table.csv"
    _sample_table().to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file)
    metrics = tuple(candidate.to_selection() for candidate in loaded.metric_candidates[:1])
    aggregation = ProductionAggregationState(
        time_bucket="day",
        aggregation_methods=("mean",),
        group_fields=("line",),
    )

    aggregated = aggregate_production_frame(loaded.dataframe, aggregation, metrics)
    manifest = build_production_dashboard_manifest(
        frame=loaded.dataframe,
        metric_selection=metrics,
        aggregation_state=aggregation,
        aggregation_result=aggregated,
        chart_selection=ProductionChartSelection(time_series=True, histogram=True, violin=True, box=True),
        diagnostics=loaded.diagnostics + aggregated.diagnostics,
    )

    assert aggregated.is_aggregated
    assert "line" in aggregated.dataframe.columns
    assert manifest["summary"]["chart_count"] == 5
    assert {chart["chart_type"] for chart in manifest["charts"]} == {
        "time_series",
        "time_series_raw_aggregate",
        "histogram",
        "violin",
        "box",
    }
    histogram = next(chart for chart in manifest["charts"] if chart["chart_type"] == "histogram")
    assert histogram["plotly_spec"]["config"].get("staticPlot") is not True
    assert histogram["plotly_spec"]["layout"]["yaxis"]["title"]["text"] == "Frequency (%)"
    assert histogram["group_labels"] == ["L1", "L2"]
    assert histogram["stats_tables"]


def test_tabular_groupstats_without_specs_runs_overall_and_unique_pairwise_tests() -> None:
    frame = pd.DataFrame(
        {
            "process_datetime": pd.date_range("2026-05-10 08:00", periods=24, freq="h"),
            "GROUP": ["POPULATION"] * 8 + ["A"] * 8 + ["B"] * 8,
            "length_mm": [
                1.0,
                2.0,
                3.0,
                4.0,
                5.0,
                6.0,
                7.0,
                8.0,
                10.0,
                11.0,
                12.0,
                13.0,
                14.0,
                15.0,
                16.0,
                17.0,
                1.1,
                2.1,
                3.1,
                4.1,
                5.1,
                6.1,
                7.1,
                8.1,
            ],
        }
    )

    result = analyze_production_groupstats(
        frame,
        (ProductionMetricSelection("length_mm", "Length Mm"),),
        group_fields=("GROUP",),
    )

    metric = result.metrics[0]
    assert metric["omnibus"]["test_name"]
    assert metric["omnibus"]["p_value"] is not None
    assert [(row["group_a"], row["group_b"]) for row in metric["pairwise_rows"]] == [
        ("POPULATION", "A"),
        ("POPULATION", "B"),
        ("A", "B"),
    ]
    assert all(
        (row["group_b"], row["group_a"]) not in {
            (other["group_a"], other["group_b"])
            for other in metric["pairwise_rows"]
        }
        for row in metric["pairwise_rows"]
    )
    assert {row["significant"] for row in metric["pairwise_rows"]} == {False, True}


def test_tabular_groupstats_without_population_compares_each_custom_pair() -> None:
    frame = pd.DataFrame(
        {
            "process_datetime": pd.date_range("2026-05-10 08:00", periods=24, freq="h"),
            "GROUP": ["A"] * 8 + ["B"] * 8 + ["C"] * 8,
            "length_mm": [
                1.0,
                2.0,
                3.0,
                4.0,
                5.0,
                6.0,
                7.0,
                8.0,
                10.0,
                11.0,
                12.0,
                13.0,
                14.0,
                15.0,
                16.0,
                17.0,
                20.0,
                21.0,
                22.0,
                23.0,
                24.0,
                25.0,
                26.0,
                27.0,
            ],
        }
    )

    result = analyze_production_groupstats(
        frame,
        (ProductionMetricSelection("length_mm", "Length Mm"),),
        group_fields=("GROUP",),
    )

    metric = result.metrics[0]
    assert metric["group_sample_counts"] == {"A": 8, "B": 8, "C": 8}
    assert [(row["group_a"], row["group_b"]) for row in metric["pairwise_rows"]] == [
        ("A", "B"),
        ("A", "C"),
        ("B", "C"),
    ]
    assert all("POPULATION" not in (row["group_a"], row["group_b"]) for row in metric["pairwise_rows"])


def test_tabular_aggregation_counts_source_rows_when_metric_values_are_missing() -> None:
    frame = pd.DataFrame(
        {
            "source_row_number": [1, 2, 3],
            "process_datetime": pd.date_range("2026-05-10 08:00", periods=3, freq="h"),
            "machine": ["M1", "M1", "M2"],
            "length_mm": [10.0, None, 10.5],
        }
    )

    aggregated = aggregate_production_frame(
        frame,
        ProductionAggregationState(
            time_bucket="none",
            aggregation_methods=("mean",),
            group_fields=("machine",),
        ),
        (ProductionMetricSelection("length_mm", "Length Mm"),),
    )

    by_machine = dict(zip(aggregated.dataframe["machine"], aggregated.dataframe["raw_row_count"], strict=False))
    assert by_machine == {"M1": 2, "M2": 1}
    assert int(aggregated.dataframe["raw_row_count"].sum()) == len(frame.index)


def test_tabular_workbook_export_writes_separate_parameter_sheets(tmp_path) -> None:
    input_file = tmp_path / "table.csv"
    output_file = tmp_path / "analytics.xlsx"
    _sample_table().to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file)
    metrics = tuple(candidate.to_selection() for candidate in loaded.metric_candidates)
    aggregated = aggregate_production_frame(
        loaded.dataframe,
        ProductionAggregationState(time_bucket="day", aggregation_methods=("mean",)),
        metrics,
    )

    result = export_tabular_analytics_workbook(
        dataframe=loaded.dataframe,
        metric_candidates=loaded.metric_candidates,
        output_file=output_file,
        aggregation_result=aggregated,
        diagnostics=loaded.diagnostics + aggregated.diagnostics,
        separate_parameter_sheets=True,
    )

    assert Path(result.output_file).exists()
    assert result.parameter_sheet_count == len(loaded.metric_candidates)
    with pd.ExcelFile(output_file) as workbook:
        assert {"Table Data", "Aggregates", "Metrics", "Diagnostics"}.issubset(workbook.sheet_names)
        assert {"Length Mm", "Width Mm"}.issubset(workbook.sheet_names)


@pytest.mark.parametrize(("rows", "columns"), [(1_048_576, 1), (1, 16_385)])
def test_tabular_workbook_refuses_oversized_tables_before_opening_output(tmp_path, monkeypatch, rows, columns):
    from metroliza.exporting.xlsx_writer_policy import XlsxWorksheetCapacityError

    output = tmp_path / "previous.xlsx"
    output.write_bytes(b"previous workbook bytes")
    frame = pd.DataFrame(index=pd.RangeIndex(rows), columns=pd.RangeIndex(columns))

    def fail_if_normalized(_frame):
        pytest.fail("The oversized table reached workbook preparation")

    monkeypatch.setattr(canonical_tabular_service, "_excel_safe_dataframe", fail_if_normalized)
    with pytest.raises(XlsxWorksheetCapacityError, match=r"Table Data contains .*1,048,575 data rows"):
        export_tabular_analytics_workbook(dataframe=frame, metric_candidates=(), output_file=output)

    assert output.read_bytes() == b"previous workbook bytes"
    assert list(tmp_path.iterdir()) == [output]


@pytest.mark.parametrize("serializer", ["worksheet", "shared strings"])
def test_tabular_workbook_releases_writer_scratch_after_disk_failure(tmp_path, monkeypatch, serializer):
    import errno
    import tempfile

    from xlsxwriter import workbook as xlsx_workbook
    from xlsxwriter.exceptions import FileCreateError
    from xlsxwriter.sharedstrings import SharedStrings
    from xlsxwriter.worksheet import Worksheet

    from metroliza.industrial.industrial_analytics_workflow import _export_tabular_workbook_with_temp

    output = tmp_path / "previous.xlsx"
    output.write_bytes(b"previous workbook bytes")
    scratch = tmp_path / "writer-scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    opened = []
    handles, archives = [], []
    open_zip = xlsx_workbook.ZipFile

    def remember_archive(*args, **kwargs):
        archive = open_zip(*args, **kwargs)
        archives.append(archive)
        return archive

    def fail_xml_write(writer):
        opened.extend(path for path in scratch.rglob("*") if path.is_file())
        handles.append(writer.fh)
        raise OSError(errno.ENOSPC, "synthetic workbook writer exhaustion")

    monkeypatch.setattr(xlsx_workbook, "ZipFile", remember_archive)
    if serializer == "worksheet":
        monkeypatch.setattr(Worksheet, "_write_sheet_data", fail_xml_write)
    else:
        monkeypatch.setattr(SharedStrings, "_assemble_xml_file", fail_xml_write)
    with pytest.raises(FileCreateError, match="synthetic workbook writer exhaustion"):
        _export_tabular_workbook_with_temp(
            output_workbook_file=str(output), dataframe=pd.DataFrame({"metric": [1, 2]}),
            metric_candidates=(), aggregation_result=None, groupstats_result=None, diagnostics=(),
            separate_parameter_sheets=False, chart_selection=ProductionChartSelection(),
            group_fields=(), cancel_check=None,
        )

    assert opened, "the writer must have allocated its real scratch files before failing"
    assert handles and all(handle.closed for handle in handles)
    assert archives and all(archive.fp is None for archive in archives)
    assert not list(scratch.iterdir())
    assert output.read_bytes() == b"previous workbook bytes"
    assert {path.name for path in tmp_path.iterdir()} == {"previous.xlsx", "writer-scratch"}


def test_tabular_workbook_export_keeps_formula_like_source_values_literal(tmp_path) -> None:
    output_file = tmp_path / "literal_source_values.xlsx"
    dataframe = pd.DataFrame(
        {
            "source_row_number": [1],
            "reference": ["=1+1"],
            "operator_note": ["@SUM(A1:A2)"],
        }
    )

    export_tabular_analytics_workbook(
        dataframe=dataframe,
        metric_candidates=(),
        output_file=output_file,
        separate_parameter_sheets=False,
    )

    with zipfile.ZipFile(output_file) as workbook_zip:
        worksheet_xml = "".join(
            workbook_zip.read(name).decode("utf-8")
            for name in workbook_zip.namelist()
            if name.startswith("xl/worksheets/sheet") and name.endswith(".xml")
        )
    assert "<f>1+1</f>" not in worksheet_xml
    assert "<f>SUM(A1:A2)</f>" not in worksheet_xml


def test_tabular_workbook_export_includes_selected_chart_outputs(tmp_path) -> None:
    input_file = tmp_path / "table.csv"
    output_file = tmp_path / "analytics_with_charts.xlsx"
    _sample_table().to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file)

    result = export_tabular_analytics_workbook(
        dataframe=loaded.dataframe,
        metric_candidates=loaded.metric_candidates[:1],
        output_file=output_file,
        chart_selection=ProductionChartSelection(
            time_series=True,
            histogram=True,
            violin=True,
            box=True,
        ),
        separate_parameter_sheets=False,
    )

    assert "Charts" in result.sheet_names
    with zipfile.ZipFile(output_file) as workbook_zip:
        names = set(workbook_zip.namelist())
    assert any(name.startswith("xl/charts/chart") for name in names)
    assert any(name.startswith("xl/media/image") for name in names)


def test_tabular_workbook_export_includes_groupstats_distribution_rows(tmp_path) -> None:
    input_file = tmp_path / "table.csv"
    output_file = tmp_path / "analytics_groupstats.xlsx"
    _sample_table().to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file)
    groupstats = ProductionGroupstatsResult(
        metrics=(
            {
                "metric": "Length Mm",
                "primary_insight": {"headline": "Selected group has higher mean."},
                "metric_summary": {"simulation_validation": {"iterations": 3}},
                "descriptive_stats": (
                    {
                        "group": "A",
                        "n": 3,
                        "mean": 10.2,
                        "std": 0.1,
                        "median": 10.2,
                        "iqr": 0.1,
                        "min": 10.0,
                        "max": 10.4,
                        "cp": 1.1,
                        "cpk": 1.0,
                        "capability": "ok",
                        "nok_count": 0,
                        "nok_percent": 0.0,
                    },
                ),
                "distribution_rows": (
                    {
                        "group": "A",
                        "n": 3,
                        "skewness": 0.2,
                        "excess_kurtosis": -1.0,
                        "normality_test": "Shapiro-Wilk",
                        "normality_p_value": 0.82,
                        "normality_status": "consistent",
                    },
                ),
                "capability_rows": (
                    {
                        "group": "A",
                        "n": 3,
                        "mean": 10.2,
                        "sigma": 0.1,
                        "cp": 1.1,
                        "cpk": 1.0,
                    },
                ),
                "pairwise_rows": (),
                "posthoc_rows": (
                    {
                        "group_a": "A",
                        "group_b": "B",
                        "family": "parametric",
                        "method_name": "Games-Howell",
                        "adjusted_p_value": 0.03,
                        "effect_size": 0.7,
                        "effect_type": "hedges_g",
                    },
                ),
            },
        ),
    )

    result = export_tabular_analytics_workbook(
        dataframe=loaded.dataframe,
        metric_candidates=loaded.metric_candidates[:1],
        output_file=output_file,
        groupstats_result=groupstats,
        separate_parameter_sheets=False,
    )

    assert "Groupstats" in result.sheet_names
    groupstats_sheet = pd.read_excel(output_file, sheet_name="Groupstats")
    assert {"insight", "descriptive", "distribution", "capability", "posthoc"}.issubset(
        set(groupstats_sheet["row_type"])
    )
    distribution = groupstats_sheet[groupstats_sheet["row_type"] == "distribution"].iloc[0]
    assert distribution["normality_test"] == "Shapiro-Wilk"
    assert distribution["skewness"] == 0.2
    posthoc = groupstats_sheet[groupstats_sheet["row_type"] == "posthoc"].iloc[0]
    assert posthoc["test_used"] == "Games-Howell"
    assert posthoc["effect_type"] == "hedges_g"


@pytest.mark.parametrize("suffix", ["csv", "xlsx"])
def test_sqlite_finite_numeric_loaded_integer_scope(tmp_path, suffix):
    import csv
    from openpyxl import Workbook

    values = ["9007199254740992", "9007199254740993", "bad", None,
              "9223372036854775808", "9223372036854775809",
              " +9007199254740993 ", "-9007199254740993", "1,5"]
    path = tmp_path / ("integer_scope." + suffix)
    if suffix == "csv":
        with path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["Code", "Metric"])
            writer.writerows((value, index) for index, value in enumerate(values, 1))
    else:
        workbook = Workbook()
        workbook.active.append(["Code", "Metric"])
        for index, value in enumerate(values, 1):
            workbook.active.append([value, index])
        workbook.save(path)
        workbook.close()
    loaded = canonical_tabular_service.load_tabular_analytics_file(path)
    try:
        assert loaded.sqlite_store is not None
        with closing(sqlite3.connect(loaded.sqlite_store.path)) as conn:
            before = conn.execute("SELECT * FROM tabular_rows ORDER BY rowid").fetchall()
        cases = [
            ("Code = 9007199254740992", [1]),
            ("Code = 9007199254740993", [2, 7]),
            ("Code != 9007199254740992", [2, 3, 4, 5, 6, 7, 8, 9]),
            ("Code = 9223372036854775808", [5]),
            ("Code > 9223372036854775808", [6]),
            ("Code IN (9007199254740992,9223372036854775808)", [1, 5]),
            ("Code NOT IN (9007199254740992,9223372036854775808)", [2, 3, 4, 6, 7, 8, 9]),
            ("Code = -9007199254740993", [8]),
            ("Code = 15", [] if suffix == "csv" else [9]),
            ("Code = 1.5", [9] if suffix == "csv" else []),
        ]
        for expression, expected in cases * 2:
            assert loaded.sqlite_store.row_ids(grouping_filter_expression=expression) == expected
            result = canonical_tabular_service.materialize_tabular_dataframe(
                loaded, row_filter_expression=expression, required_columns=("source_row_number",),
            )
            assert result.dataframe["source_row_number"].tolist() == expected
        with closing(sqlite3.connect(loaded.sqlite_store.path)) as conn:
            assert conn.execute("SELECT * FROM tabular_rows ORDER BY rowid").fetchall() == before
    finally:
        canonical_tabular_service.cleanup_tabular_load_result(loaded)


_COLUMN_INTEGER_CASES = [
    ("=", "9007199254740992", [1]),
    ("=", "9007199254740993", [2, 7]),
    ("=", 9007199254740993, [2, 7]),
    (">", "9007199254740992", [2, 5, 6, 7]),
    (">=", "9007199254740993", [2, 5, 6, 7]),
    ("<", "9007199254740993", [1, 8, 9]),
    ("<=", "9007199254740992", [1, 8, 9]),
    ("!=", "9007199254740992", [2, 5, 6, 7, 8, 9]),
    ("=", "-9007199254740993", [8]),
    ("=", "9223372036854775808", [5]),
    (">", "9223372036854775808", [6]),
    ("=", "1,5", {"csv": [], "xlsx": [9]}),  # Legacy filter syntax still reads this as 15.
    ("=", "1.5", {"csv": [9], "xlsx": []}),
]


@pytest.mark.parametrize("suffix", ["csv", "xlsx"])
@pytest.mark.parametrize("operator,value,expected", _COLUMN_INTEGER_CASES)
def test_sqlite_finite_numeric_loaded_column_filter_scope(tmp_path, suffix, operator, value, expected):
    import csv
    from openpyxl import Workbook

    if isinstance(expected, dict):
        expected = expected[suffix]
    sources = ["9007199254740992", "9007199254740993", "bad", None,
               "9223372036854775808", "9223372036854775809",
               " +9007199254740993 ", "-9007199254740993", "1,5", "Inf", "1e309"]
    path = tmp_path / ("column_integer_scope." + suffix)
    rows = [(source, f"row-{index}") for index, source in enumerate(sources, 1)]
    if suffix == "csv":
        with path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["code", "bucket"])
            writer.writerows(rows)
    else:
        workbook = Workbook()
        workbook.active.append(["code", "bucket"])
        for row in rows:
            workbook.active.append(row)
        workbook.save(path)
        workbook.close()
    loaded = canonical_tabular_service.load_tabular_analytics_file(path, force_sqlite=True)
    try:
        store = loaded.sqlite_store
        assert store is not None
        with closing(sqlite3.connect(store.path)) as connection:
            before = connection.execute("SELECT *, typeof(code) FROM tabular_rows ORDER BY rowid").fetchall()
        filters = (TabularColumnFilter("code", numeric_operator=operator, numeric_value=value),)
        for _ in range(2):
            assert store.row_ids(column_filters=filters) == expected
            assert canonical_tabular_service.count_tabular_materialized_rows(
                loaded, column_filters=filters,
            ) == len(expected)
            result = canonical_tabular_service.materialize_tabular_dataframe(
                loaded, column_filters=filters, required_columns=("source_row_number",),
            )
            assert result.dataframe["source_row_number"].tolist() == expected
            assert store.preview_group_keys(("bucket",), base_column_filters=filters) == tuple(
                (f"row-{index}",) for index in expected
            )
        with closing(sqlite3.connect(store.path)) as connection:
            assert connection.execute("SELECT *, typeof(code) FROM tabular_rows ORDER BY rowid").fetchall() == before
    finally:
        canonical_tabular_service.cleanup_tabular_load_result(loaded)


@pytest.mark.parametrize("operator,value,expected", [
    ("=", "9007199254740992", [1]),
    ("=", "9007199254740993", [2]),
    (">", "9007199254740992", [2]),
    ("!=", "9007199254740992", [2, 5]),
    ("=", "-9007199254740993", [5]),
])
def test_tabular_column_filter_exact_object_sources(operator, value, expected):
    frame = pd.DataFrame({
        "code": pd.Series([9007199254740992, "9007199254740993", "bad", None,
                           "-9007199254740993", "Inf", "1e309"], dtype=object),
        "source_row_number": list(range(1, 8)),
    })
    before = frame.copy(deep=True)
    result = apply_tabular_row_filter(
        frame, column_filters=(TabularColumnFilter("code", numeric_operator=operator, numeric_value=value),),
    )
    assert result.dataframe["source_row_number"].tolist() == expected
    pd.testing.assert_frame_equal(frame, before)


@pytest.mark.parametrize("backend", ["csv", "xlsx", "pandas"])
@pytest.mark.parametrize("operator,value,expected", [
    ("=", "9,223,372,036,854,775,807", [1]),
    ("!=", "9,223,372,036,854,775,807", [2, 3, 4, 5, 6, 7, 8, 9]),
    (">", "9,223,372,036,854,775,807", [2, 3]),
    (">=", "9,223,372,036,854,775,807", [1, 2, 3]),
    ("<", "9,223,372,036,854,775,807", [4, 5, 6, 7, 8, 9]),
    ("<=", "9,223,372,036,854,775,807", [1, 4, 5, 6, 7, 8, 9]),
    ("=", "-9,223,372,036,854,775,807", [4]),
    ("=", "-9,223,372,036,854,775,808", [5]),
    ("=", " +9,007,199,254,740,993 ", [7]),
    ("=", ",9,007,199,254,740,993,", [7]),  # Existing comma placement remains accepted.
    ("=", "1,5", [8]),  # The established default-decimal grammar means 15.
    ("=", "1,500.5", [9]),
    ("=", "1,500.5e0", [9]),
    ("=", "9,223,372,036,854,775,808", [2]),  # Existing binary64 fallback beyond signed64.
])
def test_tabular_column_filter_grouped_integer_literals(tmp_path, backend, operator, value, expected):
    import csv
    from openpyxl import Workbook

    sources = ["9223372036854775807", "9223372036854775808", "9223372036854775809",
               "-9223372036854775807", "-9223372036854775808",
               "9007199254740992", "9007199254740993", "15", "1500.5", "bad", None, "Inf"]
    filters = (TabularColumnFilter("code", numeric_operator=operator, numeric_value=value),)
    if backend == "pandas":
        frame = pd.DataFrame({"code": pd.Series(sources, dtype=object),
                              "source_row_number": list(range(1, len(sources) + 1))})
        before = frame.copy(deep=True)
        assert apply_tabular_row_filter(frame, column_filters=filters).dataframe["source_row_number"].tolist() == expected
        pd.testing.assert_frame_equal(frame, before)
        return

    path = tmp_path / ("grouped_integer_literals." + backend)
    rows = [(source, f"row-{index}") for index, source in enumerate(sources, 1)]
    if backend == "csv":
        with path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["code", "bucket"])
            writer.writerows(rows)
    else:
        workbook = Workbook()
        workbook.active.append(["code", "bucket"])
        for row in rows:
            workbook.active.append(row)
        workbook.save(path)
        workbook.close()
    loaded = canonical_tabular_service.load_tabular_analytics_file(path, force_sqlite=True)
    try:
        store = loaded.sqlite_store
        with closing(sqlite3.connect(store.path)) as connection:
            before = connection.execute("SELECT *, typeof(code) FROM tabular_rows ORDER BY rowid").fetchall()
        for _ in range(2):
            assert store.row_ids(column_filters=filters) == expected
            assert canonical_tabular_service.count_tabular_materialized_rows(loaded, column_filters=filters) == len(expected)
            result = canonical_tabular_service.materialize_tabular_dataframe(
                loaded, column_filters=filters, required_columns=("source_row_number",),
            )
            assert result.dataframe["source_row_number"].tolist() == expected
            assert store.preview_group_keys(("bucket",), base_column_filters=filters) == tuple((f"row-{index}",) for index in expected)
        with closing(sqlite3.connect(store.path)) as connection:
            assert connection.execute("SELECT *, typeof(code) FROM tabular_rows ORDER BY rowid").fetchall() == before
    finally:
        canonical_tabular_service.cleanup_tabular_load_result(loaded)


@pytest.mark.parametrize("assigned", [False, True])
def test_apply_tabular_grouping_keeps_renamed_default_on_sparse_row_table(assigned):
    from metroliza.analytics.row_table import RowTable
    from metroliza.exporting.export_grouping_utils import set_default_group_label

    grouping = RowTable(rows=((1, "Selected"),) if assigned else (), columns=("REPORT_ID", "GROUP"))
    set_default_group_label(grouping, "Rest")
    frame = pd.DataFrame({"source_row_number": [1, 2], "measurement": [10, 20]})
    result = apply_tabular_grouping(frame, grouping.copy())
    assert result.dataframe["GROUP"].tolist() == (["Selected", "Rest"] if assigned else ["Rest", "Rest"])
    assert result.applied


def test_numeric_chunk_conversion_matches_scalar_parser():
    import numpy as np
    from metroliza.tabular import tabular_analytics_service as service

    values = ["1.0000000000000002", "-0.0", "1e-320", "1e309", "NaN", "", None,
              "1_000", "001", "1,234.50", "bad", "１２", " 2.5 "]
    for decimal in (".", ","):
        # Freeze the scalar oracle before the vectorized loader is introduced.
        expected = [service._parse_tabular_number(value, decimal=decimal) for value in values]
        assert expected[0] == (1.0000000000000002 if decimal == "." else 10000000000000002.0)
        assert expected[1] == 0.0 and np.signbit(expected[1])
        assert expected[3:7] == [None, None, None, None]

        actual = service._parse_tabular_numbers(
            [service._display_cell_text(value) if value is not None else None for value in values],
            decimal=decimal,
        )
        assert actual == expected
        assert np.signbit(actual[1])
        clean = [
            "1.0000000000000002", "-0.0", "1e-320", "1e309", "NaN", "１２",
            "0.30000000000000004", "0.306610199380709547156",
        ]
        chunks = [
            clean,
            ["1,5\x00", "2.5\x00", "  -0,0  ", " １２,５ ", " ٢.٥ "],
            [None, " 1,5 ", "-0,0", "１２,５"],
        ]
        for chunk in chunks:
            converted = service._parse_tabular_numbers(chunk, decimal=decimal)
            for value, actual_value in zip(chunk, converted):
                expected_value = service._parse_tabular_number(value, decimal=decimal)
                assert actual_value == expected_value, (decimal, repr(value))
                if expected_value == 0:
                    assert np.signbit(actual_value) == np.signbit(expected_value)


@pytest.mark.parametrize("decimal", [".", ","])
def test_numeric_primitive_conversion_does_not_restart_a_bad_column(monkeypatch, decimal):
    service = canonical_tabular_service
    values = ["0.30000000000000004", "-0.0", "bad", None, "", "1,234.5", "1.5\x00", "１２", "1e309"]
    expected = [service._parse_tabular_number(value, decimal=decimal) for value in values]

    def unexpected_scalar_restart(*args, **kwargs):
        raise AssertionError("primitive column restarted through the scalar fallback")

    monkeypatch.setattr(service, "_parse_tabular_number", unexpected_scalar_restart)
    actual = service._parse_tabular_numbers(values, decimal=decimal)
    assert [value.hex() if value is not None else None for value in actual] == [
        value.hex() if value is not None else None for value in expected
    ]


def test_numeric_conversion_retains_unsupported_string_callbacks():
    service = canonical_tabular_service
    events = []

    class Text(str):
        def __float__(self):
            events.append("float")
            raise ValueError("synthetic conversion refusal")

        def __str__(self):
            events.append("str")
            return " 1.5 "

    # NumPy attempts the original object before the scalar fallback coerces it.
    assert service._parse_tabular_numbers([Text("1.5")], decimal=".") == [1.5]
    assert events == ["float", "str"]


def test_numeric_conversion_retains_list_and_decimal_subclass_dispatch(monkeypatch):
    import numpy as np

    service = canonical_tabular_service
    calls = []
    original = np.asarray

    class TextList(list):
        pass

    class Decimal(str):
        pass

    def tracked_array(*args, **kwargs):
        calls.append("array")
        return original(*args, **kwargs)

    monkeypatch.setattr(np, "asarray", tracked_array)
    for values, decimal in ((TextList(["1.5", "bad"]), "."), (["1.5", "bad"], Decimal("."))):
        assert service._parse_tabular_numbers(values, decimal=decimal) == [1.5, None]
    assert calls == ["array", "array"]


@pytest.mark.parametrize("text", [
    "", "0", "00", "+01", "-01", "++01", "--01", "+-01", "1.0", "1e3",
    " 001 ", "１２３", "٠١", "000000000000000", "123456789012345", "1234567890123456",
    "１２３４５６７８９０１２３４５６", "123456789012345x", "1234567890123456\n",
])
def test_identifier_precheck_retains_original_unicode_and_lexeme_rules(text):
    import re

    normalized = str(text or "").strip()
    digits = normalized.lstrip("+-")
    expected = bool(re.fullmatch(r"[+-]?\d+", normalized)) and (
        (len(digits) > 1 and digits.startswith("0")) or len(digits) > 15
    )
    assert canonical_tabular_service._looks_like_identifier_number(text) is expected


def test_normalized_text_keeps_object_coercion_callbacks():
    service = canonical_tabular_service
    events = []

    class Cell:
        def __str__(self):
            events.append("str")
            return " 1.5 "

    value = Cell()
    assert service._normalized_cell_text(value) == "1.5"
    assert events == ["str"]
    events.clear()
    assert service._display_cell_text(value) == "1.5"
    assert events == ["str"]
    assert service._normalized_cell_text(None) == ""


def test_prepared_metric_stats_preserve_first_seen_order_samples_and_file_reservations():
    service = canonical_tabular_service
    expected, actual = {}, {}
    columns = ("a", "b", "code", "timestamp", "reference")
    files = [
        (("timestamp", "reference"), [
            {"a": None, "b": "1", "code": "001", "timestamp": "2026-05-01", "reference": "R1"},
            {"a": "bad", "b": "-0.0", "code": "1234567890123456"},
            {"a": "2", "b": "1", "code": "12"},
        ]),
        (("a", "reference"), [
            {"a": "3", "b": "2", "code": "13", "timestamp": "1"},
            {"a": "4", "b": "3", "code": "14", "timestamp": "2"},
            {"a": "5", "b": "4", "code": "15", "timestamp": "bad"},
            {"a": "6", "b": "5", "code": "16", "timestamp": "3"},
        ]),
    ]
    for reserved, rows in files:
        prepared = [(column, actual.get(column)) for column in columns if column not in reserved]
        for row in rows:
            numbers = {column: service._parse_tabular_number(row.get(column)) for column in columns}
            service._update_metric_stats_from_row(expected, row, source_columns=columns,
                                                   reserved_columns=reserved, decimal=".", numeric_values=numbers)
            service._update_prepared_metric_stats(prepared, actual, row, numeric_values=numbers)
    assert list(actual) == list(expected) == ["b", "code", "a", "timestamp"]
    assert actual == expected
    assert actual["b"]["sample_values"] == ["1", "-0.0", "2", "3", "4"]
    assert service._metric_candidates_from_stats(actual, numeric_threshold=0, min_numeric_count=0) == (
        service._metric_candidates_from_stats(expected, numeric_threshold=0, min_numeric_count=0)
    )


def test_selected_timestamp_parse_is_reused_only_for_its_own_date_shadow(tmp_path, monkeypatch):
    service = canonical_tabular_service
    path = tmp_path / "date_sources.csv"
    path.write_text("Date,Other Date,Metric\n2026-05-01,2026-06-01,1\n2026-05-02,2026-06-02,2\n", encoding="utf-8")
    loading = False
    parsed = []
    original = service._parse_tabular_datetime

    def progress(event):
        nonlocal loading
        if event["stage"] == "loading_file":
            loading = True
        elif event["stage"] == "indexing":
            loading = False

    def parse(value, *, dayfirst=False):
        if loading:
            parsed.append(value)
        return original(value, dayfirst=dayfirst)

    monkeypatch.setattr(service, "_parse_tabular_datetime", parse)
    loaded = service.load_tabular_analytics_file(path, timestamp_column="Date", progress_callback=progress)
    try:
        assert parsed == ["2026-05-01", "2026-06-01", "2026-05-02", "2026-06-02"]
        store = loaded.sqlite_store
        with closing(sqlite3.connect(store.path)) as connection:
            assert connection.execute(
                'SELECT process_datetime, "__date_filter_date", "__date_filter_other_date" '
                'FROM tabular_rows ORDER BY source_row_number'
            ).fetchall() == [
                ("2026-05-01 00:00:00", "2026-05-01 00:00:00", "2026-06-01 00:00:00"),
                ("2026-05-02 00:00:00", "2026-05-02 00:00:00", "2026-06-02 00:00:00"),
            ]
    finally:
        service.cleanup_tabular_load_result(loaded)


def test_t23a_literal_count_search_and_date_oracle(tmp_path):
    """Freeze typed outputs before changing SQLite query shapes."""
    from datetime import date

    path = tmp_path / "literal.csv"
    pd.DataFrame({
        "Line": [" A ", None, "Żółć", "100%", "a_b", "A"],
        "Station": ["S1", "S2", "S3", "S4", "S5", "S1"],
        "When": ["2025-01-01", "2025-01-03", "bad", "", "2025-01-02", "2025-01-04"],
    }).to_csv(path, index=False)
    loaded = load_tabular_analytics_file(path, force_sqlite=True)
    store = loaded.sqlite_store
    try:
        assert store.count_source_row_numbers([6, 1, 1, None, 99]) == 2
        assert store.count_source_row_numbers([], grouping_filter_expression="invalid") == 0
        assert store.count_source_row_numbers([1, 2, 6], column_filters=(
            TabularColumnFilter("line", selected_values=("A",)),
        )) == 2
        assert store.date_bounds("when") == (date(2025, 1, 1), date(2025, 1, 4))
        assert store.date_bounds("absent") is None
        for search, expected in [("a | s1", True), ("%", True), ("_", True), ("żółć", False), ("absent", False)]:
            assert store.has_rows_for_group_search(("line", "station"), search_text=search) is expected
        assert store.has_rows_for_group_search(("absent",), search_text="absent") is True
        assert store.has_rows_for_group_search(("line",), search_text="A", grouping_filter_expression="station = 'S2'") is True
    finally:
        cleanup_tabular_load_result(loaded)


def test_t23a_count_uses_one_source_scan_and_cleans_temp_tables(tmp_path, monkeypatch):
    path = tmp_path / "count.csv"
    pd.DataFrame({"Part": ["A", "B", "C"], "Value": [1, 2, 3]}).to_csv(path, index=False)
    loaded = load_tabular_analytics_file(path, force_sqlite=True)
    original = canonical_tabular_service.sqlite_connection_scope
    statements = []
    connections = []
    @contextmanager
    def traced(*args, **kwargs):
        with original(*args, **kwargs) as connection:
            connection.set_trace_callback(statements.append)
            connections.append(connection)
            try:
                yield connection
            finally:
                assert not connection.execute("SELECT name FROM sqlite_temp_master WHERE name LIKE 'temp_source_rows_%'").fetchall()
    monkeypatch.setattr(canonical_tabular_service, "sqlite_connection_scope", traced)
    try:
        assert loaded.sqlite_store.count_source_row_numbers([*range(1, 3001), 1]) == 3
        assert sum(s.startswith('SELECT COUNT(*) FROM "tabular_rows"') for s in statements) == 1
        with pytest.raises(OverflowError):
            loaded.sqlite_store.count_source_row_numbers([2**80])
        assert loaded.sqlite_store.count_source_row_numbers([3, 1]) == 2
    finally:
        cleanup_tabular_load_result(loaded)


def test_t23a_search_existence_does_not_group_and_custom_store_keeps_hook(tmp_path, monkeypatch):
    from dataclasses import fields
    path = tmp_path / "search.csv"
    pd.DataFrame({"Part": ["A", "A", "B"], "Value": [1, 2, 3]}).to_csv(path, index=False)
    loaded = load_tabular_analytics_file(path, force_sqlite=True)
    original = canonical_tabular_service.TabularSqliteStore._grouped_search_query
    calls = []
    def traced(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        calls.append(result[0])
        return result
    monkeypatch.setattr(canonical_tabular_service.TabularSqliteStore, "_grouped_search_query", traced)
    class CustomStore(canonical_tabular_service.TabularSqliteStore):
        pass
    try:
        assert loaded.sqlite_store.has_rows_for_group_search(("part",), search_text="A")
        assert "GROUP BY" not in calls[-1]
        custom = CustomStore(**{f.name: getattr(loaded.sqlite_store, f.name) for f in fields(loaded.sqlite_store) if f.init})
        assert custom.has_rows_for_group_search(("part",), search_text="A")
        assert "GROUP BY" in calls[-1]
    finally:
        cleanup_tabular_load_result(loaded)


def test_t23a_date_and_count_custom_store_keep_general_path(tmp_path):
    from dataclasses import fields
    from datetime import date
    path = tmp_path / "custom.csv"
    pd.DataFrame({"When": ["2025-01-01", "2025-01-02"], "Value": [1, 2]}).to_csv(path, index=False)
    loaded = load_tabular_analytics_file(path, force_sqlite=True)
    calls = []
    class Mapping(dict):
        def get(self, *args):
            calls.append(args)
            return super().get(*args)
    class CustomStore(canonical_tabular_service.TabularSqliteStore):
        pass
    kwargs = {f.name: getattr(loaded.sqlite_store, f.name) for f in fields(loaded.sqlite_store) if f.init}
    kwargs['date_filter_columns'] = Mapping(kwargs['date_filter_columns'])
    store = CustomStore(**kwargs)
    try:
        assert store.date_bounds("when") == (date(2025, 1, 1), date(2025, 1, 2))
        assert calls == [("when", "when")]
        assert store.count_source_row_numbers([*range(1, 3000), 2]) == 2
    finally:
        cleanup_tabular_load_result(loaded)


@pytest.mark.parametrize("affinity, expected, filtered", [
    ("TEXT", 4, 3), ("BLOB", 2, 1), ("INTEGER", 6, 4), ("NUMERIC", 6, 4),
])
def test_t23a_source_id_affinity_keeps_literal_parameter_semantics(tmp_path, monkeypatch, affinity, expected, filtered):
    path = str(tmp_path / "affinity.sqlite")
    scope = canonical_tabular_service.sqlite_connection_scope
    with scope(path) as connection:
        with connection:
            connection.execute(f'CREATE TABLE source_rows (source_row_number {affinity}, label TEXT)')
            connection.executemany('INSERT INTO source_rows VALUES (?,?)', zip(
                ("001", "1.0", "1", 1, "2", None, "bad", 2),
                ("KEEP", "DROP", "KEEP", "KEEP", "KEEP", "KEEP", "DROP", "DROP"),
            ))
            connection.execute('CREATE INDEX source_id_index ON source_rows(source_row_number)')
    plans = []
    class PlanConnection:
        def __init__(self, connection):
            self.connection = connection
        def execute(self, query, params=()):
            if query.startswith('SELECT COUNT(*) FROM "source_rows"'):
                plans.append(self.connection.execute('EXPLAIN QUERY PLAN ' + query, params).fetchall())
            return self.connection.execute(query, params)
        def executemany(self, *args):
            return self.connection.executemany(*args)
    @contextmanager
    def planned(*args, **kwargs):
        with scope(*args, **kwargs) as connection:
            yield PlanConnection(connection)
            assert not connection.execute("SELECT name FROM sqlite_temp_master WHERE name LIKE 'temp_source_rows_%'").fetchall()
    store = canonical_tabular_service.TabularSqliteStore(
        path=path, table_name="source_rows", columns=("source_row_number", "label"),
        source_columns=("label",), row_count=8, owns_file=False,
    )
    monkeypatch.setattr(canonical_tabular_service, "sqlite_connection_scope", planned)
    assert store.count_source_row_numbers([2, 1, 1]) == expected
    assert any('USING COVERING INDEX source_id_index' in row[-1] for row in plans[0])
    assert store.count_source_row_numbers([2, 1, 1], column_filters=(TabularColumnFilter("label", selected_values=("KEEP",)),)) == filtered
