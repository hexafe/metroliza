"""Synthetic Reports-persistence to export acceptance checks for #1089."""

from __future__ import annotations

from contextlib import closing
from html.parser import HTMLParser
import json
import os
import sqlite3
from statistics import fmean
import zipfile

import pytest
from openpyxl import load_workbook
from openpyxl.utils.cell import range_boundaries
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QDialog, QInputDialog

from metroliza.analytics.group_analysis_service import build_group_analysis_payload
from metroliza.app.version import VERSION_LABEL
from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest
from metroliza.exporting.export_outcomes import ExportRunStatus
from metroliza.reports.report_repository import ReportRepository
from metroliza.reports.report_query_service import build_measurement_filter_query
from metroliza.reports.report_schema import ensure_report_schema
from metroliza.ui.data_grouping import DataGrouping
from metroliza.exporting.export_data_thread import ExportDataThread
from metroliza.shared.capability_provenance import CAPABILITY_METHOD_VERSION
from tests.report_analysis_fixtures import persist_typed_value_controls, write_reference_pdfs


_APP = None


def _persist_report(repository, root, *, number, reference, header="FEATURE_1", ax="X", meas=10.1, sample_number=None):
    source = root / f"public-synthetic-{number}.pdf"
    source.write_bytes(f"public-synthetic-report-{number}".encode())
    repository.persist_parsed_report(
        source_path=source,
        parser_id="cmm",
        parser_version="1.0",
        template_family="cmm_pdf_header_box",
        template_variant="cmm_pdf_header_box_serial_variant",
        parse_status="parsed_with_warnings",
        metadata={
            "reference": reference,
            "reference_raw": reference,
            "report_date": f"2024-01-0{number}",
            "part_name": f"Part {number}",
            "revision": "A",
            "sample_number": str(number) if sample_number is None else sample_number,
            "sample_number_kind": "explicit_sample_number",
            "stats_count_raw": str(number),
            "stats_count_int": number,
            "operator_name": "Operator A",
            "comment": None,
        },
        measurements=[{
            "page_number": 1,
            "row_order": 1,
            "header": header,
            "section_name": header,
            "feature_label": header,
            "characteristic_name": "LOC",
            "characteristic_family": "LOC",
            "description": "Synthetic feature",
            "ax": ax,
            "nominal": 10.0,
            "tol_plus": 0.5,
            "tol_minus": -0.5,
            "bonus": 0.0,
            "meas": meas,
            "dev": meas - 10.0,
            "outtol": 0.0,
            "is_nok": False,
            "status_code": "ok",
        }],
        candidates=[],
        warnings=[],
        metadata_version="report_metadata_v1",
        metadata_profile_id="cmm_pdf_header_box",
        metadata_profile_version="1",
        page_count=1,
        measurement_count=1,
        has_nok=False,
        nok_count=0,
        metadata_confidence=0.5,
        identity_hash=f"synthetic-identity-{number}",
    )


def _fixture_db(tmp_path):
    db_path = tmp_path / "public-synthetic.sqlite"
    ensure_report_schema(str(db_path))
    repository = ReportRepository(str(db_path))
    for number, reference in ((1, None), (2, ""), (3, "REF-3")):
        _persist_report(
            repository,
            tmp_path,
            number=number,
            reference=reference,
            header="FEATURE_B" if number == 2 else "FEATURE_A",
            ax="Y" if number == 2 else "X",
            meas=10.0 + number / 10,
        )
    return db_path


def _workbook_parts(path):
    with zipfile.ZipFile(path) as workbook:
        return sorted(workbook.namelist())


class _MeasurementPlots(HTMLParser):
    def __init__(self):
        super().__init__()
        self.specs = {}

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        key = attributes.get("data-dashboard-chart-key", "")
        if tag == "div" and key.startswith("section-") and key.endswith(":chart-01"):
            assert key not in self.specs
            self.specs[key] = json.loads(attributes["data-plotly-spec-light"])


def _series_values(sheet, series):
    reference = series.val.numRef.f.partition("!")[2]
    first_col, first_row, last_col, last_row = range_boundaries(reference)
    assert first_col == last_col
    return tuple(sheet.cell(row, first_col).value for row in range(first_row, last_row + 1))


def _assert_published_measurement_parity(workbook_path, content, unreferenced_report):
    charts = _MeasurementPlots()
    charts.feed(content)
    assert set(charts.specs) == {"section-001:chart-01", "section-002:chart-01"}
    workbook = load_workbook(workbook_path, data_only=True)
    tolerance = {"rel": 1e-6, "abs": 1e-12}
    try:
        for sheet_name, chart_key, expected, blanks in (
            ("REF-SHARED", "section-001:chart-01", (10.01, 10.07), 2),
            (unreferenced_report, "section-002:chart-01", (9.94,), 0),
        ):
            sheet = workbook[sheet_name]
            chart, = sheet._charts
            readings, upper, lower = chart.series
            spec = charts.specs[chart_key]
            traces = {trace["name"].partition("=")[0]: trace["y"] for trace in spec["data"]}
            assert readings.title.strRef.strCache.pt[0].v == spec["layout"]["yaxis"]["title"]["text"] == "SMOKE FEATURE - X"
            workbook_readings = _series_values(sheet, readings)
            assert workbook_readings[:len(expected)] == pytest.approx(expected, **tolerance)
            assert workbook_readings[len(expected):] == (None,) * blanks
            assert traces["Points"] == pytest.approx(expected, **tolerance)
            assert traces["Mean"] == pytest.approx((fmean(expected),) * 2, **tolerance)
            assert _series_values(sheet, upper) == pytest.approx((10.1,) * len(workbook_readings), **tolerance)
            assert _series_values(sheet, lower) == pytest.approx((9.9,) * len(workbook_readings), **tolerance)
            assert traces["USL"] == pytest.approx((10.1, 10.1), **tolerance)
            assert traces["LSL"] == pytest.approx((9.9, 9.9), **tolerance)
            assert sheet["B4"].value == pytest.approx(traces["USL"][0], **tolerance)
            assert sheet["B5"].value == pytest.approx(traces["LSL"][0], **tolerance)
            assert sheet["D2"].value == pytest.approx(fmean(expected), **tolerance)
            assert sheet["D7"].value == len(expected)
        return tuple(workbook.sheetnames), charts.specs
    finally:
        workbook.close()


