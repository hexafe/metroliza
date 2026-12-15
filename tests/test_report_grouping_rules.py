from contextlib import closing
from dataclasses import replace
from html import escape
from itertools import combinations
import json
import os
from pathlib import Path
import sqlite3
from xml.etree import ElementTree

from openpyxl import load_workbook
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QFileDialog, QPushButton
import pytest

from metroliza.analytics import group_analysis_service
from metroliza.charts.export_html_dashboard import _group_analysis_copy_functions
from metroliza.exporting import report_group_analysis
from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest
from metroliza.exporting.export_data_thread import ExportDataThread
from metroliza.reports import report_grouping_rules as rules
from metroliza.reports.db import sqlite_file_identity, sqlite_readonly_connection_scope
from metroliza.reports.report_identity import ImportedReportBatch
from metroliza.reports.report_query_service import build_measurement_filter_query
from metroliza.reports.report_repository import ReportRepository
from metroliza.reports.report_schema import ensure_report_schema
from metroliza.ui.report_grouping_rules_dialog import ReportGroupingRulesDialog
from tests.test_1089_acceptance_analytics import _persist_report
from tests.test_export_dialog_behavior import _build_dialog
from tests.test_report_planner_integration import wait_until


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "reports.sqlite"
    ensure_report_schema(str(path))
    repository = ReportRepository(str(path))
    for number, reference, header in ((1, "001", "Width"), (2, "1", "Width"), (3, "001", "Height"),
                                      (4, "001", "Width"), (5, "001", "Width")):
        _persist_report(repository, tmp_path, number=number, reference=reference, header=header)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("UPDATE report_metadata SET report_date = '2024-01-05' WHERE report_id = 4")
        connection.execute("DELETE FROM report_measurements WHERE report_id = 5")
    return path


@pytest.fixture
def selection():
    return build_measurement_filter_query(header_values=("Width",), date_to="2024-01-03")


def _rule(number, label, expression):
    return rules.ReportGroupRule(f"{number:032x}", label, "#DAE9F6", expression)


def test_rule_grouping_dialog_f1_explains_preview_and_population(qapplication_session, tmp_path, monkeypatch):
    from metroliza.ui.offline_manual_dialog import OfflineManualDialog
    from tests.qt_key_input import press_key

    opened = []
    monkeypatch.setattr(OfflineManualDialog, "exec", lambda guide: opened.append((
        guide.parent(), guide.browser.textCursor().block().text(), guide.browser.toPlainText(),
    )))
    dialog = ReportGroupingRulesDialog(None, str(tmp_path / "synthetic.sqlite"), None, ())
    try:
        menu_bar = dialog.layout().menuBar()
        assert menu_bar is not None
        help_menu, = menu_bar.actions()
        assert help_menu.text() == "Help"
        action, = help_menu.menu().actions()
        assert action.text() == "Grouping rule help"
        dialog.show()
        press_key(qapplication_session, dialog, "F1")
        (parent, title, guide), = opened
        assert parent is dialog and title == "Reusing grouping rules"
        assert 'Reference = "001" AND Date >= 2026-01-01' in guide
        assert "Edit overlapping rules" in guide
        assert "Assign remaining reports to POPULATION" in guide
        assert "If any report matches no rule" in guide
        assert "replaces the current grouping" in guide
    finally:
        dialog.close()


def test_preset_round_trip_retains_order_ids_text_and_style():
    original = rules.ReportGroupingPreset("Supplier drops", (
        _rule(3, "Case 001", 'Reference = "001"'),
        replace(_rule(4, "Date-based", "Date >= 2024-01-02"), color="#1AaF55"),
    ))
    raw = rules.dump_grouping_preset(original)
    assert rules.load_grouping_preset(raw) == original
    assert json.loads(raw)["groups"][0]["filter"]["expression"]["values"] == ["001"]
    assert {item["id"] for item in json.loads(raw)["groups"]} == {item.group_id for item in original.rules}


