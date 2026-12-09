use std::hint::black_box;
use std::time::Instant;

use super::{cohen_d, mann_whitney_pvalue};

const SAMPLE_SIZE: u32 = 160;
const B_SHIFT: f64 = 16.25;
const WARMUP_CALLS: usize = 1_000;
const CALLS_PER_BATCH: usize = 1_000;
const WARM_BATCHES: usize = 7;

fn run_batch(
    kernel: &impl Fn(&[f64], &[f64]) -> Option<f64>,
    sample_a: &[f64],
    sample_b: &[f64],
    calls: usize,
) {
    for _ in 0..calls {
        black_box(kernel(black_box(sample_a), black_box(sample_b)));
    }
}

fn report_kernel(
    name: &str,
    kernel: impl Fn(&[f64], &[f64]) -> Option<f64>,
    sample_a: &[f64],
    sample_b: &[f64],
) {
    let time_batch = || {
        let start = Instant::now();
        run_batch(&kernel, sample_a, sample_b, CALLS_PER_BATCH);
        start.elapsed().as_nanos()
    };
    let first_batch_ns = time_batch();
    run_batch(&kernel, sample_a, sample_b, WARMUP_CALLS);
    let warm_batches_ns: [u128; WARM_BATCHES] = std::array::from_fn(|_| time_batch());
    println!("{name} first_batch_ns={first_batch_ns} warm_batches_ns={warm_batches_ns:?}");
}

#[test]
#[ignore = "opt-in microbenchmark; no timing assertion"]
fn benchmark_pairwise_rust_kernels() {
    let sample_a: Vec<_> = (0..SAMPLE_SIZE)
        .map(|index| f64::from(index * 53 % SAMPLE_SIZE))
        .collect();
    let sample_b: Vec<_> = (0..SAMPLE_SIZE)
        .map(|index| f64::from(index * 97 % SAMPLE_SIZE) + B_SHIFT)
        .collect();

    // Both samples are permutations of the same integer grid, shifted by
    // B_SHIFT in B. The sample variance of 0..n-1 is n * (n + 1) / 12.
    let n = f64::from(SAMPLE_SIZE);
    let expected_effect = -B_SHIFT / (n * (n + 1.0) / 12.0).sqrt();
    let effect = cohen_d(&sample_a, &sample_b).expect("finite pooled effect size");
    assert!((effect - expected_effect).abs() < 1e-12);

    // SciPy 1.17.1, two-sided asymptotic Mann–Whitney with continuity correction.
    let p_value = mann_whitney_pvalue(&sample_a, &sample_b).expect("finite p-value");
    assert!((p_value - 0.002484022243870841).abs() < 1e-10);

    println!(
        "fixture=pairwise-grid-v1 sample_a={SAMPLE_SIZE} sample_b={SAMPLE_SIZE} \
         warmup_calls={WARMUP_CALLS} calls_per_batch={CALLS_PER_BATCH} warm_batches={WARM_BATCHES}"
    );
    report_kernel("cohen_d", cohen_d, &sample_a, &sample_b);
    report_kernel(
        "mann_whitney_pvalue",
        mann_whitney_pvalue,
        &sample_a,
        &sample_b,
    );
}
