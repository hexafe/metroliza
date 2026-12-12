"""Distribution fitting helpers with GOF, model selection, and tail-risk estimation."""

from __future__ import annotations

import math
from collections.abc import MutableMapping
from dataclasses import asdict, dataclass, field
from hashlib import blake2b
from secrets import randbits
from typing import Callable

import numpy as np
from metroliza.native_bridges.distribution_fit_native import (
    compute_ad_ks_statistics_native,
    estimate_ad_pvalue_monte_carlo_native,
    native_backend_available as native_gof_backend_available,
)
from metroliza.native_bridges.distribution_fit_candidate_native import (
    ERROR_NONE,
    KERNEL_MODE_NATIVE,
    build_kernel_input,
    build_batch_fit_input,
    build_batch_kernel_input,
    compute_candidate_fit_batch,
    compute_candidate_metrics,
    compute_candidate_metrics_batch_native,
    native_metrics_backend_available,
    resolve_kernel_mode,
)
from scipy.stats import (
    foldnorm,
    gamma,
    gaussian_kde,
    halfnorm,
    johnsonsu,
    kstwo,
    kstest,
    lognorm,
    norm,
    skewnorm,
    weibull_min,
)


@dataclass(frozen=True)
class _CandidateDistribution:
    name: str
    display_name: str
    scipy_dist: object
    fit_method: Callable[..., tuple]
    positive_support: bool = False
    force_loc_zero: bool = False


@dataclass
class DistributionFitResult:
    status: str
    sample_size: int
    inferred_support_mode: str
    selected_model: dict | None
    selected_model_pdf: dict | None
    selected_model_cdf: dict | None
    kde_reference_pdf: dict | None
    gof_metrics: dict | None
    ranking_metrics: list[dict]
    fit_quality: dict
    risk_estimates: dict
    model_candidates: list[dict]
    warning: str | None = None
    notes: list[str] = field(default_factory=list)
    monte_carlo: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        payload = asdict(self)
        for key in ('selected_model_pdf', 'selected_model_cdf', 'kde_reference_pdf'):
            curve = payload.get(key)
            if isinstance(curve, dict):
                if curve.get('x') is not None:
                    curve['x'] = np.asarray(curve['x'])
                if curve.get('y') is not None:
                    curve['y'] = np.asarray(curve['y'])
        return payload


_BILATERAL_CANDIDATES: tuple[_CandidateDistribution, ...] = (
    _CandidateDistribution('norm', 'Normal', norm, norm.fit),
    _CandidateDistribution('skewnorm', 'Skew Normal', skewnorm, skewnorm.fit),
    _CandidateDistribution('johnsonsu', 'Johnson SU', johnsonsu, johnsonsu.fit),
)

_POSITIVE_CANDIDATES: tuple[_CandidateDistribution, ...] = (
    _CandidateDistribution('halfnorm', 'Half Normal', halfnorm, halfnorm.fit, True, True),
    _CandidateDistribution('foldnorm', 'Folded Normal', foldnorm, foldnorm.fit, True, True),
    _CandidateDistribution('gamma', 'Gamma', gamma, gamma.fit, True, True),
    _CandidateDistribution('weibull_min', 'Weibull (Min)', weibull_min, weibull_min.fit, True, True),
    _CandidateDistribution('lognorm', 'Lognormal', lognorm, lognorm.fit, True, True),
)

_DISTRIBUTION_BY_NAME = {
    'norm': norm,
    'skewnorm': skewnorm,
    'johnsonsu': johnsonsu,
    'halfnorm': halfnorm,
    'foldnorm': foldnorm,
    'gamma': gamma,
    'weibull_min': weibull_min,
    'lognorm': lognorm,
}

# Stable candidate-kernel contract (frozen for Rust/Python parity):
# Input: contiguous float64 1D sample array + candidate model metadata (distribution + fitted params).
# Output: nll, aic, bic, ad_statistic, ks_statistic, and kernel error flags (consumed internally for fallback).

_MONTE_CARLO_PVALUE_CACHE_NAMESPACE = '__distribution_fit_ad_monte_carlo_pvalue__'
_FIT_PAYLOAD_CACHE_NAMESPACE = '__distribution_fit_payload__'
_MONTE_CARLO_VECTOR_TARGET_FLOATS = 2_000_000
_DEFAULT_GOF_MAX_SAMPLE_SIZE = 2_000
_GOF_SAMPLE_POLICIES = frozenset({'auto', 'full', 'subsampled'})
_GOF_SUBSAMPLE_METHODS = frozenset({'quantile_stratified'})
_CACHE_MISS = object()


def resolve_density_curve_sampling(sample_size, *, requested_point_count=100):
    """Resolve curve point density and KDE smoothing safeguards for low sample sizes."""
    n = max(0, int(sample_size))
    if n <= 10:
        return {'point_count': min(int(requested_point_count), 40), 'kde_min_bandwidth': 0.45}
    if n <= 20:
        return {'point_count': min(int(requested_point_count), 60), 'kde_min_bandwidth': 0.35}
    if n <= 40:
        return {'point_count': min(int(requested_point_count), 80), 'kde_min_bandwidth': 0.25}
    return {'point_count': max(20, int(requested_point_count)), 'kde_min_bandwidth': 0.0}


def _safe_float(value):
    if value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if np.isfinite(parsed) else None


def _as_float64_1d_contiguous(values) -> np.ndarray:
    if isinstance(values, np.ndarray) and values.dtype == np.float64 and values.flags['C_CONTIGUOUS']:
        array = values
    else:
        array = np.asarray(values, dtype=np.float64)
    if array.ndim != 1:
        array = array.reshape(-1)
    if array.flags['C_CONTIGUOUS'] and array.dtype == np.float64:
        return array
    return np.ascontiguousarray(array, dtype=np.float64)


def _coerce_float(value) -> float:
    if value is None:
        return np.nan
    try:
        if value != value:
            return np.nan
    except (TypeError, ValueError):
        pass
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return np.nan
    try:
        return float(value)
    except (TypeError, ValueError):
        return np.nan


def _iter_measurement_values(measurements):
    if isinstance(measurements, str | bytes | bytearray):
        return (measurements,)
    try:
        return iter(measurements)
    except TypeError:
        return (measurements,)


