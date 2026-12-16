"""Reviewed, in-package v1 extensions. No dynamic callables or renderer dependencies."""

from dataclasses import dataclass
from hashlib import sha256
from itertools import chain
import json
import math
import statistics


class ExtensionError(ValueError):
    """Stable diagnostic category with a safe message for the operator."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def require_interface(kind: str, version: object) -> None:
    supported = (1, 2) if kind == "parser" else (1,)
    if type(version) is not int or version not in supported:
        choices = " or ".join(map(str, supported))
        raise ExtensionError("unsupported_interface", f"Unsupported {kind} interface version. Use integer {choices}.")


@dataclass(frozen=True, slots=True)
class Extension:
    kind: str
    id: str
    version: str | None
    sha256: str | None
    interface_version: int | None = 1
    assumptions: tuple[str, ...] = ()


def _bundled(kind, name, assumptions):
    # The digest identifies the reviewed method/spec manifest, not the application binary.
    definition = json.dumps([kind, name, "1.0.0", 1, assumptions], separators=(",", ":")).encode()
    return Extension(kind, name, "1.0.0", sha256(definition).hexdigest(), 1, assumptions)


_ANALYSIS = _bundled("analysis", "pooled-descriptive", (
    "One metric, comparable units, finite eligible values, equal weight per observation.",
    "Sample SD uses N-1. Missing for N < 2 or unrepresentable spread.",
))
_REPORT = _bundled("report", "combined-sample", (
    "Table: n, mean, std, min, max. Range chart: min, mean, max. No imputation.",
))


def discover_extensions() -> tuple[Extension, ...]:
    """The complete reviewed catalog for this build. Parser discovery uses list_plugins()."""
    return _ANALYSIS, _REPORT


def _require_selected(extension: Extension, requested_id: str, version: int) -> None:
    require_interface(extension.kind, version)
    if type(requested_id) is not str or requested_id != extension.id:
        raise ExtensionError("unknown_extension", f"Unknown {extension.kind} extension. Select {extension.id}.")


@dataclass(frozen=True, slots=True)
class AnalysisRequest:
    # The compact alternative is an immutable block of native binary64 observations.
    groups: tuple[tuple[float, ...] | bytes, ...]
    interface_version: int = 1
    method_id: str = _ANALYSIS.id


@dataclass(frozen=True, slots=True)
class AnalysisResult:
    n: int
    mean: float | None
    std: float | None
    min: float | None
    max: float | None
    method: Extension = _ANALYSIS

    def as_payload(self) -> dict[str, int | float | None]:
        validate_result(self)
        return {key: getattr(self, key) for key in _FIELDS}


_FIELDS = ("n", "mean", "std", "min", "max")


def _finite(value):
    return type(value) is float and math.isfinite(value)


def _observations(group):
    if type(group) is bytes and len(group) % 8 == 0:
        return memoryview(group).cast("d")
    if type(group) is tuple:
        return group
    raise ExtensionError("invalid_request", "Invalid request group. Supply finite float tuples or packed doubles.")


def _valid_summary(result):
    if type(result.n) is not int or result.n < 0:
        return False
    if not result.n:
        return all(value is None for value in (result.min, result.mean, result.max, result.std))
    if not all(map(_finite, (result.min, result.mean, result.max))):
        return False
    if not result.min <= result.mean <= result.max:
        return False
    if result.n == 1:
        return result.min == result.max and result.std is None
    return result.std is None or (_finite(result.std) and result.std >= 0)


def validate_result(result: AnalysisResult) -> None:
    if type(result) is not AnalysisResult or result.method is not _ANALYSIS or not _valid_summary(result):
        raise ExtensionError("invalid_result", "Invalid pooled analysis result. Check method, count and finite bounds.")


def _extrema(groups):
    # The Reports adapter supplies packed native doubles. Keep tuples and the
    # standard-library fallback usable without loading any scientific packages.
    if all(isinstance(group, memoryview) for group in groups):
        try:
            import numpy as np
        except ImportError:
            pass
        else:
            arrays = tuple(np.frombuffer(group, dtype=np.float64) for group in groups if group)
            bounds = np.array([(array.min(), array.max()) for array in arrays])
            if not np.isfinite(bounds).all():
                raise ExtensionError("invalid_request", "Supply only finite float observations.")
            return float(bounds[:, 0].min()), float(bounds[:, 1].max())
    if not all(map(_finite, chain.from_iterable(groups))):
        raise ExtensionError("invalid_request", "Invalid request. Supply only finite float observations.")
    return min(chain.from_iterable(groups)), max(chain.from_iterable(groups))


def analyze(request: AnalysisRequest) -> AnalysisResult:
    """Run the approved pooled descriptive method on already selected observations."""
    if type(request) is not AnalysisRequest or type(request.groups) is not tuple:
        raise ExtensionError("invalid_request", "Expected an immutable analysis request.")
    _require_selected(_ANALYSIS, request.method_id, request.interface_version)
    groups = tuple(_observations(group) for group in request.groups)
    n = sum(map(len, groups))
    if not n:
        return AnalysisResult(0, None, None, None, None)
    low, high = _extrema(groups)
    mean = statistics.mean(chain.from_iterable(groups))
    sd = None
    if n > 1:
        try:
            sd = statistics.stdev(chain.from_iterable(groups))
        except OverflowError:
            # Even finite measurements can have an unrepresentable sample SD.
            pass
    result = AnalysisResult(n, mean, sd, low, high)
    validate_result(result)
    return result


@dataclass(frozen=True, slots=True)
class TableSpec:
    columns: tuple[str, ...]
    values: tuple[int | float | None, ...]


@dataclass(frozen=True, slots=True)
class ChartSpec:
    series: tuple[str, ...]
    values: tuple[float | None, ...]


@dataclass(frozen=True, slots=True)
class ReportSection:
    title: str
    table: TableSpec
    chart: ChartSpec
    extension: Extension = _REPORT


def project_section(
    result: AnalysisResult, *, interface_version: int = 1, report_id: str = _REPORT.id,
) -> ReportSection:
    """Only field references are projected. There is no expression or raw-sample input."""
    _require_selected(_REPORT, report_id, interface_version)
    validate_result(result)
    return ReportSection(
        "Combined sample",
        TableSpec(_FIELDS, tuple(getattr(result, key) for key in _FIELDS)),
        ChartSpec(("min", "mean", "max"), (result.min, result.mean, result.max)),
    )


def section_from_payload(summary: dict) -> ReportSection:
    """Adapt the existing Group Analysis metric without accepting extra result fields."""
    if type(summary) is not dict or summary.keys() != set(_FIELDS):
        raise ExtensionError("invalid_result", "Expected the five pooled analysis result fields.")
    return project_section(AnalysisResult(**summary))
