"""Edge cases for capability provenance: small, constant, non-finite and specification-missing data (#934)."""

import numpy as np
import pandas as pd
import pytest

from metroliza.analytics import hexafe_groupstats_adapter as adapter_module
from metroliza.analytics.group_analysis_service import build_group_analysis_payload, compute_capability_payload
from metroliza.analytics.hexafe_groupstats_adapter import analyze_group_metric
from metroliza.shared.capability_provenance import capability_unavailable_reason, format_capability_provenance

INF = float('inf')
NAN = float('nan')
SPREAD = [9.9, 10.0, 10.1, 10.0, 9.95, 10.05]
BILATERAL = {'lsl': 9.0, 'nominal': 10.0, 'usl': 11.0}
GEO_UPPER = {'lsl': 0.0, 'nominal': 0.0, 'usl': 0.5}
GEO_LOWER = {'lsl': -0.5, 'nominal': 0.0, 'usl': 0.0}
NO_LIMITS = {'lsl': None, 'nominal': None, 'usl': None}
# 0.1 * 3 has a floating-point standard deviation of ~1.7e-17 although every value is identical.
NOISY_CONSTANT = [0.1, 0.1, 0.1]
# Not identical (min != max) but std ~ 5e-17: the engine treats it as zero variance (np.isclose(std, 0)).
NEAR_CONSTANT = [0.1, 0.1, 0.1 + 1e-16]


def _adapter(groups, spec=BILATERAL):
    return analyze_group_metric(
        'Width',
        groups,
        spec_records=[] if spec is None else [spec],
        backend='python',
        distribution_diagnostics=False,
    )


def _rows(payload):
    return {row['group']: row for row in payload['descriptive_stats']}


def _assert_capability_hidden(row):
    assert row['cp'] is None
    assert row['capability'] is None
    assert row['capability_type'] is None
    assert row['capability_ci'] == {'cp': None, 'cpk': None}


def _service_payload(groups, *, lsl=9.0, nominal=10.0, usl=11.0):
    values, labels = [], []
    for name, group_values in groups.items():
        values.extend(group_values)
        labels.extend([name] * len(group_values))
    count = len(values)
    frame = pd.DataFrame(
        {
            'REFERENCE': ['REF-1'] * count,
            'HEADER - AX': ['DIA - X'] * count,
            'GROUP': labels,
            'MEAS': values,
            'LSL': [lsl] * count,
            'NOMINAL': [nominal] * count,
            'USL': [usl] * count,
        }
    )
    return build_group_analysis_payload(
        frame,
        requested_scope='auto',
        analysis_level='light',
        backend='python',
        distribution_diagnostics=False,
    )


def _service_metric(groups, **limits):
    payload = _service_payload(groups, **limits)
    assert len(payload['metric_rows']) == 1
    metric = payload['metric_rows'][0]
    return metric, {row['group']: row for row in metric['descriptive_stats']}


# ---------------------------------------------------------------- small samples


# (spec, mode, one-value group, group with a real spread inside the limits)
SPEC_CASES = [
    (BILATERAL, 'bilateral', [10.0], SPREAD),
    (GEO_UPPER, 'upper_only', [0.1], [0.1, 0.2, 0.3]),
    (GEO_LOWER, 'lower_only', [-0.1], [-0.1, -0.2, -0.3]),
]


@pytest.mark.parametrize(('spec', 'mode', 'single', 'spread'), SPEC_CASES)
def test_adapter_single_value_group_is_insufficient_data(spec, mode, single, spread):
    rows = _rows(_adapter({'One': single, 'Many': spread}, spec))
    one = rows['One']
    assert (one['n'], one['capability_status'], one['capability_mode']) == (1, 'insufficient_data', mode)
    _assert_capability_hidden(one)
    assert capability_unavailable_reason(one['capability_status'], one['capability_mode']) == 'not enough data'
    assert format_capability_provenance(one) == 'Not available: not enough data'


def test_adapter_two_distinct_values_are_enough_for_capability():
    row = _rows(_adapter({'Pair': [9.9, 10.1], 'Many': SPREAD}))['Pair']
    assert (row['n'], row['capability_status'], row['capability_mode']) == (2, 'ok', 'bilateral')
    assert row['capability'] is not None


def test_adapter_two_identical_values_read_zero_spread_not_insufficient():
    row = _rows(_adapter({'Pair': [10.0, 10.0], 'Many': SPREAD}))['Pair']
    assert (row['n'], row['capability_status'], row['capability_mode']) == (2, 'not_applicable', 'bilateral')
    _assert_capability_hidden(row)
    assert format_capability_provenance(row) == 'Not available: zero spread'


