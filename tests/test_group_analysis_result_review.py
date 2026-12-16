"""Regression controls for Reports input identity, diagnostics and projection ownership."""

from contextlib import closing
from pathlib import Path
import sqlite3

from metroliza.analytics import group_analysis_result as model, group_analysis_service as service
from metroliza.analytics.hexafe_groupstats_adapter import analyze_group_metric
from metroliza.analytics.row_table import RowTable
from metroliza.exporting.export_grouping_utils import prepare_grouping_dataframe
from metroliza.exporting.export_query_service import load_measurement_export_dataframe
from metroliza.exporting.report_group_analysis import prepare_report_group_analysis, run_report_group_analysis
from metroliza.reports.report_query_service import build_measurement_filter_query
from tests.report_analysis_fixtures import build_headless_report_analysis_fixture


def _prepared(database, assignments, scope='auto'):
    query = build_measurement_filter_query(ax_values=('X',))
    rows = load_measurement_export_dataframe(database, query)
    return prepare_report_group_analysis(
        rows, prepare_grouping_dataframe(assignments), analysis_level='light', requested_scope=scope,
    )


def _reference_result(database, assignments):
    return run_report_group_analysis(_prepared(database, assignments)).payload['analysis_result']


def test_real_selection_binds_verbatim_unit_source_occurrence_sample_and_header(tmp_path):
    database, assignments = build_headless_report_analysis_fixture(tmp_path)
    original = _reference_result(database, assignments)
    seen = {original['metrics'][0]['input_digest']}
    first = assignments[0]['REPORT_ID']
    with closing(sqlite3.connect(database)) as conn:
        for sql, params in [
            ("UPDATE report_measurements SET raw_measurement_json=json_set("
             "raw_measurement_json,'$.source_unit',?) WHERE report_id=?", (' µm ', first)),
            ("UPDATE report_measurements SET raw_measurement_json=json_set("
             "raw_measurement_json,'$.source_unit',?) WHERE report_id=?", ('µm', first)),
            ("UPDATE source_files SET sha256=? WHERE id=(SELECT source_file_id FROM parsed_reports WHERE id=?)",
             ('a' * 64, first)),
            ("UPDATE report_metadata SET sample_number=? WHERE report_id=?", ('other', first)),
            ("UPDATE report_measurements SET header=?", ('Other feature',)),
        ]:
            with conn:
                assert conn.execute(sql, params).rowcount > 0
            result = _reference_result(database, assignments)
            metric, = result['metrics']
            assert metric['groups'] == original['metrics'][0]['groups']
            assert result['configuration_id'] == original['configuration_id']
            assert metric['input_digest'] not in seen, sql
            seen.add(metric['input_digest'])
    projected = _prepared(database, assignments).measurements
    row = next(r for r in projected.iter_rows(as_dict=True) if r['REPORT_ID'] == first)
    assert (row['SOURCE_UNIT'], row['SOURCE_IDENTITY']) == ('µm', 'a' * 64)


def test_snapshot_freezes_evidence_and_does_not_publish_it(tmp_path, qapplication_session):
    from openpyxl import load_workbook
    from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest
    from metroliza.exporting.export_data_thread import ExportDataThread

    database, assignments = build_headless_report_analysis_fixture(tmp_path)
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("UPDATE report_measurements SET raw_measurement_json=?", ('{"source_unit":"mm"}',))
    target = tmp_path / 'analysis.xlsx'
    worker = ExportDataThread(ExportRequest(
        paths=AppPaths(db_file=database, excel_file=str(target)),
        options=ExportOptions(group_analysis_level='light'),
        filter_query=build_measurement_filter_query(ax_values=('X',)), grouping_df=assignments,
    ))
    with closing(sqlite3.connect(database)) as conn:
        worker._db_connection = conn
        worker._prepare_export_snapshot()
        try:
            assert worker._snapshot_table_name
            with conn:
                conn.execute("UPDATE report_measurements SET raw_measurement_json='broken'")
            frozen = worker._build_export_filtered_dataframe()
            assert set(frozen['SOURCE_UNIT']) == {'mm'}
            assert all(frozen['SOURCE_IDENTITY'])
        finally:
            worker._cleanup_export_snapshot()
            worker._db_connection = None
    worker.run()
    book = load_workbook(target, read_only=True)
    try:
        assert {'SOURCE_IDENTITY', 'SOURCE_UNIT'}.isdisjoint(next(book['MEASUREMENTS'].values))
    finally:
        book.close()
    assert set(_prepared(database, assignments).measurements['SOURCE_UNIT']) == {None}


