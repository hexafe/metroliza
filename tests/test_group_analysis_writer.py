import os
import unittest

import pytest
from openpyxl import load_workbook
from xlsxwriter import Workbook

from metroliza.exporting.export_backends import XlsxWorkbookAdapter
from metroliza.app.version import VERSION_LABEL
from metroliza.shared.docs_links import DEFAULT_RELEASE_DOCS_REF
from metroliza.shared.pairwise_interval import format_pairwise_effect_size_interval

from metroliza.exporting.group_analysis_writer import (
    GROUP_ANALYSIS_MANUAL_GITHUB_URL,
    GROUP_ANALYSIS_MANUAL_PDF_GITHUB_URL,
    _build_metric_priority_reason,
    _build_priority_metrics_summary,
    write_group_analysis_diagnostics_sheet,
    write_group_analysis_plots_sheet,
    write_group_analysis_sheet,
)


def test_xlsx_combined_descriptive_summary_is_separate_from_group_rows(tmp_path):
    metric = {
        'metric': 'Width',
        'group_count': 2,
        'descriptive_stats': [
            {'group': 'Combined sample', 'group_id': '001', 'n': 2, 'mean': 3.0},
            {'group': 'Other', 'group_id': '002', 'n': 4, 'mean': 9.0},
        ],
        'pairwise_rows': [
            {'group_a': 'Combined sample', 'group_b': 'Other', 'group_a_id': '001', 'group_b_id': '002',
             'n_a': 2, 'n_b': 4, 'delta_mean': -6.0, 'adjusted_p_value': 0.1, 'effect_size': 1.0},
        ],
    }

    def write_and_read(filename, metric_row):
        path = tmp_path / filename
        with Workbook(path) as workbook:
            worksheet = XlsxWorkbookAdapter(workbook).add_worksheet('Group Analysis')
            write_group_analysis_sheet(worksheet, {'analysis_level': 'light', 'metric_rows': [metric_row]})
        saved = load_workbook(path, read_only=True)
        try:
            return list(saved['Group Analysis'].values)
        finally:
            saved.close()

    legacy = write_and_read('legacy.xlsx', metric)
    current = write_and_read('current.xlsx', {
        **metric, 'pooled_descriptive_stats': {'n': 6, 'mean': 7.0, 'std': (56 / 5) ** 0.5, 'min': 1.0, 'max': 9.0},
    })
    for rows in (legacy, current):
        group_table = next(i for i, row in enumerate(rows) if row[0] == 'Descriptive stats')
        assert rows[group_table + 2][:3] == ('Combined sample', 2, 3.0)
        assert rows[group_table + 3][:3] == ('Other', 4, 9.0)
        assert rows[group_table + 4][0] is None
    legacy_pair_table = next(i for i, row in enumerate(legacy) if row[0] == 'Pairwise comparisons')
    current_pair_table = next(i for i, row in enumerate(current) if row[0] == 'Pairwise comparisons')
    assert current[current_pair_table:] == legacy[legacy_pair_table:]
    assert current[current_pair_table + 2][:5] == ('Combined sample', 'Other', 0.1, 1.0, -6.0)
    assert not any(row[0] == 'Combined sample' and row[1] is None for row in legacy)
    summary, = [i for i, row in enumerate(current) if row[0] == 'Combined sample' and row[1] is None]
    assert group_table < summary < current_pair_table
    assert current[summary + 1][:5] == ('N', 'Mean', 'Sample SD', 'Min', 'Max')
    assert current[summary + 2][:5] == pytest.approx((6, 7.0, (56 / 5) ** 0.5, 1.0, 9.0))


def test_effect_size_interval_keeps_legacy_bounds_and_rejects_invalid_values():
    assert format_pairwise_effect_size_interval({"effect_size_ci": [-0.25, 0.75]}) == (
        "CI -0.25 to 0.75 (confidence level unavailable, method unavailable)"
    )
    for invalid in (None, [0.5], [1.0, 0.0], [False, 1.0], [0.0, float("inf")],
                    [float("nan"), 1.0], ["0.0", "1.0"]):
        assert format_pairwise_effect_size_interval({
            "effect_size_ci": invalid, "comparison_ci": (0.25, 0.75),
        }) == "Unavailable"
    assert format_pairwise_effect_size_interval({
        "effect_size_ci": (-1.2, -0.1),
        "effect_size_ci_level": 0.9,
        "effect_size_ci_method": "percentile_bootstrap",
    }) == "90% CI -1.2 to -0.1 (percentile bootstrap)"
    assert format_pairwise_effect_size_interval({
        "effect_size_ci": (-1.2, -0.1),
        "effect_size_ci_level": 95,
        "effect_size_ci_method": "unknown_method",
    }) == "CI -1.2 to -0.1 (confidence level unavailable, method unavailable)"


