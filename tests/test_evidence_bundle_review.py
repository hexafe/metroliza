"""Regression coverage for the #953 recipient and sender review."""

import json
from types import SimpleNamespace
import zipfile

import pytest

from metroliza.app import analysis_history as history
from tests.test_results_evidence_bundle import INDEX, README, RUN, _digest, _members, _record, _repack


@pytest.fixture(autouse=True)
def _history(monkeypatch, tmp_path):
    monkeypatch.setattr(history, "history_recording_enabled", lambda: True)
    monkeypatch.setattr(history, "_history_directory", lambda: tmp_path / "history")


def _indexed(path, files, version):
    hashes = {name: _digest(data) for name, data in files.items()}
    _repack(path, {**files, INDEX: json.dumps({"version": version, "sha256": hashes}).encode()})


def test_backslash_fixture_survives_windows_zipinfo_normalization(tmp_path, monkeypatch):
    path = tmp_path / "windows.zip"
    name = r"one\two.js"
    # Exercise the actual fixture writer with Windows separators even on Linux.
    with monkeypatch.context() as patch:
        patch.setattr(zipfile, "os", SimpleNamespace(**{**vars(zipfile.os), "sep": "\\"}))
        _indexed(path, {name: b"example"}, 1)
        with zipfile.ZipFile(path) as archive:
            assert archive.infolist()[0].orig_filename == name
        assert history.verify_results_bundle(path) == "invalid"


def test_legacy_index_accepts_nonportable_but_safe_members(tmp_path):
    path = tmp_path / "legacy.zip"
    names = ("what?.html", "a<>|.xlsx", "tail.", "space ", "CON.xlsx", "é.js", "e\u0301.js")
    _indexed(path, dict.fromkeys(names, b"example"), 1)
    assert history.verify_results_bundle(path) == "verified"


@pytest.mark.parametrize("removed", [(README,), (RUN,), (README, RUN)])
def test_new_index_requires_readme_and_run_even_after_reindexing(tmp_path, removed):
    output = tmp_path / "report.xlsx"
    output.write_bytes(b"summary")
    path = history.bundle_analysis(_record(output), tmp_path / "results.zip")
    members = _members(path)
    version = json.loads(members.pop(INDEX))["version"]
    for member in removed:
        del members[member]
    _indexed(path, members, version)
    assert history.verify_results_bundle(path) == "member_mismatch"
    assert version == 2
    if len(removed) == 2:
        _indexed(path, members, 1)
        assert history.verify_results_bundle(path) == "verified"


def test_report_prose_does_not_trigger_credential_filter(tmp_path):
    output = tmp_path / "summary.html"
    output.write_text("<p>Server: line A. A token: the batch identifier.</p>", encoding="utf-8")
    assert output.name in history.plan_results_bundle(_record(output)).names


@pytest.mark.parametrize("text,kind", [
    ("password=fake-sample-secret", "password"),
    ("Server=demo;UID=demo;PWD=fake-sample-secret", "password"),
    ("Authorization: Bearer fake-sample-secret", "bearer"),
    ('{"refresh_token": "fake-sample-secret"}', "token"),
    ('{"client_secret": "fake-sample-secret"}', "secret"),
    ("postgresql://demo:fake-sample-secret@db.invalid/sample", "password"),
    ("api_key=fake-sample-secret", "key"),
])
def test_credential_error_identifies_file_and_kind_only(tmp_path, text, kind):
    output = tmp_path / "summary.html"
    output.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError) as error:
        history.plan_results_bundle(_record(output))
    message = str(error.value)
    assert output.name in message and kind in message.lower()
    assert "fake-sample-secret" not in message and str(tmp_path) not in message


