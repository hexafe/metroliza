"""Pure current-versus-baseline comparison from caller-supplied sample statistics.

Both samples' statistics and any engineering band must be in the baseline's unit.
Standard deviations must be sample SDs (ddof=1).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime
from hashlib import sha256
from math import isfinite
from numbers import Real
from typing import Literal, TYPE_CHECKING

from scipy.stats import ttest_ind_from_stats

from .baseline_manifest import (
    MAX_TEXT_LENGTH, BaselineError, BaselineManifest, BaselineRef, BaselineStatus,
    BaselineValidationError, CompatibilityIssue, CompatibilityIssueKind, DatasetDescriptor,
    _data_range_payload, _pattern, _require_status, _SHA256, _text, check_compatibility, to_json_text,
)

if TYPE_CHECKING:
    from hexafe_groupstats import DescriptiveStats

COMPARISON_METHOD_VERSION = 3
_COMPARISON_JSON_LIMIT = 16 * 1024 * 1024  # Includes characteristic and dataset-wide issue records.
_DATASET_WIDE_ISSUE_KINDS = frozenset({
    CompatibilityIssueKind.SCHEMA_FINGERPRINT_CHANGED,
    CompatibilityIssueKind.ANALYSIS_METHOD_CHANGED,
    CompatibilityIssueKind.ANALYSIS_METHOD_VERSION_CHANGED,
})


class UnresolvedCompatibilityError(BaselineValidationError):
    def __init__(self, issues: tuple[CompatibilityIssue, ...]) -> None:
        self.issues = issues
        labels = ", ".join(f"{issue.characteristic} ({issue.kind})" for issue in issues)
        super().__init__(f"Unresolved compatibility issues: {labels}.")


class ComparisonMismatchError(BaselineError):
    """The stored comparison cannot be reproduced from the supplied inputs and current method."""


class UnitChangeResolutionError(BaselineValidationError):
    """A characteristic with a changed unit can only be excluded."""


def _finite_float(value: object, name: str, *, nonnegative: bool = False) -> float:
    requirement = "a finite nonnegative real number" if nonnegative else "a finite real number"
    if isinstance(value, bool) or not isinstance(value, Real):
        raise BaselineValidationError(f"{name} must be {requirement}.")
    try:
        normalized = float(value) + 0.0
    except (OverflowError, TypeError, ValueError) as exc:
        raise BaselineValidationError(f"{name} must be {requirement}.") from exc
    if not isfinite(normalized) or (nonnegative and value < 0):
        raise BaselineValidationError(f"{name} must be {requirement}.")
    return normalized


@dataclass(frozen=True, slots=True)
class SampleStatistics:
    n: int
    mean: float
    sd: float | None

    @classmethod
    def from_descriptive_stats(cls, stats: DescriptiveStats) -> SampleStatistics:
        """Project the shared Groupstats sample count, mean and sample SD."""
        return cls(stats.n, stats.mean, stats.std)

    def __post_init__(self) -> None:
        if isinstance(self.n, bool) or not isinstance(self.n, int) or self.n < 1:
            raise BaselineValidationError("Sample size must be a positive integer.")
        object.__setattr__(self, "mean", _finite_float(self.mean, "Sample mean"))
        if self.sd is not None:
            object.__setattr__(self, "sd", _finite_float(self.sd, "Sample SD", nonnegative=True))


@dataclass(frozen=True, slots=True)
class CharacteristicStatistics:
    """Both samples and the optional absolute mean-shift band are in the baseline's unit."""

    characteristic: str
    baseline: SampleStatistics
    current: SampleStatistics
    band: float | None = None

    def __post_init__(self) -> None:
        _text(self.characteristic, "characteristic name", MAX_TEXT_LENGTH)
        if self.band is not None:
            object.__setattr__(self, "band", _finite_float(self.band, "Engineering band", nonnegative=True))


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

    @classmethod
    def from_analysis(
        cls, manifest: BaselineManifest, dataset: DatasetDescriptor, current_provenance_digest: str,
        current: Mapping[str, DescriptiveStats], *, bands: Mapping[str, float] | None = None,
        resolutions: tuple[IssueResolution, ...] = (), alpha: float = 0.05,
    ) -> ComparisonInputs:
        """Rebuild inputs from a portable sample summary and one selected group per characteristic."""
        summary = manifest.embedded_summary
        if summary is None:
            raise BaselineValidationError("Replay from saved statistics requires a portable baseline sample summary.")
        bands = bands or {}
        excluded, _, _ = _resolve(check_compatibility(manifest, dataset).issues, resolutions)
        rows = []
        for item in manifest.characteristics:
            name = item.name
            if name in excluded:
                continue
            try:
                baseline_sample = SampleStatistics(**summary[name])
                current_sample = SampleStatistics.from_descriptive_stats(current[name])
            except (KeyError, TypeError) as exc:
                raise BaselineValidationError(f"Missing or invalid sample statistics for {name}.") from exc
            rows.append(CharacteristicStatistics(name, baseline_sample, current_sample, bands.get(name)))
        return cls(manifest, dataset, current_provenance_digest, tuple(rows), resolutions, alpha)

    def __post_init__(self) -> None:
        _pattern(self.current_provenance_digest, "current_provenance_digest", _SHA256)
        object.__setattr__(self, "statistics", tuple(self.statistics))
        object.__setattr__(self, "resolutions", tuple(self.resolutions))
        alpha = _finite_float(self.alpha, "Alpha")
        if not 0 < alpha < 1:
            raise BaselineValidationError("Alpha must be strictly between zero and one.")
        object.__setattr__(self, "alpha", alpha)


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
    baseline: SampleStatistics
    current: SampleStatistics
    shift: float
    resolutions: tuple[IssueResolution, ...]


