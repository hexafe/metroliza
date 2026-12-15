"""Focus and sizing for the Reports → Export workflow."""
import weakref

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QObject, Qt
from PyQt6.QtWidgets import QApplication, QFormLayout, QFrame, QHBoxLayout, QScrollArea, QWidget


def restore_focus(target, *, closing=None):
    """Return to the invoker without taking focus from a different active workflow."""
    if not isinstance(target, QWidget) or sip.isdeleted(target) or not target.isVisible() or not target.isEnabled():
        return
    owner = target.window()
    allowed = (None, closing, owner)
    if QApplication.activeModalWidget() not in allowed or QApplication.activeWindow() not in allowed:
        return
    owner.activateWindow()
    target.setFocus(Qt.FocusReason.OtherFocusReason)


class _DialogFocus(QObject):
    def __init__(self, dialog, invoker):
        super().__init__(dialog)
        self.invoker = weakref.ref(invoker)
        dialog.installEventFilter(self)

    def eventFilter(self, dialog, event):
        # Apply hides a reusable scope editor without emitting QDialog.finished.
        if event.type() == QEvent.Type.Hide and not dialog.isMinimized():
            restore_focus(self.invoker(), closing=dialog)
        return False


def return_focus_on_close(dialog, invoker):
    if not isinstance(dialog, QWidget) or not isinstance(invoker, QWidget):
        return
    if not hasattr(dialog, "_workflow_focus"):
        dialog._workflow_focus = _DialogFocus(dialog, invoker)
    else:
        dialog._workflow_focus.invoker = weakref.ref(invoker)


def action_footer(secondary, *actions):
    """Wrap the trailing actions below the secondary button when captions need more room."""
    trailing = QHBoxLayout()
    # Qt compares the two column widths without the inter-column gap when
    # deciding to wrap. Include the gap in the trailing row's own minimum.
    trailing.addSpacing(8)
    trailing.addStretch(1)
    for button in actions:
        trailing.addWidget(button)
    footer = QFormLayout()
    footer.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
    # Keep the secondary action at the leading edge on every style.
    footer.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
    footer.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    footer.setHorizontalSpacing(0)
    footer.setVerticalSpacing(8)
    trailing.setSpacing(8)
    footer.addRow(secondary, trailing)
    return footer


class WorkflowBody(QWidget):
    """Keep wrapped labels readable without forcing flexible lists to their preferred height."""

    def minimumSizeHint(self):
        size = super().minimumSizeHint()
        if self.layout() and self.layout().hasHeightForWidth():
            # A wrapped status chip's unconstrained minimum assumes a narrow
            # label even when the form has the full viewport width available.
            size.setHeight(0)
        return size

    def heightForWidth(self, width):
        layout = self.layout()
        if not layout or not layout.hasHeightForWidth():
            return super().heightForWidth(width)
        return min(layout.minimumHeightForWidth(width), layout.minimumSize().height())


class _WorkflowScroll(QScrollArea):
    def __init__(self):
        super().__init__()
        QApplication.instance().focusChanged.connect(self._reveal_focus)

    def _reveal_focus(self, previous, current):
        # Native Tab scrolling only follows the caret in an editor. A shortcut
        # can also jump from the far edge of the form without a Tab event.
        if current is None or not self.widget() or not self.widget().isAncestorOf(current):
            return
        if current.window() is not self.window() or not self.isVisible():
            return
        center = current.mapTo(self.widget(), current.rect().center())
        self.ensureVisible(
            center.x(), center.y(),
            min(current.width() // 2 + 4, self.viewport().width() // 2),
            min(current.height() // 2 + 4, self.viewport().height() // 2),
        )


def scrollable_body(content, name):
    """Allow the natural layout minimum to exceed a compact window at large fonts."""
    area = _WorkflowScroll()
    area.setAccessibleName(name)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setWidgetResizable(True)
    area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    area.setWidget(content)
    return area
