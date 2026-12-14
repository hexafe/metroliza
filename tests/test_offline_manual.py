"""Exercise the identity-bound manual data and its real Qt navigation."""

from hashlib import sha256
import json
from pathlib import Path
import shutil

import pytest

from metroliza.app import offline_manual
from metroliza.app.build_provenance import BuildProvenance, load_build_provenance
from scripts.build_offline_manual import collect_offline_manual


@pytest.fixture
def packaged_manual(tmp_path, monkeypatch):
    source = tmp_path / "checkout/docs/user_manual"
    source.mkdir(parents=True)
    (source / "README.md").write_text(
        "# User Manual\n\n[Read the page](nested/page.md#detail)\n\n[Source notes](../project.md)\n",
        encoding="utf-8",
    )
    (source / "nested").mkdir()
    (source / "nested/page.md").write_text("# Detail\n\nExample instructions.", encoding="utf-8")
    (source / "cover.png").write_bytes(b"not a Markdown page")
    (source.parent / "project.md").write_text("developer material", encoding="utf-8")
    return _stage_package(tmp_path / "checkout", tmp_path, monkeypatch)


def _stage_package(checkout, tmp_path, monkeypatch):
    package = tmp_path / "package"
    app = package / "metroliza/app"
    app.mkdir(parents=True)
    provenance_file = app / "build_provenance.json"
    provenance = BuildProvenance("0.8.0-dev.42", "a" * 40, True, "2026-01-01T00:00:00Z", "pyinstaller", "3.11")
    provenance_file.write_text(json.dumps(provenance.to_mapping()), encoding="utf-8")
    datas = collect_offline_manual(checkout, tmp_path / "staging", str(provenance_file))
    for filename, destination in datas:
        output = package / destination / Path(filename).name
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(filename, output)
    monkeypatch.setattr(offline_manual, "__file__", str(app / "offline_manual.py"))
    monkeypatch.setattr(offline_manual, "load_build_provenance", lambda: load_build_provenance(provenance_file))
    monkeypatch.setattr(offline_manual, "runtime_mode", lambda: "frozen")
    return app / offline_manual.MANUAL_DIRECTORY, provenance


def test_staged_manual_has_matching_build_identity_and_only_manual_paths(packaged_manual):
    directory, provenance = packaged_manual
    manifest_path = directory / offline_manual.MANUAL_MANIFEST
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["build"] == {"release_label": "0.8.0-dev.42", "git_sha": "a" * 40, "dirty": True}
    assert set(manifest["files"]) == {"README.md", "nested/page.md"}
    for name, digest in manifest["files"].items():
        assert sha256((directory / name).read_bytes()).hexdigest() == digest
    assert offline_manual.packaged_offline_manual().provenance == provenance
    manifest["build"]["git_sha"] = "b" * 40
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert offline_manual.packaged_offline_manual() is None


def test_unverified_index_or_unlisted_path_cannot_be_opened(packaged_manual, monkeypatch):
    directory, _ = packaged_manual
    manual = offline_manual.packaged_offline_manual()
    with pytest.raises(ValueError):
        manual.markdown("../project.md")
    (directory / "nested/page.md").write_text("modified", encoding="utf-8")
    with pytest.raises(ValueError, match="hash mismatch"):
        manual.markdown("nested/page.md")
    (directory / "README.md").write_text("modified", encoding="utf-8")
    assert offline_manual.packaged_offline_manual() is None
    monkeypatch.setattr(offline_manual, "runtime_mode", lambda: "source")
    assert offline_manual.packaged_offline_manual() is None


