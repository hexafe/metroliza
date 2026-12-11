from __future__ import annotations

import json
import os
from copy import deepcopy
from io import BytesIO
from itertools import pairwise
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pytest
from matplotlib.colors import to_rgb

from metroliza.charts.chart_render_spec import build_resolved_histogram_spec, histogram_spec_to_mapping
from metroliza.charts.chart_renderer import NativeChartRenderer, native_histogram_backend_available
from metroliza.charts.hexafe_plotstats_adapter import build_dashboard_plotly_spec
from metroliza.charts.summary_plot_palette import SUMMARY_PLOT_PALETTE


SMOKE_MAX_DIFFERENT_PIXEL_SHARE = 0.172
GEOMETRY_TOLERANCE_PX = 2
COLOR_TOLERANCE = 6 / 255
MIN_LINE_COVERAGE = 0.25


def _histogram_axes_bounds(image, backend):
    # Both renderers draw a left and bottom spine. Grid lines and text use other colors.
    if backend == "Native":
        spine_rgb = to_rgb(SUMMARY_PLOT_PALETTE["axis_spine"])
        spine = (np.abs(image - spine_rgb) < 0.5 / 255).all(axis=2)
    else:
        # Agg antialiases the black spines against white.
        spine = (image <= 96 / 255).all(axis=2)
    left = int(spine.sum(axis=0).argmax())
    bottom = int(spine.sum(axis=1).argmax())
    spine_rows = np.flatnonzero(spine[:bottom, left])
    spine_columns = np.flatnonzero(spine[bottom, left:])
    assert spine_rows.size and spine_columns.size, f"{backend} histogram axes frame missing"
    return left, int(spine_rows[0]), left + int(spine_columns[-1]), bottom


def _histogram_line_mask(pixels, line, backgrounds):
    color = np.asarray(to_rgb(line["color"]))
    matches = np.zeros(pixels.shape[:2], dtype=bool)
    for background in backgrounds:
        # Project onto the blend from the background to a fully covered stroke.
        stroke = line["alpha"] * (color - background)
        delta = pixels - background
        coverage = np.clip((delta @ stroke) / (stroke @ stroke), 0, 1)
        residual = np.abs(delta - coverage[..., None] * stroke)
        matches |= (coverage >= MIN_LINE_COVERAGE) & (residual <= COLOR_TOLERANCE).all(axis=-1)
    return matches


def _assert_histogram_bar_edges(filled, x0, x1, height, message):
    # A column can lose some fill to a line or grid crossing. Look for transitions
    # between columns with substantial fill and the outline or background.
    occupied = filled.sum(axis=0) >= max(1, height / 4)
    for side, expected, transitions in (
        ("left", x0, ~occupied[:-1] & occupied[1:]),
        ("right", x1, occupied[:-1] & ~occupied[1:]),
    ):
        # Pixel intervals use an exclusive right boundary.
        edges = np.flatnonzero(transitions) + 1
        assert (np.abs(edges - expected) <= GEOMETRY_TOLERANCE_PX).any(), (
            f"{message}: {side} edge missing within ±2 px of column {expected}"
        )