def test_rule_group_rename_keeps_identity_and_exact_request_binding(database, selection, tmp_path):
    source = rules.ReportGroupingSource.capture(database, selection)
    first = _rule(1, "Original label", 'Reference = "001"')
    original = rules.ReportGroupingPreset("Suppliers", (first,))
    renamed = replace(original, rules=(replace(first, label="New label", color="#aAbBcC"),))
    reopened = rules.load_grouping_preset(rules.dump_grouping_preset(renamed))
    before = rules.preview_grouping_preset(original, source)
    after = rules.preview_grouping_preset(reopened, source)
    previous, previous_population = before.source.group_descriptors
    current, population = after.source.group_descriptors
    assert previous.group_id == current.group_id == first.group_id
    assert (current.label, current.color, current.role) == ("New label", "#aAbBcC", "rule")
    assert population == previous_population
    assert (population.group_id, population.label, population.role) == ("population", "POPULATION", "population")
    assert after.source.assignments is after.assignments
    request = ExportRequest(
        AppPaths(str(database), str(tmp_path / "rename.xlsx")), ExportOptions(),
        filter_query=selection, grouping_df=before.assignments, grouping_rule_source=after.source,
    )
    with pytest.raises(ValueError, match="differ from the preview"):
        ExportDataThread(request)


@pytest.mark.parametrize("damage", ["future", "field", "type", "drift", "id", "name", "color", "extra"])
def test_incompatible_files_fail_before_application(damage):
    original = rules.ReportGroupingPreset("Supplier", (_rule(1, "Case 001", 'Reference = "001"'),))
    document = json.loads(rules.dump_grouping_preset(original))
    item = document["groups"][0]
    predicate = item["filter"]["expression"]
    match damage:
        case "future":
            document["version"] = 101
        case "field":
            predicate["field"] = "removed"
        case "type":
            predicate["kind"] = "number"
        case "drift":
            item["expression"] = 'Reference = "1"'
        case "id":
            document["groups"].append({**item, "label": "Different"})
        case "name":
            document["groups"].append({**item, "id": "2" * 32, "label": "case 001"})
        case "color":
            item["color"] = "<b>unsafe</b>"
        case "extra":
            item["sql"] = "ignored?"
    with pytest.raises(ValueError, match="unsupported|incompatible|differ|duplicate|hexadecimal"):
        rules.load_grouping_preset(json.dumps(document).encode())


def test_invalid_json_and_oversized_file_have_actionable_errors():
    with pytest.raises(ValueError, match="duplicate"):
        rules.load_grouping_preset(b'{"version": 1, "version": 1}')
    with pytest.raises(ValueError, match="64 KiB"):
        rules.load_grouping_preset(b" " * (rules.MAX_PRESET_BYTES + 1))
    with pytest.raises(ValueError, match="valid UTF-8"):
        rules.load_grouping_preset(b"[" * 2_000)


def test_report_grain_preview_counts_overlap_and_unassigned_uses_export_scope(database, selection):
    before = database.read_bytes()
    overlap = rules.ReportGroupingPreset("Suppliers", (
        _rule(1, "First", 'Reference = "001"'),
        _rule(2, "Second", 'Reference IN ("001", "bad") AND Date <= 2024-01-03'),
    ))
    source = rules.ReportGroupingSource.capture(database, selection)
    preview = rules.preview_grouping_preset(overlap, source)
    assert preview.counts == (("First", 1), ("Second", 1))
    assert (preview.overlap_count, preview.overlap_sample) == (1, (1,))
    assert (preview.unassigned_count, preview.unassigned_sample) == (1, (2,))
    assert preview.assignments == ()
    assert sorted(row[0] for row in rules.ReportGroupingSource.capture(database, None).read_rows()) == [1, 2, 3, 4]
    assert database.read_bytes() == before


