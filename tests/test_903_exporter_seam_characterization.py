"""Characterize #903 via ExportDataThread.run() on the shared #912 fixture.

The re-captured baseline uses the dev exporter at 5ea452e6. The same fixture
and normalization yield equal descriptions before and immediately after the
extraction at f438a5ec and f34f3e78, including the summary warning variants.
See baseline provenance for the replay and the later changes to the dev
Group Analysis and REPORT SCOPE sheets.

Table ranges cover header-led data blocks, including the per-reference
measurements, flat sheets and Group Analysis tables. Headerless statistics,
section labels, standalone notes and pairwise evidence rows are out of scope.
Native Excel chart metadata covers the line charts in this fixture. Summary
plots are raster images, compared by image count and deterministic exporter
telemetry. Image content, chart styling and offsets, cell values and formulas,
wall-clock timings, host-dependent backend availability and live conversion
are outside this characterization.
"""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import load_workbook
from openpyxl.utils.cell import get_column_letter, range_boundaries
from pytest import MonkeyPatch

from metroliza.exporting import export_data_thread
from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest
from metroliza.exporting.google_drive_export import GoogleDriveExportError
from metroliza.exporting.output_publication import OutputConsent
from metroliza.reports.report_query_service import build_measurement_filter_query
from metroliza.tabular.contracts import validate_grouping_assignments
from tests.report_analysis_fixtures import build_headless_report_analysis_fixture


BASELINE = Path(__file__).with_name("fixtures") / "903_exporter_seam_baseline.json"
WARNING_FIELDS = (
    "summary_sheet_warnings", "group_analysis_warnings", "html_dashboard_warnings", "conversion_warnings",
)
TABLE_HEADERS = {
    ("REPORT_ID", "MEASUREMENT_ID"): 1,
    ("Setting", "Value"): 1,
    ("Date", "Sample #"): 1,
    ("Metric", "Status"): 2,
    ("Group", "N"): 2,
    ("N", "Mean"): 2,
    ("Group A", "Group B"): 2,
}
PAIRWISE_EVIDENCE_LABELS = {"Group A ID", "N A", "Effect size CI"}
REPLAY_COMMAND = (
    'env -u QT_QPA_PLATFORMTHEME QT_QPA_PLATFORM=offscreen PYTHONDONTWRITEBYTECODE=1 '
    'PYTHONPATH="$checkout/src:$harness" "$python" '
    '"$harness/tests/test_903_exporter_seam_characterization.py" "$checkout" "$output"'
)


def _title_text(title):
    if title is None:
        return None
    text = title.tx
    if text.strRef is not None:
        cache = text.strRef.strCache
        return "\n".join(point.v for point in cache.pt) if cache is not None else text.strRef.f
    return "\n".join("".join(run.t for run in paragraph.r) for paragraph in text.rich.p)


def _workbook_shape(cell_range):
    left, top, right, bottom = range_boundaries(cell_range)
    return [bottom - top + 1, right - left + 1]


def _assert_known_table_headers(sheet, rows, tables):
    """Check for table starts independently of the expected header text."""
    bounds = [range_boundaries(table) for table in tables]
    for row, values in enumerate(rows, start=1):
        for col, (first, second) in enumerate(zip(values, values[1:]), start=1):
            if not (isinstance(first, str) and isinstance(second, str)):
                continue
            if col > 1 and (
                values[col - 2] is not None or sheet.cell(row, col - 1).coordinate in sheet.merged_cells
            ):
                continue
            if any(
                (row == top and col == left) or (top < row <= bottom and left <= col <= right)
                for left, top, right, bottom in bounds
            ):
                continue
            first_cell, second_cell = sheet.cell(row, col), sheet.cell(row, col + 1)
            styled_header = first_cell.font.bold and first_cell.style_id == second_cell.style_id
            # Flat sheets and reference measurements can have unstyled headers.
            starts_block = row == 1 or rows[row - 2][col - 1] is None
            has_data = row < len(rows) and rows[row][col - 1] is not None
            assert not (styled_header or (starts_block and has_data)), (
                f"Unrecognized table header at {sheet.title}!{first_cell.coordinate}: {(first, second)!r}"
            )