def test_descriptorless_xlsx_pair_counts_preserve_legacy_rows():
    pair = {'group_a': 'Combined sample', 'group_b': 'Other', 'delta_mean': -6.0}

    def write_pair_rows(entry):
        worksheet = FakeWorksheet()
        write_group_analysis_sheet(worksheet, {
            'metric_rows': [{'metric': 'Width', 'group_count': 2, 'pairwise_rows': [entry]}],
        })
        section = next(row for row, col, value in worksheet.writes if col == 0 and value == 'Pairwise comparisons')
        return {(row - section, col): value for row, col, value in worksheet.writes if row > section}

    legacy = write_pair_rows(pair)
    current = write_pair_rows({**pair, 'n_a': 2, 'n_b': 4})
    for rows in (legacy, current):
        assert [rows[(2, col)] for col in (0, 1, 4)] == ['Combined sample', 'Other', -6.0]
        assert 'Group A ID' not in rows.values() and 'Group B ID' not in rows.values()
    assert 'N A' not in legacy.values() and 'N B' not in legacy.values()
    assert [current.get((3, col)) for col in range(4)] == ['N A', 2, 'N B', 4]


class FakeWorkbook:
    def __init__(self):
        self.formats = []

    def add_format(self, props):
        fmt = {'props': dict(props)}
        self.formats.append(fmt)
        return fmt


class FakeWorksheet:
    def __init__(self):
        self.writes = []
        self.write_formats = {}
        self.frozen = None
        self.book = FakeWorkbook()
        self.conditional_formats = []
        self.images = []
        self.charts = []
        self.columns = []
        self.rows = []
        self.gridlines_hidden = None
        self.autofilters = []
        self.merges = []
        self.urls = []
        self.formulas = []
        self.landscape = False
        self.fit_pages = None
        self.paper = None
        self.repeated_rows = None
        self.printed_area = None
        self.footer = None

    def write(self, row, col, value, *args, **kwargs):
        self.writes.append((row, col, value))
        if args:
            self.write_formats[(row, col)] = args[0]

    def freeze_panes(self, row, col):
        self.frozen = (row, col)

    def conditional_format(self, first_row, first_col, last_row, last_col, options):
        self.conditional_formats.append((first_row, first_col, last_row, last_col, dict(options)))

    def set_column(self, first_col, last_col, width=None, cell_format=None, options=None):
        self.columns.append((first_col, last_col, width, cell_format, dict(options or {})))

    def set_row(self, row, height=None, cell_format=None, options=None):
        self.rows.append((row, height, cell_format, dict(options or {})))

    def hide_gridlines(self, option):
        self.gridlines_hidden = option

    def autofilter(self, first_row, first_col, last_row, last_col):
        self.autofilters.append((first_row, first_col, last_row, last_col))

    def insert_image(self, row, col, path, options=None):
        self.images.append((row, col, path, dict(options or {})))

    def insert_chart(self, row, col, chart):
        self.charts.append((row, col, chart))

    def merge_range(self, first_row, first_col, last_row, last_col, value, cell_format=None):
        self.merges.append((first_row, first_col, last_row, last_col, value, cell_format))
        self.writes.append((first_row, first_col, value))
        if cell_format is not None:
            self.write_formats[(first_row, first_col)] = cell_format

    def write_url(self, row, col, url, cell_format=None, string=None, tip=None):
        self.urls.append((row, col, url, string, tip))
        self.writes.append((row, col, string or url))
        if cell_format is not None:
            self.write_formats[(row, col)] = cell_format

    def write_formula(self, row, col, formula, cell_format=None, value=None):
        self.formulas.append((row, col, formula, value))
        self.writes.append((row, col, value if value is not None else formula))
        if cell_format is not None:
            self.write_formats[(row, col)] = cell_format

    def set_landscape(self):
        self.landscape = True

    def fit_to_pages(self, width, height):
        self.fit_pages = (width, height)

    def set_paper(self, paper):
        self.paper = paper

    def repeat_rows(self, first_row, last_row):
        self.repeated_rows = (first_row, last_row)

    def print_area(self, first_row, first_col, last_row, last_col):
        self.printed_area = (first_row, first_col, last_row, last_col)

    def set_footer(self, footer):
        self.footer = footer


