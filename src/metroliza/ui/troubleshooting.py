"""Add local support links without changing a message box's text, result or buttons."""

from PyQt6.QtCore import QEvent, QObject, Qt
from PyQt6.QtWidgets import QGridLayout, QLabel, QMessageBox, QWidget


def add_troubleshooting_link(box: QMessageBox) -> None:
    from metroliza.ui.help_menu import open_manual

    if box.icon() not in (QMessageBox.Icon.Warning, QMessageBox.Icon.Critical):
        return
    layout = box.layout()
    if not isinstance(layout, QGridLayout) or box.findChild(QLabel, "troubleshootingLink"):
        return
    # Keep diagnostic text (including paths and markup) out of this link.
    link = QLabel(
        '<a href="troubleshooting">Troubleshooting</a><br>'
        'For a local bundle, choose Help → Report a problem… → Save diagnostic ZIP…',
        box,
    )
    link.setObjectName("troubleshootingLink")
    link.setWordWrap(True)
    link.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
    link.setOpenExternalLinks(False)
    link.linkActivated.connect(lambda _url: open_manual(box, "troubleshooting"))
    layout.addWidget(link, layout.rowCount(), 0, 1, layout.columnCount())
    link.show()


class _ErrorHelp(QObject):
    """Observe only this workflow's own dialogs, including Qt's static warning/critical helpers."""

    def eventFilter(self, owner, event):
        if event.type() == QEvent.Type.ChildPolished:
            child = event.child()
            if isinstance(child, QMessageBox):
                child.installEventFilter(self)
        elif event.type() == QEvent.Type.Show and isinstance(owner, QMessageBox):
            add_troubleshooting_link(owner)
        return False


def attach_error_help(owner: QWidget) -> None:
    if isinstance(owner, QWidget) and not hasattr(owner, "_error_help"):
        owner._error_help = _ErrorHelp(owner)
        owner.installEventFilter(owner._error_help)