def test_reports_import_filter_grouping_and_published_output_scope(tmp_path, monkeypatch, qapplication_session):
    import html
    from pathlib import Path
    from xml.etree import ElementTree
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QFileDialog, QMessageBox
    from metroliza.app.analysis_history import capture_source_stamp
    from metroliza.ui import export_dialog
    from metroliza.ui.parsing_dialog import ParsingDialog
    from tests.qt_key_input import activate_for_key
    from tests.test_report_planner_integration import wait_until

    app = qapplication_session
    expected_platform = os.environ.get("METROLIZA_EXPECT_QT_PLATFORM", "").strip()
    if expected_platform:
        assert app.platformName().casefold() == expected_platform.casefold()
    source = tmp_path / "source"
    references, dates = write_reference_pdfs(source)
    database = tmp_path / "reports.sqlite"
    workbook_path = tmp_path / "reports.xlsx"
    monkeypatch.setattr(QMessageBox, "information", lambda *_args: None)
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: None)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_args: (str(workbook_path), ""))
    monkeypatch.setattr(export_dialog.ExportDialog, "_load_dialog_config", lambda self: {"selected_preset": "full_report"})
    monkeypatch.setattr(export_dialog, "save_export_dialog_config", lambda *_args: None)
    completion = []
    monkeypatch.setattr(export_dialog, "show_export_result_message", lambda *_args, **kwargs: completion.append(kwargs))

    parser = ParsingDialog(directory=str(source), db_file=str(database))
    parser.show()
    export = None
    try:
        QTest.keyClick(parser.scan_button, Qt.Key.Key_Space)
        wait_until(app, parser.pdf_workers_idle)
        model = parser.report_planner.model
        assert model.rowCount() == 3
        reference_column = model.column_for_field("reference")
        for row in range(model.rowCount()):
            filename = Path(model.item_at(row).source_path).name
            assert model.setData(model.index(row, reference_column), references[filename])
        QTest.keyClick(parser.parse_button, Qt.Key.Key_Space)
        wait_until(app, parser.pdf_workers_idle, parse_dialog=parser)
        with closing(sqlite3.connect(database)) as connection:
            assert connection.execute("SELECT count(*) FROM report_measurements").fetchone()[0] == 3
            assert connection.execute("SELECT COUNT(*) FROM report_metadata WHERE reference IS NULL OR reference = ''").fetchone()[0] == 1
            imported_sources = connection.execute(
                "SELECT report_id, parser_id, file_name FROM vw_report_overview"
            ).fetchall()
        report_ids = {filename: report_id for report_id, _, filename in imported_sources}
        assert report_ids.keys() == references.keys()
        unreferenced_report = f"Report {report_ids['source-3.pdf']} (no reference)"
        repo = ReportRepository(str(database))
        for filename, report_id in report_ids.items():
            repo.update_report_metadata_fields(report_id, {"report_date": dates[filename]})
        # An additional stored Y measurement must stay outside the selected X analysis.
        _persist_report(repo, tmp_path, number=4, reference="REF-EXCLUDED", ax="Y")
        persist_typed_value_controls(tmp_path, database)

        export = export_dialog.ExportDialog(db_file=str(database))
        records = []
        export.analysis_completed.connect(records.append)
        export.select_excel_file()
        export.open_filter_window()
        filters = export.filter_window
        wait_until(app, lambda: not filters._values_loading)
        filters.ax_list.findItems("X", Qt.MatchFlag.MatchExactly)[0].setSelected(True)
        QTest.keyClick(filters.apply_button, Qt.Key.Key_Space)
        assert export.filter_state.ax_values == ("X",)

        export.open_grouping_window()
        grouping = export.grouping_window
        wait_until(app, lambda: not grouping.is_loading_grouping())
        user_role = Qt.ItemDataRole.UserRole
        known_reference_row = next(row for row in range(grouping.reference_list.count())
                                   if grouping.reference_list.item(row).data(user_role) == "REF-SHARED")
        grouping.reference_list.setCurrentRow(known_reference_row)
        assert grouping.part_list.count() == 3
        assert grouping.part_list.accessibleName() == "Parts in selected reference"
        activate_for_key(app, grouping.part_search_input)
        QTest.keyClick(grouping.part_search_input, Qt.Key.Key_Tab)
        assert grouping.part_list.hasFocus()
        group_keys = grouping.df.set_index("REPORT_ID")["GROUP_KEY"]
        for filename, name in (("source-1.pdf", "Batch A"), ("source-2.pdf", "Batch B")):
            grouping.part_list.clearSelection()
            group_key = group_keys.at[report_ids[filename]]
            part = next(grouping.part_list.item(row) for row in range(grouping.part_list.count())
                        if grouping.part_list.item(row).data(user_role) == group_key)
            part.setSelected(True)
            monkeypatch.setattr(QInputDialog, "getText", lambda *_args, label=name, **_kwargs: (label, True))
            grouping.create_group()
        QTest.keyClick(grouping.use_grouping_button, Qt.Key.Key_Space)

        submitted_stamp = capture_source_stamp(database)
        QTest.keyClick(export.export_button, Qt.Key.Key_Space)
        wait_until(app, lambda: export.export_thread is None)
        assert len(records) == 1
        assert records[0]["source"] == str(database)
        assert records[0]["source_stamp"] == submitted_stamp
        assert records[0]["kind"] == "reports"
        revisions = records[0]["extensions"]
        assert {item.kind for item in revisions} == {"parser", "analysis", "report"}
        assert {item.id for item in revisions if item.kind == "parser"} == (
            {parser_id for _, parser_id, _ in imported_sources} | {"synthetic-value-states"}
        )
        assert records[0]["settings"]["Filters"] == "AX: X"
        assert "Batch A" in records[0]["settings"]["Grouping"]
        workbook, dashboard, assets = map(Path, records[0]["artifacts"])
        assert workbook == workbook_path and dashboard == tmp_path / "reports_dashboard.html"
        assert assets.is_dir() and assets.parent == dashboard.parent

        from metroliza.app.analysis_history import record_analysis
        saved = record_analysis(records[0], directory=tmp_path / "history")
        manifest = saved["manifest"]
        assert manifest["run_id"] == records[0]["manifest"]["run_id"] == saved["run_id"]
        assert manifest["import_versions_sha256"] and manifest["config_sha256"]
        assert manifest["stage_seconds"] and manifest["elapsed_seconds"] > 0
        assert {item["type"] for item in manifest["artifacts"]} >= {"xlsx", "html", "resource"}
        assert "Batch A" not in str(manifest)

        result = load_workbook(workbook)
        try:
            headings, *rows = result["MEASUREMENTS"].values
            assert len(rows) == 5
            assert {row[headings.index("AX")] for row in rows} == {"X"}
            typed_readings = [row[headings.index("MEAS")] for row in rows
                              if row[headings.index("PARSER_ID")] == "synthetic-value-states"]
            assert typed_readings == [None, None]
            assert (result["REF-SHARED"]["B4"].value, result["REF-SHARED"]["B5"].value) == ("=(B1+B2)", "=(B1+B3)")
            assert sum(bool(result[sheet]._charts) for sheet in result.sheetnames) >= 2
            assert any(name.endswith("_summary") for name in result.sheetnames)
            assert "Group Analysis" not in result.sheetnames  # Manual companion analysis is in HTML.
            scope_rows = tuple(result["REPORT SCOPE"].values)
            scope = dict(scope_rows)
            assert not any(key.startswith("Recipe ") for key in scope)
            warnings = tuple(value for label, value in scope_rows if label == "Warning")
            assert scope["Source database"] == database.name
            assert scope["Filters"] == "AX: X"
            assert "Batch B" in scope["Grouping"]
            # The scope counts selected rows, while chart samples count finite values.
            assert scope["Analysed measurement rows"] == "5"
            assert scope["Analysis method"] == "Reports measurements by reference or report, header and axis"
            assert scope["Analysis method version"] == "1"
            assert scope["Group Analysis effective scope"] == "Single Reference"
            assert scope["Selected source reports"] == "4"
            expected_parsers = {parser_id for _, parser_id, _ in imported_sources} | {"synthetic-value-states"}
            assert scope["Parser IDs"] == ", ".join(sorted(expected_parsers))
            assert scope["Data through (report date)"] == "2026-05-04"
            assert manifest["data_through"] == scope["Data through (report date)"]
            assert scope["Metroliza version"] == VERSION_LABEL
            assert any("without a reference" in warning for warning in warnings)
            assert not any(warning.startswith("Summary chart") for warning in warnings)
        finally:
            result.close()
        content = dashboard.read_text(encoding="utf-8")
        assert "report-scope-title" in content and "Group comparison" in content
        assert "<dt>Recipe " not in content
        assert content.count('<span class="pill">Sample size: 2</span>') == 1
        assert content.count('<span class="pill">Sample size: 1</span>') == 1
        pairwise_html = content.split('<div class="subsection-title">Pairwise comparisons</div>', 1)[1]
        table_markup = pairwise_html[pairwise_html.index("<table"):pairwise_html.index("</table>") + len("</table>")]
        table = ElementTree.fromstring(table_markup)
        headers = [cell.text for cell in table.findall("thead/tr/th")]
        pair, = table.findall("tbody/tr")
        comparison = dict(zip(headers, [cell.text for cell in pair], strict=True))
        assert (comparison["Group A"], comparison["Group B"]) == ("Batch A", "Batch B")
        assert comparison["Test Used"] == "insufficient_n"
        assert comparison["P Value"] is None and "LOW N" in comparison["Flags"]
        preview = export.last_result_row.summary.text()
        assert "Group Analysis preview · one pair" in preview
        assert "SMOKE FEATURE - X" in preview
        assert f"Batch A (N={comparison['N A']}) vs Batch B (N={comparison['N B']})" in preview
        assert "LOW N" in preview
        assert "Open dashboard and choose Group comparison for full evidence." in preview
        assert export.last_result_row.summary.textFormat() == Qt.TextFormat.PlainText
        assert export.last_result_row.summary.accessibleName() == "Last export summary"
        accessible_preview = export.last_result_row.summary.accessibleDescription()
        assert accessible_preview.startswith("Group Analysis preview · one pair")
        assert preview.endswith(accessible_preview)
        measurement_structure = _assert_published_measurement_parity(workbook, content, unreferenced_report)
        assert len(completion) == 1
        gui_scope = completion[0]["report_scope_text"]
        for field in ("Source database", "Report scope", "Filters", "Grouping", "Analysed measurement rows",
                      "Analysis method", "Analysis method version", "Capability method version",
                      "Group Analysis effective scope",
                      "Selected source reports", "Parser IDs",
                      "Data through (report date)",
                      "Metroliza version"):
            expected = scope[field]
            assert f"<dt>{field}</dt><dd>{html.escape(expected)}</dd>" in content
            assert f"{field} — {expected}" in gui_scope
            assert str(records[0]["settings"][field]) == expected
        gui_warnings = tuple(line.removeprefix("- ") for line in gui_scope.partition("Analysis warnings\n")[2].splitlines())
        assert gui_warnings == warnings
        for warning in warnings:
            assert f"<li>{html.escape(warning)}</li>" in content
        assert "REF-EXCLUDED" not in content
        assert any(assets.glob("*.png"))

        workbook_path = tmp_path / "reports-repeat.xlsx"
        export.select_excel_file()
        QTest.keyClick(export.export_button, Qt.Key.Key_Space)
        wait_until(app, lambda: export.export_thread is None)
        assert len(records) == len(completion) == 2
        assert records[1]["manifest"]["run_id"] != manifest["run_id"]
        assert records[1]["manifest"]["config_sha256"] == manifest["config_sha256"]
        repeated_workbook, repeated_dashboard, _ = map(Path, records[1]["artifacts"])
        assert repeated_workbook == workbook_path
        repeated_content = repeated_dashboard.read_text(encoding="utf-8")
        assert _workbook_parts(repeated_workbook) == _workbook_parts(workbook)
        assert _assert_published_measurement_parity(
            repeated_workbook, repeated_content, unreferenced_report,
        ) == measurement_structure
    finally:
        for worker in (parser.preflight_thread, parser.parse_thread, parser.metadata_thread,
                       export.export_thread if export is not None else None):
            if worker is not None:
                worker.wait(20000)
        app.processEvents()
        if export is not None:
            export.close()
        parser.close()


