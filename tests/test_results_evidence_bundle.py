"""Issue #953. Exercise the history, archive, verification and desktop sharing boundaries."""

from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path, PureWindowsPath
import re
from urllib.parse import unquote, urlsplit
from zipfile import ZipFile, ZipInfo

import pytest

from metroliza.app import analysis_history as history
from metroliza.app.version import RELEASE_VERSION


INDEX = "metroliza-results.json"
RUN = "run-manifest.json"
README = "README.txt"
EXTRACT = "data/sanitized.csv"


@pytest.fixture(autouse=True)
def _enable_private_history(monkeypatch, tmp_path):
    monkeypatch.setattr(history, "history_recording_enabled", lambda: True)
    monkeypatch.setattr(history, "_history_directory", lambda: tmp_path / "history")


def _record(*outputs, **fields):
    return history.record_analysis({"kind": "reports", "artifacts": outputs, **fields})


def _members(path):
    with ZipFile(path) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def _repack(path, members):
    with ZipFile(path, "w") as archive:
        for name, payload in members.items():
            # Keep malformed fixture names verbatim even when ZipInfo normalizes os.sep.
            member = ZipInfo(name)
            member.filename = name
            archive.writestr(member, payload)


def _digest(data):
    return sha256(data).hexdigest()


def test_outputs_only_excludes_private_history_workspace_and_unrelated_dashboard_files(tmp_path, monkeypatch):
    from openpyxl import Workbook

    planted = {
        "password": "fake-password",
        "refresh_token": "fake-refresh",
        "connection_string": "Server=fixture-host-953;Database=fixture-db;UID=test;PWD=fixture",
    }
    monkeypatch.setenv("METROLIZA_OAUTH_TOKEN", "fixture-environment-953")
    source = tmp_path / "raw-measurements.csv"
    source.write_text("id,value\nfixture-measurement-953,12.34", encoding="utf-8")
    (tmp_path / "sample.metroliza-workspace").write_text(json.dumps(planted), encoding="utf-8")
    assets = tmp_path / "charts"
    assets.mkdir()
    (assets / "workspace.json").write_text(json.dumps(planted), encoding="utf-8")
    (assets / "measurements.json").write_bytes(source.read_bytes())
    (assets / "unused.js").write_text("const token = 'dummy-key'", encoding="utf-8")
    (assets / "trend.png").write_bytes(b"synthetic graph")
    dashboard = tmp_path / "dashboard.html"
    dashboard.write_text('<img src="charts/trend.png">', encoding="utf-8")
    workbook = tmp_path / "results.xlsx"
    book = Workbook()
    book.active.append(["Summary", 42])
    book.save(workbook)
    book.close()
    _record(workbook, dashboard, assets, source=source, settings={"workspace": planted})
    saved, = history.recent_analyses()
    members = _members(history.bundle_analysis(saved, tmp_path / "evidence.zip"))
    scanned = [*members.values(), "\n".join(members).encode()]
    with ZipFile(BytesIO(members[workbook.name])) as sheets:
        scanned.extend(sheets.read(name) for name in sheets.namelist())
    for private in (*planted.values(), "fixture-environment-953", "dummy-key",
                    "fixture-measurement-953", source.name, str(tmp_path)):
        assert all(private.encode() not in item for item in scanned)
    assert set(members) == {dashboard.name, workbook.name, "charts/trend.png", README, RUN, INDEX}


def test_cannot_relabel_source_as_a_published_workbook(tmp_path):
    source = tmp_path / "measurements.xlsx"
    source.write_bytes(b"synthetic raw measurements")
    alias = tmp_path / "summary.xlsx"
    os.link(source, alias)
    with pytest.raises(ValueError):
        history.bundle_analysis(_record(alias, source=source), tmp_path / "unsafe.zip")
    assert not (tmp_path / "unsafe.zip").exists()


