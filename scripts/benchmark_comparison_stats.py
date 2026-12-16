#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import math
import os
import platform
import sys
import time
import warnings
from contextlib import ExitStack, contextmanager
from importlib.machinery import ExtensionFileLoader
from itertools import combinations
from pathlib import Path
from types import BuiltinFunctionType

import numpy as np

from metroliza.analytics.comparison_stats import ComparisonStatsConfig, compute_metric_pairwise_stats
from metroliza.native_bridges import comparison_stats_native as native_bridge

_BACKEND_ENV = ('METROLIZA_COMPARISON_STATS_BACKEND', 'METROLIZA_COMPARISON_STATS_CI_BACKEND')
_NATIVE_MODULE = '_metroliza_comparison_stats_native'
_NATIVE_ENTRY_POINTS = ('pairwise_stats', 'bootstrap_percentile_ci', 'bootstrap_percentile_ci_batch')
_NUMERIC_FIELDS = ('p_value', 'adjusted_p_value', 'effect_size', 'omnibus_effect_size')
_INTERVAL_FIELDS = ('effect_size_ci', 'omnibus_effect_size_ci')


class BenchmarkQualificationError(ValueError):
    """The selected backends did not produce comparable benchmark results."""


def _build_fixture(*, group_count: int, samples_per_group: int, seed: int) -> dict[str, list[float]]:
    rng = np.random.default_rng(seed)
    fixture: dict[str, list[float]] = {}
    for idx in range(group_count):
        fixture[f'G{idx:02d}'] = rng.normal(
            loc=10.0 + idx * 0.03, scale=0.4 + (idx % 3) * 0.05, size=samples_per_group,
        ).astype(float).tolist()
    return fixture


@contextmanager
def _comparison_backend(backend: str):
    saved = {name: os.environ.get(name) for name in _BACKEND_ENV}
    try:
        os.environ.update(dict.fromkeys(_BACKEND_ENV, backend))
        yield
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _bridge_uses_native_entry_point(module, symbol: str) -> bool:
    function = getattr(module, symbol, None)
    return (
        isinstance(function, BuiltinFunctionType)
        and function.__self__ is module
        and function is getattr(native_bridge, f'_native_{symbol}', None)
    )


def _compiled_native_available() -> bool:
    # Maturin wheels may re-export compiled functions from a same-named child module.
    for name in (_NATIVE_MODULE, f'{_NATIVE_MODULE}.{_NATIVE_MODULE}'):
        module = sys.modules.get(name)
        loader = getattr(getattr(module, '__spec__', None), 'loader', None)
        if isinstance(loader, ExtensionFileLoader) and all(
            _bridge_uses_native_entry_point(module, symbol) for symbol in _NATIVE_ENTRY_POINTS
        ):
            return True
    return False


def _checked_native_call(function, expected_sizes, calls: set[str], name: str):
    def checked(*args, **kwargs):
        if [len(group) for group in args[1]] != expected_sizes:
            raise BenchmarkQualificationError(f'{name} received different group sample counts')
        result = function(*args, **kwargs)
        if result is None:
            raise BenchmarkQualificationError(f'{name} returned no native result')
        calls.add(name)
        return result

    return checked


@contextmanager
def _observe_native_calls(grouped_values, *, include_ci: bool):
    """Prove execution outside the timed runs, including potential bootstrap fallback."""
    expected_sizes = [len(values) for values in grouped_values.values()]
    required = ['_native_pairwise_stats']
    if include_ci:
        required.append('_native_bootstrap_percentile_ci_batch')
        if len(grouped_values) > 2:
            required.append('_native_bootstrap_percentile_ci')
    calls: set[str] = set()
    with ExitStack() as stack:
        for name in required:
            function = getattr(native_bridge, name)
            stack.callback(setattr, native_bridge, name, function)
            setattr(native_bridge, name, _checked_native_call(function, expected_sizes, calls, name))
        yield
    missing = set(required) - calls
    if missing:
        raise BenchmarkQualificationError(f'Native functions were not exercised: {", ".join(sorted(missing))}')


def _same_number(reference, candidate, tolerance: float) -> bool:
    if reference is None or candidate is None:
        return reference is candidate
    return math.isclose(reference, candidate, rel_tol=tolerance, abs_tol=tolerance)


def _same_interval(reference, candidate) -> bool:
    if reference is None or candidate is None:
        return reference is candidate
    return len(reference) == len(candidate) == 2 and all(
        _same_number(left, right, 3e-2) for left, right in zip(reference, candidate)
    )


def _assert_result_parity(python_rows, native_rows, expected_pairs):
    for backend, rows in (('python', python_rows), ('native', native_rows)):
        if [(row['group_a'], row['group_b']) for row in rows] != expected_pairs:
            raise BenchmarkQualificationError(f'{backend} output groups or ordering differ from the fixture')
    for index, (reference, candidate) in enumerate(zip(python_rows, native_rows), start=1):
        if reference.keys() != candidate.keys():
            raise BenchmarkQualificationError(f'row {index} field availability differs')
        for field in reference:
            if field in _NUMERIC_FIELDS:
                same = _same_number(reference[field], candidate[field], 2e-2)
            elif field in _INTERVAL_FIELDS:
                same = _same_interval(reference[field], candidate[field])
            else:
                same = reference[field] == candidate[field]
            if not same:
                raise BenchmarkQualificationError(f'row {index} differs in {field}')


