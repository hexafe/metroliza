import pytest

from metroliza.charts import native_chart_compositor
from tests.test_histogram_visual_parity import test_compiled_histogram_matches_live_matplotlib_render as run_gate


def test_histogram_gate_rejects_missing_drawn_mean(tmp_path, monkeypatch):
    # This fixture has no dashed overlays. The compositor uses this stroke for the mean.
    removed = False

    def omit_mean(*args, **kwargs):
        nonlocal removed
        removed = True

    monkeypatch.setattr(native_chart_compositor, "_draw_dashed_line", omit_mean)
    with pytest.raises(AssertionError, match="Native histogram mean line"):
        run_gate(tmp_path, monkeypatch, one_sided=False)
    assert removed


def test_histogram_gate_rejects_shortened_drawn_bar(tmp_path, monkeypatch):
    draw_bars = native_chart_compositor._draw_histogram_bars
    shortened = False

    def draw_with_short_bar(draw, **kwargs):
        rectangle = draw.rectangle

        def shorten_one(coords, **style):
            nonlocal shortened
            left, top, right, bottom = coords
            if not shortened and bottom - top > 20:
                top += 12
                shortened = True
            rectangle((left, top, right, bottom), **style)

        with monkeypatch.context() as drawing:
            drawing.setattr(draw, "rectangle", shorten_one)
            draw_bars(draw, **kwargs)

    monkeypatch.setattr(native_chart_compositor, "_draw_histogram_bars", draw_with_short_bar)
    with pytest.raises(AssertionError, match="Native histogram bar geometry"):
        run_gate(tmp_path, monkeypatch, one_sided=False)
    assert shortened
