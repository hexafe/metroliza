use numpy::PyReadonlyArray1;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use statrs::distribution::{ContinuousCDF, Normal, StudentsT};

mod bootstrap;

#[cfg(test)]
mod pairwise_kernel_benchmark;

fn cohen_d(sample_a: &[f64], sample_b: &[f64]) -> Option<f64> {
    if sample_a.len() < 2 || sample_b.len() < 2 {
        return None;
    }
    let n_a = sample_a.len() as f64;
    let n_b = sample_b.len() as f64;
    let mean_a = sample_a.iter().sum::<f64>() / n_a;
    let mean_b = sample_b.iter().sum::<f64>() / n_b;

    let var_a = sample_a.iter().map(|v| (v - mean_a).powi(2)).sum::<f64>() / (n_a - 1.0);
    let var_b = sample_b.iter().map(|v| (v - mean_b).powi(2)).sum::<f64>() / (n_b - 1.0);

    let pooled_den = n_a + n_b - 2.0;
    if pooled_den <= 0.0 {
        return None;
    }
    let pooled = ((n_a - 1.0) * var_a + (n_b - 1.0) * var_b) / pooled_den;
    if !(pooled > 0.0) {
        return None;
    }
    Some((mean_a - mean_b) / pooled.sqrt())
}

fn cliffs_delta(sample_a: &[f64], sample_b: &[f64]) -> Option<f64> {
    if sample_a.len() < 2 || sample_b.len() < 2 {
        return None;
    }
    let n_a = sample_a.len() as f64;
    let n_b = sample_b.len() as f64;

    let mut pooled: Vec<(f64, bool)> = Vec::with_capacity(sample_a.len() + sample_b.len());
    pooled.extend(sample_a.iter().copied().map(|v| (v, true)));
    pooled.extend(sample_b.iter().copied().map(|v| (v, false)));
    pooled.sort_by(|left, right| {
        left.0
            .partial_cmp(&right.0)
            .unwrap_or(std::cmp::Ordering::Equal)
    });

    let mut idx = 0usize;
    let mut rank_sum_a = 0.0f64;
    while idx < pooled.len() {
        let start = idx;
        let value = pooled[idx].0;
        while idx < pooled.len() && pooled[idx].0 == value {
            idx += 1;
        }
        let end = idx;
        let avg_rank = (start as f64 + 1.0 + end as f64) / 2.0;
        let count_a = pooled[start..end].iter().filter(|(_, is_a)| *is_a).count() as f64;
        rank_sum_a += avg_rank * count_a;
    }

    let u_statistic = rank_sum_a - (n_a * (n_a + 1.0) / 2.0);
    Some((2.0 * u_statistic) / (n_a * n_b) - 1.0)
}

fn normalize_correction_method(method: &str) -> String {
    match method.trim().to_lowercase().replace('-', "_").as_str() {
        "holm_bonferroni" => "holm".to_string(),
        "benjamini_hochberg" => "bh".to_string(),
        "fdr_bh" => "bh".to_string(),
        value => value.to_string(),
    }
}

fn adjust_pvalues(p_values: &[Option<f64>], method: &str) -> PyResult<Vec<Option<f64>>> {
    let mut indexed: Vec<(usize, f64)> = p_values
        .iter()
        .enumerate()
        .filter_map(|(idx, p)| {
            p.and_then(|value| {
                if value.is_finite() {
                    Some((idx, value))
                } else {
                    None
                }
            })
        })
        .collect();
    let mut adjusted = vec![None; p_values.len()];
    if indexed.is_empty() {
        return Ok(adjusted);
    }
    indexed.sort_by(|left, right| {
        left.1
            .partial_cmp(&right.1)
            .unwrap_or(std::cmp::Ordering::Equal)
    });

    let m = indexed.len() as f64;
    match normalize_correction_method(method).as_str() {
        "holm" => {
            let mut running_max = 0.0f64;
            for (rank, (original_idx, p_value)) in indexed.iter().enumerate() {
                let factor = m - rank as f64;
                let corrected = (p_value * factor).min(1.0);
                running_max = running_max.max(corrected);
                adjusted[*original_idx] = Some(running_max);
            }
        }
        "bh" => {
            let mut running_min = 1.0f64;
            for (reverse_rank, (original_idx, p_value)) in indexed.iter().rev().enumerate() {
                let rank = indexed.len() - reverse_rank;
                let corrected = (p_value * m / rank as f64).min(1.0);
                running_min = running_min.min(corrected);
                adjusted[*original_idx] = Some(running_min);
            }
        }
        _ => return Err(PyValueError::new_err("Unsupported correction method")),
    }
    Ok(adjusted)
}

