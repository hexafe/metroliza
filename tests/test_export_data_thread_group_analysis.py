from contextlib import closing
from dataclasses import replace
import json
import os
import re
import tempfile
import sqlite3
import sys
import types
import unittest
import zipfile
import copy
import base64
import xml.etree.ElementTree as ET
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

from pathlib import Path

from metroliza.charts.chart_render_spec import (
    build_resolved_distribution_spec,
    build_resolved_iqr_spec,
    build_resolved_trend_spec,
)
from metroliza.charts.export_html_dashboard import (
    resolve_html_dashboard_assets_dir,
    resolve_html_dashboard_path,
)
from metroliza.exporting.export_data_thread import ExportDataThread
from metroliza.exporting.export_outcomes import (
    ExportArtifactStatus,
    ExportRunStatus,
    build_export_run_message,
    render_export_failure,
)
from metroliza.exporting.output_publication import OutputConsent
import metroliza.exporting.export_data_thread as export_data_thread_module
from metroliza.reports.report_repository import ReportRepository
from metroliza.shared.contracts import AppPaths, ExportOptions, ExportRequest
from metroliza.shared.diagnostic_events import ExportFailureCode


def test_effective_alias_conflict_preserves_complete_workbook_and_dashboard(tmp_path, qapplication_session, caplog):
    database = str(tmp_path / 'reports.db')
    grouping = _seed_grouped_measurements(database)
    output = tmp_path / 'outputs'
    output.mkdir()
    workbook, html = output / 'complete.xlsx', output / 'complete.html'
    request = ExportRequest(
        paths=AppPaths(db_file=database, excel_file=str(workbook), html_dashboard_file=str(html)),
        options=ExportOptions(generate_html_dashboard=True, group_analysis_level='light'),
        grouping_df=grouping,
    )
    first = ExportDataThread(request)
    first.run()
    assert first.export_run_result.status in (ExportRunStatus.COMPLETE, ExportRunStatus.COMPLETE_WITH_OMISSIONS)
    assert workbook.is_file() and html.is_file()
    artifacts_before = {path.relative_to(output): path.read_bytes() for path in output.rglob('*') if path.is_file()}
    assert len(artifacts_before) > 2  # include at least one committed dashboard asset

    with closing(sqlite3.connect(database)) as connection, connection:
        connection.executemany(
            'INSERT INTO CHARACTERISTIC_ALIASES(alias_name, canonical_name, scope_type, scope_value) VALUES (?, ?, ?, ?)',
            [('FEATURE_1 - X', target, 'reference', 'REF-1') for target in ('TARGET-A-SENTINEL', 'TARGET-B-SENTINEL')],
        )
    consents = tuple(OutputConsent.for_path(path) for path in (workbook, html))
    for options in (request.options, replace(request.options, export_target='html_dashboard', backend_target='html')):
        caplog.clear()
        messages, completions = [], []
        rejected = ExportDataThread(replace(request, options=options, replace_outputs=consents))
        rejected.error_occurred.connect(messages.append)
        rejected.completed.connect(lambda *_args: completions.append(True))
        rejected.run()
        assert rejected.export_run_result.status is ExportRunStatus.FAILED and not completions
        assert len(messages) == 1 and 'Characteristic Name Matching' in messages[0]
        diagnostic = rejected.completion_metadata['export_failure']
        assert diagnostic.code is ExportFailureCode.CHARACTERISTIC_ALIAS_CONFLICT
        safe_text = messages[0] + render_export_failure(diagnostic) + caplog.text
        for value in ('TARGET-A-SENTINEL', 'TARGET-B-SENTINEL', 'FEATURE_1 - X', 'REF-1', str(tmp_path)):
            assert value not in safe_text
        assert {path.relative_to(output): path.read_bytes() for path in output.rglob('*') if path.is_file()} == artifacts_before