def test_preview_rejects_oversized_or_changed_reports_scope(database, selection, monkeypatch):
    preset = rules.ReportGroupingPreset("Suppliers", (_rule(1, "First", 'Reference = "001"'),))
    with monkeypatch.context() as patch:
        patch.setattr(rules, "MAX_REPORTS", 1)
        with pytest.raises(ValueError, match="up to 1 reports"):
            rules.preview_grouping_preset(preset, rules.ReportGroupingSource.capture(database, selection))
    with closing(sqlite3.connect(database)) as connection, connection:
        view = connection.execute("SELECT sql FROM sqlite_schema WHERE name = 'vw_measurement_export'").fetchone()[0]
        connection.execute("DROP VIEW vw_measurement_export")
        connection.execute(view.replace("rm.reference AS reference", "rm.part_name AS reference"))
    with pytest.raises(ValueError, match="standard Reports measurement view"):
        rules.preview_grouping_preset(preset, rules.ReportGroupingSource.capture(database, selection))


def test_foreground_rule_work_stops_when_budget_is_exhausted(database, selection, monkeypatch):
    preset = rules.ReportGroupingPreset("Suppliers", (_rule(1, "First", 'Reference = "001"'),))
    source = rules.ReportGroupingSource.capture(database, selection)
    rows = source.read_rows()
    monkeypatch.setattr(rules.ReportGroupingSource, "read_rows", lambda *_, **kwargs: rows)
    ticks = iter((0.0, rules.PREVIEW_SECONDS + 0.1))
    monkeypatch.setattr(rules, "monotonic", lambda: next(ticks))
    with pytest.raises(ValueError, match="took too long"):
        rules.preview_grouping_preset(preset, source)


def _click(editor, label):
    button = next(button for button in editor.findChildren(QPushButton) if button.text() == label)
    button.click()
    if label == "Preview":
        wait_until(QApplication.instance(), button.isEnabled)


def test_preview_start_failure_releases_worker_and_allows_retry(qapplication_session, database, monkeypatch):
    from PyQt6 import sip
    from PyQt6.QtCore import QEvent
    from metroliza.ui import detached_threads
    from metroliza.ui.local_file_task import LocalFileTask

    workers = []

    def refuse(task):
        workers.append(task)
        raise RuntimeError("simulated start failure")

    preset = rules.ReportGroupingPreset("Suppliers", (_rule(1, "First", 'Reference = "001"'),))
    editor = ReportGroupingRulesDialog(None, str(database), None, (), draft=preset)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(LocalFileTask, "start", refuse)
            _click(editor, "Preview")
        worker, = workers
        assert "Could not start" in editor.feedback.text()
        assert not editor.apply_button.isEnabled() and not detached_threads.is_registered(worker)
        qapplication_session.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert sip.isdeleted(worker)
        _click(editor, "Preview")
        assert "First · 3 reports" in editor.preview_output.toPlainText()
    finally:
        editor.close()


def test_rule_grouping_feedback_explains_the_current_population_choice(qapplication_session, database, selection):
    editor = ReportGroupingRulesDialog(None, str(database), selection, ())
    try:
        assert not editor.apply_button.isEnabled()
        assert "Preview before using" in editor.feedback.text()
        editor.name_input.setText("Suppliers")
        editor.rules_table.item(0, 0).setText("Reference 001")
        editor.rules_table.item(0, 2).setText('Reference = "001"')

        _click(editor, "Preview")
        assert not editor.apply_button.isEnabled()
        assert "Choose POPULATION or edit the rules" in editor.feedback.text()
        editor.default_checkbox.setChecked(True)
        assert editor.apply_button.isEnabled()
        assert "will be included in POPULATION" in editor.feedback.text()
        assert "replaces the current grouping" in editor.feedback.text()
        editor.default_checkbox.setChecked(False)
        assert not editor.apply_button.isEnabled()
        assert "Choose POPULATION or edit the rules" in editor.feedback.text()

        _click(editor, "Add group")
        editor.rules_table.item(1, 0).setText("Same reference")
        editor.rules_table.item(1, 2).setText('Reference = "001"')
        _click(editor, "Preview")
        editor.default_checkbox.setChecked(True)
        assert not editor.apply_button.isEnabled()
        assert "resolve overlaps" in editor.feedback.text()
    finally:
        editor.close()


