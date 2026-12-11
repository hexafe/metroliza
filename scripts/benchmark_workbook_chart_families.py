#!/usr/bin/env python3
"""Time complete synthetic XLSX exports with one summary chart family enabled."""

from __future__ import annotations

import argparse
import json
import os
import statistics
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from scripts.benchmark_paths import _create_export_db_fixture, _run_excel_export_with_close_timing

from metroliza.charts import chart_renderer
from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest
from metroliza.exporting.export_data_thread import ExportDataThread


FAMILIES: dict[str, Callable[[], bool]] = {
    "histogram": chart_renderer.native_histogram_backend_available,
    "distribution": chart_renderer.native_distribution_backend_available,
    "iqr": chart_renderer.native_iqr_backend_available,
    "trend": chart_renderer.native_trend_backend_available,
}
REPORTS = 80
HEADERS = 2
REFERENCES = 4  # The shared fixture cycles through four references.


def export_sample(root: Path, family: str, backend: str) -> float:
    output = root / f"{family}-{backend}.xlsx"
    request = ExportRequest(
        paths=AppPaths(db_file=str(root / "input.sqlite"), excel_file=str(output)),
        options=ExportOptions(generate_summary_sheet=True, chart_worker_count=1),
    )
    settings = {
        "METROLIZA_CHART_RENDERER_BACKEND": backend,
        "METROLIZA_CHART_RENDERER_ROLLOUT_CHARTS": family,
        "METROLIZA_PLOTSTATS_EXPORT_CHARTS": "0",
        "METROLIZA_EXPORT_CHART_MP": "0",
    }
    with (
        patch.dict(os.environ, settings),
        patch.object(ExportDataThread, "_summary_chart_required", lambda _thread, name: name == family),
    ):
        start = time.perf_counter()
        thread = ExportDataThread(request)
        completed, _ = _run_excel_export_with_close_timing(thread)
        elapsed = time.perf_counter() - start

    expected_count = REFERENCES * HEADERS
    observed = thread.build_export_observability_summary()["per_chart_type_backend_distribution"]
    counts = observed[family]["counts"]
    if not completed or counts.get(backend) != expected_count or sum(counts.values()) != expected_count:
        raise RuntimeError(f"{family}/{backend} export did not render {expected_count} charts: {counts}")
    with ZipFile(output) as workbook:
        images = [name for name in workbook.namelist() if name.startswith("xl/media/")]
        if len(images) != expected_count or workbook.testzip() is not None:
            raise RuntimeError(f"{family}/{backend} workbook has unexpected image count or invalid ZIP data")
    output.unlink()
    return elapsed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--family", choices=FAMILIES, action="append", help="Default: all chart families")
    parser.add_argument("--repeats", type=int, default=4, help="Timed exports per backend, after one warm-up")
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")

    with tempfile.TemporaryDirectory(prefix="metroliza-workbook-charts-") as temp_dir:
        root = Path(temp_dir)
        fixture = _create_export_db_fixture(root / "input.sqlite", report_count=REPORTS, headers_per_report=HEADERS)
        fixture.update(references=REFERENCES, summary_charts_per_workbook=REFERENCES * HEADERS)
        results = {}
        for family in dict.fromkeys(args.family or FAMILIES):
            backends = ["matplotlib"]
            if FAMILIES[family]():
                backends.append("native")
            samples = {backend: [] for backend in backends}
            for backend in backends:
                export_sample(root, family, backend)
            for repeat in range(args.repeats):
                for backend in backends if repeat % 2 == 0 else reversed(backends):
                    samples[backend].append(export_sample(root, family, backend))
            results[family] = {
                backend: {"samples_s": timings, "median_s": statistics.median(timings)}
                for backend, timings in samples.items()
            }
            if "native" not in samples:
                results[family]["native"] = "not measured: extension unavailable"
    print(json.dumps({"fixture": fixture, "families": results}, indent=2))


if __name__ == "__main__":
    main()