def _xlsx_sheet_names(xlsx_path):
    with zipfile.ZipFile(xlsx_path, 'r') as workbook_zip:
        workbook_xml = ET.fromstring(workbook_zip.read('xl/workbook.xml'))
    ns = {'x': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    return [sheet.attrib.get('name') for sheet in workbook_xml.findall('x:sheets/x:sheet', ns)]


def _xlsx_sheet_text_values(xlsx_path, target_sheet_name):
    ns_main = {'x': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    ns_rel = {'r': 'http://schemas.openxmlformats.org/package/2006/relationships'}

    with zipfile.ZipFile(xlsx_path, 'r') as workbook_zip:
        workbook_xml = ET.fromstring(workbook_zip.read('xl/workbook.xml'))
        workbook_rels = ET.fromstring(workbook_zip.read('xl/_rels/workbook.xml.rels'))

        shared_strings = []
        if 'xl/sharedStrings.xml' in workbook_zip.namelist():
            sst = ET.fromstring(workbook_zip.read('xl/sharedStrings.xml'))
            for si in sst.findall('x:si', ns_main):
                text_parts = [node.text or '' for node in si.findall('.//x:t', ns_main)]
                shared_strings.append(''.join(text_parts))

        rel_map = {rel.attrib['Id']: rel.attrib['Target'] for rel in workbook_rels.findall('r:Relationship', ns_rel)}
        sheet_path = None
        for sheet in workbook_xml.findall('x:sheets/x:sheet', ns_main):
            if sheet.attrib.get('name') != target_sheet_name:
                continue
            rel_id = sheet.attrib.get('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id')
            target = rel_map.get(rel_id, '')
            sheet_path = f"xl/{target}" if not target.startswith('xl/') else target
            break

        if not sheet_path:
            return []

        sheet_xml = ET.fromstring(workbook_zip.read(sheet_path))
        values = []
        for cell in sheet_xml.findall('.//x:c', ns_main):
            cell_type = cell.attrib.get('t')
            if cell_type == 's':
                idx_node = cell.find('x:v', ns_main)
                if idx_node is not None and idx_node.text and idx_node.text.isdigit():
                    idx = int(idx_node.text)
                    if 0 <= idx < len(shared_strings):
                        values.append(shared_strings[idx])
            elif cell_type == 'inlineStr':
                text_node = cell.find('x:is/x:t', ns_main)
                if text_node is not None and text_node.text is not None:
                    values.append(text_node.text)
            else:
                value_node = cell.find('x:v', ns_main)
                if value_node is not None and value_node.text is not None:
                    values.append(value_node.text)

        return values


def _xlsx_sheet_relationships(xlsx_path, target_sheet_name):
    ns_main = {'x': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    ns_rel = {'r': 'http://schemas.openxmlformats.org/package/2006/relationships'}

    with zipfile.ZipFile(xlsx_path, 'r') as workbook_zip:
        workbook_xml = ET.fromstring(workbook_zip.read('xl/workbook.xml'))
        workbook_rels = ET.fromstring(workbook_zip.read('xl/_rels/workbook.xml.rels'))
        rel_map = {rel.attrib['Id']: rel.attrib['Target'] for rel in workbook_rels.findall('r:Relationship', ns_rel)}
        sheet_path = None
        for sheet in workbook_xml.findall('x:sheets/x:sheet', ns_main):
            if sheet.attrib.get('name') != target_sheet_name:
                continue
            rel_id = sheet.attrib.get('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id')
            target = rel_map.get(rel_id, '')
            sheet_path = f"xl/{target}" if not target.startswith('xl/') else target
            break

        if not sheet_path:
            return ''

        sheet_rel_name = sheet_path.rsplit('/', 1)[-1] + '.rels'
        sheet_rel_path = f"xl/worksheets/_rels/{sheet_rel_name}"
        if sheet_rel_path not in workbook_zip.namelist():
            return ''
        return workbook_zip.read(sheet_rel_path).decode('utf-8', errors='replace')


def _sheet_cell_text_map(sheet_xml, xlsx_path):
    ns_main = {'x': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    text_map = {}
    with zipfile.ZipFile(xlsx_path, 'r') as workbook_zip:
        shared_strings = []
        if 'xl/sharedStrings.xml' in workbook_zip.namelist():
            sst = ET.fromstring(workbook_zip.read('xl/sharedStrings.xml'))
            for si in sst.findall('x:si', ns_main):
                text_parts = [node.text or '' for node in si.findall('.//x:t', ns_main)]
                shared_strings.append(''.join(text_parts))
        for cell in sheet_xml.findall('x:sheetData/x:row/x:c', ns_main):
            ref = cell.attrib.get('r')
            cell_type = cell.attrib.get('t')
            value = None
            if cell_type == 's':
                idx_node = cell.find('x:v', ns_main)
                if idx_node is not None and idx_node.text and idx_node.text.isdigit():
                    idx = int(idx_node.text)
                    if 0 <= idx < len(shared_strings):
                        value = shared_strings[idx]
            elif cell_type == 'inlineStr':
                text_node = cell.find('x:is/x:t', ns_main)
                if text_node is not None:
                    value = text_node.text or ''
            else:
                value_node = cell.find('x:v', ns_main)
                if value_node is not None:
                    value = value_node.text
            if ref and value is not None:
                text_map[ref] = value
    return text_map


def _xlsx_sheet_xml_details(xlsx_path, target_sheet_name):
    ns_main = {'x': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    ns_rel = {'r': 'http://schemas.openxmlformats.org/package/2006/relationships'}

    with zipfile.ZipFile(xlsx_path, 'r') as workbook_zip:
        workbook_xml = ET.fromstring(workbook_zip.read('xl/workbook.xml'))
        workbook_rels = ET.fromstring(workbook_zip.read('xl/_rels/workbook.xml.rels'))
        rel_map = {rel.attrib['Id']: rel.attrib['Target'] for rel in workbook_rels.findall('r:Relationship', ns_rel)}

        sheet_path = None
        for sheet in workbook_xml.findall('x:sheets/x:sheet', ns_main):
            if sheet.attrib.get('name') == target_sheet_name:
                rel_id = sheet.attrib.get('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id')
                target = rel_map.get(rel_id, '')
                sheet_path = f"xl/{target}" if not target.startswith('xl/') else target
                break

        if sheet_path is None:
            raise AssertionError(f'Missing worksheet {target_sheet_name}')

        sheet_xml = ET.fromstring(workbook_zip.read(sheet_path))
        styles_xml = ET.fromstring(workbook_zip.read('xl/styles.xml'))
        return sheet_xml, styles_xml


def _xlsx_sheet_hyperlinks(xlsx_path, target_sheet_name):
    ns_main = {'x': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    sheet_xml, _styles_xml = _xlsx_sheet_xml_details(xlsx_path, target_sheet_name)
    return [link.attrib for link in sheet_xml.findall('x:hyperlinks/x:hyperlink', ns_main)]


def _xlsx_sheet_formulas(xlsx_path, target_sheet_name):
    ns_main = {'x': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    sheet_xml, _styles_xml = _xlsx_sheet_xml_details(xlsx_path, target_sheet_name)
    formulas = {}
    for cell in sheet_xml.findall('x:sheetData/x:row/x:c', ns_main):
        formula = cell.find('x:f', ns_main)
        if formula is not None and formula.text is not None:
            formulas[cell.attrib.get('r')] = formula.text
    return formulas


def _xlsx_sheet_drawing_cnvpr_attrs(xlsx_path, target_sheet_name):
    ns_main = {'x': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    ns_rel = {'r': 'http://schemas.openxmlformats.org/package/2006/relationships'}
    ns_draw = {'xdr': 'http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing'}

    with zipfile.ZipFile(xlsx_path, 'r') as workbook_zip:
        workbook_xml = ET.fromstring(workbook_zip.read('xl/workbook.xml'))
        workbook_rels = ET.fromstring(workbook_zip.read('xl/_rels/workbook.xml.rels'))
        rel_map = {rel.attrib['Id']: rel.attrib['Target'] for rel in workbook_rels.findall('r:Relationship', ns_rel)}

        sheet_path = None
        for sheet in workbook_xml.findall('x:sheets/x:sheet', ns_main):
            if sheet.attrib.get('name') != target_sheet_name:
                continue
            rel_id = sheet.attrib.get('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id')
            target = rel_map.get(rel_id, '')
            sheet_path = f"xl/{target}" if not target.startswith('xl/') else target
            break
        if not sheet_path:
            return []

        sheet_rel_name = sheet_path.rsplit('/', 1)[-1] + '.rels'
        sheet_rel_path = f"xl/worksheets/_rels/{sheet_rel_name}"
        if sheet_rel_path not in workbook_zip.namelist():
            return []

        sheet_rels = ET.fromstring(workbook_zip.read(sheet_rel_path))
        drawing_target = None
        for rel in sheet_rels.findall('r:Relationship', ns_rel):
            rel_type = rel.attrib.get('Type', '')
            if rel_type.endswith('/drawing'):
                drawing_target = rel.attrib.get('Target', '')
                break
        if not drawing_target:
            return []

        drawing_path = drawing_target
        if drawing_path.startswith('../'):
            drawing_path = f"xl/{drawing_path[3:]}"
        elif not drawing_path.startswith('xl/'):
            drawing_path = f"xl/worksheets/{drawing_path}"
        drawing_path = drawing_path.replace('xl/worksheets/drawings/', 'xl/drawings/')
        drawing_xml = ET.fromstring(workbook_zip.read(drawing_path))
        return [dict(node.attrib) for node in drawing_xml.findall('.//xdr:cNvPr', ns_draw)]


def _style_maps(styles_xml):
    ns = {'x': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    style_to_alignment = {}
    style_to_border = {}
    style_to_fill = {}
    cell_xfs = styles_xml.findall('x:cellXfs/x:xf', ns)
    for idx, xf in enumerate(cell_xfs):
        alignment = xf.find('x:alignment', ns)
        style_to_alignment[str(idx)] = alignment.attrib if alignment is not None else {}
        style_to_border[str(idx)] = xf.attrib.get('borderId', '0')
        style_to_fill[str(idx)] = xf.attrib.get('fillId', '0')
    return style_to_alignment, style_to_border, style_to_fill


def _column_width_for(cols, target_idx):
    for min_idx, max_idx, width in cols:
        if min_idx <= target_idx <= max_idx:
            return width
    raise KeyError(target_idx)


def _row_heights(sheet_xml):
    ns = {'x': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    return {
        int(row.attrib['r']): float(row.attrib['ht'])
        for row in sheet_xml.findall('x:sheetData/x:row', ns)
        if row.attrib.get('ht')
    }


def _seed_grouped_measurements(db_path):
    repository = ReportRepository(db_path)
    rows = [
        (1, 'part_1.pdf', '2024-01-01', '1', 'A', 10.10, 0.10),
        (2, 'part_2.pdf', '2024-01-02', '2', 'A', 10.12, 0.12),
        (3, 'part_3.pdf', '2024-01-03', '3', 'A', 10.08, 0.08),
        (4, 'part_4.pdf', '2024-01-04', '4', 'B', 10.42, 0.42),
        (5, 'part_5.pdf', '2024-01-05', '5', 'B', 10.39, 0.39),
        (6, 'part_6.pdf', '2024-01-06', '6', 'B', 10.41, 0.41),
    ]
    persisted_rows = []
    for report_id, filename, report_date, sample_number, _group, meas, dev in rows:
        source_path = Path(db_path).with_name(filename)
        source_path.write_bytes(f'report-content-{report_id}'.encode('utf-8'))
        persisted_rows.append(
            {
                'REPORT_ID': repository.persist_parsed_report(
                    source_path=source_path,
                    parser_id='cmm',
                    parser_version='1.0',
                    template_family='cmm_pdf_header_box',
                    template_variant='cmm_pdf_header_box_serial_variant',
                    parse_status='parsed',
                    metadata={
                        'reference': 'REF-1',
                        'reference_raw': 'REF-1',
                        'report_date': report_date,
                        'report_time': None,
                        'part_name': None,
                        'revision': None,
                        'sample_number': sample_number,
                        'sample_number_kind': 'stats_count',
                        'stats_count_raw': sample_number,
                        'stats_count_int': int(sample_number),
                        'operator_name': None,
                        'comment': None,
                    },
                    candidates=[],
                    warnings=[],
                    measurements=[
                        {
                            'page_number': 1,
                            'row_order': 1,
                            'header': 'FEATURE_1',
                            'section_name': 'FEATURE_1',
                            'feature_label': 'FEATURE_1',
                            'characteristic_name': 'FEATURE_1',
                            'characteristic_family': 'FEATURE_1',
                            'description': 'Feature 1',
                            'ax': 'X',
                            'nominal': 10.0,
                            'tol_plus': 0.5,
                            'tol_minus': -0.5,
                            'bonus': 0.0,
                            'meas': meas,
                            'dev': dev,
                            'outtol': 0,
                            'is_nok': False,
                            'status_code': 'ok',
                        }
                    ],
                    metadata_version='report_metadata_v1',
                    metadata_profile_id='cmm_pdf_header_box',
                    metadata_profile_version='1',
                    page_count=1,
                    measurement_count=1,
                    has_nok=False,
                    nok_count=0,
                    metadata_confidence=1.0,
                    identity_hash=f'identity-{report_id}',
                ),
                'GROUP': _group,
            }
        )

    with closing(sqlite3.connect(db_path)) as conn, conn:
        overview_df = pd.read_sql_query(
            'SELECT report_id AS REPORT_ID, reference AS REFERENCE, report_date AS DATE, sample_number AS SAMPLE_NUMBER '
            'FROM vw_report_overview ORDER BY report_id',
            conn,
        )

    overview_df['GROUP'] = [row['GROUP'] for row in persisted_rows]
    return overview_df[['REPORT_ID', 'REFERENCE', 'DATE', 'SAMPLE_NUMBER', 'GROUP']]


@pytest.mark.parametrize(("target", "broken_oauth"), [
    pytest.param("excel_xlsx", False, id="local-xlsx"),
    pytest.param("google_sheets_drive_convert", False, id="oauth-absent"),
    pytest.param("google_sheets_drive_convert", True, id="oauth-unloadable"),
])
def test_real_workbook_export_with_unavailable_google_oauth(
    tmp_path, monkeypatch, qapplication_session, target, broken_oauth,
):
    from openpyxl import load_workbook
    from metroliza.exporting import google_drive_export

    database = tmp_path / "reports.db"
    _seed_grouped_measurements(str(database))
    workbook = tmp_path / "export.xlsx"
    credentials = tmp_path / "credentials.json"
    credentials.write_text(json.dumps({"installed": {
        "client_id": "fixture-id",
        "client_secret": "dummy-secret",
        "token_uri": "https://oauth2.googleapis.com/token",
    }}), encoding="utf-8")
    token = tmp_path / "private-cache" / "token.json"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(google_drive_export, "default_google_token_path", lambda: token)
    if broken_oauth:
        # A flow module that cannot provide InstalledAppFlow represents an incomplete install.
        monkeypatch.setitem(sys.modules, "google_auth_oauthlib.flow", types.ModuleType("google_auth_oauthlib.flow"))
    else:
        monkeypatch.delitem(sys.modules, "google_auth_oauthlib.flow", raising=False)
        monkeypatch.setitem(sys.modules, "google_auth_oauthlib", None)

    request = ExportRequest(
        paths=AppPaths(db_file=str(database), excel_file=str(workbook)),
        options=ExportOptions(export_target=target),
    )
    worker = ExportDataThread(request)
    errors, completed = [], []
    worker.error_occurred.connect(errors.append)
    worker.completed.connect(lambda: completed.append(True))
    with patch.object(google_drive_export, "_urlopen_google_https") as network:
        worker.run()
        network.assert_not_called()

    assert completed == [True] and not errors
    assert not token.exists()
    result = worker.export_run_result
    artifacts = {artifact.artifact_id: artifact for artifact in result.artifacts}
    assert artifacts["workbook"].status is ExportArtifactStatus.COMPLETE
    assert artifacts["workbook"].location == str(workbook)
    saved = load_workbook(workbook, read_only=True)
    try:
        assert any(10.42 in row for row in saved["MEASUREMENTS"].values)
    finally:
        saved.close()
    if target == "google_sheets_drive_convert":
        assert result.status is ExportRunStatus.COMPLETE_WITH_OMISSIONS
        assert artifacts["google_sheet"].status is ExportArtifactStatus.OMITTED
        assert artifacts["google_sheet"].location == ""
        _, _, message = build_export_run_message(result)
        assert str(workbook) in message
        assert "python -m pip install -r requirements-google.txt" in message
        expected_problem = "could not load" if broken_oauth else "is missing"
        assert f"Google OAuth support {expected_problem}" in message
        assert "dummy-secret" not in message
    else:
        assert result.status is ExportRunStatus.COMPLETE
        assert "google_sheet" not in artifacts


@pytest.mark.parametrize("group_b_upper_limit", [0.50, 0.75], ids=["common-limit", "different-limits"])
def test_reports_outputs_require_common_geometric_limits_for_capability(
    tmp_path, qapplication_session, group_b_upper_limit,
):
    from openpyxl import load_workbook

    database = str(tmp_path / "reports.sqlite")
    grouping = _seed_grouped_measurements(database)
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.executemany(
            "UPDATE report_measurements SET ax='TP', meas=dev, nominal=0, tol_minus=0, "
            "tol_plus=? WHERE report_id=?",
            [(0.50 if row.GROUP == "A" else group_b_upper_limit, row.REPORT_ID)
             for row in grouping.itertuples(index=False)],
        )
    workbook, dashboard = tmp_path / "reports.xlsx", tmp_path / "reports.html"
    request = ExportRequest(
        paths=AppPaths(db_file=database, excel_file=str(workbook), html_dashboard_file=str(dashboard)),
        options=ExportOptions(
            generate_html_dashboard=True, generate_summary_sheet=False, group_analysis_level="standard",
        ),
        grouping_df=grouping,
    )
    export = ExportDataThread(request)
    export.run()
    assert export.export_run_result.status in (ExportRunStatus.COMPLETE, ExportRunStatus.COMPLETE_WITH_OMISSIONS)

    # The companion dashboard owns the detailed Group Analysis for manual assignments.
    workbook_only = tmp_path / "reports-with-group-analysis.xlsx"
    workbook_export = ExportDataThread(replace(
        request,
        paths=AppPaths(db_file=database, excel_file=str(workbook_only)),
        options=replace(request.options, generate_html_dashboard=False),
    ))
    workbook_export.run()
    assert workbook_export.export_run_result.status in (
        ExportRunStatus.COMPLETE, ExportRunStatus.COMPLETE_WITH_OMISSIONS,
    )
    sheet = _xlsx_sheet_text_values(workbook_only, "Group Analysis")
    html = dashboard.read_text(encoding="utf-8")
    metric = html.split('<article id="group-metric-001"', 1)[1]
    for name in ("Descriptive stats", "Pairwise comparisons"):
        assert name in sheet
        assert name in metric
    saved = load_workbook(workbook_only, read_only=True)
    try:
        rows = list(saved['Group Analysis'].values)
    finally:
        saved.close()
    pairwise_start = next(i for i, row in enumerate(rows) if row[0] == 'Pairwise comparisons')
    assert rows[pairwise_start + 2][:2] == ('A', 'B')
    assert rows[pairwise_start + 3][:4] == ('N A', 3, 'N B', 3)
    assert 'Group A ID' not in sheet and 'Group B ID' not in sheet
    pairwise_html = metric.split('Pairwise comparisons</div>', 1)[1]
    table_start = pairwise_html.index('<table')
    table_end = pairwise_html.index('</table>') + len('</table>')
    table = ET.fromstring(pairwise_html[table_start:table_end])
    assert [cell.text for cell in table.findall('thead/tr/th')][:4] == ['Group A', 'Group B', 'N A', 'N B']
    assert [cell.text for cell in table.findall('tbody/tr/td')][:4] == ['A', 'B', '3', '3']
    descriptive_table = metric.split("Descriptive stats</div>", 1)[1].split("</table>", 1)[0]
    if group_b_upper_limit == 0.50:
        assert "Cpk+" in sheet
        assert "<th>Cpk+</th>" in descriptive_table
    else:
        assert any("Capability is disabled" in text for text in sheet)
        assert "Pairwise yes; capability off" in metric
        assert "Cpk+" not in sheet
        assert "<th>Cpk+</th>" not in descriptive_table


class TestExportDataThreadGroupAnalysis(unittest.TestCase):
    def _run_export(
        self,
        temp_dir,
        *,
        level,
        generate_summary_sheet=False,
        group_analysis_scope='auto',
        grouping_df_transform=None,
    ):
        db_path = str(Path(temp_dir) / 'metroliza.sqlite')
        out_path = str(Path(temp_dir) / f'export_{level}.xlsx')
        grouping_df = _seed_grouped_measurements(db_path)
        if grouping_df_transform is not None:
            grouping_df = grouping_df_transform(grouping_df)

        request = ExportRequest(
            paths=AppPaths(db_file=db_path, excel_file=out_path),
            options=ExportOptions(
                generate_summary_sheet=generate_summary_sheet,
                group_analysis_level=level,
                group_analysis_scope=group_analysis_scope,
            ),
            grouping_df=grouping_df,
        )
        thread = ExportDataThread(request)
        self.assertTrue(thread.get_export_backend().run(thread))
        return out_path

    def test_summary_sheet_extended_charts_runtime_native_fast_path_contract_is_behavioral(self):
        # Valid 1x1 PNG used to bypass renderer internals while testing branch behavior.
        tiny_png_bytes = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/a1cAAAAASUVORK5CYII="
        )
        save_calls = []

        def _fake_save_summary_chart(self, fig, *, chart_type=None, native_payload=None, mode='workbook'):
            del mode
            save_calls.append(
                {
                    'chart_type': chart_type,
                    'fig': fig,
                    'native_payload': copy.deepcopy(native_payload) if isinstance(native_payload, dict) else native_payload,
                }
            )
            return types.SimpleNamespace(png_bytes=tiny_png_bytes, backend='native')

        with (
            tempfile.TemporaryDirectory() as temp_dir,
            patch.object(export_data_thread_module, 'resolve_distribution_renderer_backend', return_value='native'),
            patch.object(export_data_thread_module, 'resolve_iqr_renderer_backend', return_value='native'),
            patch.object(export_data_thread_module, 'resolve_trend_renderer_backend', return_value='native'),
            patch.object(
                ExportDataThread,
                '_summary_chart_required',
                new=lambda _thread, chart_name: chart_name in {'distribution', 'iqr', 'trend'},
            ),
            patch.object(ExportDataThread, '_save_summary_chart', new=_fake_save_summary_chart),
        ):
            self._run_export(temp_dir, level='off', generate_summary_sheet=True)

        def _first_call(chart_type):
            for call in save_calls:
                if call.get('chart_type') == chart_type:
                    return call
            raise AssertionError(f"Missing _save_summary_chart call for {chart_type}")

        distribution_call = _first_call('distribution')
        iqr_call = _first_call('iqr')
        trend_call = _first_call('trend')

        self.assertIsNone(distribution_call['fig'])
        self.assertIsNone(iqr_call['fig'])
        self.assertIsNone(trend_call['fig'])

        distribution_payload = distribution_call['native_payload']
        self.assertIsInstance(distribution_payload, dict)
        self.assertIn('limits', distribution_payload)
        self.assertEqual(set(distribution_payload['limits']), {'lsl', 'usl', 'nominal'})
        distribution_spec = distribution_payload.get('resolved_render_spec')
        self.assertIsInstance(distribution_spec, dict)
        distribution_payload_input = copy.deepcopy(distribution_payload)
        distribution_payload_input.pop('resolved_render_spec', None)
        self.assertEqual(build_resolved_distribution_spec(distribution_payload_input), distribution_spec)

        iqr_payload = iqr_call['native_payload']
        self.assertIsInstance(iqr_payload, dict)
        iqr_spec = iqr_payload.get('resolved_render_spec')
        self.assertIsInstance(iqr_spec, dict)
        iqr_payload_input = copy.deepcopy(iqr_payload)
        iqr_payload_input.pop('resolved_render_spec', None)
        self.assertEqual(build_resolved_iqr_spec(iqr_payload_input), iqr_spec)

        trend_payload = trend_call['native_payload']
        self.assertIsInstance(trend_payload, dict)
        self.assertIn('limits', trend_payload)
        self.assertEqual(set(trend_payload['limits']), {'lsl', 'usl', 'nominal'})
        trend_spec = trend_payload.get('resolved_render_spec')
        self.assertIsInstance(trend_spec, dict)
        self.assertIn('LSL', [line.get('label') for line in trend_spec.get('reference_lines', [])])
        self.assertIn('USL', [line.get('label') for line in trend_spec.get('reference_lines', [])])
        self.assertNotIn('Limit 1', [line.get('label') for line in trend_spec.get('reference_lines', [])])
        trend_payload_input = copy.deepcopy(trend_payload)
        trend_payload_input.pop('resolved_render_spec', None)
        self.assertEqual(build_resolved_trend_spec(trend_payload_input), trend_spec)

    def test_off_mode_emits_no_group_analysis_sheets(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            out_path = self._run_export(temp_dir, level='off')
            sheet_names = _xlsx_sheet_names(out_path)
            self.assertNotIn('Group Analysis', sheet_names)
            self.assertNotIn('Group Comparison', sheet_names)
            self.assertNotIn('Diagnostics', sheet_names)

    def test_forced_multi_reference_scope_writes_group_analysis_skip_message(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            out_path = self._run_export(temp_dir, level='light', group_analysis_scope='multi_reference')

            sheet_names = _xlsx_sheet_names(out_path)
            self.assertIn('Group Analysis', sheet_names)
            analysis_values = _xlsx_sheet_text_values(out_path, 'Group Analysis')
            self.assertIn('Group Analysis', analysis_values)
            self.assertIn(
                'Multi-reference group analysis skipped: grouped rows span only one reference.',
                analysis_values,
            )
            self.assertNotIn('Metric index', analysis_values)

    def test_group_analysis_skips_when_grouping_assignments_cannot_be_matched(self):
        def _mismatch_merge_keys(grouping_df):
            unmatched = grouping_df.copy()
            unmatched['REPORT_ID'] = unmatched['REPORT_ID'].astype(int) + 1000
            return unmatched

        with tempfile.TemporaryDirectory() as temp_dir:
            out_path = self._run_export(
                temp_dir,
                level='light',
                grouping_df_transform=_mismatch_merge_keys,
            )

            sheet_names = _xlsx_sheet_names(out_path)
            self.assertIn('Group Analysis', sheet_names)
            analysis_values = _xlsx_sheet_text_values(out_path, 'Group Analysis')
            self.assertIn('Group Analysis', analysis_values)
            self.assertIn(
                'Group Analysis skipped: grouping assignments could not be matched '
                'to the exported measurement rows.',
                analysis_values,
            )
            self.assertNotIn('Metric index', analysis_values)

    def test_group_analysis_matches_integer_like_grouping_report_ids(self):
        def _float_like_merge_keys(grouping_df):
            normalized = grouping_df.copy()
            normalized['REPORT_ID'] = normalized['REPORT_ID'].astype(float)
            return normalized

        with tempfile.TemporaryDirectory() as temp_dir:
            out_path = self._run_export(
                temp_dir,
                level='light',
                grouping_df_transform=_float_like_merge_keys,
            )

            sheet_names = _xlsx_sheet_names(out_path)
            self.assertIn('Group Analysis', sheet_names)
            analysis_values = _xlsx_sheet_text_values(out_path, 'Group Analysis')
            self.assertIn('Group Analysis', analysis_values)
            self.assertIn('Metric index', analysis_values)
            self.assertIn('Descriptive stats', analysis_values)
            self.assertNotIn(
                'Group Analysis skipped: grouping assignments could not be matched '
                'to the exported measurement rows.',
                analysis_values,
            )

    def test_light_mode_exports_group_analysis_only_without_default_debug_sheets(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            out_path = self._run_export(temp_dir, level='light')
            sheet_names = _xlsx_sheet_names(out_path)
            self.assertIn('Group Analysis', sheet_names)
            self.assertNotIn('Group Comparison', sheet_names)
            self.assertNotIn('Diagnostics', sheet_names)

            analysis_values = _xlsx_sheet_text_values(out_path, 'Group Analysis')
            self.assertIn('Group Analysis', analysis_values)
            self.assertIn('Metric index', analysis_values)
            self.assertIn('Descriptive stats', analysis_values)
            self.assertIn('Pairwise comparisons', analysis_values)
            self.assertTrue(any(isinstance(value, str) and 'Shape note: no clear distribution-shape difference after correction.' in value for value in analysis_values))
            self.assertNotIn('Plots', analysis_values)
            self.assertNotIn('Shown below.', analysis_values)
            self.assertNotIn('Shown', analysis_values)

    def test_standard_mode_exports_group_analysis_only_with_plots_and_no_default_debug_sheets(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            out_path = self._run_export(temp_dir, level='standard')

            sheet_names = _xlsx_sheet_names(out_path)
            self.assertIn('Group Analysis', sheet_names)
            self.assertIn('Group Analysis Plots', sheet_names)
            self.assertNotIn('Group Comparison', sheet_names)
            self.assertNotIn('Diagnostics', sheet_names)

            analysis_values = _xlsx_sheet_text_values(out_path, 'Group Analysis')
            plot_values = _xlsx_sheet_text_values(out_path, 'Group Analysis Plots')
            self.assertIn('Metric index', analysis_values)
            self.assertNotIn('Plots', analysis_values)
            self.assertNotIn('Violin', analysis_values)
            self.assertNotIn('Histogram', analysis_values)
            self.assertIn('Group Analysis Plots', plot_values)
            self.assertIn('Plots', plot_values)
            self.assertIn('Violin', plot_values)
            self.assertIn('Histogram', plot_values)
            self.assertIn('Test', analysis_values)
            self.assertIn('Why', analysis_values)
            self.assertTrue(any(isinstance(value, str) and 'Chosen because' in value for value in analysis_values))
            self.assertNotIn('Shown', analysis_values)
            self.assertNotIn('Shown below.', analysis_values)
            self.assertNotIn('Detail', analysis_values)
            self.assertNotIn('AD p-value estimated via KS proxy; set monte_carlo_gof_samples>0 for bootstrap.', analysis_values)
            self.assertNotIn('Plot could not be shown because the image asset is unavailable.', analysis_values)

            with zipfile.ZipFile(out_path, 'r') as workbook_zip:
                media_files = sorted(name for name in workbook_zip.namelist() if name.startswith('xl/media/'))
            self.assertGreaterEqual(len(media_files), 2)


    def test_group_analysis_internal_diagnostics_can_be_enabled_only_by_internal_debug_policy(self):
        with tempfile.TemporaryDirectory() as temp_dir, patch.dict(os.environ, {'METROLIZA_EXPORT_GROUP_ANALYSIS_DIAGNOSTICS': '1'}):
            out_path = self._run_export(temp_dir, level='light')
            sheet_names = _xlsx_sheet_names(out_path)
            self.assertIn('Group Analysis', sheet_names)
            self.assertIn('Diagnostics', sheet_names)
            self.assertNotIn('Group Comparison', sheet_names)

            diagnostics_values = _xlsx_sheet_text_values(out_path, 'Diagnostics')
            self.assertIn('ran', diagnostics_values)
            self.assertIn('light', diagnostics_values)

    def test_standard_mode_group_analysis_sheet_has_persisted_layout_and_content_contract(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            out_path = self._run_export(temp_dir, level='standard')
            analysis_values = _xlsx_sheet_text_values(out_path, 'Group Analysis')
            plot_values = _xlsx_sheet_text_values(out_path, 'Group Analysis Plots')
            sheet_xml, styles_xml = _xlsx_sheet_xml_details(out_path, 'Group Analysis')
            plots_sheet_xml, _plots_styles_xml = _xlsx_sheet_xml_details(out_path, 'Group Analysis Plots')
            ns = {'x': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}

            self.assertIn('Group Analysis', analysis_values)
            self.assertIn('Status', analysis_values)
            self.assertTrue(any(isinstance(value, str) and 'Standard | Single Reference' in value for value in analysis_values))
            self.assertTrue(any(isinstance(value, str) and '2 groups across 1 reference' in value for value in analysis_values))
            self.assertTrue(any(isinstance(value, str) and value.startswith('DIFFERENCE\n1 metric') for value in analysis_values))
            self.assertTrue(any(isinstance(value, str) and 'Top:' in value for value in analysis_values))
            self.assertTrue(any(isinstance(value, str) and 'adj p=' in value for value in analysis_values))
            self.assertIn('Open Markdown manual', analysis_values)
            self.assertIn('Open PDF manual', analysis_values)
            self.assertIn('Metric index', analysis_values)
            self.assertIn('Priority signal', analysis_values)
            self.assertIn('Next step', analysis_values)
            self.assertIn('Capability summary', analysis_values)
            self.assertIn('Descriptive stats', analysis_values)
            self.assertIn('Capability CI', analysis_values)
            self.assertIn('Fit model', analysis_values)
            self.assertIn('Fit quality', analysis_values)
            self.assertIn('Notes', analysis_values)
            self.assertTrue(any(isinstance(value, str) and '95% CI' in value for value in analysis_values))
            self.assertIn('Pairwise comparisons', analysis_values)
            self.assertIn('Recommended action', analysis_values)
            self.assertIn('Takeaway', analysis_values)
            self.assertIn('Action', analysis_values)
            self.assertIn('Test', analysis_values)
            self.assertIn('Why', analysis_values)
            self.assertIn('Comment', analysis_values)
            self.assertTrue(any(isinstance(value, str) and 'Caution:' in value for value in analysis_values))
            self.assertTrue(any(isinstance(value, str) and 'no clear distribution-shape difference after correction.' in value for value in analysis_values))
            self.assertNotIn('Plots', analysis_values)
            self.assertNotIn('Violin', analysis_values)
            self.assertNotIn('Histogram', analysis_values)
            self.assertIn('Go to metric', analysis_values)
            self.assertIn('DIFFERENCE', analysis_values)
            self.assertIn('Group Analysis Plots', plot_values)
            self.assertIn('Plots', plot_values)
            self.assertIn('Violin', plot_values)
            self.assertIn('Histogram', plot_values)

            cols = [
                (int(col.attrib['min']), int(col.attrib['max']), float(col.attrib['width']))
                for col in sheet_xml.findall('x:cols/x:col', ns)
            ]
            self.assertAlmostEqual(_column_width_for(cols, 1), 16.7109375, places=3)
            self.assertAlmostEqual(_column_width_for(cols, 2), 10.7109375, places=3)
            self.assertAlmostEqual(_column_width_for(cols, 11), 12.7109375, places=3)
            self.assertAlmostEqual(_column_width_for(cols, 12), 16.7109375, places=3)
            self.assertAlmostEqual(_column_width_for(cols, 15), 18.7109375, places=3)

            pane = sheet_xml.find('x:sheetViews/x:sheetView/x:pane', ns)
            self.assertIsNone(pane)
            self.assertGreaterEqual(len(sheet_xml.findall('x:conditionalFormatting', ns)), 1)

            row_heights = _row_heights(sheet_xml)
            self.assertGreaterEqual(row_heights.get(1, 0), 28)
            self.assertTrue(any(height >= 22 for height in row_heights.values()))
            self.assertTrue(any(height >= 30 for height in row_heights.values()))

            alignment_by_style, border_by_style, fill_by_style = _style_maps(styles_xml)

            self.assertTrue(any(attrs.get('wrapText') == '1' for attrs in alignment_by_style.values()))
            self.assertTrue(any(attrs.get('vertical') == 'top' for attrs in alignment_by_style.values()))
            self.assertTrue(any(border_id != '0' for border_id in border_by_style.values()))
            styled_rows = [
                row
                for row in sheet_xml.findall('x:sheetData/x:row', ns)
                if row.attrib.get('customHeight') == '1'
            ]
            self.assertTrue(styled_rows)

            fills = styles_xml.findall('x:fills/x:fill', ns)
            self.assertGreaterEqual(len(fills), 6)
            solid_fill_count = sum(1 for fill in fills if fill.find('x:patternFill/x:fgColor', ns) is not None)
            self.assertGreaterEqual(solid_fill_count, 4)

            fonts = styles_xml.findall('x:fonts/x:font', ns)
            self.assertTrue(any(font.find('x:b', ns) is not None for font in fonts))

            merge_refs = {merge.attrib.get('ref') for merge in sheet_xml.findall('x:mergeCells/x:mergeCell', ns)}
            self.assertIn('A1:O1', merge_refs)
            self.assertIn('A2:C2', merge_refs)
            self.assertIn('D2:F2', merge_refs)
            self.assertIn('G2:H2', merge_refs)
            self.assertIn('I2:J2', merge_refs)
            self.assertIn('K2:L2', merge_refs)
            self.assertIn('M2:O2', merge_refs)
            self.assertIn('A3:C3', merge_refs)
            self.assertIn('D3:L3', merge_refs)
            self.assertIn('A4:I4', merge_refs)
            self.assertIn('E5:I5', merge_refs)
            self.assertIn('J5:O5', merge_refs)

            drawing = sheet_xml.find('x:drawing', ns)
            self.assertIsNone(drawing)
            plots_drawing = plots_sheet_xml.find('x:drawing', ns)
            self.assertIsNotNone(plots_drawing)
            analysis_page_setup = sheet_xml.find('x:pageSetup', ns)
            plots_page_setup = plots_sheet_xml.find('x:pageSetup', ns)
            self.assertIsNotNone(analysis_page_setup)
            self.assertIsNotNone(plots_page_setup)
            self.assertEqual(analysis_page_setup.attrib.get('orientation'), 'landscape')
            self.assertEqual(plots_page_setup.attrib.get('orientation'), 'landscape')
            drawing_cnvpr_attrs = _xlsx_sheet_drawing_cnvpr_attrs(out_path, 'Group Analysis Plots')
            described_pictures = [attrs for attrs in drawing_cnvpr_attrs if attrs.get('name', '').startswith('Picture')]
            self.assertGreaterEqual(len(described_pictures), 2)
            self.assertTrue(all(attrs.get('descr') for attrs in described_pictures))
            analysis_hyperlinks = _xlsx_sheet_hyperlinks(out_path, 'Group Analysis')
            plots_hyperlinks = _xlsx_sheet_hyperlinks(out_path, 'Group Analysis Plots')
            self.assertTrue(any(link.get('display') == 'Open plots sheet' for link in analysis_hyperlinks))
            self.assertTrue(any(link.get('display') == 'Back to Group Analysis' for link in plots_hyperlinks))

            formulas = _xlsx_sheet_formulas(out_path, 'Group Analysis')
            self.assertTrue(any(ref.startswith('C') and 'HYPERLINK(' in formula for ref, formula in formulas.items()))
            cell_text_map = _sheet_cell_text_map(sheet_xml, out_path)
            metric_title_targets = [
                int(match.group(1))
                for row_ref, formula in formulas.items()
                if row_ref.startswith('C')
                for match in [re.search(r"#'Group Analysis'!A(\d+)", formula)]
                if match
            ]
            metric_title_rows = {
                ref
                for ref, value in cell_text_map.items()
                if isinstance(value, str) and value.startswith('Metric: FEATURE_1')
            }
            self.assertTrue(metric_title_rows)
            self.assertTrue(any(f'D{target_row}' in metric_title_rows for target_row in metric_title_targets))
            outline_rows = [
                row.attrib
                for row in sheet_xml.findall('x:sheetData/x:row', ns)
                if row.attrib.get('outlineLevel') == '1'
            ]
            self.assertTrue(outline_rows)

            styled_cells = sheet_xml.findall('x:sheetData/x:row/x:c', ns)
            wrap_styles = {
                cell.attrib.get('r'): alignment_by_style.get(cell.attrib.get('s', '0'), {})
                for cell in styled_cells
            }
            self.assertEqual(wrap_styles.get('A1', {}).get('wrapText'), None)
            self.assertTrue(any(ref.startswith('J') and attrs.get('wrapText') == '1' for ref, attrs in wrap_styles.items()))
            self.assertTrue(any(ref.startswith('L') and attrs.get('wrapText') == '1' for ref, attrs in wrap_styles.items()))
            self.assertTrue(any(ref.startswith('O') and attrs.get('wrapText') == '1' for ref, attrs in wrap_styles.items()))

            jump_header_row = next(int(ref[1:]) for ref, value in cell_text_map.items() if value == 'Jump')
            self.assertGreaterEqual(row_heights.get(jump_header_row, 0), 24)

            feature_metric_row = next(
                int(ref[1:])
                for ref, value in cell_text_map.items()
                if isinstance(value, str) and value.startswith('Metric: FEATURE_1')
            )
            linked_targets = [
                int(match.group(1))
                for formula in formulas.values()
                for match in [re.search(r"#'Group Analysis'!A(\d+)", formula)]
                if match
            ]
            self.assertIn(feature_metric_row, linked_targets)

            descriptive_wrapped_rows = [
                int(ref[1:])
                for ref, attrs in wrap_styles.items()
                if ref.startswith(('L', 'N', 'O')) and attrs.get('wrapText') == '1'
            ]
            self.assertTrue(descriptive_wrapped_rows)
            self.assertTrue(any(row_heights.get(row, 0) > 22 for row in descriptive_wrapped_rows))

            pairwise_wrapped_rows = [
                int(ref[1:])
                for ref, attrs in wrap_styles.items()
                if ref.startswith(('G', 'I', 'J', 'M', 'O')) and attrs.get('wrapText') == '1'
            ]
            self.assertTrue(pairwise_wrapped_rows)
            self.assertTrue(any(row_heights.get(row, 0) > 22 for row in pairwise_wrapped_rows))

    def test_group_analysis_violin_uses_horizontal_spec_lines_with_annotations(self):
        metric_row = {
            'metric': 'M1',
            'capability_allowed': True,
            'capability': {
                'cp': 1.10,
                'cpk': 1.00,
                'capability': 1.00,
                'capability_type': 'Cpk',
                'group': 'B',
                'capability_ci': {'cp': {'lower': 0.9, 'upper': 1.3}, 'cpk': {'lower': 0.75, 'upper': 1.2}},
                'status': 'ok',
            },
            'chart_payload': {
                'groups': [
                    {'group': 'A', 'values': [1.01, 1.02, 1.03]},
                    {'group': 'B', 'values': [1.00, 1.01, 1.02]},
                ],
                'spec_limits': {'lsl': 0.95, 'nominal': 1.00, 'usl': 1.05},
            },
        }

        captured_axes = []
        original_subplots = export_data_thread_module.plt.subplots

        def _capture_subplots(*args, **kwargs):
            fig, ax = original_subplots(*args, **kwargs)
            captured_axes.append(ax)
            return fig, ax

        with (
            patch.object(export_data_thread_module, '_HAS_SEABORN', False),
            patch('metroliza.exporting.export_data_thread.plt.subplots', side_effect=_capture_subplots),
        ):
            result = ExportDataThread._render_group_analysis_plot_asset(metric_row, 'violin')

        self.assertIn('image_data', result)
        self.assertIn('description', result)
        self.assertIn('A n=3, mean=1.020', result['description'])
        self.assertIn('Capability summary: marginal. Cp=1.100, Cpk=1.000.', result['description'])
        self.assertNotIn('pooled', result['description'].lower())
        self.assertIn('Group with lowest capability: B.', result['description'])
        self.assertEqual(len(captured_axes), 1)
        ax = captured_axes[0]
        horizontal_levels = {
            round(float(line.get_ydata()[0]), 3)
            for line in ax.lines
            if len(line.get_ydata()) >= 2 and abs(float(line.get_ydata()[0]) - float(line.get_ydata()[-1])) < 1e-9
        }
        self.assertTrue({0.95, 1.0, 1.05}.issubset(horizontal_levels))
        annotation_texts = [text.get_text() for text in ax.texts]
        self.assertIn('USL=1.05', annotation_texts)
        self.assertIn('Nominal=1', annotation_texts)
        self.assertIn('LSL=0.95', annotation_texts)
        self.assertTrue(any(str(text).startswith('μ=') for text in annotation_texts))
        self.assertTrue(any('Capability: Marginal' in str(text) for text in annotation_texts))
        self.assertTrue(any('Group with lowest capability: B' in text for text in annotation_texts))
        self.assertTrue(any('95% CI 0.750 to 1.200' in str(text) for text in annotation_texts))

    def test_group_analysis_violin_dashboard_asset_omits_ci_callouts(self):
        metric_row = {
            'metric': 'M1',
            'capability_allowed': True,
            'capability': {
                'cp': 1.10,
                'cpk': 1.00,
                'capability': 1.00,
                'capability_type': 'Cpk',
                'group': 'B',
                'capability_ci': {'cp': {'lower': 0.9, 'upper': 1.3}, 'cpk': {'lower': 0.75, 'upper': 1.2}},
                'status': 'ok',
            },
            'chart_payload': {
                'groups': [
                    {'group': 'A', 'values': [1.01, 1.02, 1.03]},
                    {'group': 'B', 'values': [1.00, 1.01, 1.02]},
                ],
                'spec_limits': {'lsl': 0.95, 'nominal': 1.00, 'usl': 1.05},
            },
        }

        captured_axes = []
        original_subplots = export_data_thread_module.plt.subplots

        def _capture_subplots(*args, **kwargs):
            fig, ax = original_subplots(*args, **kwargs)
            captured_axes.append(ax)
            return fig, ax

        with (
            patch.object(export_data_thread_module, '_HAS_SEABORN', False),
            patch('metroliza.exporting.export_data_thread.plt.subplots', side_effect=_capture_subplots),
        ):
            result = ExportDataThread._render_group_analysis_plot_asset(metric_row, 'violin', audience='dashboard')

        self.assertIn('image_data', result)
        self.assertIn('description', result)
        self.assertIn('Capability summary: marginal. Cp=1.100, Cpk=1.000.', result['description'])
        self.assertNotIn('pooled', result['description'].lower())
        self.assertIn('Group with lowest capability: B.', result['description'])
        self.assertNotIn('95% CI', result['description'])
        self.assertNotIn('lower confidence bound', result['description'])
        self.assertEqual(len(captured_axes), 1)
        annotation_texts = [text.get_text() for text in captured_axes[0].texts]
        self.assertTrue(any('Capability: Marginal' in str(text) for text in annotation_texts))
        self.assertTrue(any('Group with lowest capability: B' in text for text in annotation_texts))
        self.assertFalse(any('95% CI' in str(text) for text in annotation_texts))
        self.assertFalse(any('Lower CI' in str(text) for text in annotation_texts))

    def test_group_analysis_histogram_keeps_vertical_spec_lines(self):
        metric_row = {
            'metric': 'M1',
            'capability_allowed': True,
            'capability': {
                'cp': 1.10,
                'cpk': 1.00,
                'capability': 1.00,
                'capability_type': 'Cpk',
                'capability_ci': {'cp': {'lower': 0.9, 'upper': 1.3}, 'cpk': {'lower': 0.75, 'upper': 1.2}},
                'status': 'ok',
            },
            'chart_payload': {
                'groups': [
                    {'group': 'A', 'values': [1.01, 1.02, 1.03]},
                    {'group': 'B', 'values': [1.00, 1.01, 1.02]},
                ],
                'spec_limits': {'lsl': 0.95, 'nominal': 1.00, 'usl': 1.05},
            },
        }

        fig = MagicMock()
        ax = MagicMock()
        with (
            patch('metroliza.exporting.export_data_thread.plt.subplots', return_value=(fig, ax)),
            patch('metroliza.exporting.export_data_thread.plt.close'),
        ):
            result = ExportDataThread._render_group_analysis_plot_asset(metric_row, 'histogram')

        self.assertIn('image_data', result)
        self.assertIn('description', result)
        self.assertIn('Capability summary: marginal. Cp=1.100, Cpk=1.000.', result['description'])
        self.assertNotIn('pooled', result['description'].lower())
        self.assertNotIn('Group with lowest capability', result['description'])
        self.assertEqual(ax.axvline.call_count, 5)
        ax.axhline.assert_not_called()
        histogram_labels = [kwargs.get('label') for _args, kwargs in ax.hist.call_args_list]
        self.assertEqual(histogram_labels, ['A (n=3, μ=1.020, σ=0.010)', 'B (n=3, μ=1.010, σ=0.010)'])
        for _args, kwargs in ax.hist.call_args_list:
            weights = kwargs.get('weights')
            self.assertIsNotNone(weights)
            self.assertAlmostEqual(float(sum(weights)), 1.0)
        self.assertGreaterEqual(ax.plot.call_count, 2)
        for _args, kwargs in ax.plot.call_args_list:
            self.assertIn(kwargs.get('color'), ['#0072B2', '#D55E00'])
        ax.set_ylabel.assert_any_call('Frequency (%)')
        _legend_args, legend_kwargs = ax.legend.call_args
        self.assertEqual(legend_kwargs.get('title'), 'Group (n, mean, σ)')
        histogram_note_texts = [args[2] for args, _kwargs in ax.text.call_args_list if len(args) >= 3]
        self.assertTrue(any('Capability: Marginal' in str(text) for text in histogram_note_texts))
        self.assertTrue(any('95% CI 0.750 to 1.200' in str(text) for text in histogram_note_texts))

    def test_group_analysis_histogram_dashboard_asset_omits_ci_callouts(self):
        metric_row = {
            'metric': 'M1',
            'capability_allowed': True,
            'capability': {
                'cp': 1.10,
                'cpk': 1.00,
                'capability': 1.00,
                'capability_type': 'Cpk',
                'capability_ci': {'cp': {'lower': 0.9, 'upper': 1.3}, 'cpk': {'lower': 0.75, 'upper': 1.2}},
                'status': 'ok',
            },
            'chart_payload': {
                'groups': [
                    {'group': 'A', 'values': [1.01, 1.02, 1.03]},
                    {'group': 'B', 'values': [1.00, 1.01, 1.02]},
                ],
                'spec_limits': {'lsl': 0.95, 'nominal': 1.00, 'usl': 1.05},
            },
        }

        fig = MagicMock()
        ax = MagicMock()
        with (
            patch('metroliza.exporting.export_data_thread.plt.subplots', return_value=(fig, ax)),
            patch('metroliza.exporting.export_data_thread.plt.close'),
        ):
            result = ExportDataThread._render_group_analysis_plot_asset(metric_row, 'histogram', audience='dashboard')

        self.assertIn('image_data', result)
        self.assertIn('description', result)
        self.assertIn('Capability summary: marginal. Cp=1.100, Cpk=1.000.', result['description'])
        self.assertNotIn('95% CI', result['description'])
        self.assertNotIn('lower confidence bound', result['description'])
        histogram_note_texts = [args[2] for args, _kwargs in ax.text.call_args_list if len(args) >= 3]
        self.assertTrue(any('Capability: Marginal' in str(text) for text in histogram_note_texts))
        self.assertFalse(any('95% CI' in str(text) for text in histogram_note_texts))
        self.assertFalse(any('Lower CI' in str(text) for text in histogram_note_texts))

    def test_group_analysis_histogram_reuses_resolved_histogram_bin_strategy(self):
        metric_row = {
            'metric': 'M1',
            'chart_payload': {
                'groups': [
                    {'group': 'A', 'values': [0.95, 1.00, 1.05, 1.08]},
                    {'group': 'B', 'values': [0.98, 1.01, 1.02, 1.06]},
                ],
                'spec_limits': {},
            },
        }

        fig = MagicMock()
        ax = MagicMock()
        with (
            patch('metroliza.exporting.export_data_thread.plt.subplots', return_value=(fig, ax)),
            patch('metroliza.exporting.export_data_thread.plt.close'),
            patch('metroliza.exporting.export_data_thread.resolve_histogram_bin_count', return_value={'bin_count': 7, 'method': 'fd', 'sample_size': 8}) as resolve_bins,
            patch('metroliza.exporting.export_data_thread.np.histogram_bin_edges', return_value=[0.95, 0.97, 0.99, 1.01, 1.03, 1.05, 1.07, 1.08]) as histogram_bin_edges,
        ):
            result = ExportDataThread._render_group_analysis_plot_asset(metric_row, 'histogram')

        self.assertIn('image_data', result)
        resolve_bins.assert_called_once()
        histogram_values = resolve_bins.call_args.args[0]
        self.assertEqual(histogram_values.shape, (8,))
        histogram_bin_edges.assert_called_once()
        self.assertEqual(histogram_bin_edges.call_args.kwargs['bins'], 7)

    def test_standard_mode_html_dashboard_includes_group_analysis_data(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = str(Path(temp_dir) / 'metroliza.sqlite')
            out_path = str(Path(temp_dir) / 'export_standard.xlsx')
            grouping_df = _seed_grouped_measurements(db_path)
            grouping_df.loc[grouping_df['GROUP'] == 'B', 'GROUP'] = 'Combined sample'

            request = ExportRequest(
                paths=AppPaths(db_file=db_path, excel_file=out_path),
                options=ExportOptions(
                    generate_summary_sheet=False,
                    generate_html_dashboard=True,
                    group_analysis_level='standard',
                ),
                grouping_df=grouping_df,
            )
            thread = ExportDataThread(request)
            thread.run()

            sheet_names = _xlsx_sheet_names(out_path)
            self.assertNotIn('Group Analysis', sheet_names)
            self.assertNotIn('Group Analysis Plots', sheet_names)

            html_path = resolve_html_dashboard_path(out_path)
            assets_path = resolve_html_dashboard_assets_dir(html_path)
            self.assertTrue(Path(html_path).exists())
            generations = list(
                assets_path.parent.glob(f'{assets_path.name}.generation-*')
            )
            self.assertEqual(1, len(generations))
            self.assertTrue(Path(generations[0], 'plotly-2.27.0.min.js').exists())
            html_text = Path(html_path).read_text(encoding='utf-8')

            self.assertIn('Group Analysis', html_text)
            self.assertIn('FEATURE_1', html_text)
            self.assertIn('Descriptive stats', html_text)
            self.assertNotIn('Group definitions', html_text)
            self.assertIn('Pairwise comparisons', html_text)
            pairwise_table = html_text.split('Pairwise comparisons</div>', 1)[1].split('</table>', 1)[0]
            self.assertIn('<th>Group A</th><th>Group B</th><th>N A</th><th>N B</th><th>Delta mean</th>', pairwise_table)
            self.assertIn('<tr><td>A</td><td>Combined sample</td><td>3</td><td>3</td><td>-0.307</td>', pairwise_table)
            for heading in ('Group A ID', 'Group B ID'):
                self.assertNotIn(f'<th>{heading}</th>', pairwise_table)
            descriptive_table = html_text.split('Descriptive stats</div>', 1)[1].split('</table>', 1)[0]
            self.assertIn('<tr><td>A</td><td>3</td><td>10.1</td>', descriptive_table)
            self.assertIn('<tr><td>Combined sample</td><td>3</td><td>10.407</td>', descriptive_table)
            combined_title = '<div class="subsection-title">Combined sample</div>'
            self.assertEqual(html_text.count(combined_title), 1)
            combined_table = html_text.split(combined_title, 1)[1].split('</table>', 1)[0]
            self.assertIn('<th>N</th><th>Mean</th><th>Sample SD</th><th>Min</th><th>Max</th>', combined_table)
            table = ET.fromstring(combined_table + '</table></div>').find('table')
            labels = [cell.text for cell in table.findall('thead/tr/th')]
            values = [cell.text for cell in table.findall('tbody/tr/td')]
            self.assertEqual(values[:5], ['6', '10.2533', '0.168721', '10.08', '10.42'])
            combined = dict(zip(labels, values))
            self.assertEqual((combined['Fit quality'], combined['NOK'], combined['NOK %']), ('unreliable', '0', '0'))
            for label in ('Est. NOK %', 'Est. PPM', 'Yield %'):
                self.assertIsNone(combined[label])
            self.assertIn('plotly-chart', html_text)
            self.assertIn('data-plotly-spec-dark=', html_text)
            self.assertIn(f'{generations[0].name}/plotly-2.27.0.min.js', html_text)
            self.assertIn('data-theme-choice="auto"', html_text)
            self.assertIn('data-theme-choice="light"', html_text)
            self.assertIn('data-theme-choice="dark"', html_text)
            self.assertIn('chart-lightbox-plotly', html_text)
            self.assertIn('plotly-expand-trigger', html_text)
            self.assertNotIn('No extended summary charts were generated.', html_text)


if __name__ == '__main__':
    unittest.main()
