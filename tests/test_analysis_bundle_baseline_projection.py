from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
from types import SimpleNamespace
import zipfile
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from metroliza.analytics.baseline_manifest import (
    BaselineCharacteristic,
    BaselineDataMode,
    BaselineTransitionError,
    approve,
    create_draft,
    dump_baseline_manifest,
    mark_superseded,
    project_for_sharing,
    retire,
    revise,
)
from metroliza.app import analysis_history as history


INDEX_NAME = "metroliza-results.json"
WORKBOOK = b"synthetic workbook contents"
BASELINE_ID = "a" * 32
BASELINE_NAME = f"baselines/{BASELINE_ID}-v1.json"
NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


@pytest.fixture
def receipt(tmp_path, monkeypatch):
    monkeypatch.setattr(history, "history_recording_enabled", lambda: True)
    workbook = tmp_path / "sample.xlsx"
    workbook.write_bytes(WORKBOOK)
    return history.record_analysis(
        {"kind": "reports", "artifacts": [workbook]}, directory=tmp_path / "history"
    )


@pytest.fixture
def draft():
    return create_draft(
        baseline_id=BASELINE_ID,
        creator="Synthetic Creator",
        data_mode=BaselineDataMode.PORTABLE,
        dataset_fingerprint="b" * 64,
        schema_fingerprint="c" * 64,
        characteristics=(BaselineCharacteristic("Średnica", "mm", "diameter-map"),),
        analysis_method="capability",
        analysis_method_version=2,
        embedded_summary={"Średnica": {"mean": 10.25, "n": 50}},
        now=NOW,
    )


def _approve(draft):
    return approve(draft, approver="Synthetic Approver", now=NOW)


def test_legacy_zip_still_verifies_and_default_keeps_output_bytes_without_baselines(tmp_path, receipt, monkeypatch):
    # Construct the original ZIP independently of the current writer.
    timestamp = (2026, 12, 1, 0, 0, 0)
    monkeypatch.setattr(zipfile, "time", SimpleNamespace(time=lambda: 0, localtime=lambda _: timestamp))
    legacy_index = {"version": 1, "sha256": {"sample.xlsx": sha256(WORKBOOK).hexdigest()}}
    legacy = BytesIO()
    with ZipFile(legacy, "w", compression=ZIP_DEFLATED, compresslevel=3) as archive:
        with archive.open("sample.xlsx", "w", force_zip64=True) as member:
            member.write(WORKBOOK)
        archive.writestr(INDEX_NAME, json.dumps(legacy_index, indent=2))

    original = tmp_path / "legacy.zip"
    original.write_bytes(legacy.getvalue())
    assert history.verify_results_bundle(original) is history.BundleVerification.VERIFIED
    result = history.bundle_analysis(receipt, tmp_path / "default.zip")

    with ZipFile(result) as archive:
        assert archive.namelist() == ["sample.xlsx", "README.txt", "run-manifest.json", INDEX_NAME]
        assert archive.read("sample.xlsx") == WORKBOOK
        assert json.loads(archive.read("run-manifest.json"))["sha256"] == legacy_index["sha256"]
        assert json.loads(archive.read(INDEX_NAME)) == {
            "version": 2,
            "sha256": {name: sha256(archive.read(name)).hexdigest() for name in archive.namelist()[:-1]},
        }


def test_opt_in_writes_only_safe_projections_and_indexes_each_version(tmp_path, receipt, draft):
    first = _approve(draft)
    second = _approve(revise(first, creator="Synthetic Creator", now=NOW))
    superseded = mark_superseded(first, successor=second)
    second_name = f"baselines/{BASELINE_ID}-v2.json"

    result = history.bundle_analysis(
        receipt, tmp_path / "shared.zip", baseline_manifests=(superseded, second)
    )

    with ZipFile(result) as archive:
        expected = {
            "sample.xlsx": WORKBOOK,
            BASELINE_NAME: project_for_sharing(superseded),
            second_name: project_for_sharing(second),
        }
        assert archive.namelist() == [*expected, "README.txt", "run-manifest.json", INDEX_NAME]
        assert {name: archive.read(name) for name in expected} == expected
        assert set(json.loads(archive.read("run-manifest.json"))["sha256"]) == {"sample.xlsx"}
        projection = json.loads(archive.read(BASELINE_NAME))
        assert projection["characteristics"][0]["name"] == "Średnica"
        assert projection["superseded_by"] == [BASELINE_ID, 2]
        assert {"embedded_summary", "dataset_fingerprint", "creator", "approver"}.isdisjoint(projection)
        assert json.loads(archive.read(INDEX_NAME)) == {
            "version": 2,
            "sha256": {name: sha256(archive.read(name)).hexdigest() for name in archive.namelist()[:-1]},
        }
    assert history.verify_results_bundle(result) is history.BundleVerification.VERIFIED


