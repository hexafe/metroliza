from io import BytesIO

import matplotlib.pyplot as plt
import pytest

from metroliza.charts import native_chart_compositor
from metroliza.charts.chart_render_spec import build_resolved_histogram_spec, histogram_spec_to_mapping
from metroliza.charts.chart_renderer import NativeChartRenderer
from tests.test_histogram_visual_parity import (
    _assert_rendered_histogram_geometry,
    _require_native_histogram_backend,
)


def test_histogram_gate_rejects_horizontally_shifted_bar(monkeypatch):
    _require_native_histogram_backend()

    payload = {
        "type": "histogram",
        "title": "Shifted bar control",
        "values": [2.05, 2.10, 2.15],
        "x_view": {"min": 0.0, "max": 10.0},
        "bin_count": 5,
        "canvas": {"width_px": 960, "height_px": 540, "dpi": 150},
        # The mean overlaps the old left interior sample, so that sample was excluded.
        "mean_line": {"value": 2.10},
    }
    spec = histogram_spec_to_mapping(build_resolved_histogram_spec(payload))
    payload["resolved_render_spec"] = spec
    renderer = NativeChartRenderer()

    def render():
        result = renderer.render_histogram_png(payload)
        assert result.backend == "native"
        return plt.imread(BytesIO(result.png_bytes), format="png")

    monkeypatch.setenv("METROLIZA_CHART_RENDERER_ROLLOUT_CHARTS", "histogram")
    _assert_rendered_histogram_geometry(render(), spec, "Native")

    draw_bars = native_chart_compositor._draw_histogram_bars
    shifted = False

    def draw_with_shifted_bar(draw, **kwargs):
        rectangle = draw.rectangle

        def shift(coords, **style):
            nonlocal shifted
            left, top, right, bottom = coords
            assert not shifted
            shifted = True
            rectangle((left + 6, top, right + 6, bottom), **style)

        with monkeypatch.context() as drawing:
            drawing.setattr(draw, "rectangle", shift)
            draw_bars(draw, **kwargs)

    monkeypatch.setattr(native_chart_compositor, "_draw_histogram_bars", draw_with_shifted_bar)
    shifted_image = render()
    assert shifted
    with pytest.raises(AssertionError, match="Native histogram bar geometry.*edge"):
        _assert_rendered_histogram_geometry(shifted_image, spec, "Native")