@dataclass(frozen=True, slots=True)
class DatasetIdentity:
    """Local identity and supplied data coverage for one comparison input."""

    dataset_fingerprint: str | None
    schema_fingerprint: str | None
    data_from: datetime | None
    data_through: datetime | None

    def to_payload(self) -> dict[str, str | None]:
        return {
            "dataset_fingerprint": self.dataset_fingerprint,
            "schema_fingerprint": self.schema_fingerprint,
            **_data_range_payload(self.data_from, self.data_through),
        }


@dataclass(frozen=True, slots=True)
class ComparisonResult:
    baseline: BaselineRef
    fingerprint: str
    method_version: int
    alpha: float
    compared: tuple[CharacteristicComparison, ...]
    excluded: tuple[str, ...]
    excluded_resolutions: tuple[IssueResolution, ...]
    extra_characteristics: tuple[str, ...]
    dataset_resolutions: tuple[IssueResolution, ...] = ()
    baseline_dataset: DatasetIdentity = field(kw_only=True)
    current_dataset: DatasetIdentity = field(kw_only=True)

    def to_json_bytes(self) -> bytes:
        payload = asdict(self)
        payload["baseline_dataset"] = self.baseline_dataset.to_payload()
        payload["current_dataset"] = self.current_dataset.to_payload()
        return to_json_text(payload, "comparison result", _COMPARISON_JSON_LIMIT).encode("utf-8")


def _resolve(
    issues: tuple[CompatibilityIssue, ...], resolutions: tuple[IssueResolution, ...]
) -> tuple[set[str], dict[str, list[IssueResolution]], tuple[IssueResolution, ...]]:
    records = {record.issue: record for record in resolutions}
    if len(records) != len(resolutions):
        raise BaselineValidationError("Duplicate compatibility resolution.")
    if unresolved := tuple(issue for issue in issues if issue not in records):
        raise UnresolvedCompatibilityError(unresolved)
    if records.keys() - set(issues):
        raise BaselineValidationError("Stale resolution does not match a current compatibility issue.")
    excluded: set[str] = set()
    by_characteristic: dict[str, list[IssueResolution]] = {}
    dataset_resolutions: list[IssueResolution] = []
    for issue in issues:
        record = records[issue]
        if issue.kind in _DATASET_WIDE_ISSUE_KINDS:
            if record.decision == "exclude":
                raise BaselineValidationError(
                    "This dataset-wide change cannot be excluded. "
                    "Accept it as equivalent with a reason or use a matching baseline."
                )
            dataset_resolutions.append(record)
            continue
        name = issue.characteristic
        by_characteristic.setdefault(name, []).append(record)
        if record.decision == "exclude":
            excluded.add(name)
        elif issue.kind == CompatibilityIssueKind.MISSING_IN_DATASET:
            raise BaselineValidationError(f"Missing characteristic {name} must be excluded.")
        elif issue.kind == CompatibilityIssueKind.UNIT_CHANGED:
            raise UnitChangeResolutionError(
                f"Unit change for {name} requires conversion. The characteristic must be excluded."
            )
    return excluded, by_characteristic, tuple(sorted(dataset_resolutions, key=lambda record: record.issue.kind))


