from dataclasses import replace
from hashlib import sha256
import json

import pytest

from metroliza.industrial.anomaly.event_repository import AnomalyEventRepository
from metroliza.industrial.industrial_data_repository import IndustrialDataRepository
from metroliza.industrial.realtime.detector_registry import SUPPORTED_REALTIME_DETECTORS
from metroliza.industrial.realtime.realtime_dashboard_html import write_realtime_dashboard_html
from metroliza.industrial.realtime.realtime_dashboard_service import RealtimeDashboardService
from metroliza.industrial.realtime.replay import run_detectors_for_samples
from metroliza.industrial.realtime.sample_repository import RealtimeSampleRepository
from metroliza.industrial.realtime.stream_contracts import IndustrialSample, SignalDefinition
from metroliza.ui.realtime_monitor_presentation import event_review_details


_LEGACY_NOTICE = "detector configuration not recorded (alert saved by an older version)"
_LEGACY_EXPLANATION = "Archived inspection explanation."


def _sample(signal, sample_id, value, event_time):
    return IndustrialSample(
        id=sample_id, source_profile_id=signal.source_profile_id, signal_id=signal.id,
        source_record_key=f"sample-{sample_id}", metric_name=signal.metric_name,
        value=value, event_time=event_time,
    )


def test_registered_realtime_alert_kinds_have_explanations_and_versioned_configuration():
    signal = SignalDefinition(
        id=1, source_profile_id=1, signal_key="cycle_time", metric_name="cycle_time_s",
        lsl=6, lower_warning=8, upper_warning=12, usl=14,
    )
    history = [
        _sample(signal, index + 1, 9.0 + 2 * (index % 2), f"2026-06-13T10:{index:02d}:00Z")
        for index in range(30)
    ]
    triggers = [
        _sample(signal, index + 31, value, f"2026-06-13T10:{index + 30:02d}:00Z")
        for index, value in enumerate((2.0, 7.0, 13.0, 20.0))
    ]
    alerts = run_detectors_for_samples(
        [*history, *triggers], signal=signal, detectors=sorted(SUPPORTED_REALTIME_DETECTORS),
        baseline={"n": 30, "q1": 9, "q3": 11, "iqr": 2, "median": 10, "mad": 1},
        now="2026-06-13T11:00:00Z",
    )
    assert {alert.detector_key for alert in alerts} == SUPPORTED_REALTIME_DETECTORS
    assert [alert.severity for alert in alerts if alert.detector_key == "spec_limits"] == [
        "critical", "warning", "warning", "critical",
    ]
    for alert in alerts:
        assert alert.explanation.strip(), alert.detector_key
        assert alert.threshold, alert.detector_key
        evidence = alert.context["detector_evidence"]
        configuration = evidence["configuration"]
        assert evidence["schema_version"] == 1
        assert configuration["detector"] == alert.detector_key
        assert type(configuration["algorithm_version"]) is int and configuration["algorithm_version"] > 0
        assert configuration["parameters"]
        encoded = json.dumps(configuration, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        assert evidence["configuration_revision"] == sha256(encoded.encode("utf-8")).hexdigest()


@pytest.fixture
def saved_alerts(tmp_path):
    database = tmp_path / "alerts.sqlite"
    profile = IndustrialDataRepository(str(database)).upsert_source_profile(
        profile_key="assembly", profile_name="Assembly", source_db_alias="assembly_mes",
        database_type="mssql", source_object_name="dbo.events",
    )
    samples = RealtimeSampleRepository(str(database))
    signal = samples.upsert_signal_definition(SignalDefinition(
        source_profile_id=profile.id, signal_key="cycle_time", metric_name="cycle_time_s", usl=12,
    ))
    points = [
        _sample(signal, index, 20.0, f"2026-06-13T10:0{index}:00Z") for index in (1, 2)
    ]
    inserted = samples.insert_samples([replace(point, id=None) for point in points])
    scored = run_detectors_for_samples(
        [replace(point, id=sample_id) for point, sample_id in zip(points, inserted.sample_ids, strict=True)],
        signal=signal, detectors=("spec_limits",),
    )
    old, new = scored
    AnomalyEventRepository(str(database)).insert_events([
        replace(old, explanation=_LEGACY_EXPLANATION, context={"note": "PRIVATE_CONTEXT_VALUE"}),
        new,
    ])
    samples.upsert_signal_definition(replace(signal, usl=99))
    return database, new


@pytest.mark.parametrize("surface", ["review", "export"])
def test_saved_alerts_show_only_their_recorded_configuration(saved_alerts, tmp_path, surface):
    database, new = saved_alerts
    service = RealtimeDashboardService(str(database))
    before = database.read_bytes()
    if surface == "review":
        details = {
            event.explanation: event_review_details(
                event, service.read_open_anomaly_decision(event.id, expected_event=event),
            )
            for event in service.list_open_anomaly_events()
        }
        legacy_text, versioned_text = details[_LEGACY_EXPLANATION], details[new.explanation]
    else:
        output = tmp_path / "dashboard.html"
        write_realtime_dashboard_html(service.dashboard_snapshot(), output)
        rows = output.read_text(encoding="utf-8").split("<tr>")
        legacy_text = next(row for row in rows if _LEGACY_EXPLANATION in row).split("</tr>")[0]
        versioned_text = next(row for row in rows if new.explanation in row).split("</tr>")[0]

    assert _LEGACY_NOTICE in legacy_text
    assert _LEGACY_EXPLANATION in legacy_text
    assert "Algorithm version:" not in legacy_text
    assert "Configuration revision (SHA-256):" not in legacy_text
    assert "PRIVATE_CONTEXT_VALUE" not in legacy_text
    assert _LEGACY_NOTICE not in versioned_text
    assert "Algorithm version: 1" in versioned_text
    revision = new.context["detector_evidence"]["configuration_revision"]
    assert f"Configuration revision (SHA-256): {revision}" in versioned_text
    assert database.read_bytes() == before


def test_exported_chart_marker_keeps_missing_configuration_notice_after_resolution(saved_alerts, tmp_path):
    database, _ = saved_alerts
    service = RealtimeDashboardService(str(database))
    legacy = next(event for event in service.list_open_anomaly_events() if event.explanation == _LEGACY_EXPLANATION)
    service.resolve_event(event_id=legacy.id, resolved_by="operator", comment="Reviewed")

    before = database.read_bytes()
    output = write_realtime_dashboard_html(service.dashboard_snapshot(), tmp_path / "dashboard.html")
    html = output.read_text(encoding="utf-8")
    titles = (part.split("</title>", 1)[0] for part in html.split("<title>")[1:])
    marker = next(title for title in titles if _LEGACY_EXPLANATION in title)
    assert _LEGACY_EXPLANATION in marker and _LEGACY_NOTICE in marker
    assert "Algorithm version:" not in marker
    assert "PRIVATE_CONTEXT_VALUE" not in html
    assert database.read_bytes() == before