def _describe_tables(sheet):
    """Find the fixture's table headers and their contiguous data rows."""
    rows = list(sheet.values)
    tables = {}
    for row_index, header in enumerate(rows):
        measurement_columns = [
            col for col in range(len(header)) if header[col:col + 2] == ("Date", "Sample #")
        ]
        starts = measurement_columns or [0]
        ends = starts[1:] + [len(header)]
        for start, end in zip(starts, ends):
            signature = header[start:start + 2]
            key_columns = TABLE_HEADERS.get(signature)
            if key_columns is None:
                continue
            last_column = max(col for col in range(start, end) if header[col] is not None) + 1
            for merged in sheet.merged_cells.ranges:
                if merged.min_row == row_index + 1 and start < merged.min_col <= last_column:
                    last_column = max(last_column, merged.max_col)
            stop = row_index + 1
            for row in rows[stop:]:
                if any(value is None for value in row[start:start + key_columns]):
                    break
                if signature == ("Group A", "Group B") and row[start] in PAIRWISE_EVIDENCE_LABELS:
                    break
                stop += 1
            cell_range = f"{get_column_letter(start + 1)}{row_index + 1}:{get_column_letter(last_column)}{stop}"
            tables[cell_range] = _workbook_shape(cell_range)
    _assert_known_table_headers(sheet, rows, tables)
    return tables


def _describe_series(series):
    label = series.tx
    title_ref = label.strRef if label is not None else None
    name = label.v if label is not None else None
    if title_ref is not None and title_ref.strCache is not None:
        name = "\n".join(point.v for point in title_ref.strCache.pt)
    category_ref = series.cat and (series.cat.numRef or series.cat.strRef or series.cat.multiLvlStrRef)
    value_ref = series.val and series.val.numRef
    return {
        "name": name,
        "name_ref": title_ref.f if title_ref is not None else None,
        "category_ref": category_ref.f if category_ref is not None else None,
        "value_ref": value_ref.f if value_ref is not None else None,
    }


def _describe_chart(chart):
    anchor = chart.anchor._from
    return {
        "kind": chart.tagname,
        "grouping": chart.grouping,
        "anchor": f"{get_column_letter(anchor.col + 1)}{anchor.row + 1}",
        "series_count": len(chart.series),
        "series": [_describe_series(series) for series in chart.series],
        "title": _title_text(chart.title),
        "x_axis": _title_text(chart.x_axis.title),
        "y_axis": _title_text(chart.y_axis.title),
    }


def _describe_workbook(path):
    # Read the published workbook to skip package timestamps and image bytes.
    workbook = load_workbook(path)
    try:
        return [
            {
                "name": sheet.title,
                "shape": _workbook_shape(sheet.dimensions),
                "tables": _describe_tables(sheet),
                "excel_tables": {table.name: _workbook_shape(table.ref) for table in sheet.tables.values()},
                "embedded_images": len(sheet._images),
                "charts": [_describe_chart(chart) for chart in sheet._charts],
            }
            for sheet in workbook.worksheets
        ]
    finally:
        workbook.close()


def _describe_outcome(worker, path, signals):
    metadata = worker.completion_metadata
    result = worker.export_run_result

    def normalize(text):
        return text.replace(str(path), "<workbook>").replace(str(path.parent), "<tmp>")

    return {
        "local_outcome": metadata["local_export_outcome"],
        "status": result.status.value,
        "signals": signals,
        "artifacts": {item.artifact_id: item.status.value for item in result.artifacts},
        "locations": {item.artifact_id: normalize(item.location) for item in result.artifacts if item.location},
        "warnings": {key: [normalize(warning) for warning in metadata.get(key, ())] for key in WARNING_FIELDS},
    }


def _describe_plot_observability(worker):
    summary = worker.completion_metadata["chart_observability_summary"]
    cardinality = {key: value for key, value in summary["high_header_cardinality_scenario"].items() if key != "timings_s"}
    renderer = summary["backend_diagnostics"]["chart_renderer"]
    return {
        "chart_backend_distribution": summary["chart_backend_distribution"],
        "per_chart_type_backend_distribution": summary["per_chart_type_backend_distribution"],
        "high_header_cardinality_scenario": cardinality,
        "backend_selection": {
            key: value for key, value in renderer.items()
            if key == "selected_mode" or key.endswith("effective_backend")
        },
    }


