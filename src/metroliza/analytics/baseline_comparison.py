"""Pure current-versus-baseline comparison from caller-supplied sample statistics."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from hashlib import sha256
from math import isfinite
from typing import Literal

from scipy.stats import ttest_ind_from_stats

from .baseline_manifest import (
    MAX_TEXT_LENGTH, BaselineError, BaselineManifest, BaselineRef, BaselineStatus,
    BaselineValidationError, CompatibilityIssue, CompatibilityIssueKind, DatasetDescriptor,
    _pattern, _require_status, _SHA256, _text, check_compatibility, to_json_text,
)

COMPARISON_METHOD_VERSION = 1
_COMPARISON_JSON_LIMIT = 16 * 1024 * 1024  # Includes up to two issue records per characteristic.


class UnresolvedCompatibilityError(BaselineValidationError):
    def __init__(self, issues: tuple[CompatibilityIssue, ...]) -> None:
        self.issues = issues
        labels = ", ".join(f"{issue.characteristic} ({issue.kind})" for issue in issues)
        super().__init__(f"Unresolved compatibility issues: {labels}.")


class ComparisonMismatchError(BaselineError):
    """The stored comparison cannot be reproduced from the supplied inputs and current method."""


@dataclass(frozen=True, slots=True)
class SampleStatistics:
    n: int
    mean: float
    sd: float | None

    def __post_init__(self) -> None:
        if type(self.n) is not int or self.n < 0:
            raise BaselineValidationError("Sample size must be a nonnegative integer.")
        if not isfinite(self.mean):
            raise BaselineValidationError("Sample mean must be finite.")


@dataclass(frozen=True, slots=True)
class CharacteristicStatistics:
    """Both samples and the optional absolute mean-shift band are in the baseline's unit."""

    characteristic: str
    baseline: SampleStatistics
    current: SampleStatistics
    band: float | None = None

    def __post_init__(self) -> None:
        _text(self.characteristic, "characteristic name", MAX_TEXT_LENGTH)
        if self.band is not None and (not isfinite(self.band) or self.band < 0):
            raise BaselineValidationError("Engineering band must be finite and nonnegative.")


@dataclass(frozen=True, slots=True)
class IssueResolution:
    issue: CompatibilityIssue
    decision: Literal["accept_as_equivalent", "exclude"]
    reason: str

    def __post_init__(self) -> None:
        if self.decision not in ("accept_as_equivalent", "exclude"):
            raise BaselineValidationError("Unknown compatibility decision.")
        _text(self.reason, "resolution reason", MAX_TEXT_LENGTH)


@dataclass(frozen=True, slots=True)
class ComparisonInputs:
    """Caller provenance must bind the current dataset and the selected workspace/configuration."""

    manifest: BaselineManifest
    dataset: DatasetDescriptor
    current_provenance_digest: str
    statistics: tuple[CharacteristicStatistics, ...]
    resolutions: tuple[IssueResolution, ...] = ()
    alpha: float = 0.05

    def __post_init__(self) -> None:
        _pattern(self.current_provenance_digest, "current_provenance_digest", _SHA256)
        object.__setattr__(self, "statistics", tuple(self.statistics))
        object.__setattr__(self, "resolutions", tuple(self.resolutions))
        if not 0 < self.alpha < 1:
            raise BaselineValidationError("Alpha must be strictly between zero and one.")


@dataclass(frozen=True, slots=True)
class EngineeringResult:
    verdict: Literal["within_band", "outside_band"]
    band: float
    shift: float


@dataclass(frozen=True, slots=True)
class StatisticalResult:
    label: Literal["difference_detected_at_alpha", "no_difference_detected", "not_assessable"]
    p_value: float | None = None
    shift_in_baseline_sd: float | None = None


@dataclass(frozen=True, slots=True)
class CharacteristicComparison:
    characteristic: str
    unit: str
    engineering: EngineeringResult | None  # None means no engineering threshold supplied.
    statistical: StatisticalResult


@dataclass(frozen=True, slots=True)
class ComparisonResult:
    baseline: BaselineRef
    fingerprint: str
    method_version: int
    alpha: float
    compared: tuple[CharacteristicComparison, ...]
    excluded: tuple[str, ...]

    def to_json_bytes(self) -> bytes:
        return to_json_text(asdict(self), "comparison result", _COMPARISON_JSON_LIMIT).encode("utf-8")


def _resolve(issues: tuple[CompatibilityIssue, ...], resolutions: tuple[IssueResolution, ...]) -> set[str]:
    decisions = {record.issue: record.decision for record in resolutions}
    if len(decisions) != len(resolutions):
        raise BaselineValidationError("Duplicate compatibility resolution.")
    if unresolved := tuple(issue for issue in issues if issue not in decisions):
        raise UnresolvedCompatibilityError(unresolved)
    if decisions.keys() - set(issues):
        raise BaselineValidationError("Stale resolution does not match a current compatibility issue.")
    for issue in issues:
        if issue.kind == CompatibilityIssueKind.MISSING_IN_DATASET and decisions[issue] != "exclude":
            raise BaselineValidationError(f"Missing characteristic {issue.characteristic} must be excluded.")
    return {issue.characteristic for issue, decision in decisions.items() if decision == "exclude"}


