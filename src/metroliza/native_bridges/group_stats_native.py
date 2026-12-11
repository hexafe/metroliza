"""Helpers for fast group-stats numeric coercion with optional native acceleration."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import numpy as np
from metroliza.shared.env_utils import env_choice
from metroliza.shared.runtime_backend_policy import should_prefer_python_backend_in_auto_mode

try:
    from _metroliza_group_stats_native import coerce_sequence_to_float64 as _native_coerce_sequence_to_float64  # type: ignore
except Exception:  # pragma: no cover - optional native module
    _native_coerce_sequence_to_float64 = None


def _runtime_backend_choice() -> str:
    choice = env_choice(
        "METROLIZA_GROUP_STATS_BACKEND",
        choices=frozenset({"auto", "native", "python"}),
        default="auto",
    )
    if choice == "auto" and should_prefer_python_backend_in_auto_mode(experimental=True):
        return "python"
    return choice


def _coerce_scalar_to_float64_or_nan(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return np.nan


def _flatten_measurements(values: np.ndarray) -> np.ndarray:
    if values.dtype == object:
        return values.reshape(-1)
    if values.dtype == np.float64 and values.flags.c_contiguous and values.ndim == 1:
        return values
    return np.ascontiguousarray(np.asarray(values, dtype=np.float64).reshape(-1))


def _coerce_sequence_to_float64_python(values: Sequence[Any]) -> np.ndarray:
    iterable = _flatten_measurements(values) if isinstance(values, np.ndarray) else values
    if isinstance(iterable, np.ndarray) and iterable.dtype == np.float64:
        return iterable

    coerced = np.array(
        [_coerce_scalar_to_float64_or_nan(value) for value in iterable],
        dtype=np.float64,
    )
    return np.ascontiguousarray(coerced, dtype=np.float64)


def coerce_sequence_to_float64(values: Sequence[Any]) -> np.ndarray:
    """Return contiguous float64 values with NaN placeholders for failed coercions."""

    selected_backend = _runtime_backend_choice()
    if selected_backend == "python":
        return _coerce_sequence_to_float64_python(values)

    if _native_coerce_sequence_to_float64 is not None:
        native_input = _flatten_measurements(values) if isinstance(values, np.ndarray) else values
        coerced = _native_coerce_sequence_to_float64(native_input)
        return np.ascontiguousarray(coerced, dtype=np.float64)

    if selected_backend == "native":
        raise RuntimeError("Native group-stats backend requested but unavailable")

    return _coerce_sequence_to_float64_python(values)


def native_backend_available() -> bool:
    return _native_coerce_sequence_to_float64 is not None