def _coerce_measurements_array(measurements) -> np.ndarray:
    if isinstance(measurements, np.ndarray):
        values = _as_float64_1d_contiguous(measurements)
        if np.all(np.isfinite(values)):
            return values
        finite_values = values[np.isfinite(values)]
        if finite_values.flags['C_CONTIGUOUS']:
            return finite_values
        return np.ascontiguousarray(finite_values, dtype=np.float64)

    to_numpy = getattr(measurements, "to_numpy", None)
    if callable(to_numpy):
        try:
            raw_values = to_numpy(dtype=np.float64, copy=False)
        except (TypeError, ValueError):
            try:
                raw_values = to_numpy(copy=False)
            except TypeError:
                raw_values = to_numpy()
    else:
        raw_values = measurements

    try:
        values = _as_float64_1d_contiguous(raw_values)
    except (TypeError, ValueError):
        values = np.fromiter(
            (_coerce_float(value) for value in _iter_measurement_values(raw_values)),
            dtype=np.float64,
        )
        values = _as_float64_1d_contiguous(values)
    finite_values = values[np.isfinite(values)]
    if finite_values.flags['C_CONTIGUOUS']:
        return finite_values
    return np.ascontiguousarray(finite_values, dtype=np.float64)


def measurement_fingerprint(values: np.ndarray):
    """Public fingerprint helper for callers that precompute cache keys per group."""
    return _measurement_fingerprint(values)


def _infer_support_mode(values: np.ndarray, tolerance: float = 1e-9) -> str:
    min_value = float(np.min(values))
    near_zero_count = int(np.sum(np.abs(values) <= tolerance))
    zero_ratio = near_zero_count / max(values.size, 1)
    if min_value >= -tolerance and (near_zero_count > 0 or zero_ratio >= 0.02):
        return 'one_sided_zero_bound_positive'
    return 'bilateral_signed'


def _infer_support_mode_from_spec(*, nom=None, lsl=None, usl=None, tolerance: float = 1e-12) -> str | None:
    try:
        nominal_value = float(nom)
        lsl_value = float(lsl)
        usl_value = float(usl)
    except (TypeError, ValueError):
        return None
    if not all(np.isfinite(value) for value in (nominal_value, lsl_value, usl_value)):
        return None
    if abs(nominal_value) <= tolerance and abs(lsl_value) <= tolerance and usl_value > 0:
        return 'one_sided_zero_bound_positive'
    if abs(nominal_value) <= tolerance and abs(usl_value) <= tolerance and lsl_value < 0:
        return 'one_sided_zero_bound_negative'
    return None


def _candidate_pool_for_mode(mode: str) -> tuple[_CandidateDistribution, ...]:
    if mode == 'one_sided_zero_bound_positive':
        return _POSITIVE_CANDIDATES
    return _BILATERAL_CANDIDATES


def _resolve_active_candidate_pool(values: np.ndarray, mode: str) -> tuple[_CandidateDistribution, ...]:
    pool = _candidate_pool_for_mode(mode)
    if mode != 'bilateral_signed' or values.size < 60:
        return pool

    centered = values - float(np.mean(values))
    second_moment = float(np.mean(centered ** 2))
    if second_moment <= 0.0 or not np.isfinite(second_moment):
        return pool

    third_moment = float(np.mean(centered ** 3))
    fourth_moment = float(np.mean(centered ** 4))
    skewness = third_moment / (second_moment ** 1.5)
    excess_kurtosis = fourth_moment / (second_moment ** 2) - 3.0

    if abs(skewness) < 0.6 and abs(excess_kurtosis) < 1.0:
        return tuple(candidate for candidate in pool if candidate.name != 'johnsonsu')
    return pool


def _resolve_curve_x_values(values: np.ndarray, *, point_count: int, coverage_padding: float = 0.03):
    x_min = float(np.min(values))
    x_max = float(np.max(values))
    if np.isclose(x_min, x_max):
        return None
    spread = x_max - x_min
    sampling = resolve_density_curve_sampling(int(values.size), requested_point_count=point_count)
    resolved_point_count = max(20, int(sampling['point_count']))
    return np.linspace(x_min - (coverage_padding * spread), x_max + (coverage_padding * spread), resolved_point_count)


def _measurement_fingerprint(values: np.ndarray):
    normalized = _as_float64_1d_contiguous(values)
    digest = blake2b(normalized.tobytes(), digest_size=16).hexdigest()
    return (int(normalized.size), digest)


def _fit_cache_key(
    *,
    fit_signature: tuple[int, str],
    support_mode: str,
    point_count: int,
    include_kde_reference: bool,
    gof_acceptance_alpha: float,
    monte_carlo_gof_samples: int,
    monte_carlo_seed: int | None,
    gof_sample_policy: str,
    gof_max_sample_size: int,
    gof_subsample_method: str,
    kernel_mode: str,
):
    return (
        _FIT_PAYLOAD_CACHE_NAMESPACE,
        fit_signature,
        str(support_mode),
        int(point_count),
        bool(include_kde_reference),
        float(gof_acceptance_alpha),
        int(monte_carlo_gof_samples),
        None if monte_carlo_seed is None else int(monte_carlo_seed),
        str(gof_sample_policy),
        int(gof_max_sample_size),
        str(gof_subsample_method),
        kernel_mode,
    )


def _clone_curve_payload(curve: dict | None):
    if not isinstance(curve, dict):
        return curve
    cloned = dict(curve)
    if curve.get('x') is not None:
        cloned['x'] = np.asarray(curve['x'], dtype=float).copy()
    if curve.get('y') is not None:
        cloned['y'] = np.asarray(curve['y'], dtype=float).copy()
    return cloned


def clone_fit_payload(payload: dict | None):
    if not isinstance(payload, dict):
        return payload
    cloned = dict(payload)
    for key in ('selected_model_pdf', 'selected_model_cdf', 'kde_reference_pdf'):
        cloned[key] = _clone_curve_payload(payload.get(key))
    for key in ('selected_model', 'gof_metrics', 'fit_quality', 'risk_estimates', 'monte_carlo'):
        if isinstance(payload.get(key), dict):
            cloned[key] = dict(payload[key])
    if isinstance(payload.get('ranking_metrics'), list):
        cloned['ranking_metrics'] = [dict(item) if isinstance(item, dict) else item for item in payload['ranking_metrics']]
    if isinstance(payload.get('model_candidates'), list):
        cloned['model_candidates'] = [dict(item) if isinstance(item, dict) else item for item in payload['model_candidates']]
    if isinstance(payload.get('notes'), list):
        cloned['notes'] = list(payload['notes'])
    return cloned


def _clone_fit_payload_for_spec(payload: dict | None, *, lsl, usl):
    cloned = clone_fit_payload(payload)
    if not isinstance(cloned, dict):
        return cloned

    selected_model = cloned.get('selected_model') or {}
    model_name = selected_model.get('name') or selected_model.get('model')
    params = selected_model.get('params')
    dist = _DISTRIBUTION_BY_NAME.get(model_name)
    if dist is None or not params:
        return cloned

    cloned['risk_estimates'] = _compute_tail_risk(
        dist,
        params,
        lsl,
        usl,
        inferred_support_mode=cloned.get('inferred_support_mode'),
    )
    return cloned


