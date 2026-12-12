"""Acceptance checks for the #934 metric inventory and canonical combined sample."""

from statistics import NormalDist
from xml.etree import ElementTree as ET

import pytest
from openpyxl import load_workbook
from xlsxwriter import Workbook

from metroliza.analytics.distribution_fit_service import fit_measurement_distribution
from metroliza.analytics.distribution_shape_analysis import compute_distribution_difference
from metroliza.analytics.group_analysis_service import build_group_analysis_payload
from metroliza.analytics.grouping_labels import GroupDescriptor
from metroliza.analytics.row_table import RowTable
from metroliza.charts.export_chart_payload_helpers import build_histogram_table_data
from metroliza.charts.export_html_dashboard import (
    resolve_html_dashboard_assets_dir,
    write_export_html_dashboard,
)
from metroliza.exporting.export_data_thread import (
    _apply_non_normal_cpk_reference_label,
    _build_distribution_fit_table_rows,
    _build_histogram_native_visual_metadata,
)
from metroliza.exporting.export_group_comparison_writer import _build_distribution_pairwise_display_rows
from metroliza.exporting.export_summary_utils import compute_measurement_summary
from metroliza.exporting.group_analysis_writer import (
    _format_metric_capability_summary,
    _format_metric_highlights,
    write_group_analysis_diagnostics_sheet,
    write_group_analysis_sheet,
)
from metroliza.exporting.report_export_context import _COMPLETION_FIELDS
from metroliza.exporting.report_group_analysis import analyze_report_groups, prepare_report_group_analysis
from metroliza.exporting.export_backends import XlsxWorkbookAdapter


@pytest.fixture
def scoped_exports(tmp_path):
    sample = tuple(NormalDist().inv_cdf((i + 0.5) / 32) for i in range(32))
    groups = ('Combined sample', 'Other')
    rows = [
        (reference, 'Width', groups[i >= 10], value + offset, -1.5, 0, 1.5)
        for reference, offset in (('R1', 0), ('R2', 10))
        for i, value in enumerate(sample)
    ]
    rows.extend((reference, 'Width', groups[0], value, -1.5, 0, 1.5)
                for reference, value in ((None, 1000), ('R1', float('inf'))))
    measurements = RowTable(rows=rows, columns=('REFERENCE', 'HEADER', 'GROUP', 'MEAS', 'LSL', 'NOMINAL', 'USL'))
    prepared = prepare_report_group_analysis(
        measurements, None, analysis_level='light', requested_scope='multi_reference',
    )
    descriptors = tuple(GroupDescriptor(str(i), label, None, 'rule') for i, label in enumerate(groups, 1))
    result, _ = analyze_report_groups(prepared, group_descriptors=descriptors)
    assert result['effective_scope'] == 'multi_reference'

    sheets, html = _write_scoped_exports(tmp_path, result, stem='reports')
    return sample, result, sheets, html


def _write_scoped_exports(tmp_path, result, *, stem):
    xlsx, html = tmp_path / f'{stem}.xlsx', tmp_path / f'{stem}.html'
    with Workbook(xlsx) as workbook:
        adapter = XlsxWorkbookAdapter(workbook)
        write_group_analysis_sheet(adapter.add_worksheet('Group Analysis'), result)
        write_group_analysis_diagnostics_sheet(adapter.add_worksheet('Diagnostics'), result['diagnostics'])
    saved = load_workbook(xlsx, read_only=True)
    try:
        sheets = {sheet.title: list(sheet.values) for sheet in saved}
    finally:
        saved.close()
    write_export_html_dashboard(
        output_path=html, assets_dir=resolve_html_dashboard_assets_dir(html), sections=[],
        dashboard_mode='html_only', group_analysis_payload=result,
    )
    return sheets, html.read_text(encoding='utf-8')


def _html_table(article, title):
    markup = article.split(f'>{title}</div>', 1)[1]
    return ET.fromstring('<table' + markup.split('<table', 1)[1].split('</table>', 1)[0] + '</table>')


def _xlsx_table(rows, title):
    start = next(i for i, row in enumerate(rows) if row[0] == title and all(cell is None for cell in row[1:]))
    return rows[start + 1], rows[start + 2]