def _build_export_runner(tmp_path, monkeypatch):
    monkeypatch.setenv("METROLIZA_CHART_RENDERER_BACKEND", "matplotlib")
    monkeypatch.setenv("METROLIZA_EXPORT_CHART_MP", "0")
    monkeypatch.setenv("METROLIZA_PLOTSTATS_EXPORT_CHARTS", "0")
    database, assignments = build_headless_report_analysis_fixture(tmp_path)

    def run(path, *, target="excel_xlsx", cancel=False, group_analysis_level="standard"):
        request = ExportRequest(
            AppPaths(database, str(path)),
            ExportOptions(
                # The local case already exercises the slower raster chart path.
                export_target=target, generate_summary_sheet=target == "excel_xlsx",
                group_analysis_level=group_analysis_level, chart_worker_count=1,
            ),
            filter_query=build_measurement_filter_query(ax_values=("X",)),
            grouping_df=validate_grouping_assignments(assignments),
            replace_outputs=(OutputConsent.for_path(path),) if cancel else (),
        )
        worker = export_data_thread.ExportDataThread(request)
        signals = []
        worker.completed.connect(lambda: signals.append("completed"))
        worker.canceled.connect(lambda: signals.append("canceled"))
        worker.error_occurred.connect(lambda _: signals.append("error"))
        if cancel:
            run_pipeline = worker.run_export_pipeline

            def cancel_after_writer_open(writer):
                worker.stop_exporting()
                return run_pipeline(writer)

            worker.run_export_pipeline = cancel_after_writer_open
        worker.run()
        return worker, _describe_outcome(worker, path, signals)

    return run


def _characterize_exporter_seam(tmp_path, monkeypatch):
    run = _build_export_runner(tmp_path, monkeypatch)
    workbook_path = tmp_path / "report.xlsx"
    worker, completed = run(workbook_path)
    workbook = _describe_workbook(workbook_path)
    completed["plot_observability"] = _describe_plot_observability(worker)
    chart_types = completed["plot_observability"]["per_chart_type_backend_distribution"]
    completed["summary_plot_counts"] = {kind: sum(item["counts"].values()) for kind, item in chart_types.items()}

    canceled_path = tmp_path / "canceled.xlsx"
    previous_workbook = workbook_path.read_bytes()
    canceled_path.write_bytes(previous_workbook)
    _, canceled = run(canceled_path, cancel=True)
    canceled["previous_workbook_preserved"] = canceled_path.read_bytes() == previous_workbook
    canceled["staged_workbooks_remaining"] = len(list(tmp_path.glob(".metroliza-workbook-*.xlsx")))

    fallback_path = tmp_path / "fallback.xlsx"
    conversion_inputs = []

    def fail_conversion(path, **_kwargs):
        conversion_inputs.append((Path(path), Path(path).read_bytes()))
        raise GoogleDriveExportError("Synthetic network failure")

    monkeypatch.setattr(export_data_thread, "upload_and_convert_workbook", fail_conversion)
    fallback_worker, fallback = run(fallback_path, target="google_sheets_drive_convert")
    fallback["reason"] = fallback_worker.completion_metadata["fallback_reason"]
    fallback["message"] = fallback_worker.completion_metadata["fallback_message"].replace(
        str(fallback_path), "<workbook>",
    )
    assert conversion_inputs == [(fallback_path, fallback_path.read_bytes())]
    assert _describe_workbook(fallback_path) == [sheet for sheet in workbook if not sheet["name"].endswith("_summary")]

    return {"workbook": workbook, "completed": completed, "canceled": canceled, "fallback": fallback}