def test_report_scope_schema_revisions_require_the_analysed_population(tmp_path):
    from dataclasses import replace
    from metroliza.exporting.contracts import RecipeExportIdentity
    from metroliza.exporting.report_export_context import freeze_report_export_scope

    request = ExportRequest(AppPaths(str(tmp_path / 'report.sqlite'), str(tmp_path / 'output.xlsx')), ExportOptions())
    selection = (("Selected source reports", 1),)
    before = dict(freeze_report_export_scope(request, {}, measurement_rows=None,
                                             effective_group_scope=None, selection=selection).entries)
    without_selection = dict(freeze_report_export_scope(request, {}, measurement_rows=0,
                                                        effective_group_scope=None).entries)
    after = dict(freeze_report_export_scope(request, {}, measurement_rows=0,
                                            effective_group_scope=None, selection=selection).entries)
    assert before["Report scope schema"] == 1
    assert "Analysis method version" not in before
    assert "Capability method version" not in before
    assert "Selected source reports" not in before
    assert without_selection["Report scope schema"] == 2
    assert without_selection["Analysis method version"] == 1
    assert without_selection["Capability method version"] == CAPABILITY_METHOD_VERSION
    assert "Selected source reports" not in without_selection
    assert after["Report scope schema"] == 3
    assert after["Analysed measurement rows"] == 0 and after["Analysis method version"] == 1
    assert after["Selected source reports"] == 1

    recipe = replace(request, recipe_identity=RecipeExportIdentity("reports_excel_main", 1, 1))
    cases = ((None, selection, before), (0, (), without_selection), (0, selection, after))
    for rows, selected, manual_scope in cases:
        scope = freeze_report_export_scope(recipe, {}, measurement_rows=rows,
                                           effective_group_scope=None, selection=selected)
        assert dict(scope.entries) == {
            **manual_scope,
            "Report scope schema": 4,
            "Recipe ID": "reports_excel_main",
            "Recipe format version": 1,
            "Recipe method version": 1,
        }


