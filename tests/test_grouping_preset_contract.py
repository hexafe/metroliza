"""End-to-end contracts for reusable Reports groups and name matches (#932)."""

from contextlib import closing
import json
from pathlib import Path
from threading import Event, get_ident
from time import monotonic
from xml.etree import ElementTree

from openpyxl import load_workbook
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QFileDialog, QPushButton
import pytest

from metroliza.analytics import group_analysis_service
from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest
from metroliza.exporting.export_data_thread import ExportDataThread
from metroliza.reports import characteristic_alias_service as aliases
from metroliza.reports import report_grouping_rules as rules
from metroliza.reports.report_repository import ReportRepository
from metroliza.reports.report_schema import ensure_report_schema
from metroliza.shared.typed_filter import dump_typed_filter
from metroliza.ui.report_grouping_rules_dialog import ReportGroupingRulesDialog
from tests.test_1089_acceptance_analytics import _persist_report


@pytest.fixture
def reports(tmp_path):
    database = tmp_path / "synthetic.sqlite"
    ensure_report_schema(str(database))
    repository = ReportRepository(str(database))
    for number, sample in enumerate(("A", "B") * 4, start=1):
        _persist_report(repository, tmp_path, number=number, reference="R", sample_number=sample,
                        meas=9.9 + number / 100)
    return database


def _preset():
    return rules.ReportGroupingPreset("Samples", (
        rules.ReportGroupRule("1" * 32, "Alpha", "#123456", 'Sample = "A"'),
        rules.ReportGroupRule("2" * 32, "Beta", "#654321", 'Sample = "B"'),
    ))


def _button(editor, label):
    return next(button for button in editor.findChildren(QPushButton) if button.text() == label)


def _wait_for(predicate):
    deadline = monotonic() + 10
    while not predicate() and monotonic() < deadline:
        QTest.qWait(5)
    assert predicate()


def _preview(editor):
    button = _button(editor, "Preview")
    button.click()
    _wait_for(button.isEnabled)
    assert editor.preview_output.toPlainText(), editor.feedback.text()


def test_service_and_editor_edit_by_identity_and_leave_source_untouched(qapplication_session, reports):
    before = reports.read_bytes()
    original = _preset()
    editor = ReportGroupingRulesDialog(None, str(reports), None, (), draft=original)
    try:
        table = editor.rules_table
        _button(editor, "Add group").click()
        created = table.item(2, 0).data(Qt.ItemDataRole.UserRole)
        table.item(2, 0).setText("Temporary")
        table.item(2, 2).setText('Sample = "B"')
        _button(editor, "Up").click()
        table.item(1, 0).setText("New B")
        table.item(1, 1).setText("#aAbBcC")
        table.setCurrentCell(2, 0)
        _button(editor, "Remove").click()
        _preview(editor)
        editor.apply_button.click()
        accepted = editor.accepted_preview
        assert accepted.counts == (("Alpha", 4), ("New B", 4))
        assert [(g.group_id, g.color) for g in accepted.source.group_descriptors] == [
            ("1" * 32, "#123456"), (created, "#aAbBcC"),
        ]
        assert reports.read_bytes() == before

        draft = rules.ReportGroupingDraft(original)
        added = draft.add_group("Temporary", "#DAE9F6", 'Sample = "B"')
        draft.edit_group(added, label="New B", color="#aAbBcC")
        draft.move_group(added, 1)
        draft.remove_group(original.rules[1].group_id)
        frozen = draft.snapshot(original.name)
        assert [rule.group_id for rule in frozen.rules] == ["1" * 32, added]
        preview = rules.preview_grouping_preset(frozen, rules.ReportGroupingSource.capture(reports, None))
        assert preview.assignments == accepted.assignments
        draft.edit_group(added, label="Later")
        assert frozen.rules[1].label == "New B" and original == _preset()
        assert reports.read_bytes() == before
    finally:
        editor.close()