def test_closed_database_cli_keeps_private_evidence_in_analysis(tmp_path, monkeypatch):
    from metroliza.app import report_analysis_cli as cli

    database, assignments = build_headless_report_analysis_fixture(tmp_path)
    job = Path(__file__).parent / 'fixtures/reports/canonical_analysis.json'
    observed = []
    analyze = cli.analyze_report_groups

    def capture(prepared, **kwargs):
        observed.append(prepared.measurements)
        return analyze(prepared, **kwargs)

    monkeypatch.setattr(cli, 'analyze_report_groups', capture)
    output = cli.analyze_reports_database(Path(database), job, include_statistics=False, include_measurements=True)
    assert all(observed[0]['SOURCE_IDENTITY'])
    assert 'SOURCE_UNIT' in observed[0].columns
    assert {row['REPORT_ID'] for row in output['measurements']} >= {a['REPORT_ID'] for a in assignments}
    assert all({'SOURCE_IDENTITY', 'SOURCE_UNIT'}.isdisjoint(row) for row in output['measurements'])


def test_metric_alias_and_effective_spec_status_are_bound_independently(tmp_path, monkeypatch):
    database, assignments = build_headless_report_analysis_fixture(tmp_path)
    prepared = _prepared(database, assignments)

    def digest():
        result = run_report_group_analysis(prepared, alias_db_path=database).payload['analysis_result']
        return result['metrics'][0]['input_digest']

    initial = digest()
    from metroliza.reports.characteristic_alias_service import upsert_characteristic_alias
    upsert_characteristic_alias(database, alias_name='SMOKE FEATURE - X', canonical_name='renamed',
                                scope_type='reference', scope_value='REF-SHARED')
    renamed = digest()
    assert renamed != initial
    analyze = service.analyze_group_metric

    def mismatch(*args, **kwargs):
        return {**analyze(*args, **kwargs), 'spec_status': 'LIMIT_MISMATCH'}

    monkeypatch.setattr(service, 'analyze_group_metric', mismatch)
    assert digest() != renamed


def test_metric_name_is_never_an_engine_reason_code():
    package = analyze_group_metric('width', {'A': [1, float('inf')], 'B': [2]}, spec_records=[])
    warning, = [w for w in package['warnings'] if w.startswith('width: removed')]
    reasons = model.analysis_issues([warning, 'unknown_word', 'zero_variance: removed 1 value', 'test_error:detail'])
    assert [r['code'] for r in reasons] == ['engine_warning', 'test_error']


def _small_table():
    return RowTable(columns=('REFERENCE', 'GROUP', 'HEADER', 'MEAS', 'LSL', 'NOMINAL', 'USL'),
                    rows=tuple((ref, name, 'W', value, 0, 5, 10)
                               for ref in ('R2', 'R1') for name, values in [('B', (3, 5, 6)), ('A', (1, 2, 4))]
                               for value in values))


def test_engine_revision_changes_config_identity(monkeypatch):
    import hexafe_groupstats

    def analyze():
        return service.build_group_analysis_payload(
            _small_table(), distribution_fit_policy={'mode': 'never'},
        )['analysis_result']

    original = analyze()
    assert original['configuration']['engine_version'] == hexafe_groupstats.__version__
    monkeypatch.setattr(hexafe_groupstats, '__version__', 'synthetic-version')
    assert analyze()['configuration_id'] != original['configuration_id']


