"""Display indexed Markdown from the verified offline resources only."""

import posixpath
import re

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QTextCursor, QTextDocument
from PyQt6.QtWidgets import QDialog, QLabel, QPushButton, QTextBrowser, QVBoxLayout

from metroliza.app.offline_manual import (
    MANUAL_INDEX, OfflineManual, SourceManual, manual_link_options, packaged_offline_manual,
)
from metroliza.shared.docs_links import github_blob_url
from metroliza.ui.ui_foundation import apply_metroliza_theme, configure_window_size


class _ManualDocument(QTextDocument):
    def loadResource(self, resource_type, url):
        # Links are handled below. Markdown must never load external or file resources itself.
        return None


class OfflineManualDialog(QDialog):
    def __init__(self, parent, manual: OfflineManual | SourceManual):
        super().__init__(parent)
        self.setWindowTitle("Offline user manual")
        configure_window_size(self, minimum=(520, 360), initial=(820, 640))
        self._manual = manual
        self._page = MANUAL_INDEX
        self.browser = QTextBrowser(self)
        self.browser.setDocument(_ManualDocument(self.browser))
        self.browser.setOpenLinks(False)
        self.browser.setOpenExternalLinks(False)
        self.browser.anchorClicked.connect(self._follow)
        self.status = QLabel(self)
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.status.hide()
        identity = manual.provenance
        changed = " (local changes)" if identity.dirty else ""
        build = QLabel(f"{identity.release_label} · {identity.git_sha}{changed}", self)
        build.setTextFormat(Qt.TextFormat.PlainText)
        build.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        build.setWordWrap(True)
        index = QPushButton("Manual index", self)
        index.clicked.connect(lambda: self._show_page(MANUAL_INDEX))
        layout = QVBoxLayout(self)
        layout.addWidget(index, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(build)
        layout.addWidget(self.browser, 1)
        layout.addWidget(self.status)
        apply_metroliza_theme(self)
        self._show_page(MANUAL_INDEX)

    def _show_page(self, page: str) -> bool:
        try:
            markdown = self._manual.markdown(page)
        except (OSError, ValueError, RuntimeError):
            self._show_unavailable()
            return False
        features = QTextDocument.MarkdownFeature
        self.browser.document().setMarkdown(markdown, features.MarkdownDialectGitHub | features.MarkdownNoHTML)
        self.browser.moveCursor(QTextCursor.MoveOperation.Start)
        self.status.hide()
        self._page = page
        return True

    def _show_unavailable(self, message="This page is unavailable offline."):
        self.status.setText(message)
        self.status.show()

    def _follow(self, url):
        if not url.isRelative() or url.authority() or url.hasQuery():
            self._show_unavailable()
            return
        target = url.path()
        if target:
            target = posixpath.normpath(posixpath.join(posixpath.dirname(self._page), target))
            if target == "group_analysis/user_manual.pdf":
                guide = github_blob_url(
                    "docs/user_manual/group_analysis/user_manual.md", **manual_link_options(self._manual.provenance),
                )
                self._show_unavailable(f"Find the printable PDF in the online Group Analysis manual.\n{guide}")
                return
            if not self._show_page(target):
                return
        if url.fragment():
            self._select_heading(url.fragment())

    def show_section(self, page: str, anchor: str) -> bool:
        """Resolve a registered page relative to the manual root, never the last link."""
        return self._show_page(page) and self._select_heading(anchor)

    def _select_heading(self, anchor):
        block = self.browser.document().begin()
        while block.isValid():
            if block.blockFormat().headingLevel():
                slug = re.sub(r"[^\w -]", "", block.text().strip().lower()).replace(" ", "-")
                if slug == anchor:
                    self.browser.setTextCursor(QTextCursor(block))
                    self.browser.ensureCursorVisible()
                    return True
            block = block.next()
        self._show_unavailable("This section is unavailable offline.")
        return False


def add_offline_manual_action(parent, help_menu) -> None:
    action = help_menu.addAction("Offline user manual…")
    action.setVisible(False)

    def open_manual():
        manual = packaged_offline_manual()
        if manual is not None:
            OfflineManualDialog(parent, manual).exec()

    help_menu.aboutToShow.connect(lambda: action.setVisible(packaged_offline_manual() is not None))
    action.triggered.connect(open_manual)