def test_snapshot_dates_mark_unavailable_dates_before_claiming_data_through():
    from metroliza.exporting.report_export_context import report_selection_from_snapshot

    with closing(sqlite3.connect(':memory:')) as connection:
        connection.execute('CREATE TEMP TABLE selected (REPORT_ID, DATE, PARSER_ID)')
        connection.executemany('INSERT INTO selected VALUES (?, ?, ?)', [
            (1, '2026-05-03', 'cmm'), (2, '2026-05-04T12:00:00', 'cmm'),
            (3, '2027-02-30', 'cmm'), (4, None, 'cmm'),
        ])
        report_scope = dict(report_selection_from_snapshot(connection, 'selected'))
    assert report_scope["Selected source reports"] == 4
    assert report_scope["Data through (report date)"] == "2026-05-03 (other report dates unavailable)"


@pytest.mark.parametrize('approved', [False, True])
def test_unavailable_provenance_keeps_the_frozen_snapshot(tmp_path, monkeypatch, approved):
    from metroliza.exporting import export_data_thread as runtime

    def unavailable(*args):
        raise sqlite3.OperationalError('simulated summary failure')

    monkeypatch.setattr(runtime, 'report_selection_from_snapshot', unavailable)
    request = ExportRequest(AppPaths(':memory:', str(tmp_path / 'output.xlsx')), ExportOptions())
    thread = ExportDataThread(request)
    thread._approved_report_ids = (1,) if approved else ()
    thread.filter_query = 'SELECT * FROM source_rows'
    with closing(sqlite3.connect(':memory:')) as connection:
        thread._db_connection = connection
        connection.execute('CREATE TABLE source_rows (REPORT_ID, REFERENCE, HEADER, AX, MEAS)')
        connection.execute("INSERT INTO source_rows VALUES (1, 'R1', 'H1', 'X', 12)")
        thread._prepare_export_snapshot()
        try:
            assert thread._snapshot_table_name and thread._report_selection == ()
            connection.execute('UPDATE source_rows SET MEAS = 13')
            assert connection.execute(thread._active_export_query).fetchone()[-1] == 12
        finally:
            thread._cleanup_export_snapshot()