def test_credential_warning_for_selected_csv_names_local_file_only(tmp_path):
    output = tmp_path / "report.xlsx"
    output.write_bytes(b"summary")
    csv = tmp_path / "review.csv"
    csv.write_bytes(b"group,mean\npassword=fake-sample-secret,7\n")
    with pytest.raises(ValueError) as error:
        history.plan_results_bundle(_record(output), sanitized_data=csv)
    message = str(error.value)
    assert csv.name in message and "password" in message
    assert "fake-sample-secret" not in message and str(tmp_path) not in message


def test_credential_in_filename_is_not_echoed(tmp_path):
    output = tmp_path / "token=fake-sample-secret.xlsx"
    output.write_bytes(b"summary")
    with pytest.raises(ValueError) as error:
        history.plan_results_bundle(_record(output))
    message = str(error.value)
    assert "token" in message and "filename" in message and "fake-sample-secret" not in message


@pytest.mark.parametrize("suffix,reference", [
    ("js", "ws://demo.invalid/live"),
    ("js", "wss://demo.invalid/live"),
    ("css", "ftp://demo.invalid/font"),
    ("css", "//[::1]/font"),
    ("js", "//[::1]/script"),
])
def test_remote_literals_in_script_and_stylesheet_assets(tmp_path, suffix, reference):
    output = tmp_path / "report.html"
    assets = tmp_path / "assets"
    assets.mkdir()
    asset = assets / f"theme.{suffix}"
    markup = ('<script src="assets/theme.js"></script>' if suffix == "js"
              else '<link rel="stylesheet" href="assets/theme.css">')
    output.write_text(markup, encoding="utf-8")
    content = f'const url = "{reference}"' if suffix == "js" else f':root {{ --font: "{reference}" }}'
    asset.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="not local"):
        history.plan_results_bundle(_record(output, assets))


def test_history_disables_preview_for_legacy_receipt_only(tmp_path, monkeypatch, qapplication_session):
    from metroliza.ui import analysis_history_dialog as ui
    from tests.test_results_evidence_bundle import _finish

    output = tmp_path / "report.xlsx"
    output.write_bytes(b"summary")
    run = _record(output)
    old = run.copy()
    old.pop("artifact_sha256")
    listing = history.AnalysisListing((old, run))
    monkeypatch.setattr(ui, "_load_history", lambda *_: listing)
    previews = []
    monkeypatch.setattr(ui.BundlePreviewDialog, "exec", lambda self: previews.append(self))
    dialog = ui.AnalysisHistoryDialog(None)
    try:
        _finish(dialog._listing_task, qapplication_session)
        assert not dialog.pack.isEnabled()
        assert dialog.pack.toolTip() == "Run the analysis again to create a verifiable bundle"
        dialog.pack.click()
        assert not previews
        dialog.runs.setCurrentRow(1)
        assert dialog.pack.isEnabled() and dialog.pack.toolTip() == ""
    finally:
        dialog.close()


def test_csv_encoding_error_and_local_name_in_preview(tmp_path):
    output = tmp_path / "report.xlsx"
    output.write_bytes(b"summary")
    run = _record(output)
    csv = tmp_path / "local.csv"
    csv.write_bytes(b"group,mean\n\xc3")
    with pytest.raises(ValueError, match="UTF-8 CSV") as error:
        history.plan_results_bundle(run, sanitized_data=csv)
    assert not isinstance(error.value, UnicodeDecodeError)
    csv.write_bytes(b"group,mean\nA,7\n")
    preview = history.plan_results_bundle(run, sanitized_data=csv).preview
    assert "local.csv" in preview and "name excluded" not in preview


def test_readme_explains_installed_app_and_unsigned_legacy_limit(tmp_path):
    output = tmp_path / "report.xlsx"
    output.write_bytes(b"summary")
    plan = history.plan_results_bundle(_record(output))
    readme = dict(plan.generated)[README].decode()
    assert "installed" in readme and "File > Verify results bundle" in readme
    assert "version 1" in readme and "unsigned" in readme