def test_report_grouping_rules_save_reopen_and_export_real_outputs(database, selection, tmp_path, monkeypatch):
    def source_rows():
        # A committed WAL change need not have reached the main database file yet.
        with sqlite_readonly_connection_scope(str(database)) as connection:
            return (
                connection.execute("SELECT * FROM parsed_reports ORDER BY id").fetchall(),
                connection.execute("SELECT * FROM report_metadata ORDER BY report_id").fetchall(),
                connection.execute("SELECT * FROM report_measurements ORDER BY id").fetchall(),
            )

    original_rows = source_rows()
    # Use the normal Grouping button and opened rule editor with offscreen file choosers.
    export = _build_dialog(monkeypatch, tmp_path, db_file=str(database))
    export.excel_file = str(tmp_path / "report-with-groups.xlsx")
    export.set_filter_query(selection)
    preset_file = tmp_path / "suppliers.json"
    edit_results = []

    def edit(dialog):
        dialog.name_input.setText("Suppliers")
        dialog.rules_table.item(0, 0).setText("Reference 001")
        dialog.rules_table.item(0, 2).setText('Reference = "001"')
        initial_id = dialog.rules_table.item(0, 0).data(Qt.ItemDataRole.UserRole)
        _click(dialog, "Save preset…")
        assert preset_file.is_file()
        _click(dialog, "Preview")
        assert not dialog.apply_button.isEnabled()
        dialog.default_checkbox.setChecked(True)
        assert dialog.apply_button.isEnabled()
        dialog.rules_table.item(0, 2).setText('Reference = "1"')
        assert not dialog.apply_button.isEnabled()
        _click(dialog, "Open preset…")
        assert dialog.rules_table.item(0, 0).data(Qt.ItemDataRole.UserRole) == initial_id
        assert not dialog.default_checkbox.isChecked()
        assert not dialog.apply_button.isEnabled()
        _click(dialog, "Preview")
        assert "Unassigned · 1" in dialog.preview_output.toPlainText()
        dialog.default_checkbox.setChecked(True)
        _click(dialog, "Use rule grouping")
        edit_results.append(dialog.accepted_preview)
        return dialog.result()

    monkeypatch.setattr(ReportGroupingRulesDialog, "exec", edit)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(preset_file), ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(preset_file), ""))
    try:
        export.open_grouping_window()
        grouping = export.grouping_window
        for _ in range(200):
            if not grouping.is_loading_grouping():
                break
            QTest.qWait(10)
        assert grouping.grouping_rules_button.isEnabled()
        grouping.grouping_rules_button.click()
        preview, = edit_results
        assert source_rows() == original_rows
        assert [(assignment.report_id, assignment.group) for assignment in preview.assignments] == [
            (1, "Reference 001"), (2, "POPULATION"),
        ]
        request = export._build_export_request()
        assert request.grouping_df == preview.assignments
        assert request.filter_query == selection
        assert request.grouping_rule_source is preview.source
        with pytest.raises(ValueError, match="grouping preset"):
            export._build_recipe_export_request()

        export.open_grouping_window()
        assert export.grouping_window.df.loc[export.grouping_window.df["REPORT_ID"] == 1, "GROUP"].tolist() == [
            "Reference 001"
        ]
        export.grouping_window.use_grouping()
        assert export._build_export_request().grouping_rule_source is preview.source

        identity = sqlite_file_identity(database)
        assert identity is not None
        batch = ImportedReportBatch(database.resolve(), identity, ((3, "b" * 64),))
        export.set_import_batch(batch, select=True)
        batch_request = export._build_export_request()
        assert batch_request.approved_report_ids == (3,)
        assert batch_request.existing_database_identity == identity
        assert batch_request.grouping_df is None and batch_request.grouping_rule_source is None
        assert not export.group_button.isEnabled()
        assert export.select_group_label.text() == "Whole database only"
        export.use_whole_database()
        assert export._build_export_request().grouping_rule_source is preview.source
        assert export._build_export_request().grouping_df == preview.assignments

        worker = ExportDataThread(request)
        original_analysis = report_group_analysis.run_report_group_analysis
        analyzed_groups = []

        def capture_analysis(prepared, **kwargs):
            rows = prepared.measurements
            analyzed_groups.append(set(zip(rows["REPORT_ID"], rows["GROUP"], strict=True)))
            return original_analysis(prepared, **kwargs)

        monkeypatch.setattr(report_group_analysis, "run_report_group_analysis", capture_analysis)
        failures = []
        worker.error_occurred.connect(failures.append)
        source_bytes = database.read_bytes()
        worker.run()
        assert not failures
        assert database.read_bytes() == source_bytes
        assert source_rows() == original_rows
        assert analyzed_groups == [{(1, "Reference 001"), (2, "POPULATION")}]
        workbook = load_workbook(export.excel_file, read_only=True)
        try:
            headings, *rows = workbook["MEASUREMENTS"].values
            assert {row[headings.index("REPORT_ID")] for row in rows} == {1, 2}
            assert any("Reference 001" in str(value) for label, value in workbook["REPORT SCOPE"].values
                       if label == "Grouping")
        finally:
            workbook.close()
        html = Path(worker.html_dashboard_file)
        assert html.is_file()
        assert "Reference 001" in html.read_text(encoding="utf-8")
        export.set_filter_query(build_measurement_filter_query(header_values=("Height",)))
        with pytest.raises(ValueError, match="Preview grouping rules again"):
            export._build_export_request()
    finally:
        export.close()