def test_qt_index_navigation_stays_in_the_bundled_manual(packaged_manual, qapplication_session, monkeypatch, tmp_path):
    from PyQt6.QtCore import QUrl
    from PyQt6.QtGui import QDesktopServices, QImage, QTextDocument
    from PyQt6.QtWidgets import QMenu, QWidget

    from metroliza.ui import offline_manual_dialog

    def unexpected_open(*args):
        pytest.fail("Offline help opened the desktop browser")

    monkeypatch.setattr(QDesktopServices, "openUrl", unexpected_open)
    dialogs = []
    monkeypatch.setattr(offline_manual_dialog.OfflineManualDialog, "exec", lambda dialog: dialogs.append(dialog))
    owner = QWidget()
    menu = QMenu(owner)
    offline_manual_dialog.add_offline_manual_action(owner, menu)
    (action,) = menu.actions()
    assert not action.isVisible()
    menu.aboutToShow.emit()
    assert action.isVisible()
    action.trigger()
    (dialog,) = dialogs
    assert "User Manual" in dialog.browser.toPlainText()
    unlisted_image = tmp_path / "not_doc_asset.png"
    image = QImage(1, 1, QImage.Format.Format_RGB32)
    image.fill(0)
    assert image.save(str(unlisted_image))
    assert dialog.browser.document().resource(
        QTextDocument.ResourceType.ImageResource, QUrl.fromLocalFile(str(unlisted_image)),
    ) is None
    dialog.browser.anchorClicked.emit(QUrl("nested/page.md#detail"))
    assert "Example instructions" in dialog.browser.toPlainText()
    assert dialog.browser.textCursor().block().text() == "Detail"
    for outside in ("../../project.md", "https://example.invalid/"):
        dialog.browser.anchorClicked.emit(QUrl(outside))
        assert "Example instructions" in dialog.browser.toPlainText()
        assert not dialog.status.isHidden()
        assert "unavailable offline" in dialog.status.text()
    (packaged_manual[0] / "manifest.json").unlink()
    menu.aboutToShow.emit()
    assert not action.isVisible()


def test_qt_printable_pdf_links_keep_the_current_page(tmp_path, monkeypatch, qapplication_session):
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QDesktopServices, QTextCursor
    from PyQt6.QtTest import QTest

    from metroliza.ui.offline_manual_dialog import OfflineManualDialog

    checkout = Path(__file__).resolve().parents[1]
    directory, _ = _stage_package(checkout, tmp_path, monkeypatch)

    def unexpected_open(*args):
        pytest.fail("Printable PDF link opened the desktop browser")

    monkeypatch.setattr(QDesktopServices, "openUrl", unexpected_open)
    dialog = OfflineManualDialog(None, offline_manual.packaged_offline_manual())
    dialog.show()
    qapplication_session.processEvents()

    def click_link(label, target):
        cursor = dialog.browser.document().find(label)
        assert not cursor.isNull()
        cursor.setPosition(cursor.selectionStart() + 1, QTextCursor.MoveMode.MoveAnchor)
        dialog.browser.setTextCursor(cursor)
        dialog.browser.ensureCursorVisible()
        qapplication_session.processEvents()
        point = dialog.browser.cursorRect(cursor).center()
        assert dialog.browser.anchorAt(point) == target
        QTest.mouseClick(dialog.browser.viewport(), Qt.MouseButton.LeftButton, pos=point)

    def check_pdf(label, target):
        previous_page = dialog.browser.toPlainText()
        click_link(label, target)
        assert dialog.browser.toPlainText() == previous_page
        assert not dialog.status.isHidden()
        assert "printable PDF" in dialog.status.text()
        build = dialog._manual.provenance
        assert (f"/blob/{build.git_sha}/docs/user_manual/group_analysis/user_manual.md"
                f"?version={build.release_label}") in dialog.status.text()

    try:
        check_pdf("Printable PDF", "group_analysis/user_manual.pdf")
        click_link("Group Analysis guide", "group_analysis/README.md")
        check_pdf("user_manual.pdf", "user_manual.pdf")
        click_link("user_manual.md", "user_manual.md")
        check_pdf("user_manual.pdf", "user_manual.pdf")
    finally:
        dialog.close()

    manifest = json.loads((directory / offline_manual.MANUAL_MANIFEST).read_text(encoding="utf-8"))
    assert all(name.endswith(".md") for name in manifest["files"])
    assert not list(directory.rglob("*.pdf"))
