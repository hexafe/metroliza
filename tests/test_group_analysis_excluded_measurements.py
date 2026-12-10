"""Excluded measurements and analysis warnings reach Group Analysis outputs (#934)."""

import math
from pathlib import Path

import pandas as pd
import pytest
from openpyxl import load_workbook
from xlsxwriter import Workbook

from metroliza.analytics.group_analysis_service import (
    _build_warning_summary,
    _classify_meas_exclusion,
    build_group_analysis_payload,
)
from metroliza.charts.export_html_dashboard import write_export_html_dashboard
from metroliza.exporting.export_backends import XlsxWorkbookAdapter
from metroliza.exporting.group_analysis_writer import write_group_analysis_diagnostics_sheet

NAN = math.nan
INF = math.inf

DIA_A = [10.0, 10.1, 9.9, 10.05]
DIA_B = [10.3, 10.2, 10.4, 10.25]
LEN_A = [1.0, 1.1, 0.9, 1.05]
LEN_B = [1.3, 1.2, 1.4, 1.25]
BAD_A = ['', 'abc', None]
BAD_B = [NAN, INF, -INF]

DIA_MESSAGE = 'DIA: excluded 6 measurements (3 missing, 3 non-finite) before analysis.'


def _frame(groups, *, reference='R1'):
    """groups: {(metric, group): [values]} -> long frame with an exact specification."""
    rows = []
    for (metric, group), values in groups.items():
        for value in values:
            rows.append(
                {
                    'REFERENCE': reference,
                    'HEADER - AX': metric,
                    'GROUP': group,
                    'MEAS': value,
                    'LSL': 9.0,
                    'NOMINAL': 10.0,
                    'USL': 11.0,
                }
            )
    return pd.DataFrame(rows)


def _run(frame, **kwargs):
    return build_group_analysis_payload(
        frame,
        requested_scope=kwargs.pop('requested_scope', 'auto'),
        analysis_level='light',
        backend='python',
        distribution_diagnostics=False,
        **kwargs,
    )


def _dirty_groups():
    return {
        ('DIA', 'A'): [*DIA_A, *BAD_A],
        ('DIA', 'B'): [*DIA_B, *BAD_B],
        ('LEN', 'A'): LEN_A,
        ('LEN', 'B'): LEN_B,
    }


def _clean_groups():
    return {('DIA', 'A'): DIA_A, ('DIA', 'B'): DIA_B, ('LEN', 'A'): LEN_A, ('LEN', 'B'): LEN_B}


def _previous_warning_count(payload):
    """Warning count as computed before exclusions were reported (limits, flags, skipped metrics)."""
    count = len(payload['diagnostics']['skipped_metrics'])
    for row in payload['metric_rows']:
        limits = str(row.get('comparability_summary', {}).get('interpretation_limits') or 'none')
        flags = str(row.get('metric_flags') or 'none')
        count += (limits != 'none') + (flags != 'none')
    return count


def _metric_rows_repr(payload):
    return repr(payload['metric_rows'])


# ------------------------------------------------------------------ service


def test_service_counts_each_excluded_reason_per_metric():
    diagnostics = _run(_frame(_dirty_groups()))['diagnostics']

    assert diagnostics['excluded_measurements'] == {
        'count': 6,
        'by_metric': {'DIA': {'missing': 3, 'non_finite': 3}},
    }
    assert DIA_MESSAGE in diagnostics['warning_summary']['messages']
    assert not any(message.startswith('LEN: excluded') for message in diagnostics['warning_summary']['messages'])


def test_service_statistics_match_the_same_data_with_bad_rows_removed_up_front():
    dirty = _run(_frame(_dirty_groups()))
    clean = _run(_frame(_clean_groups()))

    assert _metric_rows_repr(dirty) == _metric_rows_repr(clean)
    assert clean['diagnostics']['excluded_measurements'] == {'count': 0, 'by_metric': {}}


def test_service_warning_count_equals_messages_plus_skipped_metrics():
    summary = _run(_frame(_dirty_groups()))['diagnostics']['warning_summary']
    assert summary['count'] == len(summary['messages'])
    assert len(summary['messages']) == len(set(summary['messages']))


def test_service_metric_with_only_excluded_rows_still_reports_the_exclusions():
    groups = {**_clean_groups(), ('GONE', 'A'): ['', NAN], ('GONE', 'B'): [INF, 'x']}
    payload = _run(_frame(groups))

    assert [row['metric'] for row in payload['metric_rows']] == ['DIA', 'LEN']
    assert payload['diagnostics']['excluded_measurements']['by_metric'] == {
        'GONE': {'missing': 2, 'non_finite': 2}
    }
    assert 'GONE: excluded 4 measurements (2 missing, 2 non-finite) before analysis.' in (
        payload['diagnostics']['warning_summary']['messages']
    )


def test_service_multi_reference_uses_the_metric_row_identity():
    frame = pd.concat(
        [
            _frame(_dirty_groups(), reference='R1'),
            _frame(_clean_groups(), reference='R2'),
        ],
        ignore_index=True,
    )
    payload = _run(frame, requested_scope='multi_reference')

    by_metric = payload['diagnostics']['excluded_measurements']['by_metric']
    assert by_metric == {'R1 :: DIA': {'missing': 3, 'non_finite': 3}}
    assert {row['metric'] for row in payload['metric_rows']} >= {'R1 :: DIA', 'R2 :: DIA'}
    assert 'R1 :: DIA: excluded 6 measurements (3 missing, 3 non-finite) before analysis.' in (
        payload['diagnostics']['warning_summary']['messages']
    )