@pytest.mark.parametrize(("level", "ci_level", "reference"), [
    ("light", None, "Group Analysis"), ("standard", None, "001"), ("light", 0.9, "001"),
])
def test_rule_group_analysis_shares_definitions_and_pairwise_evidence_in_xlsx_and_html(
    level, ci_level, reference, tmp_path, monkeypatch,
):
    from metroliza.ui.export_dialog import _group_preview_text

    database = tmp_path / "one-reference.sqlite"
    ensure_report_schema(str(database))
    repository = ReportRepository(str(database))
    samples = ("001", "1", "other") * 3 + ("1", "1", "001", "001")
    for number, sample in enumerate(samples, start=1):
        _persist_report(repository, tmp_path, number=number, reference=reference, sample_number=sample,
                        header="Width", meas=9.9 + number / 100)
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.executemany(
            "UPDATE report_metadata SET report_date = ? WHERE report_id = ?",
            [(f"2024-01-{number:02d}", number) for number in range(10, 14)],
        )
        # Older databases can contain missing and non-finite measurements in otherwise selected reports.
        connection.executemany("UPDATE report_measurements SET meas = ? WHERE report_id = ?",
                               [(None, 12), (float("inf"), 13)])

    preset = rules.ReportGroupingPreset("Samples", (
        replace(_rule(1, "Zulu Plotly chart <sample>", 'Sample = "001"'), color="#AaBbCc"),
        _rule(2, "{=1+1}", 'Sample = "1"'),
    ))
    restored = rules.load_grouping_preset(rules.dump_grouping_preset(preset))
    preview = rules.preview_grouping_preset(restored, rules.ReportGroupingSource.capture(database, None))
    descriptors = preview.source.group_descriptors
    expected_labels = [descriptor.label for descriptor in descriptors]
    assert expected_labels == ["Zulu Plotly chart <sample>", "{=1+1}", "POPULATION"]
    assert tuple(descriptor.role for descriptor in descriptors) == ("rule", "rule", "population")
    assert preview.counts == ((expected_labels[0], 5), (expected_labels[1], 5))
    expected_groups = {
        label: (descriptor.group_id, count)
        for label, descriptor, count in zip(expected_labels, descriptors, (3, 5, 3), strict=True)
    }

    output = tmp_path / f"analysis-{level}.xlsx"
    request = ExportRequest(
        AppPaths(str(database), str(output)),
        ExportOptions(
            group_analysis_level=level, generate_html_dashboard=True, chart_worker_count=1,
            allow_non_essential_chart_skipping=reference == "Group Analysis",
        ),
        grouping_df=preview.assignments, grouping_rule_source=preview.source,
    )
    worker = ExportDataThread(request)
    original_analysis = group_analysis_service.build_group_analysis_payload
    built = []
    plot_audiences = []
    original_plots = worker._build_group_analysis_plot_assets

    def observe_analysis(*args, **kwargs):
        assert "include_effect_size_ci" not in kwargs
        if ci_level is not None:
            kwargs.update(include_effect_size_ci=True, ci_level=ci_level, ci_bootstrap_iterations=25)
        payload = original_analysis(*args, **kwargs)
        built.append(payload)
        return payload

    def observe_plots(*args, audience, **kwargs):
        plot_audiences.append(audience)
        return original_plots(*args, audience=audience, **kwargs)

    monkeypatch.setattr(group_analysis_service, "build_group_analysis_payload", observe_analysis)
    monkeypatch.setattr(worker, "_build_group_analysis_plot_assets", observe_plots)
    failures = []
    worker.error_occurred.connect(failures.append)
    worker.run()
    assert failures == []
    payload, = built
    assert payload["group_descriptors"] is descriptors
    assert plot_audiences == ["dashboard"]
    metric, = payload["metric_rows"]
    assert [(row["group"], row["group_id"], row["n"]) for row in metric["descriptive_stats"]] == [
        (label, group_id, count) for label, (group_id, count) in expected_groups.items()
    ]
    pairs = {(row["group_a"], row["group_b"]): row for row in metric["pairwise_rows"]}
    assert len(pairs) == len(metric["pairwise_rows"]) == 3
    assert {frozenset(pair) for pair in pairs} == {
        frozenset(pair) for pair in combinations(expected_labels, 2)
    }
    expected_intervals = {}
    for (group_a, group_b), pair in pairs.items():
        assert (pair["group_a_id"], pair["n_a"]) == expected_groups[group_a]
        assert (pair["group_b_id"], pair["n_b"]) == expected_groups[group_b]
        assert "LOW N" in pair["flags"]
        assert pair["test_used"]
        interval = pair["effect_size_ci"]
        if ci_level is None:
            assert interval is None
        if interval is None:
            expected_intervals[group_a, group_b] = "Unavailable"
        else:
            assert pair["effect_size_ci_level"] == ci_level
            assert pair["effect_size_ci_method"] == "percentile_bootstrap"
            lower, upper = interval
            assert lower <= upper
            expected_intervals[group_a, group_b] = f"90% CI {lower:.4g} to {upper:.4g} (percentile bootstrap)"
    if ci_level is not None:
        assert any(text != "Unavailable" for text in expected_intervals.values())

    analysis_sheet_name = "Group Analysis_1" if reference == "Group Analysis" else "Group Analysis"
    workbook = load_workbook(output)
    try:
        assert "Group Analysis Plots" not in workbook.sheetnames
        assert "Group Analysis" in workbook.sheetnames
        if analysis_sheet_name != "Group Analysis":
            assert all(row[0] != "Pairwise comparisons" for row in workbook["Group Analysis"].values)
        sheet = workbook[analysis_sheet_name]
        rows = list(sheet.values)
        definitions_row = next(index for index, row in enumerate(rows) if row[0] == "Group definitions")
        description_row = next(index for index, row in enumerate(rows) if row[0] == "Descriptive stats")
        assert [tuple(row[column] for column in (0, 5, 10, 13))
                for row in rows[definitions_row + 2:definitions_row + 5]] == [
            (descriptor.label, descriptor.group_id, descriptor.role, descriptor.color) for descriptor in descriptors
        ]
        assert [row[0] for row in rows[description_row + 2:description_row + 5]] == expected_labels
        for row_number in (definitions_row + 4, description_row + 4):
            label_cell = sheet.cell(row=row_number, column=1)
            assert (label_cell.value, label_cell.data_type) == ("{=1+1}", "s")
        pairwise_row = next(index for index, row in enumerate(rows) if row[0] == "Pairwise comparisons")
        assert rows[pairwise_row + 1][:2] == ("Group A", "Group B")
        assert rows[pairwise_row + 1][7] == "Test"
        assert rows[pairwise_row + 1][12] == "Action"
        assert sheet.max_column == 15
        for pair_index, (group_a, group_b) in enumerate(pairs):
            comparison = pairwise_row + 3 + 3 * pair_index
            label_cells = sheet[comparison][:2]
            assert tuple((cell.value, cell.data_type) for cell in label_cells) == (
                (group_a, "s"), (group_b, "s"),
            )
            assert sheet.cell(comparison, 8).value == pairs[group_a, group_b]["test_used"]
            assert "LOW N" in sheet.cell(comparison, 7).value
            evidence = sheet[comparison + 1]
            for label_index, value_index, header, value, excel_type in (
                (0, 1, "Group A ID", expected_groups[group_a][0], "s"),
                (5, 6, "N A", expected_groups[group_a][1], "n"),
                (8, 9, "Group B ID", expected_groups[group_b][0], "s"),
                (13, 14, "N B", expected_groups[group_b][1], "n"),
            ):
                assert evidence[label_index].value == header
                value_cell = evidence[value_index]
                assert (value_cell.value, value_cell.data_type, value_cell.hyperlink) == (value, excel_type, None)
            assert sheet.cell(comparison + 2, 1).value == "Effect size CI"
            assert sheet.cell(comparison + 2, 3).value == expected_intervals[group_a, group_b]
        comparison_rows = [pairwise_row + 3 + 3 * offset for offset in range(len(pairs))]
        assert any(str(rule.sqref) == " ".join(f"C{number}" for number in comparison_rows)
                   for rule in sheet.conditional_formatting)
        assert not any("Open plots sheet" in row for row in rows)
        if level == "standard":
            assert any("Plots are in the companion HTML dashboard." in str(cell) for row in rows for cell in row)
    finally:
        workbook.close()

    html = Path(worker.html_dashboard_file).read_text(encoding="utf-8")
    group_analysis = html.split('<section id="group-analysis"', 1)[1]
    assert "Zulu interactive chart &lt;sample&gt;" not in group_analysis
    assert f"{escape(expected_labels[0])} vs " in group_analysis
    if level == "standard":
        plot_notes = group_analysis.split('class="chart-note">')
        assert sum("Zulu Plotly chart &lt;sample&gt;" in note.split("</p>", 1)[0] for note in plot_notes[1:]) == 2
    definitions = html.split("<h4>Group definitions</h4>", 1)[1].split("</table>", 1)[0]
    descriptions = html.split('<div class="subsection-title">Descriptive stats</div>', 1)[1].split("</table>", 1)[0]
    ordered = []
    for descriptor in descriptors:
        row = (
            f"<tr><td>{escape(descriptor.label)}</td><td>{descriptor.group_id}</td>"
            f"<td>{descriptor.role}</td><td>{descriptor.color or ''}</td></tr>"
        )
        ordered.append(definitions.index(row))
    assert ordered == sorted(ordered)
    positions = [descriptions.index(f"<tr><td>{escape(label)}</td>") for label in expected_labels]
    assert positions == sorted(positions)
    pairwise_html = html.split('<div class="subsection-title">Pairwise comparisons</div>', 1)[1]
    table_markup = pairwise_html[pairwise_html.index("<table"):pairwise_html.index("</table>") + len("</table>")]
    table = ElementTree.fromstring(table_markup)
    headers = [cell.text for cell in table.findall("thead/tr/th")]
    assert headers[headers.index("Effect size") + 1] == "Effect size CI"
    assert "Effect Size Ci Level" not in headers and "Effect Size Ci Method" not in headers
    pairwise_html_rows = [dict(zip(headers, [cell.text for cell in row], strict=True))
                          for row in table.findall("tbody/tr")]
    assert [(row["Group A"], row["Group B"]) for row in pairwise_html_rows] == list(pairs)
    for row in pairwise_html_rows:
        a_id, n_a = expected_groups[row["Group A"]]
        b_id, n_b = expected_groups[row["Group B"]]
        assert (row["Group A ID"], row["N A"]) == (a_id, str(n_a))
        assert (row["Group B ID"], row["N B"]) == (b_id, str(n_b))
        assert "LOW N" in row["Flags"]
        assert row["Test Used"] == pairs[row["Group A"], row["Group B"]]["test_used"]
        assert row["Effect size CI"] == expected_intervals[row["Group A"], row["Group B"]]
    first_pair = pairwise_html_rows[0]
    workbook_preview = _group_preview_text(worker._report_group_analysis_preview, (output,))
    assert f"{first_pair['Group A']} (N={first_pair['N A']}) vs {first_pair['Group B']} (N={first_pair['N B']})" in workbook_preview
    assert f"Open workbook and go to {analysis_sheet_name} for full evidence." in workbook_preview
    assert workbook_preview.count(" (N=") == 2  # Show one of the three analyzed pairs.
    dashboard_preview = _group_preview_text(
        worker._report_group_analysis_preview, (output, Path(worker.html_dashboard_file)),
    )
    assert "Open dashboard and choose Group comparison for full evidence." in dashboard_preview

    if level == "light":
        standalone_html = tmp_path / "standalone.html"
        unused_workbook = tmp_path / "standalone.xlsx"
        standalone_request = replace(
            request,
            paths=AppPaths(str(database), str(unused_workbook), html_dashboard_file=str(standalone_html)),
            options=replace(request.options, export_target="html_dashboard", backend_target="html"),
        )
        standalone = ExportDataThread(standalone_request)
        standalone.error_occurred.connect(failures.append)
        standalone.run()
        assert failures == []
        assert not unused_workbook.exists()
        assert table_markup in standalone_html.read_text(encoding="utf-8")