@pytest.mark.parametrize("status", ["draft", "retired", "duplicate"])
def test_refused_baselines_leave_no_bundle_or_staging_file(tmp_path, receipt, draft, status, monkeypatch):
    approved = _approve(draft)
    refused = {"draft": draft, "retired": retire(approved, now=NOW), "duplicate": approved}[status]
    error = ValueError if status == "duplicate" else BaselineTransitionError
    contents_before = set(tmp_path.iterdir())

    def forbid_staging(*args, **kwargs):
        pytest.fail("A refused baseline must be detected before staging begins")

    monkeypatch.setattr(history.tempfile, "NamedTemporaryFile", forbid_staging)
    with pytest.raises(error, match=status):
        history.bundle_analysis(
            receipt, tmp_path / "refused.zip", baseline_manifests=(approved, refused)
        )

    assert set(tmp_path.iterdir()) == contents_before


def test_projection_payloads_share_the_bundle_metadata_budget(tmp_path, receipt, draft, monkeypatch):
    first = _approve(draft)
    second = _approve(revise(first, creator="Synthetic Creator", now=NOW))
    budget = len(project_for_sharing(first)) + len(project_for_sharing(second)) - 1
    monkeypatch.setattr(history, "_MAX_BUNDLE_METADATA_BYTES", budget)
    contents_before = set(tmp_path.iterdir())

    with pytest.raises(ValueError, match="metadata size limit"):
        history.bundle_analysis(receipt, tmp_path / "oversized.zip", baseline_manifests=(first, second))

    assert set(tmp_path.iterdir()) == contents_before


def test_projection_does_not_replace_a_missing_dashboard_resource(tmp_path, draft, monkeypatch):
    monkeypatch.setattr(history, "history_recording_enabled", lambda: True)
    dashboard = tmp_path / "sample.html"
    dashboard.write_text(f'<script src="{BASELINE_NAME}"></script>', encoding="utf-8")
    receipt = history.record_analysis(
        {"kind": "reports", "artifacts": [dashboard]}, directory=tmp_path / "history"
    )
    target = tmp_path / "missing-resource.zip"
    with pytest.raises(ValueError, match="resource is missing"):
        history.bundle_analysis(receipt, target, baseline_manifests=(_approve(draft),))
    assert not target.exists()


@pytest.mark.parametrize(
    ("change", "update_index", "expected"),
    [
        (lambda baseline: b"tampered", False, history.BundleVerification.HASH_MISMATCH),
        (lambda baseline: b"{bad json", True, history.BundleVerification.INVALID),
        (dump_baseline_manifest, True, history.BundleVerification.INVALID),
        (lambda baseline: _change_version(baseline, 999), True, history.BundleVerification.INVALID),
        (lambda baseline: _change_version(baseline, True), True, history.BundleVerification.INVALID),
        (lambda baseline: project_for_sharing(baseline, include_summaries=True), True, history.BundleVerification.INVALID),
        (lambda baseline: _change_field(baseline, "baseline_id", "d" * 32), True, history.BundleVerification.INVALID),
        (lambda baseline: _change_field(baseline, "version", 2), True, history.BundleVerification.INVALID),
        (lambda baseline: project_for_sharing(baseline) + b" " * 1024, True, history.BundleVerification.INVALID),
    ],
)
def test_verifier_checks_projection_checksum_and_format(
    tmp_path, receipt, draft, monkeypatch, change, update_index, expected,
):
    baseline = _approve(draft)
    result = history.bundle_analysis(receipt, tmp_path / "shared.zip", baseline_manifests=(baseline,))
    with ZipFile(result) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    index = json.loads(members[INDEX_NAME])
    payload = change(baseline)
    if update_index:
        index["sha256"][BASELINE_NAME] = sha256(payload).hexdigest()
    members[BASELINE_NAME] = payload
    members[INDEX_NAME] = json.dumps(index).encode("utf-8")
    with ZipFile(result, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)

    monkeypatch.setattr(history, "_MAX_BUNDLE_METADATA_BYTES", 1024)
    assert history.verify_results_bundle(result) is expected


def _change_version(baseline, version):
    projection = json.loads(project_for_sharing(baseline))
    projection["projection_version"] = version
    return json.dumps(projection).encode("utf-8")


def _change_field(baseline, field, value):
    projection = json.loads(project_for_sharing(baseline))
    projection[field] = value
    return json.dumps(projection).encode("utf-8")