def _welch(row: CharacteristicStatistics, shift: float, alpha: float) -> StatisticalResult:
    baseline, current = row.baseline, row.current
    baseline_sd, current_sd = baseline.sd, current.sd
    if min(baseline.n, current.n) < 2 or baseline_sd is None or current_sd is None:
        return StatisticalResult("not_assessable")
    if not all(0 <= sd < float("inf") for sd in (baseline_sd, current_sd)) or baseline_sd == current_sd == 0:
        return StatisticalResult("not_assessable")
    # Welch is invariant to common centering and scaling. Scaling avoids squaring large SDs.
    scale = max(baseline_sd, current_sd)
    _, p = ttest_ind_from_stats(
        shift / scale, current_sd / scale, current.n,
        0.0, baseline_sd / scale, baseline.n, equal_var=False,
    )
    if not isfinite(p):
        return StatisticalResult("not_assessable")
    effect = shift / baseline_sd if baseline_sd else None
    label = "difference_detected_at_alpha" if p < alpha else "no_difference_detected"
    return StatisticalResult(label, float(p), effect if effect is not None and isfinite(effect) else None)


def _compare_characteristic(unit: str, row: CharacteristicStatistics, alpha: float) -> CharacteristicComparison:
    shift = row.current.mean - row.baseline.mean
    if not isfinite(shift):
        raise BaselineValidationError("Mean shift must be finite.")
    engineering = None
    if row.band is not None:
        verdict = "within_band" if abs(shift) <= row.band else "outside_band"
        engineering = EngineeringResult(verdict, row.band, shift)
    return CharacteristicComparison(row.characteristic, unit, engineering, _welch(row, shift, alpha))


def _statistics_payload(row: CharacteristicStatistics) -> dict:
    payload = asdict(row)
    for sample in (payload["baseline"], payload["current"]):
        sd = sample["sd"]
        if sd is not None and not isfinite(sd):
            sample["sd"] = str(sd)  # Keep invalid SDs distinct in canonical JSON.
    return payload


def _fingerprint(inputs: ComparisonInputs, rows: dict[str, CharacteristicStatistics]) -> str:
    payload = {
        "baseline": inputs.manifest.ref,
        "content_digest": inputs.manifest.content_digest,
        "dataset": asdict(inputs.dataset),
        "current_provenance_digest": inputs.current_provenance_digest,
        "statistics": [_statistics_payload(rows[name]) for name in sorted(rows)],
        "resolutions": [asdict(record) for record in sorted(
            inputs.resolutions, key=lambda record: (record.issue.characteristic, record.issue.kind)
        )],
        "alpha": inputs.alpha,
        "method_version": COMPARISON_METHOD_VERSION,
    }
    return sha256(to_json_text(payload, "comparison inputs", _COMPARISON_JSON_LIMIT).encode("utf-8")).hexdigest()


def compare_baseline(inputs: ComparisonInputs) -> ComparisonResult:
    """Compare only after every compatibility issue has been resolved. No conversion is applied."""
    manifest = inputs.manifest
    _require_status(manifest, "compare", BaselineStatus.APPROVED, BaselineStatus.SUPERSEDED)
    excluded = _resolve(check_compatibility(manifest, inputs.dataset).issues, inputs.resolutions)
    units = {item.name: item.unit for item in manifest.characteristics}
    rows = {row.characteristic: row for row in inputs.statistics}
    if len(rows) != len(inputs.statistics) or rows.keys() - units.keys():
        raise BaselineValidationError("Statistics must name unique baseline characteristics.")
    if missing := units.keys() - rows.keys() - excluded:
        raise BaselineValidationError(f"Missing statistics for: {', '.join(sorted(missing))}.")
    compared = tuple(
        _compare_characteristic(unit, rows[name], inputs.alpha)
        for name, unit in units.items() if name not in excluded
    )
    return ComparisonResult(
        manifest.ref, _fingerprint(inputs, rows), COMPARISON_METHOD_VERSION,
        inputs.alpha, compared, tuple(sorted(excluded)),
    )


def verify_comparison(stored: bytes, inputs: ComparisonInputs) -> None:
    """Raise on input, method or output drift against the stored canonical result bytes."""
    try:
        replayed = compare_baseline(inputs).to_json_bytes()
    except BaselineError as exc:
        raise ComparisonMismatchError("The supplied inputs no longer yield a comparison.") from exc
    if stored != replayed:
        raise ComparisonMismatchError("Stored comparison differs from recomputation.")
