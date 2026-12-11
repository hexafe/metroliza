"""Operator-facing wording for saved realtime alert configuration."""


def detector_configuration_lines(
    algorithm_version: int | None,
    configuration_revision: str | None,
    *,
    unreadable: bool = False,
) -> tuple[str, ...]:
    if algorithm_version is None:
        if unreadable:
            return ("Saved detector configuration could not be read.",)
        return ("detector configuration not recorded (alert saved by an older version)",)
    revision = (
        f"Configuration revision (SHA-256): {configuration_revision}"
        if configuration_revision
        else "Configuration revision: unavailable"
    )
    return (f"Algorithm version: {algorithm_version}", revision)