def _build_density_curve(dist, params, x_values: np.ndarray):
    try:
        y_values = dist.pdf(x_values, *params)
    except Exception:
        return None
    if not np.all(np.isfinite(y_values)):
        return None
    return {'x': np.asarray(x_values), 'y': np.asarray(y_values)}


def _build_cdf_curve(dist, params, x_values: np.ndarray):
    try:
        y_values = dist.cdf(x_values, *params)
    except Exception:
        return None
    if not np.all(np.isfinite(y_values)):
        return None
    return {'x': np.asarray(x_values), 'y': np.asarray(np.clip(y_values, 0.0, 1.0))}


def _build_kde_reference_curve(values: np.ndarray, x_values: np.ndarray):
    if values.size < 2:
        return None
    try:
        kde = gaussian_kde(values)
        sampling = resolve_density_curve_sampling(int(values.size), requested_point_count=int(np.asarray(x_values).size))
        min_bandwidth = float(sampling.get('kde_min_bandwidth', 0.0))
        if min_bandwidth > 0:
            kde.set_bandwidth(bw_method=max(float(kde.factor), min_bandwidth))
        y_values = kde(x_values)
    except Exception:
        return None
    if not np.all(np.isfinite(y_values)):
        return None
    return {'x': np.asarray(x_values), 'y': np.asarray(y_values)}


def _ad_statistic(sample: np.ndarray, cdf: Callable[[np.ndarray], np.ndarray]) -> float:
    sorted_values = np.sort(sample)
    n = sorted_values.size
    probs = np.clip(cdf(sorted_values), 1e-12, 1.0 - 1e-12)
    reverse_probs = np.clip(1.0 - probs[::-1], 1e-12, 1.0)
    idx = np.arange(1, n + 1)
    stat = -n - np.sum((2 * idx - 1) * (np.log(probs) + np.log(reverse_probs))) / n
    return float(stat)


def _ad_statistic_batch(samples: np.ndarray, cdf: Callable[[np.ndarray], np.ndarray]) -> np.ndarray:
    sorted_values = np.sort(samples, axis=1)
    n = sorted_values.shape[1]
    probs = np.clip(cdf(sorted_values), 1e-12, 1.0 - 1e-12)
    reverse_probs = np.clip(1.0 - probs[:, ::-1], 1e-12, 1.0)
    idx = np.arange(1, n + 1, dtype=float)
    weights = (2.0 * idx - 1.0)[None, :]
    stats = -n - np.sum(weights * (np.log(probs) + np.log(reverse_probs)), axis=1) / n
    return np.asarray(stats, dtype=float)


def _normalize_gof_sample_policy(policy: str | None) -> str:
    normalized = str(policy or 'auto').strip().lower()
    if normalized not in _GOF_SAMPLE_POLICIES:
        raise ValueError(f"Unsupported GOF sample policy: {policy!r}")
    return normalized


def _normalize_gof_subsample_method(method: str | None) -> str:
    normalized = str(method or 'quantile_stratified').strip().lower()
    if normalized not in _GOF_SUBSAMPLE_METHODS:
        raise ValueError(f"Unsupported GOF subsample method: {method!r}")
    return normalized


def _normalize_gof_max_sample_size(max_sample_size: int | None) -> int:
    if max_sample_size is None:
        return _DEFAULT_GOF_MAX_SAMPLE_SIZE
    try:
        parsed = int(max_sample_size)
    except (TypeError, ValueError):
        return _DEFAULT_GOF_MAX_SAMPLE_SIZE
    return max(3, parsed)


def _quantile_stratified_sample(values: np.ndarray, target_size: int) -> np.ndarray:
    target_size = max(3, min(int(target_size), int(values.size)))
    if target_size >= values.size:
        return values
    sorted_values = np.sort(values)
    indices = np.linspace(0, values.size - 1, target_size, dtype=np.int64)
    return np.ascontiguousarray(sorted_values[indices], dtype=np.float64)


def _resolve_gof_sample(
    values: np.ndarray,
    *,
    policy: str | None,
    max_sample_size: int | None,
    subsample_method: str | None,
) -> tuple[np.ndarray, dict]:
    requested_policy = _normalize_gof_sample_policy(policy)
    resolved_method = _normalize_gof_subsample_method(subsample_method)
    resolved_max_sample_size = _normalize_gof_max_sample_size(max_sample_size)
    full_sample_size = int(values.size)

    use_subsample = requested_policy == 'subsampled' or (
        requested_policy == 'auto' and full_sample_size > resolved_max_sample_size
    )
    if use_subsample:
        effective_values = _quantile_stratified_sample(values, resolved_max_sample_size)
        effective_policy = 'subsampled' if effective_values.size < full_sample_size else 'full'
        sample_method = resolved_method if effective_policy == 'subsampled' else 'full'
    else:
        effective_values = values
        effective_policy = 'full'
        sample_method = 'full'

    metadata = {
        'ad_requested_sample_policy': requested_policy,
        'ad_sample_policy': effective_policy,
        'ad_subsample_method': sample_method,
        'ad_full_sample_size': full_sample_size,
        'ad_effective_sample_size': int(effective_values.size),
        'ad_max_sample_size': resolved_max_sample_size,
    }
    return effective_values, metadata


def _estimate_ad_pvalue_monte_carlo_vectorized(
    *,
    dist,
    params: tuple,
    sample_size: int,
    observed_stat: float,
    iterations: int,
    random_seed: int | None,
):
    try:
        rng = np.random.default_rng(random_seed)
        max_chunk_iterations = max(
            1,
            min(
                int(iterations),
                _MONTE_CARLO_VECTOR_TARGET_FLOATS // max(1, int(sample_size)),
            ),
        )
        exceed_count = 0
        valid_trials = 0
        for start in range(0, int(iterations), max_chunk_iterations):
            chunk_iterations = min(max_chunk_iterations, int(iterations) - start)
            simulated = np.asarray(
                dist.rvs(*params, size=(chunk_iterations, int(sample_size)), random_state=rng),
                dtype=float,
            )
            if simulated.shape != (chunk_iterations, int(sample_size)):
                simulated = np.reshape(simulated, (chunk_iterations, int(sample_size)))
            finite_mask = np.isfinite(simulated).all(axis=1)
            if not bool(finite_mask.any()):
                continue
            sim_stats = _ad_statistic_batch(
                simulated[finite_mask],
                lambda x: dist.cdf(x, *params),
            )
            sim_stats = sim_stats[np.isfinite(sim_stats)]
            valid_trials += int(sim_stats.size)
            exceed_count += int(np.count_nonzero(sim_stats >= float(observed_stat)))
        if valid_trials == 0:
            return None
        return float((exceed_count + 1) / (valid_trials + 1))
    except Exception:
        return _CACHE_MISS


