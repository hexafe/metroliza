"""Capability provenance (spec mode, unavailable reason, intervals, strategy) in Reports outputs."""

from pathlib import Path

import numpy as np
import pytest
from openpyxl import load_workbook
from xlsxwriter import Workbook

from metroliza.analytics.group_analysis_service import build_group_descriptive_rows
from metroliza.charts.export_html_dashboard import (
    _normalize_group_analysis_manifest,
    _render_group_analysis_metric,
)
from metroliza.exporting.export_backends import XlsxWorkbookAdapter
from metroliza.exporting.group_analysis_writer import write_group_analysis_sheet
from metroliza.shared.capability_provenance import (
    capability_unavailable_reason,
    format_capability_provenance,
)

SPREAD = [9.9, 10.0, 10.1, 10.0, 9.95, 10.05]
BILATERAL = {'lsl': 9.5, 'nominal': 10.0, 'usl': 10.5}
UPPER = {'lsl': None, 'nominal': None, 'usl': 10.5}
LOWER = {'lsl': 9.5, 'nominal': None, 'usl': None}
NO_LIMITS = {'lsl': None, 'nominal': None, 'usl': None}
STRATEGY = 'Per-group normal-theory capability'  # as produced by hexafe-groupstats


def _metric(group_values, spec, *, strategy=STRATEGY, allowed=True):
    rows = build_group_descriptive_rows(
        {name: np.asarray(values, dtype=float) for name, values in group_values.items()},
        spec_payload=spec,
        allow_capability=allowed,
    )
    return {
        'metric': 'M1',
        'group_count': len(rows),
        'descriptive_stats': rows,
        'capability_allowed': allowed,
        'capability_strategy': strategy,
        'spec': spec,
    }


def _with_insufficient_group(metric_row):
    # The canonical builder drops empty groups, so the stored insufficient_data case is a literal row.
    empty = {
        'group': 'B', 'n': 0, 'capability': None, 'capability_type': None,
        'capability_ci': {'cp': None, 'cpk': None},
        'capability_status': 'insufficient_data', 'capability_mode': 'bilateral',
    }
    return {**metric_row, 'descriptive_stats': [*metric_row['descriptive_stats'], empty]}


def _xlsx_group_rows(tmp_path, metric_row):
    path = tmp_path / 'group_analysis.xlsx'
    with Workbook(path) as workbook:
        worksheet = XlsxWorkbookAdapter(workbook).add_worksheet('Group Analysis')
        write_group_analysis_sheet(worksheet, {'analysis_level': 'light', 'metric_rows': [metric_row]})
    saved = load_workbook(path, read_only=True)
    try:
        rows = list(saved['Group Analysis'].values)
    finally:
        saved.close()
    table = next(i for i, row in enumerate(rows) if row[0] == 'Descriptive stats')
    data = []
    for row in rows[table + 2:]:
        if row[0] is None:
            break
        data.append(row)
    return rows, data


def _html_text(tmp_path, metric_row):
    payload = {'status': 'ready', 'metric_rows': [metric_row]}
    manifest = _normalize_group_analysis_manifest(payload, None, asset_directory=Path(tmp_path))
    return _render_group_analysis_metric(manifest['metrics'][0])


def test_service_rows_carry_status_and_mode_for_every_case():
    rows = {
        'bilateral': build_group_descriptive_rows({'A': np.asarray(SPREAD)}, spec_payload=BILATERAL, allow_capability=True),
        'upper': build_group_descriptive_rows({'A': np.asarray(SPREAD)}, spec_payload=UPPER, allow_capability=True),
        'none': build_group_descriptive_rows({'A': np.asarray(SPREAD)}, spec_payload=NO_LIMITS, allow_capability=True),
        'disabled': build_group_descriptive_rows({'A': np.asarray(SPREAD)}, spec_payload=BILATERAL, allow_capability=False),
    }
    assert (rows['bilateral'][0]['capability_status'], rows['bilateral'][0]['capability_mode']) == ('ok', 'bilateral')
    assert (rows['upper'][0]['capability_status'], rows['upper'][0]['capability_mode']) == ('ok', 'upper_only')
    assert (rows['none'][0]['capability_status'], rows['none'][0]['capability_mode']) == ('not_applicable', 'unusable')
    assert (rows['disabled'][0]['capability_status'], rows['disabled'][0]['capability_mode']) == (None, None)


@pytest.mark.parametrize(
    ('status', 'mode', 'expected'),
    [
        ('not_applicable', 'unusable', 'no specification limits'),
        ('not_applicable', 'bilateral', 'zero spread'),
        ('insufficient_data', 'bilateral', 'not enough data'),
        ('not_applicable', 'upper_only', 'zero spread'),
        ('not_applicable', 'lower_only', 'zero spread'),
        ('insufficient_data', None, 'not enough data'),
        ('ok', 'bilateral', ''),
        (None, None, ''),
    ],
)
def test_unavailable_reason_is_derived_from_status_and_mode_only(status, mode, expected):
    assert capability_unavailable_reason(status, mode) == expected


