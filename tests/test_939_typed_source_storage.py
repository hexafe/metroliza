"""Regression coverage for the SQLite typed source payload in Issue #939."""

from contextlib import closing
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
import sqlite3

from openpyxl import Workbook

from metroliza.tabular.tabular_analytics_service import (
    cleanup_tabular_load_result,
    load_tabular_analytics_file,
    materialize_tabular_dataframe,
)
from metroliza.tabular.tabular_typed_filter import prepare_tabular_typed_filter


def test_xlsx_temporal_and_decimal_cells_load(tmp_path):
    path = tmp_path / "cells.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(("Clock", "Elapsed", "Recorded date", "Measurement"))
    sheet.append((time(13, 14, 15), timedelta(hours=27, minutes=5),
                  datetime(2026, 2, 15, 13, 14, 15), Decimal("12.125")))
    sheet["B2"].number_format = "[h]:mm"
    workbook.save(path)
    workbook.close()

    loaded = load_tabular_analytics_file(path, timestamp_column="Recorded date")
    try:
        columns = tuple(loaded.column_mapping[name] for name in ("Clock", "Elapsed", "Measurement"))
        frame = materialize_tabular_dataframe(loaded, required_columns=(*columns, "process_datetime")).dataframe
        assert frame[columns[0]].tolist() == ["13:14:15"]
        assert frame[columns[1]].tolist() == ["1 day, 3:05:00"]
        assert float(frame[columns[2]].iloc[0]) == 12.125
        assert frame["process_datetime"].iloc[0] == datetime(2026, 2, 15, 13, 14, 15, tzinfo=timezone.utc)
    finally:
        cleanup_tabular_load_result(loaded)


def test_xlsx_numeric_row_needs_no_typed_payload(tmp_path):
    path = tmp_path / "numbers.xlsx"
    workbook = Workbook()
    workbook.active.append(("Measurement one", "Measurement two", "Measurement three"))
    workbook.active.append((125, 12.125, -2.5))
    workbook.save(path)
    workbook.close()

    loaded = load_tabular_analytics_file(path)
    try:
        store = loaded.sqlite_store
        with closing(sqlite3.connect(store.path)) as connection:
            (payload,) = connection.execute('SELECT "__typed_source_values" FROM "tabular_rows"').fetchone()
        assert payload in (None, "{}")
    finally:
        cleanup_tabular_load_result(loaded)


def test_xlsx_numeric_spelling_does_not_match_an_iso_date(tmp_path):
    path = tmp_path / "mixed_dates.xlsx"
    workbook = Workbook()
    workbook.active.append(("Recorded date",))
    workbook.active.append((20260215.12,))
    workbook.active.append(("20260215.12",))
    workbook.save(path)
    workbook.close()

    loaded = load_tabular_analytics_file(path, timestamp_column="Recorded date")
    try:
        scope = prepare_tabular_typed_filter(loaded, '`Recorded date` = "2026-02-15"')
        assert scope.preview().sample_row_ids == (2,)
        frame = materialize_tabular_dataframe(loaded, typed_scope=scope).dataframe
        assert frame["source_row_number"].tolist() == [2]
    finally:
        cleanup_tabular_load_result(loaded)