def _assert_rendered_histogram_geometry(image, spec, backend):
    if image.shape[2] == 4:
        # Measure the visible ink on a white page, including the PNG's alpha.
        alpha = image[..., 3:4]
        image = image[..., :3] * alpha + (1 - alpha)
    left, top, right, bottom = _histogram_axes_bounds(image, backend)
    x_limits = spec["axes"]["x_limits"]
    y_limits = spec["axes"]["y_limits"]
    y_min, y_max = y_limits["min"], y_limits["max"]
    assert y_min == 0, f"{backend} histogram planner must use a zero baseline, got y_min={y_min}"
    plot_height = bottom - top
    bars = spec["bars"]
    fills = {}
    for color, alpha in {(bar["fill_color"], bar["fill_alpha"]) for bar in bars}:
        rgb = alpha * np.asarray(to_rgb(color)) + (1 - alpha)
        fills[color, alpha] = rgb, (np.abs(image[top:bottom] - rgb) <= COLOR_TOLERANCE).all(axis=-1)

    def x_pixel(value):
        return int(round(np.interp(value, [x_limits["min"], x_limits["max"]], [left, right])))

    lines = [("mean", spec["lines"]["mean"])]
    lines.extend(("limit", line) for line in spec["lines"]["specification"])
    line_columns = [x_pixel(line["value"]) for _, line in lines]
    backgrounds = [np.ones(3), *(rgb for rgb, _ in fills.values())]
    for (name, line), x in zip(lines, line_columns, strict=True):
        pixels = image[top + 10:bottom - 10, x - GEOMETRY_TOLERANCE_PX:x + GEOMETRY_TOLERANCE_PX + 1]
        matches = _histogram_line_mask(pixels, line, backgrounds)
        # Require a vertical stroke. Short runs from labels and leaders cannot satisfy this.
        min_length = plot_height / (2 if name == "mean" else 8)
        assert matches.sum(axis=0).max() >= min_length, (
            f"{backend} histogram {name} line at {line['value']} missing within ±2 px of column {x}"
        )

    nonempty_ranges = [(left, left)]
    for bar in bars:
        x0 = x_pixel(bar["left_edge"])
        x1 = x_pixel(bar["right_edge"])
        expected_height = round(max(0, bar["count"] - y_min) * plot_height / (y_max - y_min))
        if expected_height == 0:
            continue
        nonempty_ranges.append((x0, x1))
        _, filled = fills[bar["fill_color"], bar["fill_alpha"]]
        message = f"{backend} histogram bar geometry for [{bar['left_edge']:.3f}, {bar['right_edge']:.3f}]"
        _assert_histogram_bar_edges(filled, x0, x1, expected_height, message)
        columns = [x0 + 4, (x0 + x1) // 2, x1 - 4]
        columns = [x for x in columns if all(abs(x - line_x) > 3 for line_x in line_columns)]
        assert columns, f"{message}: no interior sample columns"
        for x, column in zip(columns, filled[:, columns].T, strict=True):
            rows = np.flatnonzero(column)
            assert rows.size, f"{message}: no fill at column {x}"
            height = int(rows[-1] - rows[0] + 1)
            assert abs(height - expected_height) <= GEOMETRY_TOLERANCE_PX, (
                f"{message}: column {x} has {height} px of fill, expected {expected_height} ±2 px"
            )
            assert len(column) - 1 - rows[-1] <= GEOMETRY_TOLERANCE_PX, (
                f"{message}: column {x} does not reach the baseline"
            )

    # The planner omits empty bins, so check the gaps between visible bars too.
    nonempty_ranges.append((right, right))
    for (_, start), (stop, _) in pairwise(nonempty_ranges):
        interior = slice(start + GEOMETRY_TOLERANCE_PX + 1, stop - GEOMETRY_TOLERANCE_PX)
        assert not any(mask[:, interior].any() for _, mask in fills.values()), (
            f"{backend} histogram empty bin range [{start}, {stop}] contains bar fill"
        )


def _require_native_histogram_backend():
    if not native_histogram_backend_available():
        message = "Compiled histogram renderer unavailable"
        if os.environ.get("METROLIZA_REQUIRE_NATIVE_HISTOGRAM") == "1":
            pytest.fail(f"METROLIZA_REQUIRE_NATIVE_HISTOGRAM=1: {message}", pytrace=False)
        pytest.skip(message)


@pytest.mark.parametrize("one_sided", [False, True], ids=["two-sided", "upper-limit-only"])
def test_compiled_histogram_matches_live_matplotlib_render(tmp_path, monkeypatch, one_sided):
    _require_native_histogram_backend()

    from scripts.generate_chart_parity_fixtures import _configure_matplotlib, _render_histogram_from_spec

    monkeypatch.setenv("METROLIZA_CHART_RENDERER_ROLLOUT_CHARTS", "histogram")
    source = Path(__file__).parent / "fixtures" / "chart_parity" / "histogram" / "payload.json"
    payload = json.loads(source.read_text(encoding="utf-8"))
    mean_position = next(row["x"] for row in payload["annotation_rows"] if row["kind"] == "mean")
    payload["mean_line"] = {"value": mean_position}
    payload["x_view"] = {"min": payload["lsl"] - 0.05, "max": payload["usl"] + 0.05}
    if one_sided:
        payload.update(lsl=None, bin_count=5)
        payload["annotation_rows"] = [row for row in payload["annotation_rows"] if row["kind"] != "lsl"]
    spec = histogram_spec_to_mapping(build_resolved_histogram_spec(payload))
    expected_limits = [payload["usl"]] if one_sided else [payload["lsl"], payload["usl"]]
    assert spec["lines"]["mean"]["value"] == mean_position
    assert [line["value"] for line in spec["lines"]["specification"]] == expected_limits
    payload["resolved_render_spec"] = deepcopy(spec)

    reference = tmp_path / "matplotlib.png"
    with plt.rc_context():
        plt.rcdefaults()
        _configure_matplotlib()
        _render_histogram_from_spec(spec, reference)
        result = NativeChartRenderer().render_histogram_png(payload)
    assert result.backend == "native"

    mpl = plt.imread(reference)
    native = plt.imread(BytesIO(result.png_bytes), format="png")
    assert native.shape[:2] == mpl.shape[:2] == (540, 960)
    _assert_rendered_histogram_geometry(mpl, spec, "Matplotlib")
    _assert_rendered_histogram_geometry(native, spec, "Native")

    different = (np.abs(native[..., :3] - mpl[..., :3]).max(axis=2) > 40 / 255).mean()
    assert different <= SMOKE_MAX_DIFFERENT_PIXEL_SHARE, (
        f"Histogram image smoke check: {different:.2%} of pixels differ by more than 40/255 in an RGB channel"
    )


def test_grouped_histogram_package_matches_all_fallback_trace_geometry(monkeypatch):
    package = pytest.importorskip("hexafe_plotstats.adapters")
    monkeypatch.setenv("METROLIZA_PLOTSTATS_EXPORT_CHARTS", "1")
    payload = {
        "type": "histogram",
        "groups": [
            {"group": "A", "values": [9.8, 9.9, 10.0, 10.1, 10.2]},
            {"group": "B", "values": [9.9, 10.1, 10.2, 10.3, 10.4]},
        ],
        "limits": {"lsl": 9.5, "nominal": 10.0, "usl": 10.5},
        "bin_count": 3,
    }

    def unavailable(*args, **kwargs):
        raise RuntimeError("Simulated chart package failure")

    def build():
        return build_dashboard_plotly_spec(payload, title="Grouped measurements", static=False)

    monkeypatch.setattr(package, "plotly_spec_from_metroliza_dashboard_payload", unavailable)
    primary = build()
    assert primary["metadata"]["backend"] == "plotly"
    monkeypatch.setattr(package, "chart_artifact_from_metroliza_payload", unavailable)
    fallback = build()
    assert "backend" not in fallback["metadata"]

    positions = {
        "Min": 9.8, "Q1": 9.925, "Median": 10.1, "Mean": 10.09, "Q3": 10.2, "Max": 10.4,
        "(A) Mean": 10.0, "(B) Mean": 10.18, "LSL": 9.5, "Nominal": 10.0, "USL": 10.5,
    }
    for spec in (fallback, primary):
        bars = [trace for trace in spec["data"] if trace["type"] == "bar"]
        assert [trace["name"] for trace in bars] == ["A", "B"]
        for trace, frequencies in zip(bars, ([0.4, 0.6, 0.0], [0.2, 0.4, 0.4]), strict=True):
            assert trace["x"] == pytest.approx([9.9, 10.1, 10.3])
            assert trace["width"] == pytest.approx([0.2] * 3)
            assert trace["y"] == pytest.approx(frequencies)
        assert spec["layout"]["yaxis"]["range"] == pytest.approx([0.0, 0.648])

        lines = [trace for trace in spec["data"] if trace["type"] != "bar"]
        names = [trace["name"].split("=")[0] for trace in lines]
        assert sorted(names) == sorted(positions)
        for name, trace in zip(names, lines, strict=True):
            assert (trace["type"], trace["mode"]) == ("scatter", "lines")
            assert trace["x"] == pytest.approx([positions[name]] * 2)
            assert trace["y"] == pytest.approx([0.0, 0.6])
            assert trace["showlegend"] is True
            assert trace.get("visible", True) == (
                "legendonly" if name in {"Min", "Q1", "Median", "Q3", "Max"} else True
            )