def _estimate_ad_pvalue_monte_carlo(
    *,
    dist,
    distribution_name: str,
    params: tuple,
    sample_size: int,
    observed_stat: float,
    iterations: int,
    random_seed: int | None,
    kernel_mode: str | None = None,
):
    if iterations <= 0:
        return None

    native_result = estimate_ad_pvalue_monte_carlo_native(
        distribution=distribution_name,
        fitted_params=params,
        sample_size=sample_size,
        observed_stat=observed_stat,
        iterations=iterations,
        seed=random_seed,
        mode=kernel_mode,
    )
    if native_result is not None:
        p_value, _valid_trials = native_result
        return p_value

    vectorized_result = _estimate_ad_pvalue_monte_carlo_vectorized(
        dist=dist,
        params=params,
        sample_size=sample_size,
        observed_stat=observed_stat,
        iterations=iterations,
        random_seed=random_seed,
    )
    if vectorized_result is not _CACHE_MISS:
        return vectorized_result

    rng = np.random.default_rng(random_seed)
    exceed_count = 0
    valid_trials = 0
    for _ in range(iterations):
        simulated = np.asarray(dist.rvs(*params, size=sample_size, random_state=rng), dtype=float)
        if simulated.size != sample_size or not np.all(np.isfinite(simulated)):
            continue
        sim_stat = _ad_statistic(simulated, lambda x: dist.cdf(x, *params))
        valid_trials += 1
        if sim_stat >= observed_stat:
            exceed_count += 1
    if valid_trials == 0:
        return None
    return float((exceed_count + 1) / (valid_trials + 1))


def _monte_carlo_pvalue_cache_key(
    *,
    distribution_name: str,
    params: tuple,
    sample_size: int,
    observed_stat: float,
    iterations: int,
    random_seed: int | None,
    kernel_mode: str,
):
    return (
        _MONTE_CARLO_PVALUE_CACHE_NAMESPACE,
        str(distribution_name),
        tuple(float(value) for value in params),
        int(sample_size),
        float(observed_stat),
        int(iterations),
        None if random_seed is None else int(random_seed),
        kernel_mode,
    )


def _estimate_ad_pvalue_monte_carlo_cached(
    *,
    dist,
    distribution_name: str,
    params: tuple,
    sample_size: int,
    observed_stat: float,
    iterations: int,
    random_seed: int | None,
    memoization_cache: MutableMapping | None,
    kernel_mode: str | None = None,
):
    if memoization_cache is None:
        return _estimate_ad_pvalue_monte_carlo(
            dist=dist,
            distribution_name=distribution_name,
            params=params,
            sample_size=sample_size,
            observed_stat=observed_stat,
            iterations=iterations,
            random_seed=random_seed,
            kernel_mode=kernel_mode,
        )

    cache_key = _monte_carlo_pvalue_cache_key(
        distribution_name=distribution_name,
        params=params,
        sample_size=sample_size,
        observed_stat=observed_stat,
        iterations=iterations,
        random_seed=random_seed,
        kernel_mode=resolve_kernel_mode(kernel_mode),
    )
    cached = memoization_cache.get(cache_key, _CACHE_MISS)
    if cached is not _CACHE_MISS:
        return cached

    p_value = _estimate_ad_pvalue_monte_carlo(
        dist=dist,
        distribution_name=distribution_name,
        params=params,
        sample_size=sample_size,
        observed_stat=observed_stat,
        iterations=iterations,
        random_seed=random_seed,
        kernel_mode=kernel_mode,
    )
    memoization_cache[cache_key] = p_value
    return p_value


def _classify_fit_quality(gof_pvalue: float | None, selected_is_acceptable: bool) -> dict:
    if gof_pvalue is None:
        return {'label': 'unreliable', 'score': 0.1}
    if selected_is_acceptable and gof_pvalue >= 0.10:
        return {'label': 'strong', 'score': 1.0}
    if selected_is_acceptable and gof_pvalue >= 0.05:
        return {'label': 'medium', 'score': 0.75}
    if gof_pvalue >= 0.01:
        return {'label': 'weak', 'score': 0.45}
    return {'label': 'unreliable', 'score': 0.1}


def _resolve_fit_kernel_mode(kernel_mode: str | None) -> str:
    resolved = resolve_kernel_mode(kernel_mode)
    if kernel_mode and resolved == KERNEL_MODE_NATIVE and not (
        native_metrics_backend_available() and native_gof_backend_available()
    ):
        raise RuntimeError('Native distribution-fit kernels requested but unavailable')
    return resolved


def _candidate_gof_statistics(candidate, values, params, ad_stat, ks_stat, *, kernel_mode):
    if ad_stat is None:
        try:
            native_stats = compute_ad_ks_statistics_native(
                distribution=candidate.name, fitted_params=params, sample_values=values, mode=kernel_mode,
            )
        except ValueError:
            native_stats = None  # The native kernel can reject parameters that SciPy accepts.
        if native_stats is not None:
            ad_stat, ks_stat = native_stats

    if ad_stat is None:
        ad_stat = _ad_statistic(values, lambda x: candidate.scipy_dist.cdf(x, *params))

    if ks_stat is None:
        ks_stat, ks_pvalue = kstest(values, candidate.scipy_dist.cdf, args=params)
    else:
        ks_pvalue = kstwo.sf(ks_stat, values.size)
    return ad_stat, ks_stat, ks_pvalue


