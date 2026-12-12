# Distribution-fit native kernels

This crate builds the Python extension module `_metroliza_distribution_fit_native`.

## Exported Python symbols

The extension exports:

- `_metroliza_distribution_fit_native.compute_ad_ks_statistics(distribution, fitted_params, sample_values)`
- `_metroliza_distribution_fit_native.estimate_ad_pvalue_monte_carlo(distribution, fitted_params, sample_size, observed_stat, iterations, seed=None)`
- `_metroliza_distribution_fit_native.compute_candidate_metrics(distribution, fitted_params, sample_values)`
- `_metroliza_distribution_fit_native.compute_candidate_metrics_batch(distributions, fitted_params_batch, sample_values_batch)`
- `_metroliza_distribution_fit_native.compute_candidate_fit_params_batch(distributions, sample_values_batch, force_loc_zero_batch)`

Application-level wrappers live in:

- `src/metroliza/native_bridges/distribution_fit_native.py`
- `compute_ad_ks_statistics_native(...)`
- `estimate_ad_pvalue_monte_carlo_native(...)`
- `native_monte_carlo_backend_available()`
- `native_ad_ks_backend_available()`
- `native_backend_available()`

- `src/metroliza/native_bridges/distribution_fit_candidate_native.py`
- `compute_candidate_metrics(...)`
- `compute_candidate_metrics_batch_native(...)`
- `compute_candidate_fit_batch(...)`
- `native_metrics_backend_available()`
- `native_fit_backend_available()`

## Backend env toggles

Experimental candidate, AD/KS and Monte Carlo kernels are controlled by `METROLIZA_DISTRIBUTION_FIT_KERNEL`:

- `auto` (default) and `python` use Python implementations.
- `native` opts into native kernels. Unavailable candidate symbols return flagged
  kernel output where supported. The analysis service can fill missing metrics in Python.

Native fit batch coverage currently includes:

- `norm`
- `skewnorm`
- `halfnorm`
- `foldnorm`
- `gamma`
- `weibull_min`
- `lognorm`
- `johnsonsu`

## Fallback semantics

- Absence of the extension is non-fatal and expected to trigger Python fallback.

## Build commands

```bash
# Install extension into the current interpreter (dev/editable workflow)
python -m maturin develop --locked --manifest-path src/metroliza/native/distribution_fit_ad/Cargo.toml

# Build wheel artifact(s)
python -m maturin build --locked --manifest-path src/metroliza/native/distribution_fit_ad/Cargo.toml --release
```

On Python `3.14`, local builds currently use:

```bash
PYO3_USE_ABI3_FORWARD_COMPATIBILITY=1 python -m maturin build --locked --manifest-path src/metroliza/native/distribution_fit_ad/Cargo.toml --release
```

For cross-crate packaging and CI parity expectations, see `docs/native_build_distribution.md`.
