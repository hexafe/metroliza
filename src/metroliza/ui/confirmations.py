
from metroliza.shared.path_checks import path_exists
"""Conservative defaults for actions that discard data or local settings."""


def confirm_output_replacement(parent, *targets) -> bool:
    """Check the final names, including extensions supplied by the workflow."""
    from html import escape

    existing = [escape(str(path)) for path in targets if path and path_exists(path)]
    if not existing:
        return True
    return confirm_change(
        parent, "Replace existing files?",
        "<p>Saving will overwrite the previous contents of these files.</p>"
        + "<br>".join(existing) + "<p>Continue?</p>",
    )


def confirm_change(parent, title: str, consequence: str) -> bool:
    from PyQt6 import sip
    from PyQt6.QtWidgets import QMessageBox, QWidget

    owner = parent if isinstance(parent, QWidget) else None
    answer = QMessageBox.question(
        owner, title, consequence,
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
    )
    return answer == QMessageBox.StandardButton.Yes and (owner is None or not sip.isdeleted(owner))