@pytest.fixture
def alternate_exports(tmp_path):
    rows = [
        ('R1', metric, group, value, lsl, 0.0, usl)
        for group in ('A', 'B')
        for metric, lsl, usl, values in (
            ('Upper only', 0.0, 1.5, (0.0, 1.0, 2.0, 3.0)),
            ('Lower only', -1.5, 0.0, (-3.0, -2.0, -1.0, 0.0)),
            ('Intervals', -1.5, 1.5, tuple(i / 10 for i in range(-13, 13))),
            ('Mismatched', -1.5, 1.5 if group == 'A' else 2.5, (0.0, 1.0, 2.0, 3.0)),
            ('Failed fit', -1.5, 1.5, (1.0, 1.0)),
            ('Skipped metric', -1.5, 1.5, (1.0, 2.0) if group == 'A' else ()),
        )
        for value in values
    ]
    table = RowTable(rows=rows, columns=('REFERENCE', 'HEADER', 'GROUP', 'MEAS', 'LSL', 'NOMINAL', 'USL'))
    result = build_group_analysis_payload(
        table, include_pooled_descriptive_stats=True, include_chart_payloads=False,
        distribution_fit_policy={'mode': 'skip_large_exports', 'max_fit_samples_per_metric': 6},
    )
    by_metric = {row['metric']: row for row in result['metric_rows']}
    assert by_metric['Upper only']['descriptive_stats'][0]['capability_type'] == 'Cpk+'
    assert by_metric['Lower only']['descriptive_stats'][0]['capability_type'] == 'Cpk-'
    assert by_metric['Mismatched']['capability_allowed'] is False
    assert by_metric['Failed fit']['pooled_fit_risk']['quality'] == 'unreliable'
    assert by_metric['Upper only']['pooled_fit_risk']['quality'] == 'not run'
    assert [row['metric'] for row in result['diagnostics']['skipped_metrics']] == ['Skipped metric']

    sheets, markup = _write_scoped_exports(tmp_path, result, stem='alternate')
    metric_index = result['metric_rows'].index(by_metric['Intervals']) + 1
    article = markup.split(f'<article id="group-metric-{metric_index:03d}"', 1)[1].split('</article>', 1)[0]
    table = _html_table(article, 'Descriptive stats')
    cells = dict(zip(
        (cell.text for cell in table.findall('thead/tr/th')),
        (cell.text for cell in table.findall('tbody/tr[1]/td')),
    ))
    assert cells['Cp Ci'] and cells['Cpk Ci']
    return result, sheets, markup


def _histogram_labels(sample):
    labels = set()
    for values, lsl, usl, spec_type in (
        (sample, -1.5, 1.5, 'two_sided'),
        (sample, 0.0, 1.5, 'one_sided_upper'),
        (sample, -1.5, 0.0, 'one_sided_lower'),
        ((1.0, 1.0), -1.5, 1.5, 'two_sided'),
    ):
        stats = {**compute_measurement_summary({'MEAS': values}, usl, lsl, 0), 'spec_type': spec_type}
        fit = fit_measurement_distribution(values, lsl=lsl, usl=usl)
        histogram = build_histogram_table_data(stats)
        labels.update(label for label, _ in histogram['rows'])
        for reference_fit in (fit, {'fit_quality': {'label': 'weak'}}):
            labels.update(label for label, _ in _apply_non_normal_cpk_reference_label(
                histogram, reference_fit, summary_stats=stats,
            )['rows'])
        fit_rows = _build_distribution_fit_table_rows(fit, lsl=lsl, usl=usl, summary_stats=stats)
        labels.update(label for label, _ in fit_rows)
        # L and U share one inventory entry because they appear inside values, without a column of their own.
        if any('L:' in str(value) and 'U:' in str(value) for _, value in histogram['rows'] + fit_rows):
            labels.add('L / U')
        visual = _build_histogram_native_visual_metadata(
            summary_stats=stats, lsl=lsl, usl=usl, nominal=0, distribution_fit_result=fit,
        )
        labels.update(row['label'] for row in visual['modeled_overlays']['rows'] + visual['specification_lines'])
    return labels