fn t_test_pvalue(sample_a: &[f64], sample_b: &[f64], equal_var: bool) -> Option<f64> {
    if sample_a.len() < 2 || sample_b.len() < 2 {
        return None;
    }
    let n_a = sample_a.len() as f64;
    let n_b = sample_b.len() as f64;
    let mean_a = sample_a.iter().sum::<f64>() / n_a;
    let mean_b = sample_b.iter().sum::<f64>() / n_b;
    let var_a = sample_a.iter().map(|v| (v - mean_a).powi(2)).sum::<f64>() / (n_a - 1.0);
    let var_b = sample_b.iter().map(|v| (v - mean_b).powi(2)).sum::<f64>() / (n_b - 1.0);

    let (t_stat, df) = if equal_var {
        let pooled_den = n_a + n_b - 2.0;
        if pooled_den <= 0.0 {
            return None;
        }
        let pooled = ((n_a - 1.0) * var_a + (n_b - 1.0) * var_b) / pooled_den;
        if !(pooled > 0.0) {
            return None;
        }
        let se = (pooled * (1.0 / n_a + 1.0 / n_b)).sqrt();
        if !(se > 0.0) {
            return None;
        }
        ((mean_a - mean_b) / se, pooled_den)
    } else {
        let term_a = var_a / n_a;
        let term_b = var_b / n_b;
        let se = (term_a + term_b).sqrt();
        if !(se > 0.0) {
            return None;
        }
        let numerator = (term_a + term_b).powi(2);
        let denominator = (term_a.powi(2) / (n_a - 1.0)) + (term_b.powi(2) / (n_b - 1.0));
        if !(denominator > 0.0) {
            return None;
        }
        ((mean_a - mean_b) / se, numerator / denominator)
    };

    let dist = StudentsT::new(0.0, 1.0, df).ok()?;
    Some(2.0 * (1.0 - dist.cdf(t_stat.abs())))
}

fn mann_whitney_summary(sample_a: &[f64], sample_b: &[f64]) -> Option<(f64, f64, bool)> {
    let n1 = sample_a.len() as f64;

    let mut pooled: Vec<(f64, bool)> = Vec::with_capacity(sample_a.len() + sample_b.len());
    pooled.extend(sample_a.iter().copied().map(|v| (v, true)));
    pooled.extend(sample_b.iter().copied().map(|v| (v, false)));
    pooled.sort_by(|left, right| {
        left.0
            .partial_cmp(&right.0)
            .unwrap_or(std::cmp::Ordering::Equal)
    });

    let mut idx = 0usize;
    let mut rank_sum_a = 0.0f64;
    let mut tie_correction_numer = 0.0f64;
    let mut has_ties = false;
    while idx < pooled.len() {
        let start = idx;
        let value = pooled[idx].0;
        while idx < pooled.len() && pooled[idx].0 == value {
            idx += 1;
        }
        let end = idx;
        let tie_count = (end - start) as f64;
        has_ties |= tie_count > 1.0;
        tie_correction_numer += tie_count.powi(3) - tie_count;
        let avg_rank = (start as f64 + 1.0 + end as f64) / 2.0;
        let count_a = pooled[start..end].iter().filter(|(_, is_a)| *is_a).count() as f64;
        rank_sum_a += avg_rank * count_a;
    }

    let u1 = rank_sum_a - (n1 * (n1 + 1.0) / 2.0);
    Some((u1, tie_correction_numer, has_ties))
}