def test_adapter_literally_empty_group_stays_listed_with_no_data():
    # The engine drops an empty group; the adapter restores it, like a group left empty by the filter.
    payload = _adapter({'Many': SPREAD, 'Empty': []})
    assert list(_rows(payload)) == ['Many', 'Empty']
    row = _rows(payload)['Empty']
    assert (row['n'], row['capability_status'], row['capability_mode']) == (0, 'insufficient_data', 'bilateral')
    _assert_capability_hidden(row)


def test_service_small_groups_report_status_per_group():
    metric, rows = _service_metric({'One': [10.0], 'Pair': [9.9, 10.1], 'Same': [10.0, 10.0], 'Many': SPREAD})
    assert [rows[name]['capability_status'] for name in ('One', 'Pair', 'Same', 'Many')] == [
        'insufficient_data', 'ok', 'not_applicable', 'ok',
    ]
    assert rows['One']['n'] == 1
    _assert_capability_hidden(rows['One'])
    _assert_capability_hidden(rows['Same'])
    assert format_capability_provenance(rows['One']) == 'Not available: not enough data'
    assert format_capability_provenance(rows['Same']) == 'Not available: zero spread'
    assert metric['group_count'] == 4


# -------------------------------------------------------------- constant values


@pytest.mark.parametrize(('spec', 'mode', 'single', 'spread'), SPEC_CASES)
@pytest.mark.parametrize(
    'constant', [[0.0, 0.0, 0.0, 0.0], NOISY_CONSTANT, NEAR_CONSTANT, [-0.1, -0.1, -0.1], [-0.1, -0.1, -0.1 - 1e-16]]
)
def test_adapter_constant_values_read_zero_spread_without_a_capability_value(spec, mode, single, spread, constant):
    flat = _rows(_adapter({'Flat': constant, 'Moving': spread}, spec))['Flat']
    assert (flat['capability_status'], flat['capability_mode']) == ('not_applicable', mode)
    _assert_capability_hidden(flat)
    assert format_capability_provenance(flat) == 'Not available: zero spread'


@pytest.mark.parametrize('constant', [NOISY_CONSTANT, NEAR_CONSTANT])
def test_adapter_geometric_upper_limit_noisy_constant_is_not_an_astronomical_capability(constant):
    # Without the guard this group read Cpk+ ~ 1e16 with status 'ok'.
    payload = _adapter({'Flat': constant, 'Moving': [0.1, 0.2, 0.3]}, GEO_UPPER)
    flat = _rows(payload)['Flat']
    assert flat['capability_status'] == 'not_applicable'
    _assert_capability_hidden(flat)
    assert payload['capability']['group'] == 'Moving'


def test_adapter_constant_values_without_limits_make_no_capability_claim():
    payload = _adapter({'Flat': [10.0] * 4, 'Other': SPREAD}, NO_LIMITS)
    assert payload['analysis_policy']['allow_capability'] is False
    for row in payload['descriptive_stats']:
        assert (row['capability_status'], row['capability_mode']) == (None, None)
        _assert_capability_hidden(row)
        assert format_capability_provenance(row) == ''


@pytest.mark.parametrize('constant', [NOISY_CONSTANT, NEAR_CONSTANT])
@pytest.mark.parametrize(
    'spec',
    [BILATERAL, {'lsl': None, 'nominal': None, 'usl': 0.5}, {'lsl': -0.5, 'nominal': None, 'usl': None}],
)
def test_service_helper_noisy_constant_reads_zero_spread(constant, spec):
    payload = compute_capability_payload(constant, spec)
    assert payload['status'] == 'not_applicable'
    assert payload['sigma'] == 0.0
    assert payload['capability'] is None and payload['cp'] is None


def test_service_helper_exact_constant_and_no_limits_keep_their_reasons():
    assert compute_capability_payload([10.0] * 4, NO_LIMITS)['capability_mode'] == 'unusable'
    assert capability_unavailable_reason('not_applicable', 'unusable') == 'no specification limits'
    assert capability_unavailable_reason('not_applicable', 'bilateral') == 'zero spread'


def test_service_constant_group_reads_zero_spread_and_geometric_limit_stays_one_sided():
    _metric, rows = _service_metric({'Flat': [10.0] * 4, 'Many': SPREAD})
    assert (rows['Flat']['capability_status'], rows['Flat']['capability_mode']) == ('not_applicable', 'bilateral')
    _assert_capability_hidden(rows['Flat'])

    _metric, geo = _service_metric({'Flat': NEAR_CONSTANT, 'Moving': [0.2, 0.25, 0.3]}, lsl=0.0, nominal=0.0, usl=0.5)
    assert (geo['Flat']['capability_status'], geo['Flat']['capability_mode']) == ('not_applicable', 'upper_only')
    _assert_capability_hidden(geo['Flat'])
    assert (geo['Moving']['capability_status'], geo['Moving']['capability_type']) == ('ok', 'Cpk+')


# ------------------------------------------------------------------- non-finite