def test_provenance_text_never_gives_one_sided_value_a_two_sided_label():
    assert format_capability_provenance({'capability': 1.4, 'capability_mode': 'upper_only'}) == 'Upper limit only'
    assert format_capability_provenance({'capability': 1.4, 'capability_mode': 'lower_only'}) == 'Lower limit only'
    assert format_capability_provenance({'capability': 1.4, 'capability_mode': 'bilateral'}) == 'Two-sided limits'
    assert format_capability_provenance({'capability': 1.4}) == ''


def test_xlsx_bilateral_row_shows_two_sided_mode_and_both_intervals(tmp_path):
    rows, data = _xlsx_group_rows(tmp_path, _metric({'A': SPREAD}, BILATERAL))
    (row,) = data
    assert row[10] == 'Cpk'
    assert row[14].startswith('Two-sided limits')
    cp_line, cpk_line = row[11].split('\n')
    assert cp_line.startswith('Cp: 95% CI ')
    assert cpk_line.startswith('Cpk: 95% CI ')
    assert any(r[0] == 'Capability method' and r[3] == f'Capability strategy: {STRATEGY}' for r in rows)


def test_xlsx_upper_only_row_is_labelled_cpk_plus_without_cp(tmp_path):
    _rows, data = _xlsx_group_rows(tmp_path, _metric({'A': SPREAD}, UPPER))
    (row,) = data
    assert row[10] == 'Cpk+'
    assert row[14].startswith('Upper limit only')
    assert 'Two-sided' not in row[14]
    assert row[11].startswith('95% CI ')
    assert 'Cp:' not in row[11]


def test_xlsx_lower_only_row_is_labelled_cpk_minus(tmp_path):
    _rows, data = _xlsx_group_rows(tmp_path, _metric({'A': SPREAD}, LOWER))
    (row,) = data
    assert row[10] == 'Cpk-'
    assert row[14].startswith('Lower limit only')
    assert 'Cp:' not in row[11]


def test_xlsx_missing_limits_explains_why_capability_is_unavailable(tmp_path):
    _rows, data = _xlsx_group_rows(tmp_path, _metric({'A': SPREAD}, NO_LIMITS))
    (row,) = data
    assert row[9] is None
    assert row[14].startswith('Not available: no specification limits')


def test_xlsx_constant_data_explains_zero_spread(tmp_path):
    _rows, bilateral = _xlsx_group_rows(tmp_path, _metric({'A': [10.0] * 5}, BILATERAL))
    assert bilateral[0][14].startswith('Not available: zero spread')
    _rows, one_sided = _xlsx_group_rows(tmp_path, _metric({'A': [10.0] * 5}, UPPER))
    assert one_sided[0][14].startswith('Not available: zero spread')


def test_xlsx_insufficient_data_reason_and_no_interval_claim(tmp_path):
    _rows, data = _xlsx_group_rows(tmp_path, _with_insufficient_group(_metric({'A': SPREAD}, BILATERAL)))
    empty = next(row for row in data if row[0] == 'B')
    assert empty[14].startswith('Not available: not enough data')
    assert 'Cp:' not in (empty[11] or '')


def test_xlsx_disabled_capability_shows_no_provenance_or_strategy(tmp_path):
    rows, data = _xlsx_group_rows(tmp_path, _metric({'A': SPREAD}, BILATERAL, allowed=False))
    assert 'limits' not in (data[0][14] or '')
    assert not any(r[0] == 'Capability method' for r in rows)


def test_html_bilateral_shows_limits_and_strategy_but_keeps_simplified_view_without_intervals(tmp_path):
    html_text = _html_text(tmp_path, _metric({'A': SPREAD}, BILATERAL))
    assert 'Capability limits' in html_text
    assert 'Two-sided limits' in html_text
    assert f'Capability strategy: {STRATEGY}' in html_text
    assert 'Capability CI' not in html_text
    assert '95% CI' not in html_text
    assert 'capability_status' not in html_text and 'capability_mode' not in html_text


def test_html_one_sided_rows_use_one_sided_wording_and_type_label(tmp_path):
    upper = _html_text(tmp_path, _metric({'A': SPREAD}, UPPER))
    assert 'Upper limit only' in upper
    assert 'Two-sided limits' not in upper
    assert '<th>Cpk+</th>' in upper
    lower = _html_text(tmp_path, _metric({'A': SPREAD}, LOWER))
    assert 'Lower limit only' in lower
    assert '<th>Cpk-</th>' in lower


def test_html_unavailable_reasons(tmp_path):
    assert 'Not available: no specification limits' in _html_text(tmp_path, _metric({'A': SPREAD}, NO_LIMITS))
    assert 'Not available: zero spread' in _html_text(tmp_path, _metric({'A': [10.0] * 5}, BILATERAL))
    assert 'Not available: not enough data' in _html_text(tmp_path, _with_insufficient_group(_metric({'A': SPREAD}, BILATERAL)))


