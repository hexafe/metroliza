"""Run the selected #912 measurement and grouping calculation with Qt blocked."""

import os
from pathlib import Path
import subprocess
import sys


def test_reports_batch_to_group_analysis_without_qt(tmp_path):
    script = """
from collections import Counter
from copy import deepcopy
import importlib.abc
import math
from pathlib import Path
import sys

attempts = []

class RejectQt(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.partition('.')[0] == 'PyQt6':
            attempts.append(fullname)
            raise AssertionError(f'Unexpected Qt import {fullname}')

sys.meta_path.insert(0, RejectQt())
from metroliza.analytics.group_analysis_service import GroupAnalysisCancelled
from metroliza.exporting.export_grouping_utils import prepare_grouping_dataframe
from metroliza.exporting.export_query_service import build_export_dataframe
from metroliza.exporting.report_group_analysis import analyze_report_groups, prepare_report_group_analysis
from metroliza.parsing.cmm_report_parser import CMMReportParser
from metroliza.parsing.report_batch import parse_new_reports
from metroliza.reports.db import read_sql_query_result, sqlite_readonly_connection_scope
from metroliza.reports.report_query_service import build_measurement_filter_query
from metroliza.reports.report_repository import ReportRepository
from metroliza.reports.report_schema import ensure_report_schema
from tests.report_analysis_fixtures import persist_typed_value_controls, write_reference_pdf, write_reference_pdfs

root = Path(sys.argv[1])
source = root / 'source'
references, dates = write_reference_pdfs(source)
write_reference_pdf(source / 'excluded.pdf', 4, '10.05', '0.05', axis='Y')
references['excluded.pdf'] = 'REF-EXCLUDED'
dates['excluded.pdf'] = '2026-05-04'
database = str(root / 'reports.sqlite')
ensure_report_schema(database)

batch = parse_new_reports(
    [source / name for name in references], set(),
    parser_factory=lambda path: CMMReportParser(str(path), database, metadata_parsing_mode='light'),
    persist_report=lambda parser: parser.import_report_if_absent(),
    require_typed_persistence_outcome=True,
)
assert (batch.total_files, batch.imported_files, batch.failed_files) == (4, 4, 0), batch
repo = ReportRepository(database)
with sqlite_readonly_connection_scope(database) as connection:
    report_ids = dict(connection.execute('SELECT file_name, report_id FROM vw_report_overview'))
assert report_ids.keys() == references.keys(), report_ids
for name, report_id in report_ids.items():
    repo.update_report_metadata_fields(report_id, {'reference': references[name], 'report_date': dates[name]})
persist_typed_value_controls(root, database)

assignments = prepare_grouping_dataframe([
    {'REPORT_ID': report_ids['source-1.pdf'], 'GROUP': 'Batch A'},
    {'REPORT_ID': report_ids['source-2.pdf'], 'GROUP': 'Batch B'},
])
with sqlite_readonly_connection_scope(database) as connection:
    selected = read_sql_query_result(database, build_measurement_filter_query(ax_values=('X',)), connection=connection)
    rows = build_export_dataframe(selected.rows, selected.columns)
    prepared = prepare_report_group_analysis(rows, assignments, analysis_level='standard', requested_scope='auto')
    assert not prepared.has_unmatched_assignments
    measurements = prepared.measurements
    assert len(measurements) == 5 and set(measurements['AX']) == {'X'}
    finite_by_reference = Counter(
        row['REFERENCE'] or '' for row in measurements.iter_rows(as_dict=True)
        if row['MEAS'] is not None and math.isfinite(row['MEAS'])
    )
    assert finite_by_reference == {'REF-SHARED': 2, '': 1}, finite_by_reference

    progress = []
    payload, warnings = analyze_report_groups(
        prepared, alias_db_path=database, alias_connection=connection,
        progress_callback=progress.append,
    )
    assert payload['status'] == 'ready' and payload['effective_scope'] == 'single_reference', payload['status']
    assert progress and any('without a reference' in warning for warning in warnings)
    metric, = payload['metric_rows']
    pair, = metric['pairwise_rows']
    assert (pair['group_a'], pair['group_b'], pair['n_a'], pair['n_b']) == ('Batch A', 'Batch B', 1, 1), pair
    assert pair['test_used'] == 'insufficient_n' and pair['p_value'] is None, pair
    assert 'LOW N' in pair['flags'], pair

    unmatched = prepare_report_group_analysis(
        rows, prepare_grouping_dataframe([{'REPORT_ID': -1, 'GROUP': 'Unmatched'}]),
        analysis_level='standard', requested_scope='single_reference',
    )
    skipped, warnings = analyze_report_groups(unmatched)
    assert skipped['status'] == 'skipped' and skipped['effective_scope'] == 'single_reference', skipped
    assert skipped['skip_reason']['code'] == 'grouping_not_applied', skipped
    assert warnings == [skipped['skip_reason']['message']], warnings

    expected_skipped = deepcopy(skipped)
    warning = warnings[0]
    warnings.append('Changed by a consumer')
    assert skipped == expected_skipped
    skipped['skip_reason']['code'] = 'changed_by_consumer'
    skipped['metric_rows'].append({})
    repeated, repeated_warnings = analyze_report_groups(unmatched)
    assert repeated == expected_skipped, repeated
    assert repeated_warnings == [warning], repeated_warnings

    try:
        analyze_report_groups(prepared, should_cancel=lambda: True)
    except GroupAnalysisCancelled:
        pass
    else:
        raise AssertionError('Cancellation did not interrupt Group Analysis')

assert not attempts, attempts
assert not any(name.partition('.')[0] == 'PyQt6' for name in sys.modules)
"""
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-B", "-c", script, str(tmp_path)],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": os.pathsep.join((str(root / "src"), str(root)))},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
