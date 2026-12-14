import pytest

from metroliza.charts import chart_renderer
from tests.test_histogram_visual_parity import test_compiled_histogram_matches_live_matplotlib_render as run_gate


def test_required_histogram_backend_fails_when_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("METROLIZA_REQUIRE_NATIVE_HISTOGRAM", "1")
    monkeypatch.setattr(chart_renderer, "_native_render_histogram_png", None)

    with pytest.raises(pytest.fail.Exception, match="METROLIZA_REQUIRE_NATIVE_HISTOGRAM=1"):
        run_gate(tmp_path, monkeypatch, one_sided=False)
