"""Pair a Qt control's availability with the reason for the current restriction."""


def normal_tooltip(control) -> str:
    """Read the normal tip, including any shortcut, without a temporary restriction."""
    tip = control.toolTip()
    previous = control.property("metrolizaAvailabilityHelp")
    if previous and (tip == previous[0] or tip.startswith(previous[0] + "\n")):
        return previous[1]
    return tip


def set_normal_tooltip(control, tip: str) -> None:
    """Allow a new shortcut or caption while preserving a disabled reason."""
    previous = control.property("metrolizaAvailabilityHelp")
    if previous:
        reason, _, status = previous
        control.setProperty("metrolizaAvailabilityHelp", (reason, tip, status))
        tip = f"{reason}\n{tip}" if tip and tip != reason else reason
    control.setToolTip(tip)


def availability_reason(control) -> str:
    """Return the recorded restriction even when another hint owns the status bar."""
    previous = control.property("metrolizaAvailabilityHelp") if hasattr(control, "property") else None
    return previous[0] if previous else ""


def _fallback_reason(control) -> str:
    previous = availability_reason(control)
    if previous:
        return previous
    # Only use captions. Calling text() on an input could expose its contents.
    label = control.accessibleName() if hasattr(control, "accessibleName") else ""
    if not label and hasattr(control, "inherits"):
        if control.inherits("QAbstractButton") or control.inherits("QAction"):
            label = control.text()
        elif control.inherits("QMenu"):
            label = control.title()
    if label:
        return f"Complete the required inputs to use {label}."
    return "Complete the required inputs before continuing."


def set_available(control, enabled: bool, reason: str = "") -> None:
    """Preserve normal help and shortcut hints through repeated enable/disable cycles."""
    # Static omissions are checked by the UI inventory. A blank runtime
    # message must never turn a disabled action into an exception in a Qt slot.
    if not enabled and not (reason or "").strip():
        reason = _fallback_reason(control)
    if hasattr(control, "setEnabled"):
        control.setEnabled(enabled)
    else:
        control.setDisabled(not enabled)
    if hasattr(control, "toolTip") and hasattr(control, "setStatusTip"):
        _update_help(control, enabled, reason)
    if hasattr(control, "menuAction"):
        _update_help(control.menuAction(), enabled, reason)


def _update_help(control, enabled, reason):
    previous = control.property("metrolizaAvailabilityHelp")
    if enabled and not previous:
        return
    tip, status = normal_tooltip(control), control.statusTip()
    if previous and status == previous[0]:
        status = previous[2]
    if enabled:
        control.setProperty("metrolizaAvailabilityHelp", None)
        control.setToolTip(tip)
        control.setStatusTip(status)
        return
    control.setProperty("metrolizaAvailabilityHelp", (reason, tip, status))
    control.setStatusTip(reason)
    set_normal_tooltip(control, tip)
    # QAction tips are hidden in menus by default.
    if hasattr(control, "associatedObjects"):
        for host in control.associatedObjects():
            if hasattr(host, "setToolTipsVisible"):
                host.setToolTipsVisible(True)
