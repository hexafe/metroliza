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


def comparison_report_rows(result: ComparisonResult) -> list[tuple[str, str | int]]:
    """Build the provenance and comparison rows used by both Reports outputs."""
    rows: list[tuple[str, str | int]] = list(comparison_export_rows(result))
    rows.append(("Alpha", str(result.alpha)))
    for row in result.compared:
        label = f"{row.characteristic} · "
        rows.extend((
            (f"{label}Unit", row.unit),
            (f"{label}Baseline sample size", row.baseline.n),
            (f"{label}Current sample size", row.current.n),
            (f"{label}Baseline mean", f"{row.baseline.mean:.6g}"),
            (f"{label}Current mean", f"{row.current.mean:.6g}"),
            (f"{label}Baseline sample SD", f"{row.baseline.sd:.6g}" if row.baseline.sd is not None else "unavailable"),
            (f"{label}Current sample SD", f"{row.current.sd:.6g}" if row.current.sd is not None else "unavailable"),
            (f"{label}Mean shift", f"{row.shift:.6g}"),
            (f"{label}Statistical result", row.statistical.label.replace("_", " ")),
        ))
        if row.statistical.p_value is not None:
            p_value = row.statistical.p_value
            rows.append((f"{label}Welch p-value", "< 0.0001" if p_value < 0.0001 else f"{p_value:.4g}"))
        if row.engineering is not None:
            rows.extend((
                (f"{label}Engineering band", f"{row.engineering.band:.6g}"),
                (f"{label}Engineering verdict", row.engineering.verdict.replace("_", " ")),
            ))
    rows.extend(("Excluded characteristic", name) for name in result.excluded)
    rows.extend(("Current-only characteristic", name) for name in result.extra_characteristics)
    return rows
