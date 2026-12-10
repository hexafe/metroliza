from unittest.mock import Mock

import numpy as np
import pandas as pd
import pytest
from scipy.stats import norm

from metroliza.analytics.distribution_fit_service import fit_measurement_distribution
from metroliza.exporting.export_data_thread import (
    _build_distribution_fit_table_rows,
    _build_histogram_native_visual_metadata,
    render_modeled_tail_shading,
)
from metroliza.exporting.export_summary_sheet_compute import (
    finalize_histogram_summary_payload,
    retrieve_summary_statistics,
)


def test_weak_best_fit_withholds_modeled_risk_and_preserves_observed_nok():
    measurements = np.r_[np.linspace(-1.4, -0.6, 20), np.linspace(0.6, 1.4, 20)]
    lsl, usl, nom = -1.05, 1.1, 0.1
    stats = retrieve_summary_statistics(
        pd.DataFrame({'MEAS': measurements}), sql_summary=None, nom=nom, lsl=lsl, usl=usl,
    )
    fit = fit_measurement_distribution(
        measurements, lsl=lsl, usl=usl, nom=nom, include_kde_reference=False,
    )

    assert fit['status'] == 'ok'
    assert fit['fit_quality']['label'] == 'weak'
    assert fit['risk_estimates']['outside_probability'] is not None
    fit_rows = dict(_build_distribution_fit_table_rows(fit, lsl=lsl, usl=usl, summary_stats=stats))
    assert fit_rows['Warning'] == 'fit weak'
    assert 'Est. NOK %' not in fit_rows

    result = finalize_histogram_summary_payload(stats, fit, lsl=lsl, usl=usl)
    histogram = result['histogram_table_payload']
    empirical_rows = dict(histogram['rows'])
    assert empirical_rows['NOK'] == '17 (L: 9, U: 8)'
    assert empirical_rows['NOK %'] == '42.50%'
    metrics = histogram['summary_metrics']
    assert metrics['observed_nok_count'] == 17
    assert metrics['observed_nok_pct'] == 17 / 40
    for metric in ('estimated_nok_pct', 'estimated_nok_ppm', 'estimated_yield_pct'):
        assert metrics[metric] is None
        assert result['summary_stats'][metric] is None
    assert metrics['nok_pct_abs_diff'] is None
    assert metrics['nok_pct_discrepancy_warning'] is False
    assert result['summary_stats']['estimated_tail_below_lsl'] is None
    assert result['summary_stats']['estimated_tail_above_usl'] is None

    visual_metadata = _build_histogram_native_visual_metadata(
        summary_stats=result['summary_stats'],
        lsl=lsl,
        usl=usl,
        nominal=nom,
        rendered_rows=histogram['rows'] + list(fit_rows.items()),
        distribution_fit_result=fit,
    )
    assert [row['label'] for row in visual_metadata['modeled_overlays']['rows']] == [
        'Selected model curve',
    ]
    rendered = {row['label']: row['value'] for row in visual_metadata['summary_stats_table']['rows']}
    assert rendered['Warning'] == 'fit weak'
    assert rendered['NOK'] == empirical_rows['NOK']
    assert rendered['NOK %'] == empirical_rows['NOK %']
    ax = Mock()
    render_modeled_tail_shading(ax, fit, lsl=lsl, usl=usl, sample_size=stats['sample_size'])
    ax.fill_between.assert_not_called()


@pytest.mark.parametrize(
    ('sample_size', 'display_quality', 'warning', 'shows_modeled_risk'),
    [
        (8, 'Unreliable', 'fit unreliable; observed NOK only', False),
        (20, 'Medium', 'small sample; capability uncertain', True),
    ],
)
def test_summary_and_histogram_share_existing_sample_size_guard(
    sample_size, display_quality, warning, shows_modeled_risk,
):
    measurements = norm.ppf((np.arange(sample_size) + 0.5) / sample_size)
    lsl, usl, nom = -0.5, 0.5, 0.1
    stats = retrieve_summary_statistics(
        pd.DataFrame({'MEAS': measurements}), sql_summary=None, nom=nom, lsl=lsl, usl=usl,
    )
    fit = fit_measurement_distribution(
        measurements, lsl=lsl, usl=usl, nom=nom, include_kde_reference=False,
    )
    assert fit['fit_quality']['label'] == 'strong'
    fit_rows = dict(_build_distribution_fit_table_rows(fit, lsl=lsl, usl=usl, summary_stats=stats))
    assert fit_rows['Fit quality'] == display_quality
    assert fit_rows['Warning'] == warning

    result = finalize_histogram_summary_payload(stats, fit, lsl=lsl, usl=usl)
    estimated_nok = result['histogram_table_payload']['summary_metrics']['estimated_nok_pct']
    expected_nok = fit['risk_estimates']['outside_probability'] if shows_modeled_risk else None
    assert estimated_nok == expected_nok
    assert ('Est. NOK %' in fit_rows) is shows_modeled_risk

    ax = Mock()
    render_modeled_tail_shading(ax, fit, lsl=lsl, usl=usl, sample_size=sample_size)
    assert ax.fill_between.call_count == (2 if shows_modeled_risk else 0)


def test_rule_keeps_label_free_fits_and_withholds_weak_ones_without_a_sample_size():
    from metroliza.exporting.export_summary_utils import resolve_fit_risk_display

    assert resolve_fit_risk_display({}, sample_size=None).show_modeled_risk is True
    assert resolve_fit_risk_display({'fit_quality': {'label': 'Weak'}}).show_modeled_risk is False
    assert resolve_fit_risk_display({'fit_quality': {'label': 'weak'}}, sample_size=15).show_modeled_risk is False
    assert resolve_fit_risk_display({'fit_quality': {'label': 'strong'}}, sample_size=15).quality == 'medium'


@pytest.mark.parametrize(('sample_size', 'expects_tooltip'), [(8, False), (40, True)])
def test_compact_note_mentions_estimated_nok_only_when_it_is_shown(sample_size, expects_tooltip):
    from metroliza.exporting.export_data_thread import _build_compact_histogram_note_lines

    fit = {'fit_quality': {'label': 'strong'}}
    lines = _build_compact_histogram_note_lines(fit, summary_stats={'sample_size': sample_size})

    assert any('estimated NOK/PPM' in line for line in lines) is expects_tooltip
