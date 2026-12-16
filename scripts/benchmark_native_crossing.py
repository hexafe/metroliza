"""Measure PyO3 stages on Linux using temporary, locked release builds.

Only the scratch copy exports crossing_profile. Each ordinary entry point stays
intact for an independent wall clock and both must match the Python reference.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import tomllib
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import PIL
import scipy
from scipy.stats import norm

from metroliza.analytics.comparison_stats import _bootstrap_cohen_d_percentile_ci
from metroliza.charts.native_chart_compositor import render_histogram_png
from metroliza.cmm.block_parser import parse_raw_lines_to_blocks
from metroliza.native_bridges.group_stats_native import _coerce_sequence_to_float64_python
from scripts.benchmark_comparison_stats import _build_fixture
from scripts.benchmark_paths import build_cmm_report_lines, build_mixed_group

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src/metroliza"
NATIVE = PACKAGE / "native"
CASES = {
    # crate, normal entry point, sizes, calls per trial
    "cmm": ("cmm_parser", "parse_blocks", (12, 120), 120),
    "bootstrap": ("comparison_stats_bootstrap", "bootstrap_percentile_ci", (40, 160), 3),
    "group": ("group_stats_coercion", "coerce_sequence_to_float64", (1500, 15000), 10),
    "fit": ("distribution_fit_ad", "compute_candidate_fit_params_batch", (6, 240), 5),
    "chart": ("chart_renderer", "render_histogram_png", (160, 15000), 1),
}
WARMUPS, REPEATS = 2, 7

# Use the actual kernel and output helpers. Input extraction is inside the
# stopwatch, including PyO3 tuple conversion normally done by #[pyfunction].
PROBES = {
    "cmm": """
    let (raw_lines,): (Bound<'_, PyAny>,) = args.extract()?;
    let lines = raw_lines.downcast::<PyList>()?;
    let mut rust_lines = Vec::with_capacity(lines.len());
    for line in lines.iter() { rust_lines.push(line.extract::<String>()?); }
    let input = Instant::now();
    let blocks = parse_raw_lines_to_blocks_native(&rust_lines);
    let kernel = Instant::now();
    let result = blocks_to_pyobject(py, &blocks)?;
""",
    "bootstrap": """
    let (effect, groups, level, iterations, seed):
        (Bound<'_, PyAny>, Vec<PyReadonlyArray1<'_, f64>>, f64, usize, u64) = args.extract()?;
    let effect = effect.extract::<&str>()?;
    bootstrap::validate_level(level)?;
    let owned = groups.into_iter().map(|g| g.as_slice().map(<[f64]>::to_vec)
        .map_err(|_| PyValueError::new_err("groups must be contiguous float64 arrays")))
        .collect::<PyResult<Vec<_>>>()?;
    let groups = owned.iter().map(Vec::as_slice).collect::<Vec<_>>();
    let input = Instant::now();
    let factory = py.import_bound("numpy.random")?.getattr("default_rng")?;
    let ci = bootstrap::percentile_interval(&factory, effect, &groups, level, iterations, seed)?;
    let kernel = Instant::now();
    let result: PyObject = ci.into_py(py);
""",
    "group": """
    let (values,): (Bound<'_, PyAny>,) = args.extract()?;
    if values.extract::<PyReadonlyArray1<'_, f64>>().is_ok() {
        return Err(PyValueError::new_err("expected mixed sequence"));
    }
    let input = Instant::now();
    // MIXED_LOOP
    let kernel = Instant::now();
    let result: PyObject = out.into_pyarray_bound(py).into_py(py);
""",
    "fit": """
    let (names, samples, flags): (Vec<String>, Vec<PyReadonlyArray1<'_, f64>>, Vec<bool>)
        = args.extract()?;
    let input = Instant::now();
    let params = compute_candidate_fit_params_batch(names, samples, flags)?;
    let kernel = Instant::now();
    let result: PyObject = params.into_py(py);
""",
    "chart": """
    let (payload,): (Bound<'_, PyAny>,) = args.extract()?;
    let module = PyModule::import_bound(py, "metroliza.charts.native_chart_compositor")?;
    let function = module.getattr("render_histogram_png")?;
    let input = Instant::now();
    let png = function.call1((&payload,))?;
    let kernel = Instant::now();
    let result: PyObject = png.into_py(py);
""",
}


def instrument(source, kind, symbol):
    body = PROBES[kind]
    if kind == "group":
        # The mixed scalar kernel lives inline in the production entry point.
        loop = source[source.index("let mut out = Vec::new();"):source.index("    Ok(out.into_pyarray_bound(py))")]
        body = body.replace("// MIXED_LOOP", loop)
    marker = f"    m.add_function(wrap_pyfunction!({symbol}, m)?)?;"
    if source.count(marker) != 1:
        raise ValueError(f"Cannot locate unique {symbol} registration")
    return source.replace(marker, marker + "\n    m.add_function(wrap_pyfunction!(crossing_profile, m)?)?;") + """
#[pyfunction]
fn crossing_profile(py: Python<'_>, args: &Bound<'_, pyo3::types::PyTuple>)
    -> PyResult<(PyObject, u64, u64, u64)> {
    use std::time::Instant;
    let start = Instant::now();
""" + body + """
    let result = std::hint::black_box(result);
    let output = Instant::now();
    Ok((result, (input-start).as_nanos() as u64, (kernel-input).as_nanos() as u64,
        (output-kernel).as_nanos() as u64))
}
"""


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build(scratch, kind):
    crate, symbol, _, _ = CASES[kind]
    original = NATIVE / crate
    dest = scratch / "native" / crate
    shutil.copytree(original / "src", dest / "src")
    manifest = dest / "Cargo.toml"
    shutil.copyfile(original / "Cargo.toml", manifest)
    shutil.copyfile(original / "Cargo.lock", dest / "Cargo.lock")
    lib = dest / "src/lib.rs"
    lib.write_text(instrument(lib.read_text(), kind, symbol))
    target = scratch / "target"
    subprocess.run(
        ["cargo", "build", "--locked", "--offline", "--release", "-j", "2", "--manifest-path", str(manifest)],
        env={**os.environ, "PYO3_PYTHON": sys.executable, "CARGO_TARGET_DIR": str(target)}, check=True,
    )
    name = tomllib.loads(manifest.read_text())["lib"]["name"]
    binary = target / "release" / f"lib{name}.so"
    spec = importlib.util.spec_from_file_location(name, binary)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    paths = [original / "Cargo.toml", original / "Cargo.lock", *sorted((original / "src").rglob("*.rs"))]
    return module, {
        "source_sha256": {str(p.relative_to(original)): digest(p) for p in paths},
        "instrumented_lib_sha256": digest(lib), "binary_sha256": digest(binary),
    }


def fixture(kind, size, index):
    rng = np.random.default_rng(2026 + index)
    if kind == "cmm":
        lines = build_cmm_report_lines(index + 1, size)
        return (lines,), parse_raw_lines_to_blocks(lines)
    if kind == "group":
        values = build_mixed_group(rng, size)
        return (values,), _coerce_sequence_to_float64_python(values)
    if kind == "bootstrap":
        data = _build_fixture(group_count=2, samples_per_group=size, seed=2026 + index)
        groups = [np.asarray(group) for group in data.values()]
        expected = _bootstrap_cohen_d_percentile_ci(
            sample_a=groups[0], sample_b=groups[1], level=0.95, iterations=600, seed=42,
        )
        return ("cohen_d", groups, 0.95, 600, 42), expected
    if kind == "fit":
        groups = list(rng.normal(10, 0.8, (size, 120)))
        return (["norm"] * size, groups, [False] * size), ([norm.fit(g) for g in groups], [0] * size)
    payload = {"values": rng.normal(10, 0.8, size).tolist(), "canvas": {"width_px": 960, "height_px": 540}}
    return (payload,), render_histogram_png(payload)


def check(kind, result, expected):
    if kind == "cmm":
        if json.dumps(result) != json.dumps(expected):
            raise AssertionError("CMM order, type or value drift")
    elif kind == "chart":
        if not result.startswith(b"\x89PNG") or result != expected:
            raise AssertionError("PNG drift")
    elif kind == "group":
        np.testing.assert_array_equal(result, expected, strict=True)
    elif kind == "fit":
        np.testing.assert_array_equal(result[1], expected[1])
        np.testing.assert_allclose(result[0], expected[0], rtol=1e-10, atol=1e-12)
    else:
        np.testing.assert_allclose(result, expected, rtol=1e-10, atol=1e-12)


def trial(normal, profile, args, expected, kind, count, reverse):
    totals = [0] * 5
    for _ in range(count):
        for timed in (reverse, not reverse):
            if timed:
                start = time.perf_counter_ns()
                result, i, k, o = profile(args)
                totals[3] += time.perf_counter_ns() - start
                totals[0] += i
                totals[1] += k
                totals[2] += o
            else:
                start = time.perf_counter_ns()
                result = normal(*args)
                totals[4] += time.perf_counter_ns() - start
            check(kind, result, expected)
            del result
    return totals


def summarize(samples):
    return {
        "median_ns": [statistics.median(column) for column in zip(*samples)],
        "median_conversion_percent": statistics.median(100 * (i + o) / wall for i, _, o, wall, _ in samples),
    }


def state():
    profile = Path("/sys/firmware/acpi/platform_profile")
    return {
        "utc": datetime.now(timezone.utc).isoformat(),
        "loadavg": Path("/proc/loadavg").read_text().strip(),
        "power": profile.read_text().strip() if profile.is_file() else "unavailable",
    }


def measure(module, kind, size):
    import resource

    _, symbol, _, count = CASES[kind]
    normal = getattr(module, symbol)
    fixtures = [fixture(kind, size, index) for index in range(count)]
    encoded = json.dumps([args for args, _ in fixtures], default=np.ndarray.tolist).encode()
    samples = []
    before = state()
    for pair in range(WARMUPS + REPEATS):
        calls = [trial(normal, module.crossing_profile, args, expected, kind, 1, bool(pair % 2))
                 for args, expected in fixtures]
        if pair >= WARMUPS:
            samples.append([sum(column) for column in zip(*calls)])
    return {
        "size": size, "calls": count, "fixture_sha256": hashlib.sha256(encoded).hexdigest(),
        "before": before, "after": state(), "peak_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "samples_ns": samples, **summarize(samples), "parity": "pass",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a new evidence path")
    cpu = next(line for line in Path("/proc/cpuinfo").read_text().splitlines() if line.startswith("model name"))
    inputs = [Path(__file__), ROOT / "scripts/benchmark_paths.py", ROOT / "scripts/benchmark_comparison_stats.py",
              NATIVE / "build.rs", PACKAGE / "app/version.py", PACKAGE / "charts/native_chart_compositor.py",
              PACKAGE / "analytics/comparison_stats.py", PACKAGE / "cmm/block_parser.py",
              PACKAGE / "native_bridges/group_stats_native.py"]
    receipt = {
        "base": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "working_source_sha256": {str(p.resolve().relative_to(ROOT)): digest(p) for p in inputs},
        "platform": platform.platform(), "cpu": cpu.split(":", 1)[1].strip(), "logical_cpus": os.cpu_count(),
        "python": platform.python_version(), "numpy": np.__version__, "scipy": scipy.__version__, "pillow": PIL.__version__,
        "rustc": subprocess.check_output(["rustc", "--version"], text=True).strip(),
        "cargo": subprocess.check_output(["cargo", "--version"], text=True).strip(),
        "build": "locked offline release", "warmups": WARMUPS, "pairs": REPEATS,
        "threads": {key: os.getenv(key) for key in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS")},
        "columns": ["input", "kernel", "output", "profile_wall", "normal_wall"], "crates": {},
    }
    with tempfile.TemporaryDirectory() as directory:
        scratch = Path(directory)
        (scratch / "app").mkdir()
        (scratch / "native").mkdir()
        shutil.copyfile(PACKAGE / "app/version.py", scratch / "app/version.py")
        shutil.copyfile(NATIVE / "build.rs", scratch / "native/build.rs")
        modules = {}
        for kind in CASES:
            modules[kind], receipt["crates"][kind] = build(scratch, kind)
        receipt["before"] = state()
        for kind, module in modules.items():
            receipt["crates"][kind]["results"] = [measure(module, kind, size) for size in CASES[kind][2]]
        receipt["after"] = state()
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(receipt, stream, indent=2, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