def test_service_ignores_exclusions_in_metrics_outside_the_eligible_set():
    payload = _run(_frame(_dirty_groups()), eligible_metrics=['LEN'])
    assert payload['diagnostics']['excluded_measurements'] == {'count': 0, 'by_metric': {}}


def test_service_skipped_run_reports_no_exclusions():
    payload = _run(_frame({('DIA', 'A'): [*DIA_A, *BAD_A]}))
    assert payload['status'] == 'skipped'
    assert payload['diagnostics']['excluded_measurements'] == {'count': 0, 'by_metric': {}}


@pytest.mark.parametrize(
    ('raw', 'coerced', 'expected'),
    [
        (1.5, 1.5, None),
        ('2', 2.0, None),
        (None, None, 'missing'),
        ('', None, 'missing'),
        ('   ', None, 'missing'),
        ('abc', None, 'missing'),
        (NAN, None, 'non_finite'),
        ('nan', None, 'non_finite'),
        (INF, INF, 'non_finite'),
        (-INF, -INF, 'non_finite'),
        ('inf', INF, 'non_finite'),
    ],
)
def test_classification_of_excluded_values(raw, coerced, expected):
    assert _classify_meas_exclusion(raw, coerced) == expected


# --------------------------------------------------------- warning summary


def test_warning_summary_ignores_metric_row_engine_warnings():
    rows = [
        {'metric': 'DIA', 'warnings': ['ci_unavailable_n_lt_25', 'small_n']},
        {'metric': 'AAA', 'warnings': ['one_sided_spec'], 'metric_flags': 'LOW N'},
    ]
    summary = _build_warning_summary(rows, [{'metric': 'SKIP', 'reason': 'nom_mismatch'}])

    assert summary['messages'] == ['AAA: LOW N']
    assert summary['count'] == 2
    assert summary['skip_reason_counts'] == {'nom_mismatch': 1}


def test_warning_summary_places_exclusion_messages_first_in_metric_order():
    excluded = {
        'count': 3,
        'by_metric': {'B': {'missing': 1, 'non_finite': 0}, 'A': {'missing': 0, 'non_finite': 2}, 'Z': {'missing': 0, 'non_finite': 0}},
    }
    summary = _build_warning_summary([], [], excluded)

    assert summary['messages'] == [
        'A: excluded 2 measurements (2 non-finite) before analysis.',
        'B: excluded 1 measurement (1 missing) before analysis.',
    ]
    assert summary['count'] == 2


def test_warning_summary_without_exclusions_or_row_warnings_matches_the_previous_count():
    rows = [{'metric': 'M', 'metric_flags': 'LOW N', 'comparability_summary': {'interpretation_limits': 'none'}}]
    summary = _build_warning_summary(rows, [{'metric': 'S', 'reason': 'insufficient_groups'}])
    assert summary == {'count': 2, 'messages': ['M: LOW N'], 'skip_reason_counts': {'insufficient_groups': 1}}


def test_service_small_sample_warning_count_is_not_inflated_by_engine_warning_codes():
    payload = _run(_frame(_clean_groups()))
    diagnostics = payload['diagnostics']

    assert any(row['warnings'] for row in payload['metric_rows'])
    assert diagnostics['excluded_measurements'] == {'count': 0, 'by_metric': {}}
    assert not any('ci_unavailable' in message for message in diagnostics['warning_summary']['messages'])
    assert diagnostics['warning_summary']['count'] == _previous_warning_count(payload)


def test_service_without_exclusions_keeps_the_zero_payload_and_the_previous_warning_count():
    payload = _run(_frame(_clean_groups()))
    diagnostics = payload['diagnostics']

    assert diagnostics['excluded_measurements'] == {'count': 0, 'by_metric': {}}
    assert diagnostics['warning_summary']['count'] == _previous_warning_count(payload)


# ------------------------------------------------------------------ outputs


def test_xlsx_diagnostics_sheet_contains_the_exclusion_message(tmp_path):
    diagnostics = _run(_frame(_dirty_groups()))['diagnostics']
    path = tmp_path / 'diagnostics.xlsx'
    with Workbook(path) as workbook:
        worksheet = XlsxWorkbookAdapter(workbook).add_worksheet('Group Analysis Diagnostics')
        write_group_analysis_diagnostics_sheet(worksheet, diagnostics)

    saved = load_workbook(path, read_only=True)
    try:
        cells = [str(cell) for row in saved['Group Analysis Diagnostics'].values for cell in row if cell is not None]
    finally:
        saved.close()
    assert any(DIA_MESSAGE in cell for cell in cells)


def test_html_dashboard_contains_the_exclusion_message(tmp_path):
    payload = _run(_frame(_dirty_groups()))
    result = write_export_html_dashboard(
        output_path=tmp_path / 'dashboard.html',
        assets_dir=tmp_path / 'dashboard_assets',
        sections=[],
        group_analysis_payload=payload,
    )

    html_text = Path(result['html_dashboard_path']).read_text(encoding='utf-8')
    assert DIA_MESSAGE in html_text