class TestGroupAnalysisWriter(unittest.TestCase):
    def test_group_analysis_sheet_smoke(self):
        worksheet = FakeWorksheet()
        payload = {
            'status': 'ready',
            'analysis_level': 'standard',
            'effective_scope': 'single_reference',
            'diagnostics': {
                'reference_count': 1,
                'group_count': 2,
                'skipped_metric_count': 0,
                'warning_summary': {'count': 2},
                'unmatched_metrics_summary': {'count': 1},
            },
            'metric_rows': [
                {
                    'metric': 'M1',
                    'reference': 'R1',
                    'group_count': 2,
                    'spec_status': 'EXACT_MATCH',
                    'comparability_summary': {
                        'status': 'EXACT_MATCH',
                        'interpretation_limits': 'none',
                        'summary': 'Specs are aligned',
                    },
                    'capability': {
                        'cp': 1.1,
                        'cpk': 1.0,
                        'capability': 1.0,
                        'capability_type': 'Cpk',
                        'capability_ci': {'cp': {'lower': 0.9, 'upper': 1.3}, 'cpk': {'lower': 0.75, 'upper': 1.2}},
                        'status': 'ok',
                    },
                    'capability_allowed': True,
                    'descriptive_stats': [
                        {
                            'group': 'A',
                            'n': 2,
                            'mean': 10.1,
                            'std': 0.1,
                            'median': 10.1,
                            'iqr': 0.1,
                            'min': 10.0,
                            'max': 10.2,
                            'cp': 1.0,
                            'capability': 0.9,
                            'capability_type': 'Cpk',
                            'capability_ci': {'cp': {'lower': 0.8, 'upper': 1.2}, 'cpk': {'lower': 0.6, 'upper': 1.1}},
                            'flags': 'none',
                        },
                        {
                            'group': 'B',
                            'n': 2,
                            'mean': 9.7,
                            'std': 0.1,
                            'median': 9.7,
                            'iqr': 0.1,
                            'min': 9.6,
                            'max': 9.8,
                            'cp': 1.0,
                            'capability': 0.8,
                            'capability_type': 'Cpk',
                            'capability_ci': {'cp': {'lower': 0.7, 'upper': 1.1}, 'cpk': {'lower': 0.5, 'upper': 1.0}},
                            'flags': 'none',
                        },
                    ],
                    'pairwise_rows': [
                        {
                            'group_a': 'A',
                            'group_b': 'B',
                            'delta_mean': 0.4,
                            'adjusted_p_value': 0.03,
                            'effect_size': 0.7,
                            'difference': 'YES',
                            'comment': 'caution',
                            'takeaway': 'These groups show a reliable difference after correction. The practical gap looks moderate.',
                            'suggested_action': 'Review process differences, then confirm the gap matters operationally before changing settings.',
                            'flags': 'LOW N; IMBALANCED N',
                            'test_rationale': 'Chosen because only two groups are compared.',
                        }
                    ],
                    'metric_note': 'Shape note: spread or pattern differs across groups, not just the average.',
                    'recommended_action': 'Recommended action: start with A vs B and verify likely process drivers before changing settings.',
                    'plot_eligibility': {
                        'violin': {'eligible': True, 'skip_reason': ''},
                        'histogram': {'eligible': False, 'skip_reason': 'low_total_samples'},
                    },
                    'insights': ['Line 1', 'Line 2', 'Distribution shape: Distinct tails across groups.'],
                }
            ],
        }

        write_group_analysis_sheet(worksheet, payload)

        values = [value for _, _, value in worksheet.writes]
        self.assertIn('Group Analysis', values)
        self.assertIn('Metric index', values)
        self.assertIn('Tip', values)
        self.assertIn('Open Markdown manual', values)
        self.assertIn('Open PDF manual', values)
        self.assertIn('Open plots sheet', values)
        self.assertTrue(any(isinstance(value, str) and value.startswith('STATUS\nReady') for value in values))
        self.assertTrue(any(isinstance(value, str) and '2 groups across 1 reference' in value for value in values))
        self.assertTrue(any(isinstance(value, str) and value.startswith('DIFFERENCE\n1 metric') for value in values))
        self.assertTrue(any(isinstance(value, str) and 'Top: M1: location gap, adj p=0.0300' in value for value in values))
        self.assertIn('Priority signal', values)
        self.assertIn('Capability summary', values)
        self.assertIn('Recommended action', values)
        self.assertIn('Descriptive stats', values)
        self.assertIn('Capability CI', values)
        self.assertIn('Fit model', values)
        self.assertIn('Fit quality', values)
        self.assertIn('Notes', values)
        self.assertIn('Pairwise comparisons', values)
        self.assertIn('Test', values)
        self.assertIn('Why', values)
        self.assertIn('Comment', values)
        self.assertIn('Action', values)
        self.assertIn('Takeaway', values)
        self.assertNotIn('Plots', values)
        self.assertNotIn('Violin', values)
        self.assertNotIn('Histogram', values)
        self.assertTrue(any(isinstance(value, str) and 'Chosen because only two groups are compared.' in value for value in values))
        self.assertTrue(any(isinstance(value, str) and 'plots on separate sheet' in value.lower() for value in values))

        text_values = [str(value).upper() for value in values]
        self.assertNotIn('TRUE', text_values)
        self.assertNotIn('FALSE', text_values)
        self.assertIsNone(worksheet.frozen)
        self.assertEqual(worksheet.gridlines_hidden, 2)
        self.assertEqual(worksheet.columns[0][:3], (0, 0, 16))
        self.assertEqual(worksheet.columns[1][:3], (1, 1, 10))
        self.assertEqual(worksheet.columns[10][:3], (10, 10, 12))
        self.assertEqual(worksheet.columns[-1][:3], (14, 14, 18))
        self.assertTrue(any(url[2] == GROUP_ANALYSIS_MANUAL_GITHUB_URL and url[3] == 'Open Markdown manual' for url in worksheet.urls))
        self.assertTrue(any(url[2] == GROUP_ANALYSIS_MANUAL_PDF_GITHUB_URL and url[3] == 'Open PDF manual' for url in worksheet.urls))
        self.assertTrue(any(url[2] == "internal:'Group Analysis Plots'!A1" and url[3] == 'Open plots sheet' for url in worksheet.urls))
        self.assertTrue(any(row == 0 and height == 28 for row, height, *_ in worksheet.rows))
        self.assertTrue(worksheet.landscape)
        self.assertEqual(worksheet.fit_pages, (1, 0))
        self.assertEqual(worksheet.paper, 1)
        self.assertEqual(worksheet.repeated_rows, (0, 4))
        self.assertEqual(worksheet.printed_area[:2], (0, 0))
        self.assertTrue('Group Analysis' in (worksheet.footer or ''))

        index_header_row = next(row for row, col, value in worksheet.writes if col == 2 and value == 'Jump')
        index_header_height = max(height for row, height, *_ in worksheet.rows if row == index_header_row)
        self.assertGreaterEqual(index_header_height, 24)

        metric_row = next(row for row, col, value in worksheet.writes if col == 3 and isinstance(value, str) and value.startswith('Metric: M1 |'))
        self.assertTrue(any(merge[:4] == (metric_row, 0, metric_row, 2) and merge[4] == 'DIFFERENCE' for merge in worksheet.merges))
        self.assertTrue(any(merge[:4] == (metric_row, 3, metric_row, 14) and str(merge[4]).startswith('Metric: M1 |') for merge in worksheet.merges))
        self.assertTrue(any(row == metric_row and height >= 32 for row, height, *_ in worksheet.rows))

        metric_index_data_row = next(row for row, col, value in worksheet.writes if col == 0 and value == 'M1')
        self.assertEqual(worksheet.write_formats[(metric_index_data_row, 0)].get('props', {}).get('align'), 'left')
        self.assertEqual(worksheet.write_formats[(metric_index_data_row, 0)].get('props', {}).get('valign'), 'vcenter')
        self.assertEqual(worksheet.write_formats[(metric_index_data_row, 0)].get('props', {}).get('border'), 1)
        self.assertEqual(worksheet.write_formats[(metric_index_data_row, 3)].get('props', {}).get('align'), 'center')
        self.assertTrue(worksheet.write_formats[(metric_index_data_row, 3)].get('props', {}).get('text_wrap'))
        self.assertEqual(worksheet.write_formats[(metric_index_data_row, 4)].get('props', {}).get('align'), 'left')
        self.assertTrue(worksheet.write_formats[(metric_index_data_row, 4)].get('props', {}).get('text_wrap'))
        self.assertEqual(worksheet.write_formats[(metric_index_data_row, 9)].get('props', {}).get('align'), 'left')
        self.assertTrue(worksheet.write_formats[(metric_index_data_row, 9)].get('props', {}).get('text_wrap'))
        self.assertEqual(worksheet.write_formats[(metric_index_data_row, 2)].get('props', {}).get('border'), 1)

        overview_value_row = next(row for row, col, value in worksheet.writes if col == 0 and value == 'Recommended action')
        self.assertEqual(worksheet.write_formats[(overview_value_row, 3)].get('props', {}).get('align'), 'left')
        self.assertEqual(worksheet.write_formats[(overview_value_row, 3)].get('props', {}).get('valign'), 'top')
        self.assertTrue(worksheet.write_formats[(overview_value_row, 3)].get('props', {}).get('text_wrap'))
        self.assertEqual(worksheet.write_formats[(overview_value_row, 3)].get('props', {}).get('bg_color'), '#F8FAFC')

        capability_detail_row = next(row for row, col, value in worksheet.writes if col == 11 and value == '95% CI 0.600 to 1.100')
        self.assertTrue(worksheet.write_formats[(capability_detail_row, 11)].get('props', {}).get('text_wrap'))

        desc_group_row = next(row for row, col, value in worksheet.writes if col == 0 and value == 'A')
        self.assertEqual(worksheet.write_formats[(desc_group_row, 0)].get('props', {}).get('align'), 'left')
        self.assertEqual(worksheet.write_formats[(desc_group_row, 0)].get('props', {}).get('valign'), 'vcenter')

        pairwise_data_row = next(
            row
            for row, col, value in worksheet.writes
            if col == 14 and isinstance(value, str) and value.startswith('Caution: caution')
        )
        pairwise_data_height = next(height for row, height, *_ in worksheet.rows if row == pairwise_data_row)
        self.assertGreater(pairwise_data_height, 22)
        self.assertFalse(any(value in ('Group A ID', 'Group B ID', 'N A', 'N B', 'Effect size CI')
                             for _, _, value in worksheet.writes))
        self.assertEqual(worksheet.write_formats[(pairwise_data_row, 14)].get('props', {}).get('align'), 'left')
        self.assertEqual(worksheet.write_formats[(pairwise_data_row, 14)].get('props', {}).get('valign'), 'top')

        rationale_row = next(
            row
            for row, col, value in worksheet.writes
            if col == 8 and value == 'Chosen because only two groups are compared.'
        )
        self.assertEqual(worksheet.write_formats[(rationale_row, 8)].get('props', {}).get('align'), 'left')
        self.assertEqual(worksheet.write_formats[(rationale_row, 8)].get('props', {}).get('valign'), 'top')

        takeaway_label_row = next(row for row, col, value in worksheet.writes if col == 0 and value == 'Takeaway')
        self.assertEqual(worksheet.write_formats[(takeaway_label_row, 0)].get('props', {}).get('align'), 'center')
        self.assertEqual(worksheet.write_formats[(takeaway_label_row, 0)].get('props', {}).get('valign'), 'vcenter')
        self.assertEqual(worksheet.write_formats[(takeaway_label_row, 3)].get('props', {}).get('align'), 'left')
        self.assertEqual(worksheet.write_formats[(takeaway_label_row, 3)].get('props', {}).get('valign'), 'top')
        self.assertTrue(worksheet.write_formats[(takeaway_label_row, 3)].get('props', {}).get('text_wrap'))

        index_link_row = next(row for row, col, value in worksheet.writes if col == 2 and value == 'Go to metric')
        self.assertTrue(any(formula[0] == index_link_row and f'A{metric_row + 1}' in formula[2] for formula in worksheet.formulas))
        self.assertTrue(any(options.get('level') == 1 for _row, _height, _fmt, options in worksheet.rows if options))

        pairwise_rules = [
            rule
            for rule in worksheet.conditional_formats
            if rule[1] in {2, 3, 4, 5, 6, 14}
        ]
        self.assertGreaterEqual(len(pairwise_rules), 6)
        self.assertTrue(any(r[4].get('criteria') == '<' and r[4].get('value') == 0.01 for r in pairwise_rules))
        self.assertTrue(any(r[4].get('criteria') == 'containing' and r[4].get('value') == 'LOW N' for r in pairwise_rules))
        self.assertTrue(any(r[4].get('criteria') == 'containing' and r[4].get('value') == 'Caution:' for r in pairwise_rules))
        delta_mean_rules = [
            rule
            for rule in worksheet.conditional_formats
            if rule[1] == 4 and rule[3] == 4 and rule[4].get('type') == 'no_blanks'
        ]
        self.assertTrue(delta_mean_rules)
        self.assertEqual(delta_mean_rules[0][4].get('format', {}).get('props', {}).get('num_format'), '0.000')

    def test_priority_reason_labels_shape_gap_without_location_wording(self):
        metric_row = {
            'distribution_difference': {'comment / verdict': 'Clear shape mismatch across groups.'},
            'diagnostics_comment': 'Analyzed with caution.',
            'pairwise_rows': [],
        }

        reason = _build_metric_priority_reason(metric_row)

        self.assertEqual(reason, 'Shape gap: Clear shape mismatch across groups.')

    def test_priority_summary_can_surface_capability_risk_even_without_pairwise_difference(self):
        metric_rows = [
            {
                'metric': 'M_CAP',
                'index_status': 'NO DIFFERENCE',
                'pairwise_rows': [],
                'capability_allowed': True,
                'capability': {
                    'cp': 0.95,
                    'cpk': 0.82,
                    'capability': 0.82,
                    'capability_type': 'Cpk',
                    'capability_ci': {'cpk': {'lower': 0.55, 'upper': 1.02}},
                },
            },
            {
                'metric': 'M_OK',
                'index_status': 'NO DIFFERENCE',
                'pairwise_rows': [],
                'capability_allowed': True,
                'capability': {
                    'cp': 1.80,
                    'cpk': 1.72,
                    'capability': 1.72,
                    'capability_type': 'Cpk',
                    'capability_ci': {'cpk': {'lower': 1.45, 'upper': 1.98}},
                },
            },
        ]

        summary = _build_priority_metrics_summary(metric_rows)

        self.assertIn('M_CAP (NO DIFFERENCE: Capability risk: Cp=0.950, Cpk=0.820, 95% CI 0.550 to 1.020, lower CI < 1.000)', summary)
        self.assertNotIn('M_OK', summary)

    def test_group_analysis_sheet_sorts_metrics_by_priority(self):
        worksheet = FakeWorksheet()
        payload = {
            'status': 'ready',
            'analysis_level': 'light',
            'effective_scope': 'single_reference',
            'metric_rows': [
                {
                    'metric': 'M_OK',
                    'spec_status': 'EXACT_MATCH',
                    'index_status': 'NO DIFFERENCE',
                    'capability_allowed': True,
                    'capability': {
                        'cp': 1.6,
                        'cpk': 1.5,
                        'capability': 1.5,
                        'capability_type': 'Cpk',
                        'capability_ci': {'cpk': {'lower': 1.3, 'upper': 1.7}},
                    },
                    'pairwise_rows': [
                        {
                            'group_a': 'A',
                            'group_b': 'B',
                            'adjusted_p_value': 0.5,
                            'effect_size': 0.1,
                            'difference': 'NO',
                        }
                    ],
                    'descriptive_stats': [],
                },
                {
                    'metric': 'M_CAP',
                    'spec_status': 'EXACT_MATCH',
                    'capability_allowed': True,
                    'capability': {
                        'cp': 0.9,
                        'cpk': 0.8,
                        'capability': 0.8,
                        'capability_type': 'Cpk',
                        'capability_ci': {'cpk': {'lower': 0.6, 'upper': 1.0}},
                    },
                    'pairwise_rows': [],
                    'descriptive_stats': [],
                },
                {
                    'metric': 'M_DIFF',
                    'spec_status': 'EXACT_MATCH',
                    'pairwise_rows': [
                        {
                            'group_a': 'A',
                            'group_b': 'B',
                            'adjusted_p_value': 0.004,
                            'effect_size': 1.1,
                            'difference': 'YES',
                        }
                    ],
                    'descriptive_stats': [],
                },
            ],
        }

        write_group_analysis_sheet(worksheet, payload)

        index_row_by_metric = {
            value: row
            for row, col, value in worksheet.writes
            if col == 0 and value in {'M_OK', 'M_CAP', 'M_DIFF'}
        }
        self.assertLess(index_row_by_metric['M_DIFF'], index_row_by_metric['M_CAP'])
        self.assertLess(index_row_by_metric['M_CAP'], index_row_by_metric['M_OK'])

        metric_title_rows = {
            value.split(': ', 1)[1].split(' | ', 1)[0]: row
            for row, col, value in worksheet.writes
            if col == 3 and isinstance(value, str) and value.startswith('Metric: ')
        }
        self.assertLess(metric_title_rows['M_DIFF'], metric_title_rows['M_CAP'])
        self.assertLess(metric_title_rows['M_CAP'], metric_title_rows['M_OK'])

        hidden_outline_rows = [options for _row, _height, _fmt, options in worksheet.rows if options.get('hidden')]
        self.assertTrue(hidden_outline_rows)
        self.assertTrue(any(options.get('collapsed') for options in hidden_outline_rows))

    def test_group_analysis_diagnostics_sheet_smoke(self):
        worksheet = FakeWorksheet()
        payload = {
            'requested_scope': 'auto',
            'requested_level': 'standard',
            'execution_status': 'ran',
            'effective_scope': 'single_reference',
            'reference_count': 1,
            'group_count': 2,
            'metric_count': 1,
            'skipped_metric_count': 1,
            'warning_summary': {
                'count': 2,
                'messages': ['M1: pairwise disabled'],
                'skip_reason_counts': {'nom_mismatch': 1},
            },
            'status_counts': {
                'EXACT_MATCH': 3,
                'LIMIT_MISMATCH': 2,
            },
            'histogram_skip_summary': {'applies': True, 'count': 1, 'reason_counts': {'nom_mismatch': 1}},
            'unmatched_metrics_summary': {
                'count': 1,
                'metrics': [
                    {'metric': 'M2', 'present_references': ['R1'], 'missing_references': ['R2']},
                ],
            },
            'skip_reason': None,
            'metrics': [
                {
                    'metric': 'M1',
                    'reference': 'R1',
                    'group_count': 2,
                    'spec_status': 'EXACT_MATCH',
                    'pairwise_rows': [{'group_a': 'A', 'group_b': 'B'}],
                }
            ],
            'skipped_metrics': [{'metric': 'M2', 'reason': 'insufficient_groups'}],
        }

        write_group_analysis_diagnostics_sheet(worksheet, payload)

        values = [value for _, _, value in worksheet.writes]
        self.assertIn('Group Analysis Internal Diagnostics', values)
        self.assertIn('Spec status counts', values)
        self.assertIn('Status key', values)
        self.assertIn('Status', values)
        self.assertIn('Count', values)
        self.assertIn('EXACT_MATCH', values)
        self.assertIn('LIMIT_MISMATCH', values)
        self.assertIn('NOM_MISMATCH', values)
        self.assertIn('INVALID_SPEC', values)
        self.assertIn('Exact match', values)
        self.assertIn('Limits differ', values)
        self.assertIn('Nominal differs', values)
        self.assertIn('Spec missing / Invalid spec.', values)
        self.assertIn(3, values)
        self.assertIn(2, values)
        status_count_by_key = {
            key_value: next(
                value
                for write_row, write_col, value in worksheet.writes
                if write_row == row and write_col == 2
            )
            for row, col, key_value in worksheet.writes
            if col == 0 and key_value in {'EXACT_MATCH', 'LIMIT_MISMATCH', 'NOM_MISMATCH', 'INVALID_SPEC'}
        }
        self.assertEqual(
            status_count_by_key,
            {
                'EXACT_MATCH': 3,
                'LIMIT_MISMATCH': 2,
                'NOM_MISMATCH': 0,
                'INVALID_SPEC': 0,
            },
        )
        self.assertIn('Warning summary', values)
        self.assertIn('Histogram skip summary', values)
        self.assertIn('Possible unmatched metrics across references', values)
        self.assertIn('standard', values)
        self.assertIn('ran', values)
        self.assertIn('Metric coverage', values)
        self.assertIn('Groups', values)
        self.assertIn('Spec status', values)
        self.assertIn('Pairwise comparisons', values)
        self.assertIn('Included in Light', values)
        self.assertIn('Included in Standard', values)
        self.assertIn('Comment', values)
        self.assertIn('M2', values)
        self.assertIn('M1: pairwise disabled', values)
        self.assertIn('nom_mismatch=1', values)
        self.assertEqual(worksheet.frozen, (1, 0))

        coverage_rules = [rule for rule in worksheet.conditional_formats if rule[1] in {2, 4, 5, 6}]
        self.assertGreaterEqual(len(coverage_rules), 13)
        self.assertTrue(any(r[1] == 4 and r[4].get('value') == 'YES' for r in coverage_rules))
        self.assertTrue(any(r[1] == 5 and r[4].get('value') == 'NO' for r in coverage_rules))
        self.assertTrue(any(r[1] == 2 and r[4].get('value') == 'Spec missing' for r in coverage_rules))

    def test_standard_level_plots_sheet_inserts_images_for_eligible_plots_and_keeps_row_progression(self):
        worksheet = FakeWorksheet()
        payload = {
            'status': 'ready',
            'analysis_level': 'standard',
            'effective_scope': 'single_reference',
            'metric_rows': [
                {
                    'metric': 'M1',
                    'group_count': 2,
                    'spec_status': 'EXACT_MATCH',
                    'descriptive_stats': [],
                    'pairwise_rows': [],
                    'insights': ['M1 insight'],
                    'plot_eligibility': {
                        'violin': {'eligible': True, 'skip_reason': ''},
                        'histogram': {'eligible': True, 'skip_reason': ''},
                    },
                },
                {
                    'metric': 'M2',
                    'group_count': 2,
                    'spec_status': 'EXACT_MATCH',
                    'descriptive_stats': [],
                    'pairwise_rows': [],
                    'insights': ['M2 insight'],
                    'plot_eligibility': {
                        'violin': {'eligible': False, 'skip_reason': 'low_group_samples'},
                        'histogram': {'eligible': True, 'skip_reason': ''},
                    },
                },
            ],
        }
        plot_assets = {
            'metrics': {
                'M1': {
                    'violin': {'path': 'violin.png', 'row_span': 4, 'description': 'Violin plot description'},
                    'histogram': {'path': 'histogram.png', 'row_span': 3, 'description': 'Histogram plot description'},
                }
            }
        }

        write_group_analysis_plots_sheet(worksheet, payload, plot_assets=plot_assets)

        inserted_paths = [entry[2] for entry in worksheet.images]
        self.assertEqual(inserted_paths, ['violin.png', 'histogram.png'])
        inserted_options = [entry[3] for entry in worksheet.images]
        self.assertEqual(inserted_options[0].get('description'), 'Violin plot description')
        self.assertEqual(inserted_options[1].get('description'), 'Histogram plot description')
        self.assertEqual(len(worksheet.charts), 0)

        values = [value for _, _, value in worksheet.writes]
        self.assertIn('Back to Group Analysis', values)
        self.assertNotIn('Shown', values)
        self.assertNotIn('Shown below.', values)
        self.assertTrue(any(url[2] == "internal:'Group Analysis'!A1" and url[3] == 'Back to Group Analysis' for url in worksheet.urls))
        self.assertTrue(worksheet.landscape)
        self.assertEqual(worksheet.fit_pages, (1, 0))
        self.assertEqual(worksheet.paper, 1)
        self.assertEqual(worksheet.repeated_rows, (0, 1))
        self.assertTrue('Group Analysis Plots' in (worksheet.footer or ''))

        m2_metric_row = next(
            row
            for row, col, value in worksheet.writes
            if col == 3 and isinstance(value, str) and value.startswith('Metric: M2')
        )
        self.assertGreaterEqual(m2_metric_row, 18)

        values = [value for _, _, value in worksheet.writes]
        self.assertIn('Plot could not be shown because the image asset is unavailable.', values)
        self.assertIn('Not enough samples in one or more groups.', values)

    def test_standard_level_plots_sheet_ineligible_plots_emit_explicit_skip_reasons(self):
        worksheet = FakeWorksheet()
        payload = {
            'status': 'ready',
            'analysis_level': 'standard',
            'effective_scope': 'single_reference',
            'metric_rows': [
                {
                    'metric': 'M1',
                    'group_count': 2,
                    'spec_status': 'EXACT_MATCH',
                    'descriptive_stats': [],
                    'pairwise_rows': [],
                    'insights': ['M1 insight'],
                    'plot_eligibility': {
                        'violin': {'eligible': False, 'skip_reason': 'low_group_samples'},
                        'histogram': {'eligible': False, 'skip_reason': 'low_total_samples'},
                    },
                }
            ],
        }

        write_group_analysis_plots_sheet(worksheet, payload, plot_assets={'metrics': {'M1': {}}})

        self.assertEqual(worksheet.images, [])
        self.assertEqual(worksheet.charts, [])

        note_rows = {
            label: next(
                value
                for write_row, write_col, value in worksheet.writes
                if write_row == row + 1 and write_col == 3
            )
            for row, col, label in worksheet.writes
            if col == 0 and label in {'Violin', 'Histogram'}
        }
        self.assertEqual(note_rows['Violin'], 'Not enough samples in one or more groups.')
        self.assertEqual(note_rows['Histogram'], 'Not enough total samples to show this plot.')

    def test_manual_links_use_the_pinned_release_docs_ref(self):
        # Without METROLIZA_RELEASE_DOCS_REF the export links must carry the immutable pin.
        if os.environ.get('METROLIZA_RELEASE_DOCS_REF', '').strip():
            self.skipTest('developer docs ref override is set')
        for url, path in (
            (GROUP_ANALYSIS_MANUAL_GITHUB_URL, 'docs/user_manual/group_analysis/user_manual.md'),
            (GROUP_ANALYSIS_MANUAL_PDF_GITHUB_URL, 'docs/user_manual/group_analysis/user_manual.pdf'),
        ):
            self.assertEqual(url, f'https://github.com/hexafe/metroliza/blob/{DEFAULT_RELEASE_DOCS_REF}/{path}?version={VERSION_LABEL}')
            self.assertRegex(DEFAULT_RELEASE_DOCS_REF, r'^[0-9a-f]{40}$')


if __name__ == '__main__':
    unittest.main()
