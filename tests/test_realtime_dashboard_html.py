from dataclasses import replace
from pathlib import Path

import pytest

from metroliza.industrial.industrial_data_repository import IndustrialDataRepository
from metroliza.industrial.realtime import realtime_dashboard_service as dashboard_service_module
from metroliza.industrial.realtime.offset_store import StreamOffsetStore
from metroliza.industrial.realtime.realtime_dashboard_service import RealtimeDashboardService
from metroliza.industrial.realtime.realtime_dashboard_html import (
    DashboardAggregateRow,
    DashboardAnomalyEvent,
    DashboardSamplePoint,
    DashboardSignalSeries,
    DashboardSourceHealth,
    RealtimeDashboardSnapshot,
    _stylesheet,
    render_realtime_dashboard_html,
    write_realtime_dashboard_html,
)
import metroliza.industrial.realtime.realtime_dashboard_html as dashboard_html_module
from metroliza.industrial.realtime.replay import ReplayRequest, replay_industrial_stream
from metroliza.industrial.realtime.stream_contracts import StreamOffset


FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "industrial_realtime"


def _snapshot() -> RealtimeDashboardSnapshot:
    return RealtimeDashboardSnapshot(
        generated_at="2026-06-13T10:05:00Z",
        source_health=(
            DashboardSourceHealth(
                source_name="Assembly MES",
                status="running",
                last_success_at="2026-06-13T10:04:50Z",
                last_event_time="2026-06-13T10:04:00Z",
                lag_seconds=6.5,
                open_events=1,
            ),
        ),
        signals=(
            DashboardSignalSeries(
                signal_id=10,
                signal_key="cycle_time",
                metric_name="cycle_time_s",
                unit="s",
                source_name="Assembly MES",
                samples=(
                    DashboardSamplePoint(
                        sample_id=1,
                        event_time="2026-06-13T10:00:00Z",
                        value=10.2,
                    ),
                    DashboardSamplePoint(
                        sample_id=2,
                        event_time="2026-06-13T10:01:00Z",
                        value=13.5,
                    ),
                ),
                events=(
                    DashboardAnomalyEvent(
                        event_id=90,
                        sample_id=2,
                        signal_id=10,
                        signal_key="cycle_time",
                        event_time="2026-06-13T10:01:00Z",
                        severity="critical",
                        detector_key="spec_limits",
                        observed_value=13.5,
                        expected_value=12.0,
                        explanation="Observed value is above USL.",
                    ),
                ),
            ),
        ),
    )


def test_static_dashboard_renders_required_sections_cards_tables_and_chart() -> None:
    html = render_realtime_dashboard_html(_snapshot())

    assert html.startswith("<!doctype html>")
    assert 'data-section="summary-cards"' in html
    assert 'data-section="open-events"' in html
    assert 'data-section="severity-timeline"' in html
    assert 'data-section="top-signals"' in html
    assert 'data-section="sample-aggregates"' in html
    assert 'data-section="source-health"' in html
    assert 'data-section="signal-charts"' in html
    assert "Open events" in html
    assert "cycle_time_s (s)" in html
    assert "spec_limits" in html
    assert "observed-line" in html
    assert "anomaly-marker severity-critical" in html
    assert "<script" not in html.lower()


def test_realtime_dashboard_header_reports_latest_watermark_and_freshness() -> None:
    html = render_realtime_dashboard_html(_snapshot())

    assert 'class="dashboard-meta"' in html
    assert "Generated at" in html
    assert "Data through" in html
    assert "2026-06-13T10:04:00Z" in html
    assert 'data-freshness="current"' in html
    assert "Current snapshot" in html
    assert 'class="skip-link" href="#dashboard-content"' in html
    assert '<main id="dashboard-content" tabindex="-1">' in html


@pytest.mark.parametrize("status, health", [("running", "error"), (" FAILED ", "healthy")])
def test_realtime_dashboard_keeps_measured_lag_when_a_source_fails(status, health) -> None:
    snapshot = _snapshot()
    failing = DashboardSourceHealth(source_name="Second stream", status=status, health=health)
    html = render_realtime_dashboard_html(
        replace(snapshot, generated_at="2026-06-13T10:30:00Z", source_health=(*snapshot.source_health, failing))
    )

    assert 'data-freshness="stale">' in html
    assert "Stale data" in html
    assert "26 minutes behind" in html
    assert "One or more sources reported a failure." in html