def test_reports_export_keeps_formula_like_sample_numbers_literal(tmp_path):
    database = tmp_path / "reports.sqlite"
    ensure_report_schema(str(database))
    sample_number = "{=2}"
    _persist_report(
        ReportRepository(str(database)), tmp_path, number=1, reference="REF-LITERAL",
        sample_number=sample_number,
    )
    workbook_path = tmp_path / "reports.xlsx"
    ExportDataThread(ExportRequest(
        paths=AppPaths(db_file=str(database), excel_file=str(workbook_path)),
        options=ExportOptions(generate_summary_sheet=False),
    )).run()

    workbook = load_workbook(workbook_path)
    try:
        worksheet = workbook["REF-LITERAL"]
        assert worksheet["B22"].value == sample_number
        assert worksheet["B22"].data_type == "s"
        assert worksheet["D2"].value == "=ROUND(AVERAGE(C22:C22), 3)"
        assert worksheet["D7"].value == "=COUNT(C22:C22)"
        raw_header, raw_data = workbook["MEASUREMENTS"].values
        assert raw_data[raw_header.index("SAMPLE_NUMBER")] == sample_number
    finally:
        workbook.close()


def test_missing_reference_reports_keep_analytical_workbook_and_dashboard(tmp_path):
    db_path = _fixture_db(tmp_path)
    with closing(sqlite3.connect(db_path)) as connection:
        assert connection.execute("SELECT COUNT(*) FROM report_measurements").fetchone()[0] == 3
        assert connection.execute(
            "SELECT COUNT(*) FROM report_metadata WHERE reference IS NULL OR TRIM(reference) = ''"
        ).fetchone()[0] == 2

    workbook_path = tmp_path / "public-synthetic.xlsx"
    request = ExportRequest(
        paths=AppPaths(db_file=str(db_path), excel_file=str(workbook_path)),
        options=ExportOptions(generate_summary_sheet=True, generate_html_dashboard=True),
    )
    thread = ExportDataThread(request)
    thread.run()

    assert workbook_path.exists()
    parts = _workbook_parts(workbook_path)
    assert len([part for part in parts if part.startswith("xl/charts/chart")]) == 3
    workbook = load_workbook(workbook_path)
    assert workbook["MEASUREMENTS"].max_row == 4
    raw_rows = list(workbook['MEASUREMENTS'].values)
    reference_index = raw_rows[0].index('REFERENCE')
    raw_references = [row[reference_index] for row in raw_rows[1:]]
    assert raw_references.count('REF-3') == 1
    assert sum(value in (None, '') for value in raw_references) == 2
    assert sum(bool(workbook[sheet]._charts) for sheet in workbook.sheetnames) == 3
    assert "Sheet" not in workbook.sheetnames
    assert any(name.startswith("Report 1") for name in workbook.sheetnames)
    assert any(name.startswith("Report 2") for name in workbook.sheetnames)
    assert thread.completion_metadata["html_dashboard_path"]
    assert thread.completion_metadata["html_dashboard_section_count"] == 3
    assert thread.completion_metadata["html_dashboard_chart_count"] > 0