fn mann_whitney_asymptotic_pvalue(
    u1: f64,
    n1: usize,
    n2: usize,
    tie_correction_numer: f64,
) -> Option<f64> {
    let n1 = n1 as f64;
    let n2 = n2 as f64;
    let u = u1.max((n1 * n2) - u1);
    let mu = n1 * n2 / 2.0;
    let n = n1 + n2;
    if n <= 1.0 {
        return None;
    }
    let tie_term = tie_correction_numer / (n * (n - 1.0));
    let sigma_sq = n1 * n2 / 12.0 * ((n + 1.0) - tie_term);
    if !(sigma_sq > 0.0) {
        return None;
    }
    let sigma = sigma_sq.sqrt();
    let z = (u - mu - 0.5) / sigma;
    let normal = Normal::new(0.0, 1.0).ok()?;
    Some((2.0 * (1.0 - normal.cdf(z.abs()))).min(1.0))
}

fn mann_whitney_exact_distribution(n_small: usize, n_large: usize) -> Vec<f64> {
    let max_u = n_small * n_large;
    let mut previous = vec![vec![0.0f64; max_u + 1]; n_small + 1];
    for row in &mut previous {
        row[0] = 1.0;
    }

    for j in 1..=n_large {
        let mut current = vec![vec![0.0f64; max_u + 1]; n_small + 1];
        current[0][0] = 1.0;
        for i in 1..=n_small {
            let max_u_ij = i * j;
            for u in 0..=max_u_ij {
                let mut count = previous[i][u];
                if u >= j {
                    count += current[i - 1][u - j];
                }
                current[i][u] = count;
            }
        }
        previous = current;
    }

    previous.pop().unwrap_or_default()
}

fn mann_whitney_exact_pvalue(u1: f64, n1: usize, n2: usize) -> Option<f64> {
    let rounded_u1 = u1.round();
    if (u1 - rounded_u1).abs() > 1e-9 {
        return None;
    }

    let observed_u1 = rounded_u1 as usize;
    let max_u = n1.checked_mul(n2)?;
    if observed_u1 > max_u {
        return None;
    }
    let observed_u = observed_u1.max(max_u - observed_u1);
    let (n_small, n_large) = if n1 <= n2 { (n1, n2) } else { (n2, n1) };
    let distribution = mann_whitney_exact_distribution(n_small, n_large);
    let total: f64 = distribution.iter().sum();
    if !(total > 0.0) {
        return None;
    }
    let tail: f64 = distribution.iter().skip(observed_u).sum();
    Some((2.0 * tail / total).min(1.0))
}

fn mann_whitney_pvalue(sample_a: &[f64], sample_b: &[f64]) -> Option<f64> {
    if sample_a.len() < 2 || sample_b.len() < 2 {
        return None;
    }

    // With all observations tied, U is at its null mean. SciPy clips the
    // two-sided continuity-corrected probability to one at zero variance.
    let common = sample_a[0];
    if common.is_finite()
        && sample_a
            .iter()
            .chain(sample_b)
            .all(|&value| value == common)
    {
        return Some(1.0);
    }

    let (u1, tie_correction_numer, has_ties) = mann_whitney_summary(sample_a, sample_b)?;
    if !has_ties && (sample_a.len() <= 8 || sample_b.len() <= 8) {
        return mann_whitney_exact_pvalue(u1, sample_a.len(), sample_b.len());
    }

    mann_whitney_asymptotic_pvalue(u1, sample_a.len(), sample_b.len(), tie_correction_numer)
}

#[pyfunction]
#[pyo3(signature = (effect_kernel, groups, level, iterations, seed))]
fn bootstrap_percentile_ci(
    py: Python<'_>,
    effect_kernel: &str,
    groups: Vec<PyReadonlyArray1<'_, f64>>,
    level: f64,
    iterations: usize,
    seed: u64,
) -> PyResult<Option<(f64, f64)>> {
    bootstrap::validate_level(level)?;
    let groups: Vec<Vec<f64>> = groups
        .into_iter()
        .map(|group| {
            group
                .as_slice()
                .map_err(|_| PyValueError::new_err("groups must be contiguous float64 arrays"))
                .map(|values| values.to_vec())
        })
        .collect::<PyResult<Vec<Vec<f64>>>>()?;

    if iterations == 0 || groups.is_empty() || groups.iter().any(|g| g.is_empty()) {
        return Ok(None);
    }

    let groups: Vec<&[f64]> = groups.iter().map(Vec::as_slice).collect();
    let rng_factory = py.import_bound("numpy.random")?.getattr("default_rng")?;
    bootstrap::percentile_interval(
        &rng_factory,
        effect_kernel,
        &groups,
        level,
        iterations,
        seed,
    )
}