def _compare_workload(operation, grouped_values, *, include_ci: bool):
    with _comparison_backend('python'), warnings.catch_warnings(record=True) as python_warnings:
        warnings.simplefilter('always')
        python_rows = operation()
    with (
        _comparison_backend('native'),
        _observe_native_calls(grouped_values, include_ci=include_ci),
        warnings.catch_warnings(record=True) as native_warnings,
    ):
        warnings.simplefilter('always')
        native_rows = operation()
    expected_pairs = list(combinations(grouped_values, 2))
    _assert_result_parity(python_rows, native_rows, expected_pairs)
    if [(w.category, str(w.message)) for w in python_warnings] != [
        (w.category, str(w.message)) for w in native_warnings
    ]:
        raise BenchmarkQualificationError('Python and native warnings differ')


def _time_workload(operation, backend: str) -> tuple[float, list[dict]]:
    with _comparison_backend(backend):
        start = time.perf_counter()
        rows = operation()
        return time.perf_counter() - start, rows


def _run_flow(grouped_values, *, name: str, config: ComparisonStatsConfig, native: bool) -> dict:
    include_ci = config.include_effect_size_ci
    metric = 'METRIC_CI' if include_ci else 'METRIC_PAIRWISE'

    def operation():
        return compute_metric_pairwise_stats(metric, grouped_values, config=config)

    if native:
        _compare_workload(operation, grouped_values, include_ci=include_ci)
    python_seconds, python_rows = _time_workload(operation, 'python')
    stages = {f'python_{name}_seconds': python_seconds}
    native_seconds = 0.0
    if native:
        native_seconds, native_rows = _time_workload(operation, 'native')
        _assert_result_parity(python_rows, native_rows, list(combinations(grouped_values, 2)))
        stages[f'native_{name}_seconds'] = native_seconds
        if native_seconds:
            stages[f'native_{name}_speedup_ratio'] = python_seconds / native_seconds
    return {
        'scenario': f'comparison_stats_{name}_flow',
        'wall_time_s': python_seconds + native_seconds,
        'stage_timings_s': stages,
        'input_metrics': {
            'rows': sum(map(len, grouped_values.values())),
            'headers': len(grouped_values),
            'chart_count': 0,
            'native_available': int(native),
            f'{name}_backend_used': 'native' if native else 'python',
        },
    }


def _run_marshaling_benchmark(grouped_values, *, repeats: int) -> dict:
    list_groups = list(grouped_values.values())
    ndarray_groups = [np.asarray(group, dtype=np.float64) for group in list_groups]
    times = {}
    for name, groups in (('list', list_groups), ('ndarray', ndarray_groups)):
        start = time.perf_counter()
        for _ in range(repeats):
            native_bridge._normalize_native_groups(groups)
        elapsed = time.perf_counter() - start
        times[f'{name}_input_seconds'] = elapsed
        times[f'{name}_input_seconds_per_call'] = elapsed / repeats
    return {
        'scenario': 'comparison_stats_native_marshaling',
        'wall_time_s': times['list_input_seconds'] + times['ndarray_input_seconds'],
        'stage_timings_s': times,
        'input_metrics': {
            'rows': sum(map(len, grouped_values.values())),
            'headers': len(grouped_values),
            'chart_count': 0,
            'marshal_repeats': repeats,
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Benchmark comparison-stats CI and pairwise execution paths.')
    parser.add_argument('--groups', type=int, default=8)
    parser.add_argument('--samples', type=int, default=160)
    parser.add_argument('--seed', type=int, default=2026)
    parser.add_argument('--ci-iterations', type=int, default=600)
    parser.add_argument('--ci-level', type=float, default=0.95)
    parser.add_argument('--output-json', help='Optional path to write machine-readable benchmark output JSON.')
    parser.add_argument('--marshal-repeats', type=int, default=2000, help='Repetitions for bridge input normalization.')
    parser.add_argument('--require-native', action='store_true', help='Fail if a real, parity-checked native path is unavailable.')
    args = parser.parse_args(argv)

    native = _compiled_native_available()
    if args.require_native and not native:
        parser.error('compiled comparison-stats extension with all three entry points is required')
    grouped_values = _build_fixture(group_count=max(2, args.groups), samples_per_group=max(2, args.samples), seed=args.seed)
    ci_config = ComparisonStatsConfig(
        include_effect_size_ci=True, ci_level=args.ci_level,
        ci_bootstrap_iterations=max(1, args.ci_iterations), correction_method='holm',
    )
    try:
        results = [
            _run_flow(grouped_values, name='ci', config=ci_config, native=native),
            _run_flow(grouped_values, name='pairwise', config=ComparisonStatsConfig(correction_method='holm'), native=native),
            _run_marshaling_benchmark(grouped_values, repeats=max(1, args.marshal_repeats)),
        ]
    except (BenchmarkQualificationError, RuntimeError) as error:
        parser.error(f'comparison benchmark qualification failed: {error}')
    payload = {
        'generated_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        'config': {
            'groups': len(grouped_values),
            'samples': max(2, args.samples),
            'seed': args.seed,
            'ci_iterations': ci_config.ci_bootstrap_iterations,
            'ci_level': ci_config.ci_level,
            'group_sample_counts': {label: len(values) for label, values in grouped_values.items()},
        },
        'environment': {'platform': platform.platform(), 'python': platform.python_version(), 'numpy': np.__version__},
        'native_parity': 'passed' if native else 'unavailable',
        'results': results,
    }
    for flow, result in zip(('ci', 'pairwise'), results[:2]):
        for backend in ('python', 'native'):
            seconds = result['stage_timings_s'].get(f'{backend}_{flow}_seconds')
            if seconds is not None:
                print(f'comparison_stats_{flow}_{backend}_seconds={seconds:.6f}')
    for key, seconds in results[2]['stage_timings_s'].items():
        print(f'comparison_stats_marshal_{key}={seconds:.6f}')
    print(f"comparison_stats_native_parity={payload['native_parity']}")
    if args.output_json:
        output_path = Path(args.output_json)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(payload, indent=2), encoding='utf-8')
        print(f'json_output={output_path}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