def test_grouping_can_select_and_apply_two_named_groups_to_export(tmp_path, monkeypatch):
    global _APP
    db_path = _fixture_db(tmp_path)
    _persist_report(
        ReportRepository(str(db_path)), tmp_path, number=4,
        reference='REF-3', header='FEATURE_A', ax='X', meas=10.4,
    )
    _APP = QApplication.instance() or _APP or QApplication([])
    app = _APP

    class Parent(QDialog):
        def __init__(self):
            super().__init__()
            self.df_for_grouping = None
            self.grouping_applied = False

        def set_df_for_grouping(self, frame):
            self.df_for_grouping = frame

        def set_grouping_applied(self, applied):
            self.grouping_applied = applied

    parent = Parent()
    dialog = DataGrouping(parent=parent, db_file=str(db_path))
    try:
        assert len(dialog.df) == 4
        assert dialog.reference_list.count() == 3
        for index in range(dialog.reference_list.count()):
            dialog.reference_list.setCurrentRow(index)
            app.processEvents()
            assert dialog.part_list.count() >= 1
        for report_number, group_name in ((1, "Alpha"), (3, "Alpha"), (4, "Beta")):
            target_key = dialog.df.loc[dialog.df['REPORT_ID'] == report_number, 'GROUP_KEY'].iloc[0]
            for index in range(dialog.reference_list.count()):
                dialog.reference_list.setCurrentRow(index)
                app.processEvents()
                for part_index in range(dialog.part_list.count()):
                    if dialog.part_list.item(part_index).data(Qt.ItemDataRole.UserRole) == target_key:
                        dialog.part_list.setCurrentRow(part_index)
                        break
                else:
                    continue
                break
            else:
                raise AssertionError(f"Report {report_number} unavailable for grouping")
            monkeypatch.setattr(QInputDialog, "getText", lambda *_a, _name=group_name, **_k: (_name, True))
            dialog.create_group()
        dialog.use_grouping()
        assert parent.grouping_applied is True
        assert parent.df_for_grouping is not None
        assigned = parent.df_for_grouping.set_index('REPORT_ID')['GROUP'].to_dict()
        assert assigned[1] == 'Alpha'
        assert assigned[3] == 'Alpha'
        assert assigned[4] == 'Beta'

        workbook_path = tmp_path / 'grouped.xlsx'
        request = ExportRequest(
            paths=AppPaths(db_file=str(db_path), excel_file=str(workbook_path)),
            options=ExportOptions(generate_html_dashboard=True, group_analysis_level='standard'),
            grouping_df=parent.df_for_grouping,
        )
        thread = ExportDataThread(request)
        captured = {}
        original_write = thread._write_html_dashboard_if_requested

        def capture_group_payload():
            original_write()
            captured['group_analysis'] = thread._html_group_analysis_payload

        thread._write_html_dashboard_if_requested = capture_group_payload
        thread.run()
        assert workbook_path.exists()
        workbook = load_workbook(workbook_path)
        assert workbook['MEASUREMENTS'].max_row == 5
        assert sum(bool(workbook[sheet]._charts) for sheet in workbook.sheetnames) == 3
        assert not any(sheet.endswith('_summary') for sheet in workbook.sheetnames)
        assert thread.completion_metadata['html_dashboard_section_count'] == 3
        assert captured['group_analysis']['diagnostics']['group_count'] >= 2
        assert captured['group_analysis']['metric_rows'], captured['group_analysis']
        assert thread.completion_metadata['group_analysis_completed'] is True
        assert thread.export_run_result.status is ExportRunStatus.COMPLETE_WITH_OMISSIONS
        assert 'without a reference' in thread.completion_metadata['group_analysis_warnings'][0]
        dashboard = (tmp_path / 'grouped_dashboard.html').read_text(encoding='utf-8')
        assert 'Alpha' in dashboard and 'Beta' in dashboard

        complete_path = tmp_path / 'complete-groups.xlsx'
        complete_thread = ExportDataThread(
            ExportRequest(
                paths=AppPaths(db_file=str(db_path), excel_file=str(complete_path)),
                options=ExportOptions(generate_html_dashboard=True, group_analysis_level='standard'),
                filter_query=build_measurement_filter_query(reference_values=('REF-3',)),
                grouping_df=parent.df_for_grouping,
            )
        )
        complete_thread.run()
        assert complete_thread.export_run_result.status is ExportRunStatus.COMPLETE
        assert complete_thread.completion_metadata['html_dashboard_section_count'] == 1
        assert load_workbook(complete_path)['MEASUREMENTS'].max_row == 3
    finally:
        dialog.close()
        parent.close()


def _equal_measurement_group_rows(groups, references=("REF-A",)):
    return [
        {"REFERENCE": reference, "HEADER - AX": "Width - X", "GROUP": group,
         "MEAS": 10.05, "NOMINAL": 10.0, "USL": 10.5, "LSL": 9.5}
        for reference in references
        for group in groups
        for _ in range(5)
    ]


def test_group_preview_keeps_supported_labels_and_characteristic_with_long_reference():
    from metroliza.exporting.report_group_analysis import project_report_group_analysis_preview

    groups = ("Same group prefix " + "A" * 58 + "East", "Same group prefix " + "A" * 58 + "West")
    assert len(groups[0]) == len(groups[1]) == 80
    payload = build_group_analysis_payload(_equal_measurement_group_rows(groups, ("A" * 105, "Z")))
    preview = project_report_group_analysis_preview(payload, workbook_sheet_name=None)
    assert all(f"{name} (N=5)" in preview.text for name in groups)
    assert "Width - X" in preview.text


def test_group_preview_hides_ambiguous_shortened_manual_labels():
    from metroliza.exporting.report_group_analysis import project_report_group_analysis_preview

    groups = ("L" * 80 + "East" + "R" * 80, "L" * 80 + "West" + "R" * 80)
    payload = build_group_analysis_payload(_equal_measurement_group_rows(groups))
    assert len(payload["metric_rows"][0]["pairwise_rows"]) == 1
    assert project_report_group_analysis_preview(payload, workbook_sheet_name=None) is None