def test_adapter_infinite_value_does_not_read_as_zero_spread():
    payload = _adapter({'Mixed': [10.0, INF], 'Many': SPREAD})
    row = _rows(payload)['Mixed']
    assert row['n'] == 1
    assert (row['capability_status'], row['capability_mode']) == ('insufficient_data', 'bilateral')
    _assert_capability_hidden(row)
    assert format_capability_provenance(row) == 'Not available: not enough data'
    assert row['mean'] == 10.0


def test_adapter_negative_infinity_is_dropped_and_n_counts_finite_values():
    row = _rows(_adapter({'Mixed': [-INF, 1.0, 2.0], 'Many': SPREAD}, {'lsl': 0.0, 'nominal': 1.5, 'usl': 3.0}))['Mixed']
    assert row['n'] == 2
    assert row['mean'] == 1.5
    assert row['min'] == 1.0 and row['max'] == 2.0
    assert row['capability_status'] == 'ok'


@pytest.mark.parametrize('values', [[NAN, NAN], [INF, -INF], [INF], []])
def test_adapter_group_without_finite_values_stays_present_with_no_data(values):
    payload = _adapter({'Mixed': values, 'Many': SPREAD})
    row = _rows(payload)['Mixed']
    assert row['n'] == 0
    assert (row['capability_status'], row['capability_mode']) == ('insufficient_data', 'bilateral')
    _assert_capability_hidden(row)
    assert row['mean'] is None and row['std'] is None
    assert format_capability_provenance(row) == 'Not available: not enough data'


def test_adapter_group_without_finite_values_keeps_input_order():
    payload = _adapter({'z': SPREAD, 'm': [NAN, INF], 'a': [9.8, 10.0, 10.2]})
    assert [row['group'] for row in payload['descriptive_stats']] == ['z', 'm', 'a']


def test_adapter_group_without_finite_values_in_one_sided_mode_is_insufficient_not_zero_spread():
    payload = _adapter({'Mixed': [INF, NAN], 'Many': [0.1, 0.2, 0.3]}, GEO_UPPER)
    row = _rows(payload)['Mixed']
    assert (row['n'], row['capability_status'], row['capability_mode']) == (0, 'insufficient_data', 'upper_only')
    _assert_capability_hidden(row)
    capability_rows = {item['group']: item for item in payload['capability_rows']}
    assert capability_rows['Mixed']['n'] == 0 and capability_rows['Mixed']['cpk'] is None


def test_adapter_mix_across_groups_matches_the_same_groups_cleaned_by_hand():
    dirty = {
        'A': [10.0, INF],
        'B': [NAN, NAN],
        'C': [-INF, 9.8, 10.2],
        'D': SPREAD,
    }
    clean = {'A': [10.0], 'B': [], 'C': [9.8, 10.2], 'D': SPREAD}
    dirty_rows = _rows(_adapter(dirty))
    clean_rows = _rows(_adapter(clean))
    assert list(dirty_rows) == list(clean_rows) == ['A', 'B', 'C', 'D']
    assert dirty_rows == clean_rows


def test_adapter_reports_how_many_non_finite_values_were_removed_and_from_which_groups():
    payload = _adapter({'A': [10.0, INF], 'B': [NAN, NAN], 'C': [-INF, 9.8, 10.2], 'D': SPREAD})
    removed = [text for text in payload['warnings'] if 'non-finite' in text]
    assert removed == ['Width: removed 4 non-finite values (NaN or infinite) from groups: A, B, C.']


def test_adapter_warning_uses_singular_noun_for_one_value():
    payload = _adapter({'A': [10.0, 10.1, INF], 'B': SPREAD})
    assert [text for text in payload['warnings'] if 'non-finite' in text] == [
        'Width: removed 1 non-finite value (NaN or infinite) from groups: A.'
    ]


def test_adapter_all_finite_input_gets_no_removal_warning():
    payload = _adapter({'A': SPREAD, 'B': [10.1, 10.2, 10.3]})
    assert not [text for text in payload['warnings'] if 'non-finite' in text]


def test_non_finite_filter_returns_the_same_object_and_no_removals_for_all_finite_input():
    groups = {'A': [9.9, 10.0, 10.1], 'B': np.array([10.2, 10.3]), 'C': (10.0, 10.1)}
    cleaned, removed = adapter_module._finite_grouped_values(groups)
    assert cleaned is groups
    assert removed == {}
    assert list(adapter_module._finite_grouped_values({'A': [1.0, INF]})[1]) == ['A']