def test_reorder_and_rename_reach_analysis_html_and_xlsx(qapplication_session, reports, tmp_path, monkeypatch):
    original = _preset()
    editor = ReportGroupingRulesDialog(None, str(reports), None, (), draft=original)
    try:
        editor.rules_table.setCurrentCell(1, 0)
        _button(editor, "Up").click()
        editor.rules_table.item(0, 0).setText("Zulu & B")
        _preview(editor)
        editor.apply_button.click()
        preview = editor.accepted_preview
    finally:
        editor.close()
    expected = [("Zulu & B", original.rules[1].group_id), ("Alpha", original.rules[0].group_id)]
    assert [(g.label, g.group_id) for g in preview.source.group_descriptors] == expected
    assert [(a.report_id, a.group) for a in preview.assignments] == [
        (i, "Alpha" if i % 2 else "Zulu & B") for i in range(1, 9)
    ]
    output = tmp_path / "groups.xlsx"
    worker = ExportDataThread(ExportRequest(
        AppPaths(str(reports), str(output)),
        ExportOptions(group_analysis_level="light", generate_html_dashboard=True, chart_worker_count=1),
        grouping_df=preview.assignments, grouping_rule_source=preview.source,
    ))
    build = group_analysis_service.build_group_analysis_payload
    payloads = []

    def observe(*args, **kwargs):
        payload = build(*args, **kwargs)
        payloads.append(payload)
        return payload

    monkeypatch.setattr(group_analysis_service, "build_group_analysis_payload", observe)
    errors = []
    worker.error_occurred.connect(errors.append)
    worker.run()
    assert not errors
    payload, = payloads
    assert payload["group_descriptors"] is preview.source.group_descriptors
    metric, = payload["metric_rows"]
    assert [(row["group"], row["group_id"]) for row in metric["descriptive_stats"]] == expected
    with closing(load_workbook(output, read_only=True)) as book:
        rows = list(book["Group Analysis"].values)
        start = next(i for i, row in enumerate(rows) if row[0] == "Group definitions") + 2
        assert [(row[0], row[5]) for row in rows[start:start + 2]] == expected
    html = Path(worker.html_dashboard_file).read_text(encoding="utf-8")
    section = html.split("<h4>Group definitions</h4>", 1)[1]
    table = ElementTree.fromstring(section[section.index("<table"):section.index("</table>") + 8])
    assert [(row[0].text, row[1].text) for row in table.findall("tbody/tr")] == expected


def test_simultaneous_editors_share_only_explicitly_saved_rules(qapplication_session, reports, tmp_path, monkeypatch):
    shared = _preset()
    path = tmp_path / "shared.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(path), ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(path), ""))
    first, second = [ReportGroupingRulesDialog(None, str(reports), None, (), draft=shared) for _ in range(2)]
    try:
        first.show()
        second.show()
        _preview(second)
        first.rules_table.item(0, 0).setText("First only")
        first.rules_table.item(0, 1).setText("#999999")
        first.rules_table.item(0, 2).setText('Sample = "missing"')
        first.default_checkbox.setChecked(True)
        _preview(first)
        assert "Unassigned · 4" in first.preview_output.toPlainText()
        assert first.apply_button.isEnabled() and not path.exists()
        assert shared == _preset() == second._read_draft()
        assert "Unassigned · 0" in second.preview_output.toPlainText()
        assert not second.default_checkbox.isChecked() and second.apply_button.isEnabled()
        _button(first, "Save preset…").click()
        assert path.is_file() and second._read_draft() == shared
        _button(second, "Open preset…").click()
        assert second._read_draft() == first._read_draft() != shared
        assert not second.apply_button.isEnabled() and not second.default_checkbox.isChecked()
        assert first.apply_button.isEnabled()
    finally:
        first.close()
        second.close()


def test_migrate_v1_grouping_preserves_typed_rules_and_requires_explicit_population():
    original = _preset()
    legacy = {"version": 1, "name": original.name, "groups": [
        {"id": rule.group_id, "label": rule.label, "color": rule.color,
         "expression": rule.expression, "filter": dump_typed_filter(rule.predicate)}
        for rule in original.rules
    ]}
    restored = rules.load_grouping_preset(json.dumps(legacy).encode())
    assert restored == original
    current = rules.dump_grouping_preset(restored)
    document = json.loads(current)
    assert document["version"] == 2
    assert document["policy"] == {"overlap": "reject", "unassigned": "confirm_population"}
    assert rules.dump_grouping_preset(rules.load_grouping_preset(current)) == current
    for bad in (dict(document, version=3), dict(document, version=True), dict(document, version=1),
                dict(document, policy={"overlap": "first", "unassigned": "drop"})):
        with pytest.raises(ValueError):
            rules.load_grouping_preset(json.dumps(bad).encode())


def test_migrate_v1_mappings_preserves_precedence_and_is_reproducible(tmp_path):
    legacy = {
        "version": 1, "format": "metroliza.characteristic_aliases", "mappings": [
            {"alias_name": "D", "canonical_name": "Diameter", "scope_type": "global", "scope_value": None},
            {"alias_name": "D", "canonical_name": "Depth", "scope_type": "reference", "scope_value": "001"},
        ],
    }
    source = tmp_path / "matches.json"
    source.write_text(json.dumps(legacy), encoding="utf-8")
    database = str(tmp_path / "first.db")
    aliases.ensure_characteristic_alias_schema(database)
    plan = aliases.preview_characteristic_aliases_json(database, source)
    assert aliases.apply_characteristic_alias_import(database, plan) == 2
    current, count = aliases.build_characteristic_aliases_json(database)
    document = json.loads(current)
    assert document["version"] == 2 and count == 2
    assert document["precedence"] == ["reference", "global"]
    target = str(tmp_path / "second.db")
    aliases.ensure_characteristic_alias_schema(target)
    source.write_bytes(current)
    reopened = aliases.preview_characteristic_aliases_json(target, source)
    assert reopened.rows == plan.rows
    assert aliases.apply_characteristic_alias_import(target, reopened) == 2
    assert aliases.build_characteristic_aliases_json(target) == (current, count)
    keys = [("D", "001"), ("D", "1")]
    assert aliases.resolve_characteristic_aliases_bulk(keys, target) == dict(zip(keys, ("Depth", "Diameter")))
    before = Path(target).read_bytes()
    for bad in (dict(document, version=3), dict(document, version=True), dict(document, version=1),
                dict(document, precedence=["global", "reference"])):
        source.write_text(json.dumps(bad), encoding="utf-8")
        with pytest.raises(ValueError):
            aliases.preview_characteristic_aliases_json(target, source)
    assert Path(target).read_bytes() == before