@pytest.mark.parametrize("suffix", [".html", ".xlsx"])
def test_obvious_embedded_credentials_are_refused_without_echoing_them(tmp_path, suffix):
    from openpyxl import Workbook

    output = tmp_path / f"result{suffix}"
    marker = "fixture-hidden-953"
    if suffix == ".xlsx":
        book = Workbook()
        book.active.append([f"Server=fixture;UID=demo;PWD={marker}"])
        book.save(output)
        book.close()
    else:
        output.write_text(f'<p>Authorization: Bearer {marker}</p>', encoding="utf-8")
    with pytest.raises(ValueError) as rejected:
        history.bundle_analysis(_record(output), tmp_path / "unsafe.zip")
    message = str(rejected.value)
    assert output.name in message and marker not in message
    assert ("password" if suffix == ".xlsx" else "bearer token") in message.lower()
    assert not (tmp_path / "unsafe.zip").exists()


def test_run_hash_precedes_packaging_and_binds_the_saved_output_even_with_same_stat(tmp_path):
    workbook = tmp_path / "result.xlsx"
    workbook.write_bytes(b"first")
    _record(workbook)
    saved, = history.recent_analyses()
    stamp = workbook.stat()
    workbook.write_bytes(b"other")
    os.utime(workbook, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    target = tmp_path / "edited.zip"
    before = set(tmp_path.iterdir())
    with pytest.raises(ValueError, match="changed after export"):
        history.bundle_analysis(saved, target)
    assert set(tmp_path.iterdir()) == before


def test_run_manifest_hashes_verified_independently_of_zip_index(tmp_path):
    workbook = tmp_path / "report.xlsx"
    workbook.write_bytes(b"published summary")
    saved = _record(workbook)
    bundle = history.bundle_analysis(saved, tmp_path / "results.zip")
    members = _members(bundle)
    assert RUN in members
    run = json.loads(members[RUN].decode("utf-8"))
    assert run["run_id"] == saved["run_id"]
    assert run["application_version"] == RELEASE_VERSION
    assert run["method"] == "reports"
    assert run["sha256"] == saved["artifact_sha256"] == {workbook.name: _digest(workbook.read_bytes())}
    index = json.loads(members[INDEX])
    assert index["sha256"] == {n: _digest(p) for n, p in members.items() if n != INDEX}
    assert history.verify_results_bundle(bundle) == "verified"
    members[workbook.name] = b"changed"
    _repack(bundle, members)
    assert history.verify_results_bundle(bundle) == "hash_mismatch"
    index["sha256"][workbook.name] = _digest(members[workbook.name])
    members[INDEX] = json.dumps(index).encode()
    _repack(bundle, members)
    assert history.verify_results_bundle(bundle) == "hash_mismatch"
    del members[workbook.name]
    del index["sha256"][workbook.name]
    members[INDEX] = json.dumps(index).encode()
    _repack(bundle, members)
    assert history.verify_results_bundle(bundle) == "member_mismatch"


def test_old_receipt_remains_browsable_but_cannot_claim_run_hashes(tmp_path):
    output = tmp_path / "old.xlsx"
    output.write_bytes(b"old")
    _record(output)
    path, = (tmp_path / "history").glob("*.json")
    old = json.loads(path.read_bytes())
    for key in ("run_id", "artifact_sha256", "application_version"):
        old.pop(key, None)
    path.write_text(json.dumps(old), encoding="utf-8")
    saved, = history.recent_analyses()
    assert history.result_still_matches(saved, output)
    with pytest.raises(ValueError, match="again"):
        history.bundle_analysis(saved, tmp_path / "old.zip")


def _unpacked_dashboard(tmp_path):
    from PIL import Image
    from metroliza.charts.export_html_dashboard import (
        resolve_html_dashboard_assets_dir, write_export_html_dashboard,
    )

    dashboard = tmp_path / "Wyniki-Łódź.html"
    png = BytesIO()
    Image.new("RGB", (16, 16), "white").save(png, format="PNG")
    png.seek(0)
    result = write_export_html_dashboard(
        output_path=dashboard, assets_dir=resolve_html_dashboard_assets_dir(dashboard),
        sections=[{"header": "Diameter", "charts": [{
            "chart_type": "distribution", "backend": "native", "title": "Diameter",
            "image_buffer": png,
            "payload": {"type": "distribution", "render_mode": "violin", "labels": ["All"],
                        "series": [[9.9, 10.0]], "x_label": "Set", "y_label": "Measurement"},
        }]}],
    )
    assets = Path(result["html_dashboard_assets_path"])
    package = history.bundle_analysis(_record(dashboard, assets), tmp_path / "offline.zip")
    unpacked = tmp_path / "elsewhere"
    with ZipFile(package) as archive:
        archive.extractall(unpacked)
    return dashboard, assets, unpacked


def test_generated_dashboard_unpacks_offline_and_rejects_a_remote_fallback(tmp_path):
    dashboard, assets, unpacked = _unpacked_dashboard(tmp_path)
    markup = (unpacked / dashboard.name).read_text(encoding="utf-8")
    references = re.findall(r'(?:src|href)="([^"]+)"', markup)
    assert any(url.endswith(".png") for url in references)
    assert any(url.endswith(".js") for url in references)
    assert not re.search(r"https?://|//cdn\.", markup, re.I)
    for reference in references:
        if reference.startswith("#"):
            continue
        url = urlsplit(reference)
        assert not url.scheme and not url.netloc and not url.path.startswith("/")
        asset = (unpacked / unquote(url.path)).resolve()
        assert asset.is_relative_to(unpacked) and asset.is_file()
    dashboard.write_text(markup + '<img srcset="//cdn.invalid/chart.png 2x">', encoding="utf-8")
    with pytest.raises(ValueError):
        history.bundle_analysis(_record(dashboard, assets), tmp_path / "remote.zip")


@pytest.mark.parametrize("dependency", ["https://cdn.invalid/font.woff2", "missing.woff2"])
def test_dashboard_stylesheet_dependencies_must_be_local_and_complete(tmp_path, dependency):
    dashboard = tmp_path / "report.html"
    dashboard.write_text('<link rel="stylesheet" href="assets/theme.css">', encoding="utf-8")
    assets = tmp_path / "assets"
    assets.mkdir()
    css = assets / "theme.css"
    (assets / "font.woff2").write_bytes(b"font")
    css.write_text('@font-face { src: url("font.woff2") }', encoding="utf-8")
    valid = history.bundle_analysis(_record(dashboard, assets), tmp_path / "good.zip")
    assert "assets/font.woff2" in _members(valid)
    css.write_text(f'@font-face {{ src: url("{dependency}") }}', encoding="utf-8")
    with pytest.raises(ValueError):
        history.bundle_analysis(_record(dashboard, assets), tmp_path / "bad.zip")
    assert not (tmp_path / "bad.zip").exists()


def test_preview_is_the_exact_plan_and_only_selected_outputs_are_copied(tmp_path, monkeypatch):
    from metroliza.app import evidence_bundle
    from metroliza.exporting.output_publication import OutputConsent

    html = tmp_path / "customer-A.html"
    html.write_text("<h1>Summary</h1>", encoding="utf-8")
    sheets = tmp_path / "other.xlsx"
    sheets.write_bytes(b"other")
    saved = _record(html, sheets, settings={"reference": "private identifier"})
    plan = history.plan_results_bundle(saved, outputs=(html,))
    target = tmp_path / "planned.zip"
    assert not target.exists()
    saved["entries"].clear()
    saved["settings"].clear()
    members = _members(history.bundle_analysis(plan, target))
    assert tuple(members) == plan.names == (html.name, README, RUN, INDEX)
    assert plan.total_bytes == sum(map(len, members.values()))
    assert all(name in plan.preview for name in members)
    assert all(item in plan.preview for item in (
        saved["run_id"], "reports", RELEASE_VERSION, _digest(html.read_bytes()), str(plan.total_bytes),
    ))
    assert "private identifier" not in plan.preview and sheets.name not in plan.preview
    assert json.loads(members[RUN])["sha256"] == {html.name: _digest(html.read_bytes())}
    monkeypatch.setattr(evidence_bundle, "LARGE_BUNDLE_BYTES", plan.total_bytes)
    assert "Large bundle" in plan.preview

    before = target.read_bytes()
    consent = OutputConsent.for_path(target)
    stamp = html.stat()
    html.write_bytes(html.read_bytes().replace(b"Summary", b"Revised"))
    os.utime(html, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    paths = set(tmp_path.iterdir())
    with pytest.raises(ValueError, match="after preview"):
        history.bundle_analysis(plan, target, (consent,))
    assert target.read_bytes() == before and set(tmp_path.iterdir()) == paths


def test_desktop_passes_only_the_accepted_plan_to_publication(tmp_path, monkeypatch, qapplication_session):
    from metroliza.ui import analysis_history_dialog as ui

    output = tmp_path / "Summary.html"
    output.write_text("summary", encoding="utf-8")
    _record(output)
    target = tmp_path / "desktop.zip"
    monkeypatch.setattr(ui.QFileDialog, "getSaveFileName", lambda *a, **kw: (str(target), ""))
    seen = []

    def preview(dialog):
        _finish(dialog._task, qapplication_session)
        seen.append(dialog.plan)
        assert dialog.preview.toPlainText() == dialog.plan.preview
        assert not target.exists()
        return int(len(seen) == 2)

    assert hasattr(ui, "BundlePreviewDialog")
    monkeypatch.setattr(ui.BundlePreviewDialog, "exec", preview)
    window = ui.AnalysisHistoryDialog(None)
    try:
        _finish(window._listing_task, qapplication_session)
        window.pack.click()
        assert not target.exists() and window._task is None
        window.pack.click()
        task = window._task
        assert task.args[0] is seen[-1]
        _finish(task, qapplication_session)
        assert tuple(_members(target)) == seen[-1].names
    finally:
        window.close()


def _finish(task, app):
    assert task is not None and task.wait(5000)
    app.processEvents()


def test_sanitized_extract_requires_explicit_selection_and_is_bound_to_preview(tmp_path, monkeypatch,
                                                                              qapplication_session):
    from metroliza.ui import analysis_history_dialog as ui

    source = tmp_path / "measurements.csv"
    source.write_bytes(b"private\n")
    output = tmp_path / "sheet.xlsx"
    output.write_bytes(b"summary")
    extract = tmp_path / "private-review-name.csv"
    extract.write_text("group,mean\nA,7\n", encoding="utf-8")
    run = _record(output, source=source)
    dialog = ui.BundlePreviewDialog(None, run)
    try:
        _finish(dialog._task, qapplication_session)
        assert not dialog.include_data.isChecked()
        assert "you are responsible" in dialog.include_data.text().lower()
        assert "sanitiz" in dialog.include_data.text().lower()
        assert EXTRACT not in dialog.plan.names
        monkeypatch.setattr(ui.QFileDialog, "getOpenFileName", lambda *a, **kw: ("", ""))
        dialog.include_data.click()
        _finish(dialog._task, qapplication_session)
        assert not dialog.include_data.isChecked() and EXTRACT not in dialog.plan.names
        monkeypatch.setattr(ui.QFileDialog, "getOpenFileName", lambda *a, **kw: (str(extract), ""))
        dialog.include_data.click()
        _finish(dialog._task, qapplication_session)
        selected = dialog.plan
        assert EXTRACT in selected.preview and extract.name in selected.preview
        result = history.bundle_analysis(selected, tmp_path / "with-data.zip")
        members = _members(result)
        assert tuple(members) == selected.names
        assert members[EXTRACT] == extract.read_bytes()
        assert extract.name.encode() not in b"".join(members.values())
        assert history.verify_results_bundle(result) == "verified"
        dialog.include_data.click()
        _finish(dialog._task, qapplication_session)
        assert EXTRACT not in dialog.plan.names
        extract.write_bytes(b"other contents")
        with pytest.raises(ValueError):
            history.bundle_analysis(selected, tmp_path / "changed.zip")
        with pytest.raises(ValueError):
            history.plan_results_bundle(run, sanitized_data=source)
    finally:
        dialog.close()


def test_readme_explains_warnings_sampling_static_layers_and_interpretation_limits(tmp_path):
    output = tmp_path / "report.html"
    output.write_text("<p>Trend</p>", encoding="utf-8")
    saved = _record(output, source=tmp_path / "private.sqlite", source_stamp=[[1, 2, 3, 4], None])
    saved["source_changed_during_run"] = True
    members = _members(history.bundle_analysis(saved, tmp_path / "readme.zip"))
    assert README in members
    text = members[README].decode("utf-8").lower()
    for required in ("warnings", "source changed", "sampling", "static layer", "interpretation limits",
                     "report.html", "verify-results-bundle", "sha-256", "offline", "unencrypted"):
        assert required in text
    assert "private.sqlite" not in text


def test_portable_names_utf8_and_cross_platform_collision_guards(tmp_path):
    output = tmp_path / "Średnica.xlsx"
    output.write_bytes(b"synthetic")
    bundle = history.bundle_analysis(_record(output), tmp_path / "portable.zip")
    with ZipFile(bundle) as archive:
        assert archive.getinfo(output.name).flag_bits & 0x800
        for name in archive.namelist():
            assert not PureWindowsPath(name).drive and not name.startswith("/") and "\\" not in name
            assert not any(PureWindowsPath(part).is_reserved() for part in name.split("/"))
        assert output.name in json.loads(archive.read(INDEX).decode("utf-8"))["sha256"]
    for names in (["CON.xlsx"], ["dir/Lpt1.png"], ["name./file.js"], ["x?/x.js"], ["C:/a.html"],
                  ["../a.js"], ["/root.xlsx"], ["one\\two.js"], ["A.xlsx", "a.xlsx"],
                  ["a/one.css", "A/two.css"], ["a", "a/file"], ["é.xlsx", "e\u0301.xlsx"]):
        members = dict.fromkeys(names, b"example")
        members[INDEX] = json.dumps({"version": 2, "sha256": {n: _digest(b) for n, b in members.items()}}).encode()
        _repack(bundle, members)
        assert history.verify_results_bundle(bundle) == "invalid", names
    if os.name != "nt":
        reserved = tmp_path / "NUL.xlsx"
        reserved.write_bytes(b"synthetic")
        with pytest.raises(ValueError):
            history.bundle_analysis(_record(reserved), tmp_path / "reserved.zip")
        assert not (tmp_path / "reserved.zip").exists()


def test_referenced_assets_cannot_import_raw_json_or_private_files_through_a_receipt(tmp_path):
    html = tmp_path / "report.html"
    html.write_text('<script src="assets/measurements.json"></script>', encoding="utf-8")
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "measurements.json").write_text('{"raw": [1,2,3]}', encoding="utf-8")
    with pytest.raises(ValueError):
        history.bundle_analysis(_record(html, assets), tmp_path / "unsafe.zip")
    html.write_text("<h1>Overview</h1>", encoding="utf-8")
    saved = _record(html)
    private = tmp_path / "settings.json"
    private.write_bytes(b"synthetic settings")
    saved["entries"] = [(html.name, str(private), history._file_stamp(private))]
    with pytest.raises(ValueError):
        history.bundle_analysis(saved, tmp_path / "wrong.zip")


@pytest.mark.parametrize("markup", [
    '<base href="https://cdn.invalid/">',
    '<video poster="https://cdn.invalid/x.png"></video>',
    '<style>body { background:url(//cdn.invalid/trend.png) }</style>',
    '<script>fetch("https://cdn.invalid/data")</script>',
    '<img src="data:image/png;base64,QQ==" onerror="this.src=\'https://cdn.invalid/a.png\'">',
])
def test_external_dashboard_dependencies_block_publication(tmp_path, markup):
    dashboard = tmp_path / "results.html"
    dashboard.write_text(markup, encoding="utf-8")
    with pytest.raises(ValueError):
        history.bundle_analysis(_record(dashboard), tmp_path / "results.zip")
    assert not (tmp_path / "results.zip").exists()


def test_desktop_records_large_output_hashes_off_the_gui_thread(tmp_path, monkeypatch, qapplication_session):
    from PyQt6.QtCore import QSettings, QThread
    from metroliza.ui import detached_threads
    from metroliza.ui.main_window import MainWindow
    from metroliza.ui.ui_preferences import UiPreferences

    output = tmp_path / "large.xlsx"
    output.write_bytes(b"synthetic summary" * 100_000)
    settings = QSettings(str(tmp_path / "history.ini"), QSettings.Format.IniFormat)
    window = MainWindow("synthetic", None, ui_preferences=UiPreferences(settings))
    observed = []
    digest = history._recorded_digests

    def observe(entries):
        observed.append(QThread.currentThread() == qapplication_session.thread())
        return digest(entries)

    monkeypatch.setattr(history, "_recorded_digests", observe)
    try:
        prior = set(detached_threads.running_threads())
        window._record_analysis({"kind": "reports", "artifacts": [output]})
        for task in set(detached_threads.running_threads()) - prior:
            _finish(task, qapplication_session)
        assert observed == [False]
        saved, = history.recent_analyses()
        assert saved["artifact_sha256"] == {output.name: _digest(output.read_bytes())}
    finally:
        window.close()
        qapplication_session.processEvents()


def test_reindexing_cannot_add_an_unselected_extract_or_drop_a_selected_one(tmp_path):
    output = tmp_path / "report.xlsx"
    output.write_bytes(b"summary")
    extract = tmp_path / "reviewed.csv"
    extract.write_bytes(b"metric,mean\nA,1\n")
    saved = _record(output)
    for selected in (None, extract):
        plan = history.plan_results_bundle(saved, sanitized_data=selected)
        target = history.bundle_analysis(plan, tmp_path / f"results-{selected is None}.zip")
        members = _members(target)
        if selected is None:
            members[EXTRACT] = extract.read_bytes()
        else:
            del members[EXTRACT]
        hashes = {name: _digest(data) for name, data in members.items() if name != INDEX}
        members[INDEX] = json.dumps({"version": 2, "sha256": hashes}).encode()
        _repack(target, members)
        assert history.verify_results_bundle(target) == "member_mismatch"


def test_readme_distinguishes_reported_sampling_and_static_images_from_unknown_coverage(tmp_path):
    dashboard = tmp_path / "industrial.html"
    dashboard.write_text('<p>Plot shows 10 randomly sampled points from 40.</p>'
                         '<img src="data:image/png;base64,QQ==">', encoding="utf-8")
    bundle = history.bundle_analysis(_record(dashboard), tmp_path / "sampled.zip")
    text = _members(bundle)[README].decode()
    assert "A dashboard reports sampled points." in text
    assert "Static images are included." in text
    dashboard.write_text("<h1>Overview</h1>", encoding="utf-8")
    other = history.bundle_analysis(_record(dashboard), tmp_path / "unknown.zip")
    text = _members(other)[README].decode()
    assert "A dashboard reports sampled points." not in text
    assert "Static images are included." not in text
    assert "coverage is unknown" in text