@pytest.mark.parametrize('spec', [BILATERAL, GEO_UPPER, NO_LIMITS])
def test_adapter_result_for_all_finite_input_is_unchanged_by_the_non_finite_filter(monkeypatch, spec):
    groups = {
        'B': [9.9, 10.0, 10.1, 10.0, 9.95, 10.05, 10.2],
        'A': [10.3, 10.4, 10.35, 10.5, 10.45],
        'C': [0.1, 0.2, 0.15],
    }

    def identity(grouped_values):
        return grouped_values, {}

    with_filter = _adapter(groups, spec)
    monkeypatch.setattr(adapter_module, '_finite_grouped_values', identity)
    without_filter = _adapter(groups, spec)

    # The engine result holds numpy arrays, so it is compared by repr; every other key by value.
    assert repr(with_filter['result']) == repr(without_filter['result'])
    assert {k: v for k, v in with_filter.items() if k != 'result'} == {
        k: v for k, v in without_filter.items() if k != 'result'
    }


def test_service_drops_infinite_and_nan_rows_before_grouping():
    metric, rows = _service_metric({'Mixed': [10.0, INF], 'Many': SPREAD})
    assert rows['Mixed']['n'] == 1
    assert (rows['Mixed']['capability_status'], rows['Mixed']['capability_mode']) == ('insufficient_data', 'bilateral')
    _assert_capability_hidden(rows['Mixed'])
    assert not any('non-finite' in str(item) for item in metric['warnings'])

    _metric, negative = _service_metric({'Mixed': [-INF, 9.8, 10.2], 'Many': SPREAD})
    assert negative['Mixed']['n'] == 2 and negative['Mixed']['capability_status'] == 'ok'


def test_service_group_with_only_nan_values_is_skipped_as_too_few_groups():
    payload = _service_payload({'Mixed': [NAN, NAN], 'Many': SPREAD})
    assert payload['metric_rows'] == []
    assert payload['skip_reason']['code'] == 'insufficient_groups'


# ------------------------------------------------------ specification problems


@pytest.mark.parametrize(
    'spec',
    [
        NO_LIMITS,
        {'lsl': None, 'nominal': None, 'usl': 11.0},
        {'lsl': 9.0, 'nominal': None, 'usl': None},
        {'lsl': None, 'nominal': 10.0, 'usl': 11.0},
        {'lsl': NAN, 'nominal': 10.0, 'usl': 11.0},
        {'lsl': 9.0, 'nominal': 10.0, 'usl': INF},
        {'lsl': -INF, 'nominal': 10.0, 'usl': 11.0},
        {'lsl': 11.0, 'nominal': 10.0, 'usl': 9.0},
        {'lsl': 9.0, 'nominal': 12.0, 'usl': 11.0},
    ],
)
def test_adapter_unusable_specification_shows_no_capability_and_no_mode(spec):
    # Recorded behaviour: the engine rejects the spec, capability is not allowed and rows carry no claim.
    payload = _adapter({'A': SPREAD, 'B': [10.1, 10.2, 10.3, 10.4]}, spec)
    assert payload['analysis_policy']['allow_capability'] is False
    assert payload['spec_status'] == 'INVALID_SPEC'
    assert payload['capability']['status'] == 'not_applicable'
    assert payload['capability']['capability'] is None
    for row in payload['descriptive_stats']:
        assert (row['capability_status'], row['capability_mode']) == (None, None)
        _assert_capability_hidden(row)
        assert format_capability_provenance(row) == ''


def test_adapter_without_any_specification_record_shows_no_capability():
    payload = _adapter({'A': SPREAD, 'B': [10.1, 10.2, 10.3, 10.4]}, None)
    assert payload['analysis_policy']['allow_capability'] is False
    assert all(row['capability_status'] is None for row in payload['descriptive_stats'])


@pytest.mark.parametrize(
    'limits',
    [
        {'lsl': None, 'nominal': None, 'usl': None},
        {'lsl': None, 'nominal': None, 'usl': 11.0},
        {'lsl': 9.0, 'nominal': None, 'usl': None},
        {'lsl': NAN, 'nominal': 10.0, 'usl': 11.0},
        {'lsl': 9.0, 'nominal': 10.0, 'usl': INF},
        {'lsl': 11.0, 'nominal': 10.0, 'usl': 9.0},
    ],
)
def test_service_unusable_specification_shows_no_capability(limits):
    metric, rows = _service_metric({'A': SPREAD, 'B': [10.1, 10.2, 10.3, 10.4]}, **limits)
    assert metric['spec_status'] == 'INVALID_SPEC'
    assert metric['capability_allowed'] is False
    for row in rows.values():
        assert (row['capability_status'], row['capability_mode']) == (None, None)
        _assert_capability_hidden(row)


def test_service_helper_inverted_limits_show_no_capability_value():
    payload = compute_capability_payload(SPREAD, {'lsl': 11.0, 'nominal': 10.0, 'usl': 9.0})
    assert payload['status'] == 'not_applicable'
    assert payload['capability'] is None and payload['cp'] is None
    assert payload['capability_mode'] == 'bilateral'  # the mode is stored; no invalid-limits wording exists yet
