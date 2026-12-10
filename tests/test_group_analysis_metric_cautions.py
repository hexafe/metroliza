"""Engine warning codes become plain-language metric cautions in the Group Analysis diagnostics sheet (#934)."""

import pandas as pd
from openpyxl import load_workbook
from xlsxwriter import Workbook

from metroliza.analytics.group_analysis_service import (
    build_group_analysis_payload,
    build_metric_cautions,
    describe_engine_warning,
)
from metroliza.exporting.export_backends import XlsxWorkbookAdapter
from metroliza.exporting.group_analysis_writer import write_group_analysis_diagnostics_sheet
from metroliza.exporting.xlsx_writer_policy import xlsxwriter_workbook_options


def _sheet_rows(tmp_path, diagnostics):
    path = tmp_path / 'diagnostics.xlsx'
    with Workbook(path, xlsxwriter_workbook_options()) as workbook:
        worksheet = XlsxWorkbookAdapter(workbook).add_worksheet('Group Analysis Diagnostics')
        write_group_analysis_diagnostics_sheet(worksheet, diagnostics)
    saved = load_workbook(path, read_only=True)
    try:
        return [tuple(row) for row in saved['Group Analysis Diagnostics'].values]
    finally:
        saved.close()


def _cautions_section(rows):
    start = next(index for index, row in enumerate(rows) if row and row[0] == 'Metric cautions')
    return [tuple(row[:2]) for row in rows[start + 1:] if row and row[0] is not None]


ENGINE_CODES = (
    'ci_unavailable_n_lt_25',
    'ci_approximate_n_lt_100',
    'small_n',
    'insufficient_n',
    'contains_group_with_n_lt_2',
    'fewer_than_two_non_empty_groups',
    'zero_variance',
    'constant_values',
    'constant_distribution',
    'contains_constant_group',
    'empty_after_nan_drop',
    'normaltest_rejected',
    'high_skew',
    'high_kurtosis',
    'one_sided_spec',
    'test_returned_nan',
    'simulation_low_iterations',
    'input_length_mismatch',
)


def test_known_codes_read_as_sentences_and_never_as_raw_codes():
    for code in ENGINE_CODES:
        text = describe_engine_warning(code)
        assert code not in text
        assert text.endswith('.')
        assert text[0].isupper()


def test_error_codes_keep_their_detail_and_sentences_pass_through():
    assert describe_engine_warning('test_error:division by zero') == 'The statistical test failed: division by zero'
    assert describe_engine_warning('posthoc_error:') == 'The post-hoc comparison failed.'
    message = 'M1: removed 2 non-finite values (NaN or infinite) from groups: A, B.'
    assert describe_engine_warning(message) == message
    assert describe_engine_warning('brand_new_code') == 'Statistics engine note: brand new code.'
    assert describe_engine_warning(None) == ''
    assert describe_engine_warning('  ') == ''


def test_long_error_detail_is_cut():
    text = describe_engine_warning('test_error:' + 'x' * 5000)

    assert text.startswith('The statistical test failed: x')
    assert text.endswith('...')
    assert len(text) < 400


def test_a_constant_group_gives_one_caution_besides_capability():
    rows = [{'metric': 'M1', 'warnings': ['zero_variance', 'constant_values', 'constant_distribution', 'contains_constant_group']}]

    assert [entry['caution'] for entry in build_metric_cautions(rows)] == [
        describe_engine_warning('zero_variance'),
        describe_engine_warning('constant_values'),
    ]


def test_cautions_are_listed_once_per_metric_and_text():
    rows = [
        {'metric': 'M1', 'warnings': ['small_n', 'small_n', 'zero_variance', '']},
        {'metric': 'M2', 'warnings': []},
        {'metric': 'M3', 'warnings': ['small_n']},
        {'metric': 'M4'},
    ]

    assert build_metric_cautions(rows) == [
        {'metric': 'M1', 'caution': describe_engine_warning('small_n')},
        {'metric': 'M1', 'caution': describe_engine_warning('zero_variance')},
        {'metric': 'M3', 'caution': describe_engine_warning('small_n')},
    ]


def test_small_sample_analysis_lists_cautions_without_raising_the_warning_count(tmp_path):
    grouped_df = pd.DataFrame(
        {
            'REFERENCE': ['REF-1'] * 4,
            'HEADER - AX': ['DIA - X'] * 4,
            'GROUP': ['A', 'A', 'B', 'B'],
            'MEAS': [10.0, 10.2, 9.8, 9.9],
            'LSL': [9.0] * 4,
            'NOMINAL': [10.0] * 4,
            'USL': [11.0] * 4,
        }
    )

    payload = build_group_analysis_payload(grouped_df, requested_scope='single_reference', analysis_level='light')
    diagnostics = payload['diagnostics']
    cautions = diagnostics['metric_cautions']

    assert payload['metric_rows'][0]['warnings']
    assert cautions
    assert {entry['metric'] for entry in cautions} == {'DIA - X'}
    assert describe_engine_warning('ci_unavailable_n_lt_25') in {entry['caution'] for entry in cautions}
    assert diagnostics['warning_summary']['count'] == 0

    section = _cautions_section(_sheet_rows(tmp_path, diagnostics))
    assert section[0] == ('Metric', 'Caution')
    assert section[1:] == [(entry['metric'], entry['caution']) for entry in cautions]
    assert not any(code in caution for code in ENGINE_CODES for _, caution in section[1:])


def test_no_cautions_reads_none(tmp_path):
    section = _cautions_section(_sheet_rows(tmp_path, {'metric_cautions': []}))

    assert section == [('Metric', 'Caution'), ('none', None)]