def test_realtime_dashboard_reports_failed_offset_with_recent_persisted_data(tmp_path, monkeypatch) -> None:
    db_path = str(tmp_path / "failed-source-dashboard.db")
    profile = IndustrialDataRepository(db_path).upsert_source_profile(
        profile_key="assembly",
        profile_name="Assembly",
        source_db_alias="assembly_mes",
        database_type="mssql",
        source_object_name="dbo.events",
    )
    generated_at = "2026-06-13T10:05:00Z"
    monkeypatch.setattr(dashboard_service_module, "utc_timestamp", lambda: generated_at)
    watermark = "2026-06-13T10:04:00.000000Z"
    offsets = StreamOffsetStore(db_path)
    saved = offsets.upsert_offset(StreamOffset(
        source_profile_id=profile.id,
        stream_key="cycle_time",
        cursor_column="event_id",
        cursor_value="1",
        event_time_watermark=watermark,
        last_success_at="2026-06-13T10:04:50Z",
        lag_seconds=10,
        status="succeeded",
    ))
    service = RealtimeDashboardService(db_path)
    assert 'data-freshness="current">' in render_realtime_dashboard_html(service.dashboard_snapshot())

    failed = offsets.upsert_offset(replace(saved, status="failed", last_error="synthetic-offset-detail"))
    snapshot = service.dashboard_snapshot()
    assert snapshot["source_health"][0]["health"] == "error"
    output = write_realtime_dashboard_html(snapshot, tmp_path / "dashboard.html")
    html = output.read_text(encoding="utf-8")

    assert 'data-freshness="unknown">' in html
    assert "Freshness unavailable" in html
    assert "One or more sources reported a failure." in html
    assert "1 minute behind this snapshot." in html
    assert f'Generated at</dt><dd><time datetime="{generated_at}">{generated_at}</time>' in html
    assert f'Data through</dt><dd><time datetime="{watermark}">{watermark}</time>' in html
    assert '>error</span>' in html
    assert "synthetic-offset-detail" not in html
    assert "Current snapshot" not in html

    offsets.upsert_offset(replace(failed, status="succeeded", last_error=None))
    assert 'data-freshness="current">' in render_realtime_dashboard_html(service.dashboard_snapshot())


def test_realtime_dashboard_marks_stale_data_only_when_timestamps_support_it() -> None:
    html = render_realtime_dashboard_html(
        RealtimeDashboardSnapshot(
            generated_at="2026-06-13T10:30:00Z",
            signals=(
                DashboardSignalSeries(
                    signal_key="pressure",
                    metric_name="pressure",
                    samples=(
                        DashboardSamplePoint(
                            event_time="2026-06-13T10:00:00Z",
                            value=4.2,
                        ),
                    ),
                ),
            ),
        )
    )

    assert 'data-freshness="stale"' in html
    assert "Stale data" in html
    assert "30 minutes behind" in html


def test_realtime_dashboard_is_honest_when_data_watermark_is_unknown() -> None:
    html = render_realtime_dashboard_html(
        RealtimeDashboardSnapshot(generated_at="2026-06-13T10:30:00Z")
    )

    assert "Data through</dt><dd>not recorded" in html
    assert 'data-freshness="unknown"' in html
    assert "Freshness unavailable" in html


def test_realtime_dashboard_css_covers_focus_forced_colors_motion_and_print() -> None:
    styles = _stylesheet()

    assert ":focus-visible" in styles
    assert "@media (prefers-reduced-motion: reduce)" in styles
    assert "@media (forced-colors: active)" in styles
    assert "@media print" in styles


def test_realtime_dashboard_tables_are_scrollable_on_small_viewports() -> None:
    html = render_realtime_dashboard_html(_snapshot())
    styles = _stylesheet()

    assert "<div class=\"table-scroll\">" in html
    assert ".table-scroll {" in styles
    assert "overflow-x: auto;" in styles
    assert "min-width: 760px;" in styles
    assert "overflow-wrap: anywhere;" in styles
    assert "word-break: break-word;" in styles