def _welch(row: CharacteristicStatistics, shift: float, alpha: float) -> StatisticalResult:
    baseline, current = row.baseline, row.current
    baseline_sd, current_sd = baseline.sd, current.sd
    if min(baseline.n, current.n) < 2 or baseline_sd is None or current_sd is None:
        return StatisticalResult("not_assessable")
    if baseline_sd == current_sd == 0:
        return StatisticalResult("not_assessable")
    # Welch is invariant to common centering and scaling. Scaling avoids squaring large SDs.
    scale = max(baseline_sd, current_sd)
    _, p = ttest_ind_from_stats(
        shift / scale, current_sd / scale, current.n,
        0.0, baseline_sd / scale, baseline.n, equal_var=False,
    )
    if not isfinite(p):
        raise BaselineValidationError("Welch test did not produce a finite p-value.")
    effect = shift / baseline_sd if baseline_sd else None
    label = "difference_detected_at_alpha" if p < alpha else "no_difference_detected"
    return StatisticalResult(label, float(p), effect if effect is not None and isfinite(effect) else None)


def _compare_characteristic(
    unit: str, row: CharacteristicStatistics, alpha: float, resolutions: tuple[IssueResolution, ...]
) -> CharacteristicComparison:
    shift = row.current.mean - row.baseline.mean
    if not isfinite(shift):
        raise BaselineValidationError("Mean shift must be finite.")
    engineering = None
    if row.band is not None:
        verdict = "within_band" if abs(shift) <= row.band else "outside_band"
        engineering = EngineeringResult(verdict, row.band, shift)
    return CharacteristicComparison(
        row.characteristic, unit, engineering, _welch(row, shift, alpha),
        row.baseline, row.current, shift, resolutions,
    )


def _fingerprint(inputs: ComparisonInputs, rows: dict[str, CharacteristicStatistics]) -> str:
    dataset = asdict(inputs.dataset)
    dataset.update(_data_range_payload(inputs.dataset.data_from, inputs.dataset.data_through))
    payload = {
        "baseline": inputs.manifest.ref,
        "content_digest": inputs.manifest.content_digest,
        "dataset": dataset,
        "current_provenance_digest": inputs.current_provenance_digest,
        "statistics": [asdict(rows[name]) for name in sorted(rows)],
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
    compatibility = check_compatibility(manifest, inputs.dataset)
    excluded, characteristic_resolutions, dataset_resolutions = _resolve(compatibility.issues, inputs.resolutions)
    units = {item.name: item.unit for item in manifest.characteristics}
    rows = {row.characteristic: row for row in inputs.statistics}
    if len(rows) != len(inputs.statistics) or rows.keys() - units.keys():
        raise BaselineValidationError("Statistics must name unique baseline characteristics.")
    if missing := units.keys() - rows.keys() - excluded:
        raise BaselineValidationError(f"Missing statistics for: {', '.join(sorted(missing))}.")
    compared = tuple(
        _compare_characteristic(unit, rows[name], inputs.alpha, tuple(characteristic_resolutions.get(name, ())))
        for name, unit in units.items() if name not in excluded
    )
    excluded_names = tuple(sorted(excluded))
    dataset = inputs.dataset
    return ComparisonResult(
        manifest.ref, _fingerprint(inputs, rows), COMPARISON_METHOD_VERSION, inputs.alpha, compared,
        excluded_names, tuple(record for name in excluded_names for record in characteristic_resolutions[name]),
        compatibility.extra_characteristics, dataset_resolutions,
        baseline_dataset=DatasetIdentity(
            manifest.dataset_fingerprint, manifest.schema_fingerprint, manifest.data_from, manifest.data_through,
        ),
        current_dataset=DatasetIdentity(
            dataset.dataset_fingerprint, dataset.schema_fingerprint, dataset.data_from, dataset.data_through,
        ),
    )


def verify_comparison(stored: bytes, inputs: ComparisonInputs) -> None:
    """Raise on input, method or output drift against the stored canonical result bytes."""
    try:
        replayed = compare_baseline(inputs).to_json_bytes()
    except BaselineError as exc:
        raise ComparisonMismatchError("The supplied inputs no longer yield a comparison.") from exc
    if stored != replayed:
        raise ComparisonMismatchError("Stored comparison differs from recomputation.")