def test_group_analysis_copy_keeps_exact_label_spans_and_still_cleans_other_text():
    short_name = "Zulu Plotly chart"
    long_name = "Zulu Plotly chart  <sample>"
    note = f"Plotly charts compared {long_name} with {short_name}. The other group was eligible."
    clean, hide = _group_analysis_copy_functions((short_name, long_name, "backend diagnostics"))
    assert clean(note) == (
        f"interactive charts compared {long_name} with {short_name}. The other group was Eligible."
    )
    assert not hide("Compare the backend diagnostics group with its control.")
    assert hide("The chart_renderer: status field is internal.")

    legacy_clean, legacy_hide = _group_analysis_copy_functions(())
    assert "Zulu interactive chart <sample>" in legacy_clean(note)
    assert legacy_hide("Compare the backend diagnostics group with its control.")


@pytest.mark.parametrize("change", ["report", "same_stat", "view"])
def test_rule_snapshot_stale_before_worker_preserves_old_workbook(database, selection, tmp_path, change):
    preset = rules.ReportGroupingPreset("Suppliers", (_rule(1, "First", 'Reference = "001"'),))
    preview = rules.preview_grouping_preset(preset, rules.ReportGroupingSource.capture(database, selection))
    output = tmp_path / "existing.xlsx"
    output.write_bytes(b"past workbook")
    worker = ExportDataThread(ExportRequest(
        AppPaths(str(database), str(output)), ExportOptions(chart_worker_count=1),
        filter_query=selection, grouping_df=preview.assignments, grouping_rule_source=preview.source,
    ))
    prior_stat = database.stat()
    with closing(sqlite3.connect(database)) as connection, connection:
        if change == "view":
            connection.execute("DROP VIEW vw_measurement_export")
            connection.execute("CREATE VIEW vw_measurement_export AS SELECT 1 AS wrong_column")
        else:
            connection.execute("UPDATE report_metadata SET reference = '1' WHERE report_id = 1")
    if change == "same_stat":
        assert database.stat().st_size == prior_stat.st_size
        os.utime(database, ns=(prior_stat.st_atime_ns, prior_stat.st_mtime_ns))
        preview.source.require_current(database, selection, exact_stamp=True)
    errors = []
    worker.error_occurred.connect(errors.append)
    worker.run()
    assert errors and "Preview grouping rules again" in str(errors[0])
    assert output.read_bytes() == b"past workbook"