def test_service_like_mapping_output_is_normalized_and_escaped() -> None:
    html = render_realtime_dashboard_html(
        {
            "title": "Realtime <Dashboard>",
            "generated_at": "2026-06-13T11:00:00Z",
            "source_health": [
                {
                    "source_name": "Assembly <Line>",
                    "status": "idle",
                    "last_error": "operator entered <unsafe>",
                }
            ],
            "signals": [
                {
                    "id": 20,
                    "signal_key": "pressure",
                    "metric_name": "press<ure>",
                    "unit": "bar",
                    "samples": [
                        {"id": 4, "event_time": "2026-06-13T11:00:00Z", "value": 4.2},
                    ],
                }
            ],
            "open_events": [
                {
                    "id": 99,
                    "sample_id": 4,
                    "signal_id": 20,
                    "signal_key": "pressure",
                    "event_time": "2026-06-13T11:00:00Z",
                    "severity": "warning",
                    "detector_key": "iqr",
                    "observed_value": 4.2,
                    "explanation": "<script>alert('x')</script>",
                    "status": "open",
                }
            ],
        }
    )

    assert "Realtime &lt;Dashboard&gt;" in html
    assert "Assembly &lt;Line&gt;" in html
    assert "press&lt;ure&gt; (bar)" in html
    assert "&lt;script&gt;alert(&#x27;x&#x27;)&lt;/script&gt;" in html
    assert "<script>alert" not in html
    assert "anomaly-marker severity-warning" in html


def test_service_source_health_prefers_operator_health_over_raw_status() -> None:
    html = render_realtime_dashboard_html(
        {
            "generated_at": "2026-06-13T11:30:00Z",
            "source_health": [
                {
                    "profile_name": "Assembly",
                    "stream_key": "cycle_time",
                    "status": "running",
                    "health": "lagging",
                    "lag_seconds": 999.0,
                    "last_success_at": "2026-06-13T11:00:00Z",
                }
            ],
        }
    )

    assert "<th>Health</th>" in html
    assert "status-lagging" in html
    assert ">lagging</span>" in html
    assert '<span class="status status-running">' not in html


def test_static_dashboard_renders_sample_aggregates_without_open_events() -> None:
    html = render_realtime_dashboard_html(
        RealtimeDashboardSnapshot(
            generated_at="2026-06-13T12:30:00Z",
            signals=(
                DashboardSignalSeries(
                    signal_id=10,
                    signal_key="cycle_time",
                    metric_name="cycle_time_s",
                    unit="s",
                    source_name="Assembly MES",
                    samples=(
                        DashboardSamplePoint(
                            sample_id=1,
                            event_time="2026-06-13T12:00:00Z",
                            value=10.0,
                        ),
                        DashboardSamplePoint(
                            sample_id=2,
                            event_time="2026-06-13T12:01:00Z",
                            value=13.5,
                        ),
                    ),
                ),
            ),
            aggregate_rows=(
                DashboardAggregateRow(
                    signal_id=10,
                    signal_key="cycle_time",
                    metric_name="cycle_time_s",
                    unit="s",
                    source_name="Assembly MES",
                    sample_count=3,
                    minimum=10.0,
                    average=12.0,
                    maximum=13.5,
                    latest_value=13.5,
                    nominal=10.0,
                    lsl=8.0,
                    usl=12.0,
                    above_usl_count=2,
                    nok_count=2,
                    nok_pct=2 / 3,
                    first_event_time="2026-06-13T12:00:00Z",
                    last_event_time="2026-06-13T12:02:00Z",
                ),
            ),
        )
    )

    assert "No open persisted anomaly events in this snapshot." in html
    assert "Sample Aggregates" in html
    assert "cycle_time_s (s)" in html
    assert "2 (66.7%)" in html
    assert "LSL 8 / NOM 10 / USL 12" in html
    assert "2026-06-13T12:00:00Z to 2026-06-13T12:02:00Z" in html
    assert "observed-line" in html


def test_secret_like_text_is_redacted_before_rendering() -> None:
    html = render_realtime_dashboard_html(
        RealtimeDashboardSnapshot(
            title="Ops dashboard password=hunter2",
            generated_at="2026-06-13T12:00:00Z",
            source_health=(
                DashboardSourceHealth(
                    source_name="Server=sql01;User Id=metroliza;Password=hunter2;Database=ops",
                    status="error",
                    last_error="token=abc123 Bearer rawtoken",
                ),
            ),
            signals=(
                DashboardSignalSeries(
                    signal_key="temperature",
                    metric_name="postgresql://operator:dbpass@db.internal/ops",
                    samples=(
                        DashboardSamplePoint(
                            event_time="2026-06-13T12:00:00Z",
                            value=31.0,
                            sample_id=1,
                        ),
                    ),
                    events=(
                        DashboardAnomalyEvent(
                            event_time="2026-06-13T12:00:00Z",
                            severity="major",
                            detector_key="mad_zscore",
                            observed_value=31.0,
                            explanation=(
                                "api_key=KEY-123 "
                                "connection_string=Server=prod;Password=secret;"
                            ),
                            sample_id=1,
                            signal_key="temperature",
                        ),
                    ),
                ),
            ),
        )
    )

    assert "hunter2" not in html
    assert "abc123" not in html
    assert "rawtoken" not in html
    assert "KEY-123" not in html
    assert "dbpass" not in html
    assert "Server=sql01" not in html
    assert "Password=hunter2" not in html
    assert "operator:dbpass" not in html
    assert "[redacted" in html