fn pair_seed(seed: u64, offset: usize, advance_seed: bool) -> Option<u64> {
    seed.checked_add(if advance_seed { offset as u64 } else { 0 })
}

#[pyfunction]
#[pyo3(signature = (effect_kernel, groups, pairs, level, iterations, seed, *, advance_seed=false))]
fn bootstrap_percentile_ci_batch(
    effect_kernel: &str,
    groups: Vec<PyReadonlyArray1<'_, f64>>,
    pairs: Vec<(usize, usize)>,
    level: f64,
    iterations: usize,
    seed: u64,
    advance_seed: bool,
) -> PyResult<Vec<Option<(f64, f64)>>> {
    bootstrap::validate_level(level)?;
    let Some(first) = groups.first() else {
        return Ok(vec![None; pairs.len()]);
    };
    let py = first.py();
    let groups: Vec<Vec<f64>> = groups
        .into_iter()
        .map(|group| {
            group
                .as_slice()
                .map_err(|_| PyValueError::new_err("groups must be contiguous float64 arrays"))
                .map(|values| values.to_vec())
        })
        .collect::<PyResult<Vec<Vec<f64>>>>()?;

    for &(left, right) in &pairs {
        if left >= groups.len() || right >= groups.len() {
            return Err(PyValueError::new_err("pair index out of range"));
        }
        if left == right {
            return Err(PyValueError::new_err("pair indices must be different"));
        }
    }

    if iterations == 0 {
        return Ok(vec![None; pairs.len()]);
    }

    let rng_factory = py.import_bound("numpy.random")?.getattr("default_rng")?;
    let mut out = Vec::with_capacity(pairs.len());
    for (offset, &(left, right)) in pairs.iter().enumerate() {
        // An unrelated group can be empty after removing missing measurements.
        if groups[left].is_empty() || groups[right].is_empty() {
            out.push(None);
            continue;
        }
        let pair_seed = pair_seed(seed, offset, advance_seed)
            .ok_or_else(|| PyValueError::new_err("pair seed out of range"))?;
        let pair_groups: [&[f64]; 2] = [groups[left].as_slice(), groups[right].as_slice()];
        out.push(bootstrap::percentile_interval(
            &rng_factory,
            effect_kernel,
            &pair_groups,
            level,
            iterations,
            pair_seed,
        )?);
    }

    Ok(out)
}

fn pair_statistics(
    sample_a: &[f64],
    sample_b: &[f64],
    non_parametric: bool,
    equal_var: bool,
) -> (&'static str, Option<f64>, Option<f64>) {
    if sample_a.len() < 2 || sample_b.len() < 2 {
        return ("insufficient_n", None, None);
    }
    if non_parametric {
        return (
            "Mann-Whitney U",
            mann_whitney_pvalue(sample_a, sample_b),
            cliffs_delta(sample_a, sample_b),
        );
    }
    (
        if equal_var {
            "Student t-test"
        } else {
            "Welch t-test"
        },
        t_test_pvalue(sample_a, sample_b, equal_var),
        cohen_d(sample_a, sample_b),
    )
}