def _characterize_summary_warning(tmp_path, monkeypatch, *, grouped):
    run = _build_export_runner(tmp_path, monkeypatch)
    exporter = export_data_thread.ExportDataThread
    build_iqr_payload = exporter._build_iqr_plot_payload
    fail_next_iqr = True

    def fail_first_iqr(self, *args, **kwargs):
        nonlocal fail_next_iqr
        if fail_next_iqr:
            fail_next_iqr = False
            raise ValueError("Synthetic IQR payload failure")
        return build_iqr_payload(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(exporter, "_build_iqr_plot_payload", fail_first_iqr)
        path = tmp_path / "summary-warning.xlsx"
        worker, outcome = run(path, group_analysis_level="standard" if grouped else "off")
    outcome["summary_sheet_warning_details"] = worker.completion_metadata["summary_sheet_warning_details"]
    return {"outcome": outcome, "workbook": _describe_workbook(path)}


def _assert_provenance(provenance, workbook):
    assert provenance["baseline_sha"] == "27616278c6e34f6a7a0cc6aa1548487f7db49632"
    assert provenance["baseline_dev_sha"] == "5ea452e67fb52833f24d7e91d6480cd29aac38d6"
    assert provenance["pre_extraction_sha"] == "f438a5ec77e28a2ae0be45453aa271d1f21c342d"
    assert provenance["immediate_post_extraction_sha"] == "f34f3e78bf977df034fe9fc729934fb29da3f6d2"
    assert provenance["entry_point"] == "ExportDataThread.run()"
    assert provenance["pre_extraction_vs_baseline"] == "different"
    assert provenance["pre_extraction_vs_immediate_post_extraction"] == {
        "standard": "equal", "summary_warning": "equal", "isolated_summary_warning": "equal",
    }
    assert provenance["replay"]["cwd"] == "/tmp"
    assert provenance["replay"]["variables"].keys() == {"harness", "checkout", "python", "output"}
    assert provenance["replay"]["command"] == REPLAY_COMMAND
    historical = {
        "Group Analysis": (
            [26, 15], {"A5:O6": [2, 15], "A17:O19": [3, 15], "A22:O23": [2, 15]},
            [(933, 1355, "7d6a87299571b84af2f427c72fc468b3688aa834"),
             (934, 1378, "c4144247468d16c954b5e5e7f68cb33ecd9c2308"),
             (934, 1414, "b49ebeb22dbcadca722d81ed424770e2c1137a60"),
             (933, 1431, "a9d3744ff66e02a68281bcfd505f95ed8c27e02d")],
        ),
        "REPORT SCOPE": (
            [24, 2], {"A1:B24": [24, 2]},
            [(934, 1398, "8709d831b5f99f994c877e7440d9776adfa9182a")],
        ),
    }
    differences = provenance["pre_extraction_vs_baseline_workbook_differences"]
    assert differences.keys() == historical.keys()
    sheets = {sheet["name"]: sheet for sheet in workbook}
    for name, (old_shape, old_tables, features) in historical.items():
        difference = differences[name]
        sheet = sheets[name]
        assert difference["shape"] == {"pre_extraction": old_shape, "baseline": sheet["shape"]}
        assert difference["tables_removed"] == {
            key: value for key, value in old_tables.items() if key not in sheet["tables"]
        }
        assert difference["tables_added"] == {
            key: value for key, value in sheet["tables"].items() if key not in old_tables
        }
        assert [(item["issue"], item["pr"], item["sha"]) for item in difference["features"]] == features
        assert all(item["effect"].strip() for item in difference["features"])


def test_exporter_seam_matches_current_baseline(tmp_path, monkeypatch, qapplication_session):
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    observed = _characterize_exporter_seam(tmp_path, monkeypatch)
    _assert_provenance(baseline["provenance"], observed["workbook"])
    assert observed == {key: value for key, value in baseline.items() if key != "provenance"}


def _main():
    parser = argparse.ArgumentParser(description="Replay #903 through the selected checkout's exporter.")
    parser.add_argument("checkout", type=Path, help="Checkout whose src directory is first on PYTHONPATH")
    parser.add_argument("output", type=Path, help="Path for the normalized JSON")
    args = parser.parse_args()
    expected_module = args.checkout.resolve() / "src/metroliza/exporting/export_data_thread.py"
    actual_module = Path(export_data_thread.__file__).resolve()
    if actual_module != expected_module:
        parser.error(f"loaded {actual_module}, expected {expected_module}")

    from PyQt6.QtWidgets import QApplication

    with TemporaryDirectory(prefix="metroliza-903-") as directory, MonkeyPatch.context() as patch:
        root = Path(directory)
        patch.setenv("XDG_CONFIG_HOME", directory)
        app = QApplication([])
        standard_dir, grouped_dir, isolated_dir = (root / name for name in ("standard", "grouped", "isolated"))
        for case_dir in (standard_dir, grouped_dir, isolated_dir):
            case_dir.mkdir()
        observed = {
            "standard": _characterize_exporter_seam(standard_dir, patch),
            "summary_warning": _characterize_summary_warning(grouped_dir, patch, grouped=True),
            "isolated_summary_warning": _characterize_summary_warning(isolated_dir, patch, grouped=False),
        }
        app.quit()
    args.output.write_text(json.dumps(observed, indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    _main()