def test_mapping_bytes_are_independent_of_case_ties_and_storage_order(tmp_path):
    rows = (("D", "Diameter", "global", None), ("d", "Depth", "global", None),
            ("D", "Length", "reference", "x"), ("D", "Width", "reference", "X"))
    exports = []
    for index, order in enumerate((rows, reversed(rows))):
        database = str(tmp_path / f"aliases-{index}.db")
        aliases.ensure_characteristic_alias_schema(database)
        for row in order:
            aliases.upsert_characteristic_alias(database, *row)
        exports.append(aliases.build_characteristic_aliases_json(database))
    assert exports[0][1] == exports[1][1] == 4
    assert exports[0][0] == exports[1][0]


def _synthetic_selection(size):
    # Generate report rows lazily in the read-only SQLite query used by the dialog.
    return f"""
        WITH RECURSIVE seq(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM seq WHERE i < {size})
        SELECT i AS REPORT_ID, 'R' AS REFERENCE, '2024-01-01' AS DATE, CAST(i AS TEXT) AS SAMPLE_NUMBER,
               'Part' AS PART_NAME, 'A' AS REVISION, 'T' AS TEMPLATE_VARIANT, 0 AS HAS_NOK,
               0 AS NOK_COUNT, 'synthetic' AS FILENAME FROM seq
    """


def test_large_preview_caps_rows_groups_and_runs_outside_gui_thread(qapplication_session, reports, monkeypatch):
    original_read = rules.ReportGroupingSource.read_rows
    reads = []
    gui_thread = get_ident()

    def observe(source, **kwargs):
        reads.append(get_ident())
        return original_read(source, **kwargs)

    monkeypatch.setattr(rules.ReportGroupingSource, "read_rows", observe)
    preset = rules.ReportGroupingPreset("Bounded", tuple(
        rules.ReportGroupRule(f"{i:032x}", f"Group {i}", "#123456", f'Sample = "{i}"')
        for i in range(1, rules.MAX_GROUPS + 1)
    ))
    started = monotonic()
    for size in (rules.MAX_REPORTS, 250_000):
        editor = ReportGroupingRulesDialog(None, str(reports), _synthetic_selection(size), (), draft=preset)
        try:
            _button(editor, "Add group").click()
            assert editor.rules_table.rowCount() == rules.MAX_GROUPS == 12
            button = _button(editor, "Preview")
            button.click()
            _wait_for(button.isEnabled)
            if size == rules.MAX_REPORTS:
                editor.default_checkbox.setChecked(True)
                editor.apply_button.click()
                preview = editor.accepted_preview
                assert preview is not None, editor.feedback.text()
                assert len(preview.assignments) == rules.MAX_REPORTS == 2_000
                assert len(preview.counts) == rules.MAX_GROUPS
                assert len(preview.unassigned_sample) == rules.PREVIEW_SAMPLE_ROWS == 8
                assert preview.unassigned_count == size - rules.MAX_GROUPS
            else:
                assert "up to 2,000 reports" in editor.feedback.text()
                assert not editor.preview_output.toPlainText() and not editor.apply_button.isEnabled()
        finally:
            editor.close()
    assert monotonic() - started < 10
    assert len(reads) == 2 and gui_thread not in reads


@pytest.mark.parametrize("action", ["edit", "cancel"])
def test_pending_preview_cannot_publish_after_edit_or_cancel(action, qapplication_session, reports, monkeypatch):
    entered, release = Event(), Event()
    original_read = rules.ReportGroupingSource.read_rows
    gui_thread = get_ident()

    def delayed(source, **kwargs):
        rows = original_read(source, **kwargs)
        entered.set()
        if get_ident() != gui_thread:
            release.wait(5)
        return rows

    monkeypatch.setattr(rules.ReportGroupingSource, "read_rows", delayed)
    editor = ReportGroupingRulesDialog(None, str(reports), None, (), draft=_preset())
    button = _button(editor, "Preview")
    try:
        editor.show()
        button.click()
        _wait_for(entered.is_set)
        assert not button.isEnabled() and not editor.apply_button.isEnabled()
        if action == "edit":
            editor.rules_table.item(0, 0).setText("Amended")
        else:
            _button(editor, "Cancel").click()
        release.set()
        _wait_for(button.isEnabled)
        assert not editor.preview_output.toPlainText() and not editor.apply_button.isEnabled()
        assert editor.accepted_preview is None
        if action == "edit":
            _preview(editor)
            assert "Amended · 4" in editor.preview_output.toPlainText()
        else:
            assert not editor.isVisible()
    finally:
        release.set()
        editor.close()