def _fit_candidate(candidate: _CandidateDistribution, values: np.ndarray, *, kernel_mode: str | None = None):
    fit_kwargs = {'floc': 0.0} if candidate.force_loc_zero else {}
    params = tuple(candidate.fit_method(values, **fit_kwargs))
    if candidate.positive_support and params:
        params = list(params)
        params[-2] = 0.0
        params = tuple(params)

    kernel_input = build_kernel_input(
        sample_values=values,
        distribution=candidate.name,
        fitted_params=params,
    )
    kernel_output = compute_candidate_metrics(kernel_input, mode=kernel_mode)

    n = values.size
    nll = None if kernel_output is None else kernel_output.nll
    aic = None if kernel_output is None else kernel_output.aic
    bic = None if kernel_output is None else kernel_output.bic
    ad_stat = None if kernel_output is None else kernel_output.ad_statistic
    ks_stat = None if kernel_output is None else kernel_output.ks_statistic

    if nll is None or aic is None or bic is None:
        logpdf = candidate.scipy_dist.logpdf(values, *params)
        if not np.all(np.isfinite(logpdf)):
            raise ValueError('logpdf returned invalid values')
        nll = float(-np.sum(logpdf))
        k = len(params)
        aic = float(2 * k + 2 * nll)
        bic = float(k * math.log(n) + 2 * nll)

    ad_stat, ks_stat, ks_pvalue = _candidate_gof_statistics(
        candidate, values, params, ad_stat, ks_stat, kernel_mode=kernel_mode,
    )

    return {
        'model': candidate.name,
        'display_name': candidate.display_name,
        'params': tuple(float(v) for v in params),
        'metrics': {'nll': nll, 'aic': aic, 'bic': bic},
        'gof': {
            'ad_statistic': float(ad_stat),
            'ad_pvalue': None,
            'ad_pvalue_method': 'not_estimated',
            'ks_statistic': float(ks_stat),
            'ks_pvalue': float(ks_pvalue),
        },
    }


def _fit_candidates_batch_native(
    grouped_values: dict[str, np.ndarray],
    *,
    support_mode_by_group: dict[str, str],
    kernel_mode: str | None = None,
    fit_batch_mode: str = 'native',
) -> dict[str, dict[str, dict]] | None:
    if resolve_kernel_mode(kernel_mode) == 'python':
        return None
    if not native_metrics_backend_available():
        return None

    fit_metadata: list[tuple[str, _CandidateDistribution, np.ndarray]] = []
    fit_distributions: list[str] = []
    fit_sample_values: list[np.ndarray] = []
    fit_force_loc_zero: list[bool] = []

    for group_name, values in grouped_values.items():
        if values.size < 3:
            continue
        if np.isclose(float(np.min(values)), float(np.max(values))):
            continue
        for candidate in _resolve_active_candidate_pool(values, support_mode_by_group[group_name]):
            if fit_batch_mode != 'legacy' and candidate.name == 'johnsonsu':
                # The per-group reference fitter keeps the Johnson SU ranking within tolerance.
                continue
            fit_metadata.append((group_name, candidate, values))
            fit_distributions.append(candidate.name)
            fit_sample_values.append(values)
            fit_force_loc_zero.append(bool(candidate.force_loc_zero))

    if not fit_metadata:
        return None

    distributions: list[str] = []
    fitted_params_batch: list[tuple[float, ...]] = []
    sample_values_batch: list[np.ndarray] = []
    metadata: list[tuple[str, _CandidateDistribution, tuple[float, ...], np.ndarray]] = []
    if fit_batch_mode == 'legacy':
        for group_name, candidate, values in fit_metadata:
            fit_kwargs = {'floc': 0.0} if candidate.force_loc_zero else {}
            params = tuple(candidate.fit_method(values, **fit_kwargs))
            if candidate.positive_support and params:
                mutable = list(params)
                mutable[-2] = 0.0
                params = tuple(mutable)
            distributions.append(candidate.name)
            fitted_params_batch.append(params)
            sample_values_batch.append(values)
            metadata.append((group_name, candidate, params, values))
    else:
        fitters_by_distribution = {
            candidate.name: candidate.fit_method
            for candidate in (*_BILATERAL_CANDIDATES, *_POSITIVE_CANDIDATES)
        }
        fit_output = compute_candidate_fit_batch(
            build_batch_fit_input(
                sample_values_batch=fit_sample_values,
                distributions=fit_distributions,
                force_loc_zero_batch=fit_force_loc_zero,
            ),
            mode=kernel_mode,
            fitters_by_distribution=fitters_by_distribution,
        )
        if fit_output is None:
            return None

        for idx, (group_name, candidate, values) in enumerate(fit_metadata):
            if fit_output.error_flags[idx] != ERROR_NONE:
                continue
            params = fit_output.fitted_params_batch[idx]
            if params is None:
                continue
            resolved_params = tuple(float(v) for v in params)
            if candidate.positive_support and resolved_params:
                mutable = list(resolved_params)
                mutable[-2] = 0.0
                resolved_params = tuple(mutable)
            distributions.append(candidate.name)
            fitted_params_batch.append(resolved_params)
            sample_values_batch.append(values)
            metadata.append((group_name, candidate, resolved_params, values))

    if not metadata:
        return None

    batch_output = compute_candidate_metrics_batch_native(
        build_batch_kernel_input(
            sample_values_batch=sample_values_batch,
            distributions=distributions,
            fitted_params_batch=fitted_params_batch,
        )
    )
    if batch_output is None:
        return None

    result: dict[str, dict[str, dict]] = {}
    for idx, (group_name, candidate, params, values) in enumerate(metadata):
        n = values.size
        nll = batch_output.nll[idx]
        aic = batch_output.aic[idx]
        bic = batch_output.bic[idx]
        ad_stat = batch_output.ad_statistic[idx]
        ks_stat = batch_output.ks_statistic[idx]

        if nll is None or aic is None or bic is None:
            logpdf = candidate.scipy_dist.logpdf(values, *params)
            if not np.all(np.isfinite(logpdf)):
                raise ValueError('logpdf returned invalid values')
            nll = float(-np.sum(logpdf))
            k = len(params)
            aic = float(2 * k + 2 * nll)
            bic = float(k * math.log(n) + 2 * nll)

        ad_stat, ks_stat, ks_pvalue = _candidate_gof_statistics(
            candidate, values, params, ad_stat, ks_stat, kernel_mode=kernel_mode,
        )

        result.setdefault(group_name, {})[candidate.name] = {
            'model': candidate.name,
            'display_name': candidate.display_name,
            'params': tuple(float(v) for v in params),
            'metrics': {'nll': nll, 'aic': aic, 'bic': bic},
            'gof': {
                'ad_statistic': float(ad_stat),
                'ad_pvalue': None,
                'ad_pvalue_method': 'not_estimated',
                'ks_statistic': float(ks_stat),
                'ks_pvalue': float(ks_pvalue),
            },
        }
    return result