#[pyfunction]
#[pyo3(signature = (labels, groups, alpha, correction_method, non_parametric, equal_var))]
fn pairwise_stats(
    py: Python<'_>,
    labels: Vec<String>,
    groups: Vec<PyReadonlyArray1<'_, f64>>,
    alpha: f64,
    correction_method: &str,
    non_parametric: bool,
    equal_var: bool,
) -> PyResult<Vec<PyObject>> {
    let groups: Vec<Vec<f64>> = groups
        .into_iter()
        .map(|group| {
            group
                .as_slice()
                .map_err(|_| PyValueError::new_err("groups must be contiguous float64 arrays"))
                .map(|values| values.to_vec())
        })
        .collect::<PyResult<Vec<Vec<f64>>>>()?;

    if labels.len() != groups.len() {
        return Err(PyValueError::new_err(
            "labels and groups must have equal length",
        ));
    }

    let mut rows = Vec::new();
    let mut raw_p_values = Vec::new();
    for left in 0..labels.len() {
        for right in (left + 1)..labels.len() {
            let (test_used, p_value, effect_size) =
                pair_statistics(&groups[left], &groups[right], non_parametric, equal_var);
            rows.push((
                &labels[left],
                &labels[right],
                test_used,
                p_value,
                effect_size,
            ));
            raw_p_values.push(p_value);
        }
    }

    let adjusted = adjust_pvalues(&raw_p_values, correction_method)?;
    let mut out: Vec<PyObject> = Vec::with_capacity(rows.len());
    for (idx, row) in rows.iter().enumerate() {
        let dict = PyDict::new_bound(py);
        dict.set_item("group_a", row.0)?;
        dict.set_item("group_b", row.1)?;
        dict.set_item("test_used", row.2)?;
        dict.set_item("p_value", row.3)?;
        dict.set_item("effect_size", row.4)?;
        dict.set_item("adjusted_p_value", adjusted[idx])?;
        let significant = adjusted[idx].is_some_and(|p| p < alpha);
        dict.set_item("significant", significant)?;
        out.push(dict.into_any().unbind());
    }
    Ok(out)
}

#[pymodule]
fn _metroliza_comparison_stats_native(_py: Python<'_>, m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add(
        "METROLIZA_PRODUCT_VERSION",
        env!("METROLIZA_NATIVE_PRODUCT_VERSION"),
    )?;
    m.add("SUPPORTS_PAIR_SEED_OFFSETS", true)?;
    m.add_function(wrap_pyfunction!(bootstrap_percentile_ci, m)?)?;
    m.add_function(wrap_pyfunction!(bootstrap_percentile_ci_batch, m)?)?;
    m.add_function(wrap_pyfunction!(pairwise_stats, m)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::{cliffs_delta, mann_whitney_pvalue, pair_seed, pair_statistics};

    #[test]
    fn advance_seed_offsets_only_the_requested_batch_and_checks_overflow() {
        assert_eq!(pair_seed(42, 0, true), Some(42));
        assert_eq!(pair_seed(42, 2, true), Some(44));
        assert_eq!(pair_seed(42, 2, false), Some(42));
        assert_eq!(pair_seed(u64::MAX, 1, false), Some(u64::MAX));
        assert_eq!(pair_seed(u64::MAX, 1, true), None);
    }

    #[test]
    fn insufficient_n_has_neither_p_value_nor_effect_in_either_order() {
        let valid = &[1.0, 2.0];
        for short in [&[][..], &[3.0][..]] {
            for (a, b) in [(short, &valid[..]), (&valid[..], short)] {
                assert_eq!(cliffs_delta(a, b), None);
                for rank in [false, true] {
                    assert_eq!(
                        pair_statistics(a, b, rank, false),
                        ("insufficient_n", None, None)
                    );
                }
            }
        }
        let (name, p, effect) = pair_statistics(valid, &[3.0, 4.0], true, false);
        assert_eq!(name, "Mann-Whitney U");
        assert!(p.is_some());
        assert_eq!(effect, Some(-1.0));
    }

    #[test]
    fn mann_whitney_matches_scipy_exact_for_small_untied_samples() {
        let p_value = mann_whitney_pvalue(&[1.0, 2.0], &[3.0, 4.0]).unwrap();
        assert!((p_value - (1.0 / 3.0)).abs() < 1e-12);
    }

    #[test]
    fn mann_whitney_matches_scipy_asymptotic_when_ties_are_present() {
        let p_value = mann_whitney_pvalue(&[1.0, 1.0, 2.0], &[2.0, 3.0, 3.0]).unwrap();
        assert!(
            (p_value - 0.11014892418594699).abs() < 1e-10,
            "unexpected p-value: {p_value}"
        );
    }

    #[test]
    fn mann_whitney_matches_scipy_when_all_observations_are_tied() {
        assert_eq!(mann_whitney_pvalue(&[5.0; 4], &[5.0; 3]), Some(1.0));
        assert_eq!(mann_whitney_pvalue(&[5.0], &[5.0; 3]), None);
    }
}
