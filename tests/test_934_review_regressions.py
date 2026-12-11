"""Regression coverage for the #934 review findings."""

import re
from pathlib import Path

import numpy as np
import pytest
from openpyxl import load_workbook

from metroliza.analytics import distribution_shape_analysis as shape_analysis
from tests.test_934_closure_metric_inventory_and_pooled_scope import (
    _displayed_inventory_labels,
    alternate_exports as alternate_exports,
    scoped_exports as scoped_exports,
)


@pytest.mark.parametrize(
    'grouped_values,spec',
    [({}, {}), ({}, {'usl': 1.0}), ({'A': np.array([])}, {'usl': 1.0})],
    ids=['no-groups', 'no-groups-with-spec', 'empty-group'],
)
def test_empty_pool_reports_unavailable_without_attempting_fit(monkeypatch, grouped_values, spec):
    def unexpected_fit(*args, **kwargs):
        pytest.fail('An empty pool must not reach the fitter')

    monkeypatch.setattr(shape_analysis, 'fit_measurement_distribution', unexpected_fit)
    assert shape_analysis.build_pooled_fit_risk(
        grouped_values, spec=spec, statistical_spec=spec, sample_size=0, fit_policy=None, fit_cache=None,
    ) == {'model': 'Not available', 'quality': 'unreliable'}


def test_pooled_fit_exception_preserves_observed_risk(monkeypatch):
    def failing_fit(*args, **kwargs):
        raise FloatingPointError('synthetic pooled fit failure')

    monkeypatch.setattr(shape_analysis, 'fit_measurement_distribution', failing_fit)
    spec = {'lsl': -1.0, 'usl': 1.0}
    assert shape_analysis.build_pooled_fit_risk(
        {'A': np.array([-2.0, 0.0]), 'B': np.array([0.0, 2.0])},
        spec=spec, statistical_spec=spec, sample_size=4, fit_policy=None, fit_cache=None,
    ) == {'model': 'Not available', 'quality': 'unreliable', 'observed_count': 2, 'observed_percent': 50.0}


def test_pooled_xlsx_risk_cells_use_numeric_formats(scoped_exports, tmp_path):
    workbook = load_workbook(tmp_path / 'reports.xlsx', read_only=True)
    try:
        rows = list(workbook['Group Analysis'].iter_rows())
        start = next(
            i for i, row in enumerate(rows)
            if row[0].value == 'Combined sample' and all(cell.value is None for cell in row[1:])
        )
        headers, cells = rows[start + 1:start + 3]
        formats = {header.value: cell.number_format for header, cell in zip(headers, cells) if header.value}
        start = next(i for i, row in enumerate(rows) if row[0].value == 'Descriptive stats')
        assert {label: formats[label] for label in ('NOK', 'NOK %', 'Est. NOK %', 'Est. PPM', 'Yield %')} == {
            'NOK': rows[start + 2][1].number_format,
            'NOK %': '0.00"%"',
            'Est. NOK %': '0.00"%"',
            'Est. PPM': rows[start + 2][2].number_format,
            'Yield %': '0.00"%"',
        }
    finally:
        workbook.close()


def test_manual_inventory_matches_displayed_fields_in_both_directions(scoped_exports, alternate_exports):
    labels = _displayed_inventory_labels(scoped_exports, alternate_exports)
    manual = Path(__file__).resolve().parents[1] / 'docs/user_manual/group_analysis/user_manual.md'
    inventory = manual.read_text(encoding='utf-8').partition('### Capability, distribution and risk inventory')[2]
    documented = set()
    for line in inventory.partition('\n## ')[0].splitlines():
        if not line.startswith('| ') or line.startswith(('| Display field |', '| --- |')):
            continue
        fields, *details = [cell.strip() for cell in line.strip('|').split('|')]
        assert len(details) == 4 and all(details), line
        names = {label.strip('`').casefold() for label in fields.split(', ')}
        definition = details[0].strip('`').rstrip('.')
        assert len(definition) >= 16 and len(re.findall(r'\b[A-Za-z]{2,}\b', definition)) >= 2, line
        assert definition.casefold() not in names, line
        documented.update(names)
    displayed = {label.casefold() for label in labels}
    assert documented == displayed, str({
        'missing definitions': sorted(displayed - documented),
        'unused definitions': sorted(documented - displayed),
    })