def build_fit_curve_payload(
    measurements,
    *,
    point_count: int = 100,
    mode: str = 'normal_fit',
    distribution_fit_result: dict | None = None,
):
    """Return canonical histogram overlay curve payloads for export/render callers."""
    values = _coerce_measurements_array(measurements)
    if values.size == 0:
        return None

    if distribution_fit_result:
        if mode == 'kde':
            kde_curve = distribution_fit_result.get('kde_reference_pdf')
            if kde_curve is not None:
                return _clone_curve_payload(kde_curve)
        else:
            selected_curve = distribution_fit_result.get('selected_model_pdf')
            if selected_curve is not None:
                return _clone_curve_payload(selected_curve)

    x_values = _resolve_curve_x_values(values, point_count=point_count, coverage_padding=0.0)
    if x_values is None:
        return None

    if mode == 'kde':
        return _build_kde_reference_curve(values, x_values)

    if distribution_fit_result:
        selected_model = distribution_fit_result.get('selected_model') or {}
        model_name = selected_model.get('name') or selected_model.get('model')
        params = selected_model.get('params')
        dist = _DISTRIBUTION_BY_NAME.get(model_name)
        if dist is not None and params:
            return _build_density_curve(dist, params, x_values)

    mu = float(np.mean(values))
    std = float(np.std(values))
    if std <= 0:
        return None
    return _build_density_curve(norm, (mu, std), x_values)


def compute_estimated_tail_metrics(distribution_fit_result, *, lsl=None, usl=None):
    """Return export-friendly tail metrics derived from canonical fit risk estimates."""
    distribution_fit_result = distribution_fit_result or {}
    risk_estimates = distribution_fit_result.get('risk_estimates') or {}
    outside_probability = risk_estimates.get('outside_probability')
    if outside_probability is None:
        selected_model = distribution_fit_result.get('selected_model') or {}
        model_name = selected_model.get('name') or selected_model.get('model')
        params = selected_model.get('params')
        dist = _DISTRIBUTION_BY_NAME.get(model_name)
        inferred_support_mode = distribution_fit_result.get('inferred_support_mode')
        if dist is None or not params:
            return {
                'estimated_nok_pct': None,
                'estimated_nok_ppm': None,
                'estimated_yield_pct': None,
                'estimated_tail_below_lsl': None,
                'estimated_tail_above_usl': None,
            }
        recomputed = _compute_tail_risk(
            dist,
            params,
            lsl,
            usl,
            inferred_support_mode=inferred_support_mode,
        )
        outside_probability = recomputed.get('outside_probability')
        risk_estimates = recomputed
        if outside_probability is None:
            return {
                'estimated_nok_pct': None,
                'estimated_nok_ppm': None,
                'estimated_yield_pct': None,
                'estimated_tail_below_lsl': None,
                'estimated_tail_above_usl': None,
            }
    return {
        'estimated_nok_pct': outside_probability,
        'estimated_nok_ppm': risk_estimates.get('ppm_nok'),
        'estimated_yield_pct': 1.0 - outside_probability,
        'estimated_tail_below_lsl': risk_estimates.get('below_lsl_probability'),
        'estimated_tail_above_usl': risk_estimates.get('above_usl_probability'),
    }


def _compute_tail_risk(dist, params, lsl, usl, *, inferred_support_mode=None) -> dict:
    below_lsl = None if lsl is None else float(np.clip(dist.cdf(lsl, *params), 0.0, 1.0))
    above_usl = None if usl is None else float(np.clip(1.0 - dist.cdf(usl, *params), 0.0, 1.0))

    if inferred_support_mode == 'one_sided_zero_bound_positive' and lsl is not None and np.isclose(lsl, 0.0):
        below_lsl = 0.0
        lsl = None

    if inferred_support_mode == 'one_sided_zero_bound_negative' and usl is not None and np.isclose(usl, 0.0):
        above_usl = 0.0
        usl = None

    if lsl is not None and usl is not None:
        nok_probability = float(np.clip((below_lsl or 0.0) + (above_usl or 0.0), 0.0, 1.0))
        spec_type = 'bilateral'
    elif usl is not None:
        nok_probability = float(np.clip(above_usl or 0.0, 0.0, 1.0))
        spec_type = 'upper_only'
    elif lsl is not None:
        nok_probability = float(np.clip(below_lsl or 0.0, 0.0, 1.0))
        spec_type = 'lower_only'
    else:
        nok_probability = None
        spec_type = 'none'

    if nok_probability is None:
        risk_label = 'unknown'
    elif nok_probability <= 1e-4:
        risk_label = 'low'
    elif nok_probability <= 1e-3:
        risk_label = 'moderate'
    elif nok_probability <= 1e-2:
        risk_label = 'elevated'
    else:
        risk_label = 'high'

    return {
        'spec_type': spec_type,
        'below_lsl_probability': below_lsl,
        'above_usl_probability': above_usl,
        'outside_probability': nok_probability,
        'nok_percent': None if nok_probability is None else nok_probability * 100.0,
        'ppm_nok': None if nok_probability is None else nok_probability * 1_000_000.0,
        'expected_ppm_outside': None if nok_probability is None else nok_probability * 1_000_000.0,
        'yield_percent': None if nok_probability is None else (1.0 - nok_probability) * 100.0,
        'risk_label': risk_label,
    }


def _skipped_monte_carlo(reason: str) -> dict:
    return {'seed': None, 'iterations': 0, 'sample_policy': None, 'status': 'skipped', 'reason': reason}


def _failure_result(
    sample_size: int,
    inferred_support_mode: str,
    warning: str,
    notes: list[str] | None = None,
    *,
    monte_carlo: dict,
):
    result = DistributionFitResult(
        status='failed',
        warning=warning,
        sample_size=sample_size,
        inferred_support_mode=inferred_support_mode,
        selected_model=None,
        selected_model_pdf=None,
        selected_model_cdf=None,
        kde_reference_pdf=None,
        gof_metrics=None,
        ranking_metrics=[],
        fit_quality={'label': 'unreliable', 'score': 0.1},
        risk_estimates={
            'spec_type': 'none',
            'below_lsl_probability': None,
            'above_usl_probability': None,
            'outside_probability': None,
            'nok_percent': None,
            'ppm_nok': None,
            'expected_ppm_outside': None,
            'yield_percent': None,
            'risk_label': 'unknown',
        },
        model_candidates=[],
        notes=notes or [],
        monte_carlo=monte_carlo,
    )
    return result.to_dict()


