"""Display rows for baseline comparison provenance."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from metroliza.analytics.baseline_comparison import ComparisonResult, DatasetIdentity


def _data_through_range(identity: DatasetIdentity) -> str:
    payload = identity.to_payload()
    start, end = payload["data_from"], payload["data_through"]
    if start is None and end is None:
        return "unknown"
    return f"{start or 'unknown'} to {end or 'unknown'}"


def comparison_export_rows(result: ComparisonResult) -> list[tuple[str, str]]:
    """Return display-ready label/value pairs from a computed comparison."""
    baseline, current = result.baseline_dataset, result.current_dataset
    return [
        ("Baseline ID", result.baseline.baseline_id),
        ("Baseline version", str(result.baseline.version)),
        ("Comparison method version", str(result.method_version)),
        ("Baseline dataset", baseline.dataset_fingerprint or "unknown"),
        ("Baseline data range", _data_through_range(baseline)),
        ("Current dataset", current.dataset_fingerprint or "unknown"),
        ("Current data range", _data_through_range(current)),
    ]