def _group_export_labels(result, sheets, html):
    labels = set()
    for metric in result['metric_rows']:
        highlights = _format_metric_highlights(metric, _format_metric_capability_summary(metric))
        labels.update(label for label, _ in highlights)
    for title in ('Descriptive stats', 'Combined sample'):
        rows = sheets['Group Analysis']
        for index, row in enumerate(rows):
            if row[0] == title and all(cell is None for cell in row[1:]):
                labels.update(cell for cell in rows[index + 1] if cell)
        for article in html.split('<article id="group-metric-')[1:]:
            labels.update(cell.text for cell in _html_table(article, title).findall('thead/tr/th'))
    labels.update(cell for cell in _xlsx_table(sheets['Diagnostics'], 'Metric coverage')[0] if cell)
    return labels


def _displayed_inventory_labels(scoped_exports, alternate_exports):
    sample, *normal_exports = scoped_exports
    labels = _histogram_labels(sample)
    labels.update(_group_export_labels(*normal_exports))
    labels.update(_group_export_labels(*alternate_exports))
    for groups, policy in (
        ({'A': sample[:10], 'B': sample[10:]}, None),
        ({'A': (1.0, 1.0), 'B': (2.0, 2.0)}, None),
        ({'A': sample[:10], 'B': sample[10:]}, {'mode': 'never'}),
    ):
        shape = compute_distribution_difference('Width', groups, fit_policy=policy)
        labels.update(key for row in shape['profile_rows'] for key in row if not key.startswith('_'))
        labels.update(shape['omnibus_row'])
        labels.update(key for row in _build_distribution_pairwise_display_rows(shape['pairwise_rows']) for key in row)
    labels.update(label for label in _COMPLETION_FIELDS if 'Capability' in label or 'Analysis' in label)
    return labels


@pytest.mark.parametrize('output', ('xlsx', 'html'))
def test_pooled_fit_and_risk_use_the_canonical_metric_sample(scoped_exports, output):
    sample, result, sheets, html = scoped_exports
    metric, other_metric = result['metric_rows']
    assert (metric['metric'], metric['reference'], other_metric['reference']) == ('R1 :: Width', 'R1', 'R2')
    assert [(row['group_id'], row['group'], row['n']) for row in metric['descriptive_stats']] == [
        ('1', 'Combined sample', 10), ('2', 'Other', 22),
    ]
    pooled = metric['pooled_descriptive_stats']
    assert pooled['n'] == len(sample) == sum(row['n'] for row in metric['descriptive_stats'])
    fit = fit_measurement_distribution(sample, lsl=-1.5, usl=1.5, nom=0, include_kde_reference=False)
    assert fit['fit_quality']['label'] in {'strong', 'medium'}

    if output == 'xlsx':
        rows = sheets['Group Analysis']
        start = next(i for i, row in enumerate(rows) if str(row[3]).startswith('Metric: R1 :: Width |'))
        stop = next(
            (i for i in range(start + 1, len(rows)) if str(rows[i][3]).startswith('Metric: ')),
            len(rows),
        )
        labels, values = _xlsx_table(rows[start:stop], 'Combined sample')
    else:
        article = html.split('<article id="group-metric-001"', 1)[1].split('</article>', 1)[0]
        assert 'R1 :: Width' in article and 'Reference: R1' in article
        assert 'R2 :: Width' not in article
        table = _html_table(article, 'Combined sample')
        labels = [cell.text for cell in table.findall('thead/tr/th')]
        values = [cell.text for cell in table.findall('tbody/tr/td')]

    row = dict(zip(labels, values))
    assert int(row['N']) == pooled['n']
    assert float(row['Sample SD']) == pytest.approx(pooled['std'], rel=1e-5)
    assert 'Group ID' not in row and 'Group' not in row
    observed = sum(abs(value) > 1.5 for value in sample)
    assert int(row['NOK']) == observed
    assert float(row['NOK %']) == pytest.approx(observed / len(sample) * 100)
    assert row['Fit model'] == fit['selected_model']['display_name']
    assert row['Fit quality'].lower() == fit['fit_quality']['label']
    for label, key in (('Est. NOK %', 'nok_percent'), ('Est. PPM', 'ppm_nok'), ('Yield %', 'yield_percent')):
        assert float(row[label]) == pytest.approx(fit['risk_estimates'][key], rel=1e-5)