def fit_measurement_distribution(
    measurements,
    *,
    lsl=None,
    usl=None,
    nom=None,
    point_count: int = 100,
    include_kde_reference: bool = True,
    gof_acceptance_alpha: float = 0.05,
    monte_carlo_gof_samples: int = 0,
    monte_carlo_seed: int | None = None,
    gof_sample_policy: str = 'auto',
    gof_max_sample_size: int = _DEFAULT_GOF_MAX_SAMPLE_SIZE,
    gof_subsample_method: str = 'quantile_stratified',
    candidate_kernel_mode: str | None = None,
    memoization_cache: MutableMapping | None = None,
    measurement_signature: tuple[int, str] | None = None,
    precomputed_candidates_by_model: dict[str, dict] | None = None,
):
    """Fit distributions, score GOF, classify quality, and estimate tail risk.

    Returns a dictionary payload for compatibility with existing render/export paths.
    Its JSON-safe ``monte_carlo`` field describes the AD bootstrap. Status ``ran``
    means estimation was attempted for at least one candidate, even if it yielded
    no p-value. It records the integer seed, configured iterations per candidate,
    and effective sample policy (``full`` or ``subsampled``). A fresh fit with
    Monte Carlo enabled and no supplied seed generates one replayable seed.
    A cache hit carries the original provenance. Status ``skipped`` has a reason
    code, zero iterations, and null seed and sample policy.
    """

    kernel_mode = _resolve_fit_kernel_mode(candidate_kernel_mode)
    values = _coerce_measurements_array(measurements)
    sample_size = int(values.size)
    lsl_value = _safe_float(lsl)
    usl_value = _safe_float(usl)
    spec_support_mode = _infer_support_mode_from_spec(nom=nom, lsl=lsl_value, usl=usl_value)
    inferred_mode = spec_support_mode or 'unknown'
    if sample_size >= 1 and spec_support_mode is None:
        inferred_mode = _infer_support_mode(values)
    resolved_gof_sample_policy = _normalize_gof_sample_policy(gof_sample_policy)
    resolved_gof_max_sample_size = _normalize_gof_max_sample_size(gof_max_sample_size)
    resolved_gof_subsample_method = _normalize_gof_subsample_method(gof_subsample_method)

    cache_key = None
    if memoization_cache is not None and sample_size > 0:
        fit_signature = measurement_signature if measurement_signature is not None else _measurement_fingerprint(values)
        cache_key = _fit_cache_key(
            fit_signature=fit_signature,
            support_mode=inferred_mode,
            point_count=point_count,
            include_kde_reference=include_kde_reference,
            gof_acceptance_alpha=gof_acceptance_alpha,
            monte_carlo_gof_samples=monte_carlo_gof_samples,
            monte_carlo_seed=monte_carlo_seed,
            gof_sample_policy=resolved_gof_sample_policy,
            gof_max_sample_size=resolved_gof_max_sample_size,
            gof_subsample_method=resolved_gof_subsample_method,
            kernel_mode=kernel_mode,
        )
        cached = memoization_cache.get(cache_key)
        if cached is not None:
            return _clone_fit_payload_for_spec(cached, lsl=lsl_value, usl=usl_value)

    if sample_size < 3:
        return _failure_result(
            sample_size,
            inferred_mode,
            warning='Distribution fit unavailable: at least 3 valid measurements are required.',
            monte_carlo=_skipped_monte_carlo('insufficient_measurements'),
        )

    x_min = float(np.min(values))
    x_max = float(np.max(values))
    if np.isclose(x_min, x_max):
        return _failure_result(
            sample_size,
            inferred_mode,
            warning='Distribution fit unavailable: measurements are effectively constant.',
            monte_carlo=_skipped_monte_carlo('constant_measurements'),
        )

    x_values = _resolve_curve_x_values(values, point_count=point_count)
    gof_values, gof_sample_metadata = _resolve_gof_sample(
        values,
        policy=resolved_gof_sample_policy if monte_carlo_gof_samples > 0 else 'full',
        max_sample_size=resolved_gof_max_sample_size,
        subsample_method=resolved_gof_subsample_method,
    )
    if monte_carlo_gof_samples <= 0:
        gof_sample_metadata['ad_requested_sample_policy'] = resolved_gof_sample_policy

    monte_carlo = _skipped_monte_carlo('disabled' if monte_carlo_gof_samples <= 0 else 'no_fitted_candidates')
    notes: list[str] = []
    candidates = []
    active_candidate_pool = _resolve_active_candidate_pool(values, inferred_mode)
    for candidate in active_candidate_pool:
        try:
            fitted = None if precomputed_candidates_by_model is None else precomputed_candidates_by_model.get(candidate.name)
            if fitted is None:
                fitted = _fit_candidate(candidate, values, kernel_mode=kernel_mode)
            else:
                fitted = dict(fitted)
                fitted['metrics'] = dict(fitted.get('metrics') or {})
                fitted['gof'] = dict(fitted.get('gof') or {})
            fitted['gof'].update(gof_sample_metadata)
            if monte_carlo_gof_samples > 0:
                observed_stat = fitted['gof']['ad_statistic']
                if gof_sample_metadata['ad_sample_policy'] == 'subsampled':
                    observed_stat = _ad_statistic(
                        gof_values,
                        lambda x: candidate.scipy_dist.cdf(x, *fitted['params']),
                    )
                    fitted['gof']['ad_full_sample_statistic'] = fitted['gof']['ad_statistic']
                    fitted['gof']['ad_effective_sample_statistic'] = float(observed_stat)
                else:
                    fitted['gof']['ad_full_sample_statistic'] = fitted['gof']['ad_statistic']
                    fitted['gof']['ad_effective_sample_statistic'] = fitted['gof']['ad_statistic']
                if monte_carlo['seed'] is None:
                    monte_carlo = {
                        'seed': randbits(64) if monte_carlo_seed is None else int(monte_carlo_seed),
                        'iterations': int(monte_carlo_gof_samples),
                        'sample_policy': gof_sample_metadata['ad_sample_policy'],
                        'status': 'ran',
                        'reason': None,
                    }
                fitted['gof']['ad_pvalue'] = _estimate_ad_pvalue_monte_carlo_cached(
                    dist=candidate.scipy_dist,
                    distribution_name=candidate.name,
                    params=fitted['params'],
                    sample_size=gof_sample_metadata['ad_effective_sample_size'],
                    observed_stat=observed_stat,
                    iterations=monte_carlo['iterations'],
                    random_seed=monte_carlo['seed'],
                    memoization_cache=memoization_cache,
                    kernel_mode=kernel_mode,
                )
                fitted['gof']['ad_pvalue_method'] = (
                    'ad_parametric_bootstrap_subsampled'
                    if gof_sample_metadata['ad_sample_policy'] == 'subsampled'
                    else 'ad_parametric_bootstrap'
                )
                if gof_sample_metadata['ad_sample_policy'] == 'subsampled':
                    notes.append(
                        'AD p-value estimated with quantile-stratified GOF subsample '
                        f"(n={gof_sample_metadata['ad_effective_sample_size']} of "
                        f"{gof_sample_metadata['ad_full_sample_size']})."
                    )
            else:
                fitted['gof']['ad_pvalue'] = fitted['gof']['ks_pvalue']
                fitted['gof']['ad_pvalue_method'] = 'ks_proxy'
                fitted['gof']['ad_full_sample_statistic'] = fitted['gof']['ad_statistic']
                fitted['gof']['ad_effective_sample_statistic'] = fitted['gof']['ad_statistic']
                notes.append('AD p-value estimated via KS proxy; set monte_carlo_gof_samples>0 for bootstrap.')
            candidates.append(fitted)
        except Exception as exc:
            notes.append(f"Skipped {candidate.name}: {exc}")

    if not candidates:
        return _failure_result(
            sample_size,
            inferred_mode,
            warning='Distribution fit failed for all candidate models.',
            notes=notes,
            monte_carlo=monte_carlo,
        )

    for candidate in candidates:
        gof_pvalue = candidate['gof']['ad_pvalue']
        candidate['gof']['is_acceptable'] = bool(
            gof_pvalue is not None and gof_pvalue >= gof_acceptance_alpha
        )

    acceptable = [c for c in candidates if c['gof']['is_acceptable']]
    if acceptable:
        best = min(acceptable, key=lambda c: c['metrics']['bic'])
        selection_mode = 'best_bic_among_acceptable_gof'
    else:
        best = min(candidates, key=lambda c: c['metrics']['bic'])
        selection_mode = 'best_bic_overall_downgraded_quality'
        notes.append('No model met GOF threshold; selected best BIC overall with downgraded quality.')

    ranked = sorted(candidates, key=lambda c: c['metrics']['bic'])

    selected_dist = next(
        c.scipy_dist for c in active_candidate_pool if c.name == best['model']
    )
    selected_pdf = _build_density_curve(selected_dist, best['params'], x_values)
    selected_cdf = _build_cdf_curve(selected_dist, best['params'], x_values)

    fit_quality = _classify_fit_quality(best['gof']['ad_pvalue'], best['gof']['is_acceptable'])

    result = DistributionFitResult(
        status='ok',
        warning=None,
        sample_size=sample_size,
        inferred_support_mode=inferred_mode,
        selected_model={
            'name': best['model'],
            'display_name': best['display_name'],
            'params': best['params'],
            'selection_mode': selection_mode,
        },
        selected_model_pdf=selected_pdf,
        selected_model_cdf=selected_cdf,
        kde_reference_pdf=_build_kde_reference_curve(values, x_values) if include_kde_reference else None,
        gof_metrics=best['gof'],
        ranking_metrics=[
            {
                'rank': idx + 1,
                'model': c['model'],
                'display_name': c['display_name'],
                'nll': c['metrics']['nll'],
                'aic': c['metrics']['aic'],
                'bic': c['metrics']['bic'],
                'ad_statistic': c['gof']['ad_statistic'],
                'ad_pvalue': c['gof']['ad_pvalue'],
                'ad_pvalue_method': c['gof']['ad_pvalue_method'],
                'ad_sample_policy': c['gof'].get('ad_sample_policy'),
                'ad_effective_sample_size': c['gof'].get('ad_effective_sample_size'),
                'ad_full_sample_size': c['gof'].get('ad_full_sample_size'),
                'ad_subsample_method': c['gof'].get('ad_subsample_method'),
                'ad_effective_sample_statistic': c['gof'].get('ad_effective_sample_statistic'),
                'ks_statistic': c['gof']['ks_statistic'],
                'ks_pvalue': c['gof']['ks_pvalue'],
                'is_acceptable_gof': c['gof']['is_acceptable'],
            }
            for idx, c in enumerate(ranked)
        ],
        fit_quality=fit_quality,
        risk_estimates=_compute_tail_risk(
            selected_dist,
            best['params'],
            lsl_value,
            usl_value,
            inferred_support_mode=inferred_mode,
        ),
        model_candidates=ranked,
        notes=sorted(set(notes)),
        monte_carlo=monte_carlo,
    )
    payload = result.to_dict()
    if memoization_cache is not None and cache_key is not None:
        memoization_cache[cache_key] = clone_fit_payload(payload)
    return payload