@pytest.mark.parametrize("west_suffix", ["Z", "Y"])
def test_group_preview_checks_shortened_labels_against_the_third_group(west_suffix):
    from metroliza.exporting.report_group_analysis import project_report_group_analysis_preview

    prefix = "A" * 39
    east = prefix + "East" + "Z" * 40
    north = prefix + "North"
    west = prefix + "West" + west_suffix * 40
    rows = _equal_measurement_group_rows((east, north, west))
    for row in rows:
        row["MEAS"] = 9.9 if row["GROUP"] == east else 10.1
    payload = build_group_analysis_payload(rows, analysis_level="light")
    metric, = payload["metric_rows"]
    first, _, third = metric["pairwise_rows"]
    assert (first["group_a"], first["group_b"], first["difference_label"]) == (east, north, "DIFFERENCE")
    assert (third["group_a"], third["group_b"], third["difference_label"]) == (north, west, "NO DIFFERENCE")
    preview = project_report_group_analysis_preview(payload, workbook_sheet_name=None)
    if west_suffix == "Z":
        assert preview is None
    else:
        assert f"{prefix}…{'Z' * 40} (N=5) vs {north} (N=5)" in preview.text
        assert preview.text.splitlines()[-1] == "DIFFERENCE"


def test_group_preview_does_not_conclude_no_difference_when_dunn_is_unavailable():
    from metroliza.exporting.report_group_analysis import project_report_group_analysis_preview

    payload = build_group_analysis_payload(_equal_measurement_group_rows(("Alpha", "Beta", "Gamma")))
    metric, = payload["metric_rows"]
    pair = metric["pairwise_rows"][0]
    assert pair["p_value"] is None and pair["flags"] == "none"
    assert "dunn_unavailable" in pair["warnings"]
    preview = project_report_group_analysis_preview(payload, workbook_sheet_name=None)
    assert "treat this pair as unresolved" in preview.text
    assert "NO DIFFERENCE" not in preview.text


def test_group_preview_keeps_the_canonical_outcome_when_the_comparison_is_available():
    from metroliza.exporting.report_group_analysis import project_report_group_analysis_preview

    rows = _equal_measurement_group_rows(("Alpha", "Beta"))
    for row, value in zip(rows, (9.9, 9.91, 9.92, 9.93, 9.94, 10.1, 10.11, 10.12, 10.13, 10.14), strict=True):
        row["MEAS"] = value
    payload = build_group_analysis_payload(rows)
    pair, = payload["metric_rows"][0]["pairwise_rows"]
    assert pair["adjusted_p_value"] is not None
    preview = project_report_group_analysis_preview(payload, workbook_sheet_name=None)
    assert preview.text.splitlines()[-1] == pair["difference_label"]


@pytest.mark.parametrize('missing_reference', [None, '', '   '])
def test_group_analysis_never_compares_known_with_missing_reference(missing_reference):
    payload = build_group_analysis_payload([
        {'REFERENCE': 'REF-A', 'HEADER - AX': 'FEATURE_A - X', 'GROUP': 'Alpha', 'MEAS': 10.0},
        {'REFERENCE': missing_reference, 'HEADER - AX': 'FEATURE_A - X', 'GROUP': 'Beta', 'MEAS': 10.1},
    ])
    assert payload['metric_rows'] == []
    assert payload['status'] == 'skipped'
    assert payload['diagnostics']['reference_count'] == 1


def test_group_analysis_with_only_missing_references_has_explicit_skip_reason():
    payload = build_group_analysis_payload([
        {'REFERENCE': None, 'HEADER - AX': 'FEATURE_A - X', 'GROUP': 'Alpha', 'MEAS': 10.0},
        {'REFERENCE': '', 'HEADER - AX': 'FEATURE_A - X', 'GROUP': 'Beta', 'MEAS': 10.1},
    ])
    assert payload['status'] == 'skipped'
    assert payload['metric_rows'] == []
    assert payload['skip_reason']['code'] == 'missing_reference_metadata'


@pytest.mark.parametrize('scope', ['auto', 'single_reference'])
def test_group_analysis_with_no_reference_column_has_explicit_skip_reason(scope):
    payload = build_group_analysis_payload([
        {'HEADER - AX': 'FEATURE_A - X', 'GROUP': 'Alpha', 'MEAS': 10.0},
        {'HEADER - AX': 'FEATURE_A - X', 'GROUP': 'Beta', 'MEAS': 10.1},
    ], requested_scope=scope)
    assert payload['status'] == 'skipped'
    assert payload['metric_rows'] == []
    assert payload['skip_reason']['code'] == 'missing_reference_metadata'


def test_grouped_export_keeps_missing_report_charts_without_false_comparison(tmp_path):
    db_path = tmp_path / 'one-known-one-missing.sqlite'
    ensure_report_schema(str(db_path))
    repository = ReportRepository(str(db_path))
    _persist_report(repository, tmp_path, number=1, reference=None)
    _persist_report(repository, tmp_path, number=2, reference='REF-A', meas=10.2)
    workbook_path = tmp_path / 'one-known-one-missing.xlsx'
    thread = ExportDataThread(
        ExportRequest(
            paths=AppPaths(db_file=str(db_path), excel_file=str(workbook_path)),
            options=ExportOptions(generate_html_dashboard=True, group_analysis_level='standard'),
            grouping_df=(
                {'REPORT_ID': 1, 'GROUP': 'Beta'},
                {'REPORT_ID': 2, 'GROUP': 'Alpha'},
            ),
        )
    )
    captured = {}
    original_write = thread._write_html_dashboard_if_requested

    def capture_group_payload():
        original_write()
        captured['group_analysis'] = thread._html_group_analysis_payload

    thread._write_html_dashboard_if_requested = capture_group_payload
    thread.run()

    assert workbook_path.exists()
    workbook = load_workbook(workbook_path)
    assert workbook['MEASUREMENTS'].max_row == 3
    assert sum(bool(workbook[sheet]._charts) for sheet in workbook.sheetnames) == 2
    assert thread.completion_metadata['html_dashboard_section_count'] == 2
    assert captured['group_analysis']['metric_rows'] == []
    assert thread.export_run_result.status is ExportRunStatus.COMPLETE_WITH_OMISSIONS
    assert any('without a reference' in warning for warning in thread.completion_metadata['group_analysis_warnings'])