def test_html_escapes_group_label_and_provenance_text(tmp_path):
    metric = _metric({'<img src=x onerror=alert(1)>': SPREAD}, BILATERAL)
    html_text = _html_text(tmp_path, metric)
    assert '<img src=x' not in html_text
    assert '&lt;img src=x onerror=alert(1)&gt;' in html_text
    assert 'Two-sided limits' in html_text


def _adapter_metric(spec_records, groups):
    from metroliza.analytics.hexafe_groupstats_adapter import analyze_group_metric

    payload = analyze_group_metric(
        'Width', groups, spec_records=spec_records, backend='python', distribution_diagnostics=False,
    )
    return payload, {
        'metric': 'Width',
        'group_count': len(groups),
        'descriptive_stats': payload['descriptive_stats'],
        'capability_allowed': payload['analysis_policy']['allow_capability'],
        'capability_strategy': payload['capability_strategy'],
    }


def _status_by_group(payload):
    return {row['group']: (row['capability_status'], row['capability_mode']) for row in payload['descriptive_stats']}


def test_adapter_rows_carry_bilateral_mode_and_ok_status():
    payload, _metric_row = _adapter_metric(
        [{'lsl': 9.0, 'nominal': 10.0, 'usl': 11.0}], {'A': SPREAD, 'B': [10.1, 10.2, 10.3, 10.4]},
    )
    assert set(_status_by_group(payload).values()) == {('ok', 'bilateral')}


def test_adapter_rows_carry_one_sided_mode_for_geometric_upper_limit():
    groups = {'A': [0.10, 0.11, 0.12, 0.13], 'B': [0.16, 0.17, 0.18, 0.19]}
    payload, _metric_row = _adapter_metric([{'lsl': 0.0, 'nominal': 0.0, 'usl': 0.5}], groups)
    assert set(_status_by_group(payload).values()) == {('ok', 'upper_only')}
    assert all(row['capability_type'] == 'Cpk+' for row in payload['descriptive_stats'])


def test_adapter_rows_without_limits_make_no_provenance_claim_when_capability_is_not_allowed():
    payload, _metric_row = _adapter_metric([], {'A': SPREAD, 'B': [10.1, 10.2, 10.3, 10.4]})
    assert set(_status_by_group(payload).values()) == {(None, None)}


@pytest.mark.parametrize(
    ('spec', 'mode', 'groups'),
    [
        ({'lsl': 9.0, 'nominal': 10.0, 'usl': 11.0}, 'bilateral', {'Single': [10.0], 'Many': SPREAD}),
        ({'lsl': 0.0, 'nominal': 0.0, 'usl': 0.5}, 'upper_only', {'Single': [0.1], 'Many': [0.1, 0.12, 0.13, 0.14]}),
    ],
)
def test_production_path_single_sample_group_reports_not_enough_data_in_xlsx_and_html(tmp_path, spec, mode, groups):
    payload, metric_row = _adapter_metric([spec], groups)
    assert _status_by_group(payload) == {'Single': ('insufficient_data', mode), 'Many': ('ok', mode)}

    _rows, data = _xlsx_group_rows(tmp_path, metric_row)
    notes = {row[0]: row[14] for row in data}
    assert notes['Single'].startswith('Not available: not enough data')
    assert 'zero spread' not in notes['Single']
    assert not notes['Many'].startswith('Not available')

    html_text = _html_text(tmp_path, metric_row)
    assert 'Not available: not enough data' in html_text
    assert 'zero spread' not in html_text


def test_service_payload_treats_fewer_than_two_values_as_insufficient_data():
    from metroliza.analytics.group_analysis_service import compute_capability_payload

    for spec, mode in ((BILATERAL, 'bilateral'), (UPPER, 'upper_only'), (LOWER, 'lower_only')):
        payload = compute_capability_payload([10.0], spec)
        assert (payload['status'], payload['capability_mode'], payload['capability']) == ('insufficient_data', mode, None)
    assert compute_capability_payload([10.0, 10.0], BILATERAL)['status'] == 'not_applicable'


def test_strategy_text_keeps_engine_sentences_and_drops_the_unavailable_marker():
    from metroliza.shared.capability_provenance import format_capability_strategy

    assert format_capability_strategy('Per-group normal-theory capability') == 'Per-group normal-theory capability'
    assert format_capability_strategy('per_group_minimum') == 'per group minimum'
    assert format_capability_strategy('Capability unavailable') == ''
    assert format_capability_strategy(None) == ''


@pytest.mark.parametrize('status', ['not_applicable', 'insufficient_data'])
def test_metric_summary_explains_missing_capability_for_too_few_samples(status):
    from metroliza.exporting.group_analysis_writer import _format_metric_capability_summary

    summary = _format_metric_capability_summary(
        {'capability': {'status': status, 'capability': None, 'cp': None, 'cpk': None, 'capability_type': None}}
    )
    assert summary == 'Capability is not applicable with the current data or spec definition.'