def fit_measurement_distribution_batch(
    grouped_measurements: dict[str, np.ndarray],
    *,
    lsl_by_group: dict[str, float | None] | None = None,
    usl_by_group: dict[str, float | None] | None = None,
    point_count: int = 100,
    include_kde_reference: bool = True,
    gof_acceptance_alpha: float = 0.05,
    monte_carlo_gof_samples: int = 0,
    monte_carlo_seed: int | None = None,
    gof_sample_policy: str = 'auto',
    gof_max_sample_size: int = _DEFAULT_GOF_MAX_SAMPLE_SIZE,
    gof_subsample_method: str = 'quantile_stratified',
    candidate_kernel_mode: str | None = None,
    candidate_fit_batch_mode: str = 'native',
    memoization_cache: MutableMapping | None = None,
    fingerprints_by_group: dict[str, tuple[int, str]] | None = None,
) -> dict[str, dict]:
    """Batch distribution-fit API for pre-cleaned, contiguous ndarray inputs."""

    kernel_mode = _resolve_fit_kernel_mode(candidate_kernel_mode)
    lsl_by_group = lsl_by_group or {}
    usl_by_group = usl_by_group or {}
    result: dict[str, dict] = {}

    normalized_values = {group_name: _as_float64_1d_contiguous(values) for group_name, values in grouped_measurements.items()}
    support_mode_by_group = {
        group_name: ('unknown' if values.size < 1 else _infer_support_mode(values))
        for group_name, values in normalized_values.items()
    }
    precomputed_by_group = _fit_candidates_batch_native(
        normalized_values,
        support_mode_by_group=support_mode_by_group,
        kernel_mode=kernel_mode,
        fit_batch_mode=candidate_fit_batch_mode,
    ) or {}

    for group_name, group_values in normalized_values.items():
        result[group_name] = fit_measurement_distribution(
            group_values,
            lsl=lsl_by_group.get(group_name),
            usl=usl_by_group.get(group_name),
            point_count=point_count,
            include_kde_reference=include_kde_reference,
            gof_acceptance_alpha=gof_acceptance_alpha,
            monte_carlo_gof_samples=monte_carlo_gof_samples,
            monte_carlo_seed=monte_carlo_seed,
            gof_sample_policy=gof_sample_policy,
            gof_max_sample_size=gof_max_sample_size,
            gof_subsample_method=gof_subsample_method,
            candidate_kernel_mode=candidate_kernel_mode,
            memoization_cache=memoization_cache,
            measurement_signature=None if fingerprints_by_group is None else fingerprints_by_group.get(group_name),
            precomputed_candidates_by_model=precomputed_by_group.get(group_name),
        )
    return result