def test_static_dashboard_renders_from_replay_populated_database(tmp_path) -> None:
    db_path = str(tmp_path / "replay-dashboard.db")
    profile = IndustrialDataRepository(db_path).upsert_source_profile(
        profile_key="assembly",
        profile_name="Assembly",
        source_db_alias="assembly_mes",
        database_type="mssql",
        source_object_name="dbo.events",
    )
    replay_industrial_stream(
        ReplayRequest(
            input_file=str(FIXTURE_DIR / "spec_limit_breach.csv"),
            database=db_path,
            source_profile_id=profile.id,
            signal_key="cycle_time",
            metric_column="cycle_time_s",
            event_time_column="event_time",
            record_key_column="event_id",
            detectors=("spec_limits",),
            lsl=8.0,
            usl=12.0,
        )
    )

    html = render_realtime_dashboard_html(RealtimeDashboardService(db_path).dashboard_snapshot())

    assert "Real-time Industrial Monitoring" in html
    assert "spec_limits" in html
    assert "critical" in html
    assert "Observed value 13.5 is above USL 12" in html
    assert 'data-section="signal-charts"' in html


def test_realtime_dashboard_write_publishes_atomically(tmp_path, monkeypatch) -> None:
    output_path = tmp_path / "dashboard.html"
    output_path.write_text("old generation", encoding="utf-8")
    replacements: list[tuple[Path, Path]] = []
    real_replace = dashboard_html_module.os.replace

    def capture_replace(source, destination):
        replacements.append((Path(source), Path(destination)))
        real_replace(source, destination)

    monkeypatch.setattr(dashboard_html_module.os, "replace", capture_replace)

    written = write_realtime_dashboard_html(_snapshot(), output_path)

    assert written == output_path
    assert output_path.read_text(encoding="utf-8").startswith("<!doctype html>")
    assert len(replacements) == 1
    assert replacements[0][0].parent == output_path.parent
    assert replacements[0][1] == output_path
    assert not list(tmp_path.glob(".*.tmp"))


def test_realtime_dashboard_failed_publication_keeps_previous_generation(
    tmp_path,
    monkeypatch,
) -> None:
    output_path = tmp_path / "dashboard.html"
    output_path.write_text("old generation", encoding="utf-8")
    monkeypatch.setattr(
        dashboard_html_module.os,
        "replace",
        lambda *_args: (_ for _ in ()).throw(OSError("replace failed")),
    )

    try:
        write_realtime_dashboard_html(_snapshot(), output_path)
    except OSError as exc:
        assert str(exc) == "replace failed"
    else:
        raise AssertionError("expected atomic publication failure")

    assert output_path.read_text(encoding="utf-8") == "old generation"
    assert not list(tmp_path.glob(".*.tmp"))


def test_realtime_long_selected_names_preserve_atomic_write_and_cleanup(tmp_path, monkeypatch):
    import pytest

    for stem in ('h' * 245, '測' * 81 + 'ø'):
        target = tmp_path / (stem + '.html')
        target.write_bytes(b'previous complete dashboard')
        before = set(tmp_path.iterdir())
        result = write_realtime_dashboard_html(_snapshot(), target)
        assert result == target
        assert target.read_text(encoding='utf-8') == render_realtime_dashboard_html(_snapshot())
        assert set(tmp_path.iterdir()) == before
        previous = target.read_bytes()
        with monkeypatch.context() as context:
            def locked(*_args):
                raise PermissionError('locked')
            context.setattr(dashboard_html_module.os, 'replace', locked)
            with pytest.raises(PermissionError):
                write_realtime_dashboard_html(_snapshot(), target)
        assert target.read_bytes() == previous
        assert set(tmp_path.iterdir()) == before