def test_options_and_nested_counts_are_detached():
    options = {'alpha': 0.05}
    excluded = {'count': 1, 'by_metric': {'W': {'missing': 1, 'non_finite': 0}}}
    result = model.group_result(
        requested_scope='auto', effective_scope='single_reference', level='light', descriptors=[],
        fit_policy={'mode': 'never', 'max_fit_samples_per_metric': None}, options=options, excluded=excluded,
    )
    options['alpha'] = 0.01
    excluded['by_metric']['W']['missing'] = 2
    assert result['configuration']['options']['alpha'] == 0.05
    assert result['excluded_measurements']['by_metric']['W']['missing'] == 1


def test_multi_reference_keeps_exact_pair_probabilities(monkeypatch):
    probabilities = []
    analyze = service.analyze_group_metric

    def capture(*args, **kwargs):
        package = analyze(*args, **kwargs)
        pair, = package['pairwise_rows']
        probabilities.append((pair['p_value'], pair['adjusted_p_value']))
        return package

    monkeypatch.setattr(service, 'analyze_group_metric', capture)
    result = service.build_group_analysis_payload(
        _small_table(), requested_scope='multi_reference', distribution_fit_policy={'mode': 'never'},
    )['analysis_result']
    assert result['configuration']['effective_scope'] == 'multi_reference'
    assert [m['reference'] for m in result['metrics']] == ['R1', 'R2']
    assert len({m['input_digest'] for m in result['metrics']}) == 2
    for metric, expected in zip(result['metrics'], probabilities, strict=True):
        pair, = metric['pairs']
        assert 0 < expected[0] < 1 and round(expected[0], 5) != expected[0]
        assert (pair['p_value'], pair['adjusted_p_value']) == expected


def test_reports_skip_preserves_all_run_reasons(tmp_path):
    database, assignments = build_headless_report_analysis_fixture(tmp_path)
    prepared = _prepared(database, assignments, scope='multi_reference')
    result = run_report_group_analysis(prepared).payload['analysis_result']
    assert result['status'] == 'skipped' and result['metrics'] == []
    assert [d['code'] for d in result['issues']] == [
        'forced_multi_reference_scope_mismatch', 'no_comparable_metrics', 'reports_missing_reference',
    ]


def test_insufficient_groups_is_a_run_level_skip():
    table = RowTable(columns=('REFERENCE', 'GROUP', 'HEADER', 'MEAS'), rows=(('R', 'A', 'W', 1),))
    result = service.build_group_analysis_payload(table)['analysis_result']
    assert result['status'] == 'skipped' and not result['skipped_metrics']
    assert [d['code'] for d in result['issues']] == ['insufficient_groups']


def test_batched_identity_keeps_non_sql_samples_and_resolved_group_keys():
    from decimal import Decimal

    def digest(sample, label='A', key='one'):
        table = RowTable(
            columns=('GROUP', 'REFERENCE', 'MEAS', 'SAMPLE_NUMBER'),
            rows=((label, 'R', 1.0, 'first'),) * 256 + ((label, 'R', 2.0, sample),),
        )
        return model._input_digest(table, {label: key}, 'width', 'EXACT_MATCH')

    assert digest(Decimal('1.50')) == digest('1.50', label='renamed')
    assert digest('1.50') != digest('1.50', key='two')
    assert digest('1.50') != digest('1.60')


def test_no_comparable_metrics_when_each_group_measures_a_different_feature():
    rows = RowTable(
        columns=('REPORT_ID', 'REFERENCE', 'HEADER', 'MEAS'),
        rows=((1, 'R', 'width', 1.0), (2, 'R', 'height', 2.0)),
    )
    prepared = prepare_report_group_analysis(
        rows, prepare_grouping_dataframe([{'REPORT_ID': 1, 'GROUP': 'A'}, {'REPORT_ID': 2, 'GROUP': 'B'}]),
        analysis_level='light', requested_scope='auto',
    )
    result = run_report_group_analysis(prepared).payload['analysis_result']
    assert result['status'] == 'ready' and result['metrics'] == []
    assert [issue['code'] for issue in result['issues']] == ['no_comparable_metrics']
    assert {m['metric'] for m in result['skipped_metrics']} == {'width', 'height'}
    assert all(m['issues'][0]['code'] == 'insufficient_groups' for m in result['skipped_metrics'])
