use numpy::{PyArray1, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use super::cliffs_delta;

// Match NumPy's draw order without allocating all resamples. A single replicate
// can exceed this budget if the original sample itself exceeds it.
const CHUNK_INDICES: usize = 32_768;

fn resampled_rows(
    rng: &Bound<'_, PyAny>,
    group: &[f64],
    iterations: usize,
    mut consume: impl FnMut(usize, &[f64], f64),
) -> PyResult<()> {
    let width = group.len();
    let chunk_size = (CHUNK_INDICES / width).max(1);
    let group = PyArray1::from_slice_bound(rng.py(), group);
    for start in (0..iterations).step_by(chunk_size) {
        let count = chunk_size.min(iterations - start);
        let indices = rng.call_method1("integers", (0, width, (count, width)))?;
        let sampled = group.get_item(indices)?;
        // Use the reference reduction for row means. A sequential Rust sum
        // can lose the differences between groups with a large common offset.
        let means: PyReadonlyArray1<'_, f64> = sampled.call_method1("mean", (1,))?.extract()?;
        let sampled: PyReadonlyArray2<'_, f64> = sampled.extract()?;
        for (offset, (sample, &mean)) in sampled
            .as_slice()?
            .chunks_exact(width)
            .zip(means.as_slice()?)
            .enumerate()
        {
            consume(start + offset, sample, mean);
        }
    }
    Ok(())
}

fn sum_squared_deviations(sample: &[f64], mean: f64) -> f64 {
    sample.iter().map(|&value| (value - mean).powi(2)).sum()
}

fn cohen_estimates(
    rng: &Bound<'_, PyAny>,
    left: &[f64],
    right: &[f64],
    iterations: usize,
) -> PyResult<Vec<f64>> {
    let mut left_moments = Vec::with_capacity(iterations);
    let left_df = (left.len() - 1) as f64;
    let right_df = (right.len() - 1) as f64;
    // Keep the sample-variance division before pooling because it rounds
    // subnormal values before multiplication by the degrees of freedom.
    resampled_rows(rng, left, iterations, |_, sample, mean| {
        left_moments.push((mean, sum_squared_deviations(sample, mean) / left_df));
    })?;

    let mut estimates = Vec::with_capacity(iterations);
    resampled_rows(rng, right, iterations, |idx, sample, right_mean| {
        let (left_mean, left_variance) = left_moments[idx];
        let right_variance = sum_squared_deviations(sample, right_mean) / right_df;
        let pooled = (left_df * left_variance + right_df * right_variance) / (left_df + right_df);
        if pooled.is_finite() && pooled > 0.0 {
            estimates.push((left_mean - right_mean) / pooled.sqrt());
        }
    })?;
    Ok(estimates)
}

#[derive(Clone, Default)]
struct OmnibusMoments {
    grand_mean: f64,
    between: f64,
    within: f64,
}

fn omnibus_estimates(
    rng_factory: &Bound<'_, PyAny>,
    groups: &[&[f64]],
    iterations: usize,
    use_omega: bool,
    seed: u64,
) -> PyResult<Vec<f64>> {
    let rng = rng_factory.call1((seed,))?;
    let mut moments = vec![OmnibusMoments::default(); iterations];
    let mut single_replicate_means = (iterations == 1).then(|| Vec::with_capacity(groups.len()));
    let mut total_count = 0.0;
    for group in groups {
        let group_count = group.len() as f64;
        resampled_rows(&rng, group, iterations, |idx, sample, mean| {
            let combined = &mut moments[idx];
            let weighted_mean = group_count * mean;
            if let Some(means) = &mut single_replicate_means {
                means.push(weighted_mean);
            } else {
                combined.grand_mean += weighted_mean;
            }
            combined.within += sum_squared_deviations(sample, mean);
        })?;
        total_count += group_count;
    }
    if let Some(means) = single_replicate_means {
        // With one replicate NumPy sums the group means along a contiguous axis.
        let means = PyArray1::from_vec_bound(rng.py(), means);
        moments[0].grand_mean = means.call_method0("sum")?.extract()?;
    }
    for moment in &mut moments {
        moment.grand_mean /= total_count;
    }

    // Reproduce the same draws to center group means on the rounded grand
    // mean. This preserves the reference's squaring and scaling order while
    // keeping only one chunk and a fixed amount of state per replicate.
    let rng = rng_factory.call1((seed,))?;
    let mut single_replicate_between = (iterations == 1).then(|| Vec::with_capacity(groups.len()));
    for group in groups {
        let group_count = group.len() as f64;
        resampled_rows(&rng, group, iterations, |idx, _, mean| {
            let combined = &mut moments[idx];
            let between = group_count * (mean - combined.grand_mean).powi(2);
            if let Some(terms) = &mut single_replicate_between {
                terms.push(between);
            } else {
                combined.between += between;
            }
        })?;
    }
    if let Some(terms) = single_replicate_between {
        let terms = PyArray1::from_vec_bound(rng.py(), terms);
        moments[0].between = terms.call_method0("sum")?.extract()?;
    }

    let group_count = groups.len() as f64;
    Ok(moments
        .into_iter()
        .filter_map(|moment| {
            let total = moment.between + moment.within;
            if !total.is_finite() || total <= 0.0 {
                return None;
            }
            if !use_omega {
                return Some(moment.between / total);
            }
            let ms_within = moment.within / (total_count - group_count);
            let denominator = total + ms_within;
            if !denominator.is_finite() || denominator <= 0.0 {
                return None;
            }
            Some(((moment.between - (group_count - 1.0) * ms_within) / denominator).max(0.0))
        })
        .collect())
}

fn cliff_estimates(
    rng: &Bound<'_, PyAny>,
    left: &[f64],
    right: &[f64],
    iterations: usize,
) -> PyResult<Vec<f64>> {
    let width = left.len() + right.len();
    let chunk_size = (CHUNK_INDICES / width).max(1);
    let mut bounds = vec![left.len() as i64; width];
    bounds[left.len()..].fill(right.len() as i64);
    let bounds = PyArray1::from_vec_bound(rng.py(), bounds);
    let mut left_sample = vec![0.0; left.len()];
    let mut right_sample = vec![0.0; right.len()];
    let mut estimates = Vec::with_capacity(iterations);

    for start in (0..iterations).step_by(chunk_size) {
        let count = chunk_size.min(iterations - start);
        // Each row consumes the left group then the right group, as in Python's
        // scalar loop. Broadcasting bounds preserves this order in one call.
        let indices: PyReadonlyArray2<'_, i64> = rng
            .call_method1("integers", (0, &bounds, (count, width)))?
            .extract()?;
        for sample in indices.as_slice()?.chunks_exact(width) {
            let (left_indices, right_indices) = sample.split_at(left.len());
            for (value, &idx) in left_sample.iter_mut().zip(left_indices) {
                *value = left[idx as usize];
            }
            for (value, &idx) in right_sample.iter_mut().zip(right_indices) {
                *value = right[idx as usize];
            }
            if left_sample
                .iter()
                .chain(&right_sample)
                .any(|value| value.is_nan())
            {
                continue;
            }
            if let Some(estimate) = cliffs_delta(&left_sample, &right_sample) {
                estimates.push(estimate);
            }
        }
    }
    Ok(estimates)
}

pub(super) fn validate_level(level: f64) -> PyResult<()> {
    if !(0.0 < level && level < 1.0) {
        return Err(PyValueError::new_err("level must be between 0 and 1"));
    }
    Ok(())
}

pub(super) fn percentile_interval(
    rng_factory: &Bound<'_, PyAny>,
    effect_kernel: &str,
    groups: &[&[f64]],
    level: f64,
    iterations: usize,
    seed: u64,
) -> PyResult<Option<(f64, f64)>> {
    let mut estimates = match (effect_kernel, groups) {
        ("cohen_d", [left, right]) if left.len() >= 2 && right.len() >= 2 => {
            cohen_estimates(&rng_factory.call1((seed,))?, left, right, iterations)?
        }
        ("cliffs_delta", [left, right]) => {
            cliff_estimates(&rng_factory.call1((seed,))?, left, right, iterations)?
        }
        ("eta_squared" | "omega_squared", groups)
            if groups.len() >= 2 && groups.iter().all(|group| group.len() >= 2) =>
        {
            omnibus_estimates(
                rng_factory,
                groups,
                iterations,
                effect_kernel == "omega_squared",
                seed,
            )?
        }
        _ => return Ok(None),
    };
    estimates.retain(|estimate| estimate.is_finite());
    if estimates.is_empty() {
        return Ok(None);
    }
    estimates.sort_by(f64::total_cmp);
    let tail = (1.0 - level) / 2.0;
    Ok(Some((
        percentile_linear(&estimates, tail * 100.0),
        percentile_linear(&estimates, (1.0 - tail) * 100.0),
    )))
}

fn percentile_linear(sorted: &[f64], q: f64) -> f64 {
    let rank = (q / 100.0) * (sorted.len() - 1) as f64;
    let low = rank.floor() as usize;
    let high = rank.ceil() as usize;
    if low == high {
        return sorted[low];
    }
    let weight = rank - low as f64;
    sorted[low] * (1.0 - weight) + sorted[high] * weight
}