def test_filters_constrain_measurements_and_analytical_partitions_together(tmp_path):
    db_path = _fixture_db(tmp_path)
    cases = (
        ('all', {}, 3),
        ('reference', {'reference_values': ('REF-3',)}, 1),
        ('header_axis', {'header_values': ('FEATURE_B',), 'ax_values': ('Y',)}, 1),
        ('expression', {'expression_text': 'Measurement>=10.2'}, 2),
        ('metadata', {'part_name_values': ('Part 2',)}, 1),
    )
    for name, fields, expected in cases:
        workbook_path = tmp_path / f'filtered-{name}.xlsx'
        thread = ExportDataThread(
            ExportRequest(
                paths=AppPaths(db_file=str(db_path), excel_file=str(workbook_path)),
                options=ExportOptions(),
                filter_query=build_measurement_filter_query(**fields),
            )
        )
        thread.run()
        workbook = load_workbook(workbook_path)
        assert workbook['MEASUREMENTS'].max_row - 1 == expected, name
        assert sum(bool(workbook[sheet]._charts) for sheet in workbook.sheetnames) == expected, name
        assert dict(workbook["REPORT SCOPE"].values)["Analysed measurement rows"] == str(expected), name


def test_html_only_keeps_missing_reference_sections(tmp_path):
    db_path = _fixture_db(tmp_path)
    html_path = tmp_path / 'dashboard-only.html'
    thread = ExportDataThread(
        ExportRequest(
            paths=AppPaths(db_file=str(db_path), html_dashboard_file=str(html_path)),
            options=ExportOptions(
                preset='html_dashboard_only',
                export_target='html_dashboard',
                backend_target='html',
                generate_summary_sheet=True,
                generate_html_dashboard=True,
            ),
        )
    )
    thread.run()
    assert html_path.exists()
    assert thread.export_run_result.status is ExportRunStatus.COMPLETE
    assert thread.completion_metadata['html_dashboard_section_count'] == 3
    assert thread.completion_metadata['html_dashboard_chart_count'] > 0
    html = html_path.read_text(encoding='utf-8')
    assert 'Report 1 (no reference)' in html
    assert 'Report 2 (no reference)' in html
    assert '<dt>Analysed measurement rows</dt><dd>3</dd>' in html
    assert not list(tmp_path.glob('*.xlsx'))


@pytest.mark.parametrize('dashboard_requested', [False, True])
def test_grouped_export_with_no_comparable_metric_reports_omission(tmp_path, dashboard_requested):
    db_path = _fixture_db(tmp_path)
    workbook_path = tmp_path / 'uncomparable-groups.xlsx'
    thread = ExportDataThread(
        ExportRequest(
            paths=AppPaths(db_file=str(db_path), excel_file=str(workbook_path)),
            options=ExportOptions(
                generate_html_dashboard=dashboard_requested,
                group_analysis_level='standard',
            ),
            grouping_df=(
                {'REPORT_ID': 1, 'GROUP': 'Alpha'},
                {'REPORT_ID': 2, 'GROUP': 'Default'},
                {'REPORT_ID': 3, 'GROUP': 'Beta'},
            ),
        )
    )
    thread.run()
    assert workbook_path.exists()
    if dashboard_requested:
        assert thread.completion_metadata['html_dashboard_section_count'] == 3
    assert thread.export_run_result.status is ExportRunStatus.COMPLETE_WITH_OMISSIONS
    assert 'no metric with measurements from two groups' in (
        thread.completion_metadata['group_analysis_warnings'][0]
    )


def test_nonempty_scope_without_analytical_keys_fails_before_workbook_publication(tmp_path):
    db_path = tmp_path / 'incomplete.sqlite'
    ensure_report_schema(str(db_path))
    _persist_report(
        ReportRepository(str(db_path)), tmp_path,
        number=1, reference=None, header=None,
    )
    workbook_path = tmp_path / 'incomplete.xlsx'
    thread = ExportDataThread(
        ExportRequest(
            paths=AppPaths(db_file=str(db_path), excel_file=str(workbook_path)),
            options=ExportOptions(),
        )
    )
    with pytest.raises(ValueError, match='no usable reference/report partition with HEADER and AX'):
        thread.get_export_backend().run(thread)
    assert not workbook_path.exists()



def test_completion_scope_text_keeps_report_values_plain(qapplication_session):
    from PyQt6.QtWidgets import QMessageBox
    from metroliza.ui.export_dialog import _configure_export_result_dialog

    dialog = QMessageBox()
    _configure_export_result_dialog(
        dialog, level="info", title="Export complete", message="Output https://example.test/result",
        diagnostics="", report_scope_text="Filters — <untrusted> https://example.test/input",
    )
    assert '<a href="https://example.test/result">' in dialog.text()
    assert "Filters — &lt;untrusted&gt; https://example.test/input" in dialog.text()
    assert '<a href="https://example.test/input">' not in dialog.text()
    dialog.deleteLater()