def test_unpacked_dashboard_loads_offline_without_network_or_errors(tmp_path):
    import shutil
    from urllib.parse import urlsplit
    from tests.test_results_evidence_bundle import _unpacked_dashboard

    playwright = pytest.importorskip("playwright.sync_api")
    browser_path = shutil.which("chromium")
    if not browser_path:
        pytest.skip("Explicit host Chromium is required")
    dashboard, _, unpacked = _unpacked_dashboard(tmp_path)
    requests, errors = [], []

    def route_local(route):
        if urlsplit(route.request.url).scheme == "file":
            route.continue_()
        else:
            route.abort()

    with playwright.sync_playwright() as driver:
        context = driver.chromium.launch_persistent_context(
            tmp_path / "profile", executable_path=browser_path, headless=True, chromium_sandbox=True,
            offline=True, service_workers="block", accept_downloads=False, timeout=15000,
        )
        try:
            context.route("**/*", route_local)
            context.on("request", lambda request: requests.append(request.url))
            page = context.new_page()
            page.on("websocket", lambda socket: requests.append(socket.url))
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
            page.goto((unpacked / dashboard.name).as_uri(), wait_until="networkidle", timeout=15000)
            assert requests and all(urlsplit(url).scheme == "file" for url in requests)
            assert not errors
            assert page.evaluate("typeof Plotly === 'object'")
        finally:
            context.close()


@pytest.mark.parametrize("name", [
    "", "/root", "dir/", "dir//name", "./chart", "../chart", "dir/../chart", "C:/file",
    "dir/name.", "space /name", "CON.xlsx", "dir/LPt1.png", "aux", "é" * 128,
    *(f"dir/bad{char}name" for char in '\x00\x01\x1f\x7f<>:"\\|?*\u202a\u202e\u2066\u2069'),
])
def test_validate_member_names_rejects_nonportable_components(name):
    from metroliza.app.bundle_resources import validate_member_names

    with pytest.raises(ValueError, match="not portable"):
        validate_member_names([name])


@pytest.mark.parametrize("names", [
    ("same", "same"), ("file", "FILE"), ("é", "e\u0301"), ("a", "a/file"), ("a/file", "a"),
    ("a/one", "A/two"), ("é/one", "e\u0301/two"), ("dir/x", "dir/X"),
])
def test_validate_member_names_rejects_file_and_directory_collisions(names):
    from metroliza.app.bundle_resources import validate_member_names

    with pytest.raises(ValueError, match="conflicting"):
        validate_member_names(names)


def test_validate_member_names_accepts_shared_directories_and_255_byte_component():
    from metroliza.app.bundle_resources import validate_member_names

    validate_member_names(["dir/łódź.html", "dir/other.xlsx", "dir/" + "é" * 127 + "x"])


@pytest.mark.parametrize("names", [
    ("../escape",), ("nested/./file",), ("a//b",), ("/root",), ("C:/drive",),
    ("file:stream",), ("case", "CASE"),
])
def test_legacy_index_keeps_path_safety_and_duplicate_guards(tmp_path, names):
    path = tmp_path / "unsafe.zip"
    _indexed(path, dict.fromkeys(names, b"example"), 1)
    assert history.verify_results_bundle(path) == "invalid"


@pytest.mark.parametrize("kind", ["duplicate", "symlink"])
def test_legacy_index_rejects_duplicate_members_and_symlinks(tmp_path, kind):
    import stat

    path = tmp_path / "unsafe.zip"
    payload = b"target"
    entry = zipfile.ZipInfo("chart.js")
    with zipfile.ZipFile(path, "w") as archive:
        if kind == "symlink":
            entry.create_system = 3
            entry.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(entry, payload)
        else:
            archive.writestr(entry, payload)
            with pytest.warns(UserWarning, match="Duplicate name"):
                archive.writestr(entry.filename, payload)
        archive.writestr(INDEX, json.dumps({"version": 1, "sha256": {entry.filename: _digest(payload)}}))
    assert history.verify_results_bundle(path) == "invalid"
