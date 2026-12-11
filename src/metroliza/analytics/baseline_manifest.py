"""Versioned, immutable baseline manifest contract (#948 foundation).

A baseline manifest records which dataset/schema fingerprints, characteristic mappings,
units, filters, grouping and analysis method an approved baseline stands for. It is a pure,
Qt-free contract: it holds no storage location, no comparison math and no UI state.

Every manifest is a frozen value. Lifecycle functions return new objects and never change
their input; an approved manifest changes only through ``revise``, which creates a new draft
with ``version + 1``. Reading a serialized manifest only parses JSON and validates it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from enum import StrEnum
import hashlib
import json
import re
import unicodedata
from typing import Any, NamedTuple
from uuid import uuid4

BASELINE_FORMAT_VERSION = 1

MAX_MANIFEST_BYTES = 1024 * 1024
# A draft must leave this much room before it can be approved: approval, supersession and
# retirement add fields (digest, approver, times, successor) to a manifest that is already valid.
LIFECYCLE_HEADROOM_BYTES = 4096
MAX_TEXT_LENGTH = 200
MAX_CREATOR_LENGTH = 120
MAX_CHARACTERISTICS = 2000
MAX_JSON_FIELD_BYTES = 64 * 1024
MAX_EMBEDDED_SUMMARY_BYTES = 512 * 1024
MAX_JSON_DEPTH = 16

_HEX32 = re.compile(r"[0-9a-f]{32}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_RECEIPT_ID = re.compile(r"[0-9]{8}T[0-9]{12}Z-[0-9a-f]{32}")
_TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


class BaselineStatus(StrEnum):
    DRAFT = "draft"
    APPROVED = "approved"
    SUPERSEDED = "superseded"
    RETIRED = "retired"


class BaselineDataMode(StrEnum):
    """``reference_only`` forbids embedded summary data; ``portable`` may embed a bounded summary."""

    REFERENCE_ONLY = "reference_only"
    PORTABLE = "portable"


class BaselineError(ValueError):
    """Base class for every baseline manifest error."""


class BaselineValidationError(BaselineError):
    """A manifest, or a serialized manifest, breaks the contract."""


class UnsupportedBaselineVersionError(BaselineError):
    """The serialized manifest declares a format_version this build cannot read."""


class BaselineTransitionError(BaselineError):
    """A lifecycle change is not allowed from the manifest's current status."""


class BaselineRef(NamedTuple):
    """Stable identity of one manifest version: ``(baseline_id, version)``."""

    baseline_id: str
    version: int


# --------------------------------------------------------------------------- validation helpers


def _fail(message: str) -> BaselineValidationError:
    return BaselineValidationError(message)


def _is_int(value: object) -> bool:
    return type(value) is int


_BIDI_CONTROLS = frozenset("\u200e\u200f\u061c\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def _has_unsafe_character(value: str) -> bool:
    return any(unicodedata.category(char) == "Cc" or char in _BIDI_CONTROLS for char in value)


def _text(value: object, name: str, max_length: int, *, allow_empty: bool = False) -> str:
    """Single-line label text: no control or bidi-control characters, no edge whitespace."""
    if not isinstance(value, str):
        raise _fail(f"{name} must be text.")
    if len(value) > max_length:
        raise _fail(f"{name} is longer than {max_length} characters.")
    if (not allow_empty and not value.strip()) or value != value.strip():
        raise _fail(f"{name} must be non-empty text without leading or trailing whitespace.")
    if _has_unsafe_character(value):
        raise _fail(f"{name} must not contain control or bidirectional-override characters.")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise _fail(f"{name} is not valid UTF-8 text.") from exc
    return value


def _pattern(value: object, name: str, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise _fail(f"{name} has an invalid format.")
    return value


def _optional_pattern(value: object, name: str, pattern: re.Pattern[str]) -> str | None:
    return None if value is None else _pattern(value, name, pattern)


def _validate_analysis_method_version(value: int) -> None:
    if not _is_int(value) or value < 1:
        raise _fail("analysis_method_version must be a positive integer.")


def _timestamp(value: object, name: str) -> str:
    text = _pattern(value, name, _TIMESTAMP)
    try:
        datetime.strptime(text, _TIMESTAMP_FORMAT)
    except ValueError as exc:
        raise _fail(f"{name} is not a real UTC time.") from exc
    return text


def _optional_timestamp(value: object, name: str) -> str | None:
    return None if value is None else _timestamp(value, name)


def _format_time(moment: datetime | None) -> str:
    moment = datetime.now(timezone.utc) if moment is None else moment
    if not isinstance(moment, datetime):
        raise _fail("Times must be datetime values.")
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise _fail("Times must be timezone-aware.")
    return moment.astimezone(timezone.utc).strftime(_TIMESTAMP_FORMAT)


def _validate_data_range(data_from: datetime | None, data_through: datetime | None) -> None:
    for name, value in (("data_from", data_from), ("data_through", data_through)):
        if value is not None and (not isinstance(value, datetime) or value.utcoffset() != timedelta(0)):
            raise _fail(f"{name} must be a timezone-aware UTC datetime.")
    if data_from is not None and data_through is not None and data_from > data_through:
        raise _fail("data_from must be at or before data_through.")


def _data_time_text(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat().removesuffix("+00:00") + "Z"


def _data_range_payload(data_from: datetime | None, data_through: datetime | None) -> dict[str, str | None]:
    return {"data_from": _data_time_text(data_from), "data_through": _data_time_text(data_through)}


def _decode_stored_data_time(payload: dict[str, Any], name: str) -> datetime | None:
    # Stored manifests omit an unknown endpoint; an explicit null would not re-dump to the same bytes.
    if name not in payload:
        return None
    if payload[name] is None:
        raise _fail(f"{name} must be omitted, not null, when unknown.")
    return _decode_data_time(payload[name], name)


def _decode_data_time(value: object, name: str) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str) and value.endswith("Z"):
        try:
            moment = datetime.fromisoformat(value)
        except ValueError:
            pass
        else:
            if _data_time_text(moment) == value:
                return moment
    raise _fail(f"{name} must be a canonical UTC timestamp.")


def _coerce_ref(value: object, name: str) -> BaselineRef | None:
    if value is None:
        return None
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        raise _fail(f"{name} must be a (baseline_id, version) pair.")
    baseline_id, version = value
    if not _is_int(version) or version < 1:
        raise _fail(f"{name} version must be a positive integer.")
    return BaselineRef(_pattern(baseline_id, f"{name} baseline_id", _HEX32), version)


def _reject_duplicates(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise _fail("A JSON object repeats a key.")
    return result


def _reject_constant(token):
    raise _fail(f"JSON constant {token} is not allowed.")


def _parse_json(text: str):
    try:
        return json.loads(text, object_pairs_hook=_reject_duplicates, parse_constant=_reject_constant)
    except BaselineError:
        raise
    except (ValueError, RecursionError) as exc:
        raise _fail("The JSON text is invalid.") from exc


def _check_json_scalar(value: object) -> bool:
    """True for a valid JSON scalar; raises for a non-finite number; False for containers."""
    if value is None or isinstance(value, (bool, str, int)):
        return True
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise _fail("JSON numbers must be finite.")
        return True
    return False


def _json_children(value: object) -> Iterable[object]:
    if isinstance(value, (list, tuple)):
        return value
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            raise _fail("JSON object keys must be text.")
        return value.values()
    raise _fail("Only JSON-compatible values are allowed.")


def _check_json_value(value: object, depth: int = 0) -> None:
    if depth > MAX_JSON_DEPTH:
        raise _fail("A JSON value is nested too deeply.")
    if _check_json_scalar(value):
        return
    for child in _json_children(value):
        _check_json_value(child, depth + 1)


def _canonical_json(value: object, name: str, max_bytes: int) -> str:
    """Return the deterministic JSON text of a JSON-compatible value, size capped."""
    _check_json_value(value)
    try:
        text = json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        )
        size = len(text.encode("utf-8"))
    except (ValueError, TypeError, UnicodeEncodeError, RecursionError) as exc:
        raise _fail(f"{name} is not valid JSON-compatible data.") from exc
    if size > max_bytes:
        raise _fail(f"{name} is larger than {max_bytes} bytes.")
    return text


def _normalized_json_text(text: object, name: str, max_bytes: int) -> str:
    if not isinstance(text, str) or len(text) > max_bytes:
        raise _fail(f"{name} must be JSON text of at most {max_bytes} bytes.")
    return _canonical_json(_parse_json(text), name, max_bytes)


def to_json_text(value: object, name: str = "value", max_bytes: int = MAX_JSON_FIELD_BYTES) -> str:
    """Canonical JSON text for a Python filters/grouping/summary value."""
    return _canonical_json(value, name, max_bytes)


# --------------------------------------------------------------------------- value objects


@dataclass(frozen=True, slots=True)
class BaselineCharacteristic:
    """One characteristic's identity inside a baseline: name, unit and mapping identity."""

    name: str
    unit: str
    mapping_id: str

    def __post_init__(self) -> None:
        _text(self.name, "characteristic name", MAX_TEXT_LENGTH)
        _text(self.unit, "characteristic unit", MAX_TEXT_LENGTH, allow_empty=True)
        _text(self.mapping_id, "characteristic mapping_id", MAX_TEXT_LENGTH)


def _sorted_characteristics(values: object, name: str) -> tuple[BaselineCharacteristic, ...]:
    if isinstance(values, (str, bytes)) or not isinstance(values, Iterable):
        raise _fail(f"{name} must be a collection of characteristics.")
    items = tuple(values)
    if not items or len(items) > MAX_CHARACTERISTICS:
        raise _fail(f"{name} must hold 1 to {MAX_CHARACTERISTICS} characteristics.")
    if any(type(item) is not BaselineCharacteristic for item in items):
        raise _fail(f"{name} must hold BaselineCharacteristic values.")
    names = [item.name for item in items]
    if len(set(names)) != len(names):
        raise _fail(f"{name} repeats a characteristic.")
    return tuple(sorted(items, key=lambda item: item.name))


@dataclass(frozen=True, slots=True)
class DatasetDescriptor:
    """Current characteristics and any supplied dataset, schema and analysis provenance."""

    characteristics: tuple[BaselineCharacteristic, ...]
    schema_fingerprint: str | None = field(default=None, kw_only=True)
    analysis_method: str | None = field(default=None, kw_only=True)
    analysis_method_version: int | None = field(default=None, kw_only=True)
    dataset_fingerprint: str | None = field(default=None, kw_only=True)
    data_from: datetime | None = field(default=None, kw_only=True)
    data_through: datetime | None = field(default=None, kw_only=True)

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "characteristics", _sorted_characteristics(self.characteristics, "descriptor")
        )
        _optional_pattern(self.schema_fingerprint, "schema_fingerprint", _SHA256)
        _optional_pattern(self.dataset_fingerprint, "dataset_fingerprint", _SHA256)
        _validate_data_range(self.data_from, self.data_through)
        if self.analysis_method is not None:
            _text(self.analysis_method, "analysis_method", MAX_TEXT_LENGTH)
        if self.analysis_method_version is not None:
            _validate_analysis_method_version(self.analysis_method_version)


@dataclass(frozen=True, slots=True)
class BaselineManifest:
    baseline_id: str
    version: int
    status: BaselineStatus
    created_at: str
    creator: str
    data_mode: BaselineDataMode
    dataset_fingerprint: str
    schema_fingerprint: str
    characteristics: tuple[BaselineCharacteristic, ...]
    analysis_method: str
    analysis_method_version: int
    filters_json: str = "{}"
    grouping_json: str = "{}"
    run_receipt_id: str | None = None
    embedded_summary_json: str | None = None
    approver: str | None = None
    approved_at: str | None = None
    supersedes: BaselineRef | None = None
    superseded_by: BaselineRef | None = None
    retired_at: str | None = None
    content_digest: str | None = None
    format_version: int = field(default=BASELINE_FORMAT_VERSION)
    data_from: datetime | None = field(default=None, kw_only=True)
    data_through: datetime | None = field(default=None, kw_only=True)

    def __post_init__(self) -> None:
        _validate_identity(self)
        _validate_provenance(self)
        _validate_lifecycle(self)
        _validate_content_digest(self)
        _validate_serialized_size(self)

    @property
    def ref(self) -> BaselineRef:
        return BaselineRef(self.baseline_id, self.version)

    @property
    def filters(self) -> Any:
        return json.loads(self.filters_json)

    @property
    def grouping(self) -> Any:
        return json.loads(self.grouping_json)

    @property
    def embedded_summary(self) -> Any:
        return None if self.embedded_summary_json is None else json.loads(self.embedded_summary_json)


def _validate_identity(m: BaselineManifest) -> None:
    if m.format_version != BASELINE_FORMAT_VERSION or not _is_int(m.format_version):
        raise _fail("Unsupported manifest format_version.")
    _pattern(m.baseline_id, "baseline_id", _HEX32)
    if not _is_int(m.version) or m.version < 1:
        raise _fail("version must be a positive integer.")
    try:
        object.__setattr__(m, "status", BaselineStatus(m.status))
        object.__setattr__(m, "data_mode", BaselineDataMode(m.data_mode))
    except ValueError as exc:
        raise _fail("status or data_mode is not a known value.") from exc
    _timestamp(m.created_at, "created_at")
    _text(m.creator, "creator", MAX_CREATOR_LENGTH)


def _validate_provenance(m: BaselineManifest) -> None:
    _pattern(m.dataset_fingerprint, "dataset_fingerprint", _SHA256)
    _pattern(m.schema_fingerprint, "schema_fingerprint", _SHA256)
    _optional_pattern(m.run_receipt_id, "run_receipt_id", _RECEIPT_ID)
    _validate_data_range(m.data_from, m.data_through)
    object.__setattr__(m, "characteristics", _sorted_characteristics(m.characteristics, "manifest"))
    _text(m.analysis_method, "analysis_method", MAX_TEXT_LENGTH)
    _validate_analysis_method_version(m.analysis_method_version)
    object.__setattr__(
        m, "filters_json", _normalized_json_text(m.filters_json, "filters", MAX_JSON_FIELD_BYTES)
    )
    object.__setattr__(
        m, "grouping_json", _normalized_json_text(m.grouping_json, "grouping", MAX_JSON_FIELD_BYTES)
    )
    _validate_embedded(m)


def _validate_embedded(m: BaselineManifest) -> None:
    if m.embedded_summary_json is None:
        return
    if m.data_mode is BaselineDataMode.REFERENCE_ONLY:
        raise _fail("A reference_only baseline must not embed data.")
    text = _normalized_json_text(
        m.embedded_summary_json, "embedded_summary", MAX_EMBEDDED_SUMMARY_BYTES
    )
    if not isinstance(_parse_json(text), dict):
        raise _fail("embedded_summary must be a JSON object.")
    object.__setattr__(m, "embedded_summary_json", text)


def _validate_lifecycle(m: BaselineManifest) -> None:
    object.__setattr__(m, "supersedes", _coerce_ref(m.supersedes, "supersedes"))
    object.__setattr__(m, "superseded_by", _coerce_ref(m.superseded_by, "superseded_by"))
    _validate_chain(m)
    if m.approver is not None:
        _text(m.approver, "approver", MAX_CREATOR_LENGTH)
    _optional_timestamp(m.approved_at, "approved_at")
    _optional_timestamp(m.retired_at, "retired_at")
    if (m.approver is None) != (m.approved_at is None):
        raise _fail("approver and approved_at are set together.")
    _validate_status_fields(m)
    if m.approved_at is not None and m.approved_at < m.created_at:
        raise _fail("approved_at is before created_at.")
    if m.retired_at is not None:
        if m.retired_at < m.created_at:
            raise _fail("retired_at is before created_at.")
        if m.approved_at is not None and m.retired_at < m.approved_at:
            raise _fail("retired_at is before approved_at.")


def _validate_status_fields(m: BaselineManifest) -> None:
    status = m.status
    approved = m.approver is not None
    if status is BaselineStatus.DRAFT and (approved or m.superseded_by is not None):
        raise _fail("A draft has no approval or supersession.")
    if status in (BaselineStatus.APPROVED, BaselineStatus.SUPERSEDED) and not approved:
        raise _fail(f"A {status.value} manifest records its approver and approval time.")
    if (status is BaselineStatus.SUPERSEDED) and m.superseded_by is None:
        raise _fail("A superseded manifest names its successor.")
    if status is BaselineStatus.APPROVED and m.superseded_by is not None:
        raise _fail("An approved manifest has no successor.")
    if (status is BaselineStatus.RETIRED) != (m.retired_at is not None):
        raise _fail("retired_at is set exactly for retired manifests.")


def _validate_chain(m: BaselineManifest) -> None:
    if (m.version == 1) != (m.supersedes is None):
        raise _fail("supersedes is set exactly for versions above 1.")
    if m.supersedes is not None and m.supersedes != BaselineRef(m.baseline_id, m.version - 1):
        raise _fail("supersedes must name the previous version of the same baseline.")
    if m.superseded_by is not None and m.superseded_by != BaselineRef(m.baseline_id, m.version + 1):
        raise _fail("superseded_by must name the next version of the same baseline.")


# --------------------------------------------------------------------------- lifecycle


def new_baseline_id() -> str:
    return uuid4().hex


def create_draft(
    *,
    creator: str,
    data_mode: BaselineDataMode | str,
    dataset_fingerprint: str,
    schema_fingerprint: str,
    characteristics: Iterable[BaselineCharacteristic],
    analysis_method: str,
    analysis_method_version: int,
    filters: object = None,
    grouping: object = None,
    run_receipt_id: str | None = None,
    embedded_summary: object = None,
    baseline_id: str | None = None,
    now: datetime | None = None,
    data_from: datetime | None = None,
    data_through: datetime | None = None,
) -> BaselineManifest:
    """Create version 1 of a new baseline as a draft."""
    return BaselineManifest(
        baseline_id=new_baseline_id() if baseline_id is None else baseline_id,
        version=1,
        status=BaselineStatus.DRAFT,
        created_at=_format_time(now),
        creator=creator,
        data_mode=data_mode,
        dataset_fingerprint=dataset_fingerprint,
        schema_fingerprint=schema_fingerprint,
        characteristics=characteristics,
        analysis_method=analysis_method,
        analysis_method_version=analysis_method_version,
        filters_json=to_json_text({} if filters is None else filters, "filters"),
        grouping_json=to_json_text({} if grouping is None else grouping, "grouping"),
        run_receipt_id=run_receipt_id,
        embedded_summary_json=_optional_summary_text(embedded_summary),
        data_from=data_from,
        data_through=data_through,
    )


def _optional_summary_text(summary: object) -> str | None:
    if summary is None:
        return None
    return to_json_text(summary, "embedded_summary", MAX_EMBEDDED_SUMMARY_BYTES)


_EDITABLE_FIELDS = {
    "data_mode",
    "dataset_fingerprint",
    "schema_fingerprint",
    "characteristics",
    "analysis_method",
    "analysis_method_version",
    "run_receipt_id",
    "data_from",
    "data_through",
}
_EDITABLE_JSON_FIELDS = {"filters": "filters_json", "grouping": "grouping_json"}


def edit_draft(draft: BaselineManifest, **changes: object) -> BaselineManifest:
    """Return a changed copy of a draft. Only drafts can be edited."""
    _require_status(draft, "edit", BaselineStatus.DRAFT)
    unknown = set(changes) - _EDITABLE_FIELDS - set(_EDITABLE_JSON_FIELDS) - {"embedded_summary"}
    if unknown:
        raise _fail(f"Fields cannot be edited: {sorted(unknown)}.")
    values = {key: value for key, value in changes.items() if key in _EDITABLE_FIELDS}
    for name, attribute in _EDITABLE_JSON_FIELDS.items():
        if name in changes:
            values[attribute] = to_json_text(changes[name], name)
    if "embedded_summary" in changes:
        values["embedded_summary_json"] = _optional_summary_text(changes["embedded_summary"])
    return replace(draft, **values)


def _require_manifest(value: object) -> BaselineManifest:
    if type(value) is not BaselineManifest:
        raise _fail("A BaselineManifest is required.")
    return value


def _require_status(manifest: BaselineManifest, action: str, *allowed: BaselineStatus) -> None:
    _require_manifest(manifest)
    verify_content_digest(manifest)
    if manifest.status not in allowed:
        raise BaselineTransitionError(
            f"Cannot {action} a {manifest.status.value} baseline "
            f"(version {manifest.version}); allowed from: "
            f"{', '.join(status.value for status in allowed)}."
        )


def _require_approval_headroom(draft: BaselineManifest) -> None:
    limit = MAX_MANIFEST_BYTES - LIFECYCLE_HEADROOM_BYTES
    if len(_serialize(draft)) > limit:
        raise _fail(
            f"The draft is too large to approve: it must stay under {limit} bytes so that "
            "approval, supersession and retirement still fit in the file size limit."
        )


def approve(
    draft: BaselineManifest, *, approver: str, now: datetime | None = None
) -> BaselineManifest:
    """draft -> approved, recording who approved it and when, and binding its content digest."""
    _require_status(draft, "approve", BaselineStatus.DRAFT)
    _require_approval_headroom(draft)
    return replace(
        draft,
        status=BaselineStatus.APPROVED,
        approver=approver,
        approved_at=_format_time(now),
        content_digest=compute_content_digest(draft),
    )


def revise(
    approved: BaselineManifest, *, creator: str, now: datetime | None = None
) -> BaselineManifest:
    """approved -> a new draft with version + 1 that supersedes it. The input is unchanged."""
    _require_status(approved, "revise", BaselineStatus.APPROVED)
    return replace(
        approved,
        version=approved.version + 1,
        status=BaselineStatus.DRAFT,
        created_at=_format_time(now),
        creator=creator,
        approver=None,
        approved_at=None,
        supersedes=approved.ref,
        superseded_by=None,
        retired_at=None,
        content_digest=None,
    )


def mark_superseded(approved: BaselineManifest, *, successor: BaselineManifest) -> BaselineManifest:
    """approved -> superseded, once its approved successor version exists."""
    _require_status(approved, "supersede", BaselineStatus.APPROVED)
    _require_manifest(successor)
    verify_content_digest(successor)
    if successor.status is not BaselineStatus.APPROVED or successor.supersedes != approved.ref:
        raise BaselineTransitionError(
            "A baseline is superseded only by the approved version that revises it."
        )
    return replace(approved, status=BaselineStatus.SUPERSEDED, superseded_by=successor.ref)


def retire(manifest: BaselineManifest, *, now: datetime | None = None) -> BaselineManifest:
    """draft, approved or superseded -> retired. The record keeps its history."""
    _require_status(
        manifest, "retire", BaselineStatus.DRAFT, BaselineStatus.APPROVED, BaselineStatus.SUPERSEDED
    )
    retired_at = _format_time(now)
    earliest = max(manifest.created_at, manifest.approved_at or manifest.created_at)
    if retired_at < earliest:
        raise BaselineTransitionError(
            f"Cannot retire version {manifest.version} at {retired_at}: it was created or "
            f"approved at {earliest}. Check the clock and retire it later."
        )
    return replace(manifest, status=BaselineStatus.RETIRED, retired_at=retired_at)


# --------------------------------------------------------------------------- selection

_STATUS_RANK = {
    BaselineStatus.DRAFT: 0,
    BaselineStatus.APPROVED: 1,
    BaselineStatus.SUPERSEDED: 2,
    BaselineStatus.RETIRED: 3,
}


def _copy_preference(item: BaselineManifest) -> tuple[bool, int, bytes]:
    return (
        item.content_digest is not None,
        _STATUS_RANK[item.status],
        dump_baseline_manifest(item),
    )


def _one_per_version(manifests: list[BaselineManifest]) -> list[BaselineManifest]:
    """Keep one copy of each (id, version); reject conflicting content digests.

    A copy that carries a content digest (it was approved) always beats a copy that does not, so an
    altered draft or never-approved retired copy cannot hide a verified one. Among equals the most
    advanced lifecycle copy wins.
    """
    groups: dict[BaselineRef, list[BaselineManifest]] = {}
    for manifest in manifests:
        groups.setdefault(manifest.ref, []).append(manifest)
    chosen = []
    for ref, copies in groups.items():
        if len({item.content_digest for item in copies if item.content_digest}) > 1:
            raise _fail(f"Conflicting copies of baseline {ref.baseline_id} version {ref.version}.")
        chosen.append(max(copies, key=_copy_preference))
    return chosen


def _is_stale_approved(manifest: BaselineManifest, others: list[BaselineManifest]) -> bool:
    """An approved copy is stale when a later version of it was ever approved."""
    return any(
        other.baseline_id == manifest.baseline_id
        and other.version > manifest.version
        and other.content_digest is not None
        for other in others
    )


def select_baselines(
    manifests: Iterable[BaselineManifest],
    *,
    include_superseded: bool = False,
    include_retired: bool = False,
    include_drafts: bool = False,
) -> tuple[BaselineManifest, ...]:
    """Approved baselines by default; other statuses only when requested explicitly.

    Returns one entry per (baseline_id, version). An approved copy is dropped when the input
    holds its superseded or retired copy, or a newer version that was ever approved.
    """
    if isinstance(manifests, (str, bytes)) or not isinstance(manifests, Iterable):
        raise _fail("manifests must be a collection of BaselineManifest values.")
    items = [_require_manifest(manifest) for manifest in manifests]
    for item in items:
        verify_content_digest(item)
    unique = _one_per_version(items)
    wanted = {BaselineStatus.APPROVED}
    for flag, status in (
        (include_superseded, BaselineStatus.SUPERSEDED),
        (include_retired, BaselineStatus.RETIRED),
        (include_drafts, BaselineStatus.DRAFT),
    ):
        if flag:
            wanted.add(status)
    chosen = [
        item
        for item in unique
        if item.status in wanted
        and not (item.status is BaselineStatus.APPROVED and _is_stale_approved(item, unique))
    ]
    return tuple(sorted(chosen, key=lambda item: (item.baseline_id, item.version)))


# --------------------------------------------------------------------------- compatibility


class CompatibilityIssueKind(StrEnum):
    UNIT_CHANGED = "unit_changed"
    MAPPING_CHANGED = "mapping_changed"
    MISSING_IN_DATASET = "missing_in_dataset"
    SCHEMA_FINGERPRINT_CHANGED = "schema_fingerprint_changed"
    ANALYSIS_METHOD_CHANGED = "analysis_method_changed"
    ANALYSIS_METHOD_VERSION_CHANGED = "analysis_method_version_changed"


@dataclass(frozen=True, slots=True)
class CompatibilityIssue:
    """For a dataset-wide issue, ``characteristic`` names the provenance field."""

    characteristic: str
    kind: CompatibilityIssueKind
    baseline_value: str | None
    current_value: str | None


@dataclass(frozen=True, slots=True)
class CompatibilityResult:
    """Issues need an explicit user decision. Nothing here is resolved automatically."""

    baseline: BaselineRef
    issues: tuple[CompatibilityIssue, ...]
    extra_characteristics: tuple[str, ...]

    @property
    def requires_resolution(self) -> bool:
        return bool(self.issues)


def check_compatibility(
    manifest: BaselineManifest, dataset: DatasetDescriptor
) -> CompatibilityResult:
    """Report characteristic and supplied provenance discrepancies for explicit resolution."""
    _require_manifest(manifest)
    if type(dataset) is not DatasetDescriptor:
        raise _fail("A DatasetDescriptor is required.")
    current = {item.name: item for item in dataset.characteristics}
    issues: list[CompatibilityIssue] = []
    for expected in manifest.characteristics:
        found = current.get(expected.name)
        if found is None:
            issues.append(
                CompatibilityIssue(
                    expected.name, CompatibilityIssueKind.MISSING_IN_DATASET, expected.unit, None
                )
            )
            continue
        if found.unit != expected.unit:
            issues.append(
                CompatibilityIssue(
                    expected.name, CompatibilityIssueKind.UNIT_CHANGED, expected.unit, found.unit
                )
            )
        if found.mapping_id != expected.mapping_id:
            issues.append(
                CompatibilityIssue(
                    expected.name,
                    CompatibilityIssueKind.MAPPING_CHANGED,
                    expected.mapping_id,
                    found.mapping_id,
                )
            )
    for name, kind, baseline_value, current_value in (
        (
            "schema_fingerprint", CompatibilityIssueKind.SCHEMA_FINGERPRINT_CHANGED,
            manifest.schema_fingerprint, dataset.schema_fingerprint,
        ),
        (
            "analysis_method", CompatibilityIssueKind.ANALYSIS_METHOD_CHANGED,
            manifest.analysis_method, dataset.analysis_method,
        ),
        (
            "analysis_method_version", CompatibilityIssueKind.ANALYSIS_METHOD_VERSION_CHANGED,
            manifest.analysis_method_version, dataset.analysis_method_version,
        ),
    ):
        if current_value is not None and current_value != baseline_value:
            issues.append(CompatibilityIssue(name, kind, str(baseline_value), str(current_value)))
    known = {item.name for item in manifest.characteristics}
    extra = tuple(sorted(name for name in current if name not in known))
    return CompatibilityResult(manifest.ref, tuple(issues), extra)


# --------------------------------------------------------------------------- serialization

_TOP_LEVEL_KEYS = frozenset(
    {
        "format_version", "baseline_id", "version", "status", "created_at", "creator",
        "approver", "approved_at", "supersedes", "superseded_by", "retired_at", "data_mode",
        "content_digest",
        "dataset_fingerprint", "schema_fingerprint", "run_receipt_id", "characteristics",
        "filters", "grouping", "analysis_method", "analysis_method_version", "embedded_summary",
    }
)  # fmt: skip
_OPTIONAL_TOP_LEVEL_KEYS = frozenset({"data_from", "data_through"})


def _ref_payload(ref: BaselineRef | None) -> list | None:
    return None if ref is None else [ref.baseline_id, ref.version]


def _characteristics_payload(
    characteristics: tuple[BaselineCharacteristic, ...],
) -> list[dict[str, str]]:
    return [
        {"name": item.name, "unit": item.unit, "mapping_id": item.mapping_id}
        for item in characteristics
    ]


def baseline_to_payload(manifest: BaselineManifest) -> dict[str, Any]:
    """The JSON-compatible dict form of a manifest."""
    return {
        "format_version": manifest.format_version,
        "baseline_id": manifest.baseline_id,
        "version": manifest.version,
        "status": manifest.status.value,
        "created_at": manifest.created_at,
        "creator": manifest.creator,
        "approver": manifest.approver,
        "approved_at": manifest.approved_at,
        "supersedes": _ref_payload(manifest.supersedes),
        "superseded_by": _ref_payload(manifest.superseded_by),
        "retired_at": manifest.retired_at,
        "content_digest": manifest.content_digest,
        "data_mode": manifest.data_mode.value,
        "dataset_fingerprint": manifest.dataset_fingerprint,
        "schema_fingerprint": manifest.schema_fingerprint,
        "run_receipt_id": manifest.run_receipt_id,
        "characteristics": _characteristics_payload(manifest.characteristics),
        "filters": manifest.filters,
        "grouping": manifest.grouping,
        "analysis_method": manifest.analysis_method,
        "analysis_method_version": manifest.analysis_method_version,
        "embedded_summary": manifest.embedded_summary,
        # Omitting unknown endpoints preserves existing format-v1 bytes and digests.
        **{
            key: value
            for key, value in _data_range_payload(manifest.data_from, manifest.data_through).items()
            if value is not None
        },
    }


def _dump_payload(payload: dict[str, Any]) -> bytes:
    text = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return text.encode("utf-8")


def _serialize(manifest: BaselineManifest) -> bytes:
    return _dump_payload(baseline_to_payload(manifest))


def _validate_serialized_size(m: BaselineManifest) -> None:
    """Every valid manifest can be dumped: the per-field caps share one file budget."""
    if len(_serialize(m)) > MAX_MANIFEST_BYTES:
        raise _fail(f"The manifest would be larger than {MAX_MANIFEST_BYTES} bytes in total.")


def dump_baseline_manifest(manifest: BaselineManifest) -> bytes:
    """Deterministic UTF-8 JSON bytes (sorted keys, no extra whitespace)."""
    _require_manifest(manifest)
    return _serialize(manifest)


SHARING_PROJECTION_VERSION = 1


def project_for_sharing(manifest: BaselineManifest, *, include_summaries: bool = False) -> bytes:
    """Return deterministic UTF-8 JSON for sharing an approved or superseded baseline.

    The projection contains comparison fields and version links. Shared labels and any
    explicitly included summary are copied as supplied and can contain identifying text.
    """
    _require_status(manifest, "share", BaselineStatus.APPROVED, BaselineStatus.SUPERSEDED)
    if not isinstance(include_summaries, bool):
        raise _fail("include_summaries must be a boolean.")
    if include_summaries and manifest.data_mode is BaselineDataMode.REFERENCE_ONLY:
        raise _fail("A reference_only baseline has no summary data to share.")

    mode = BaselineDataMode.PORTABLE if include_summaries else BaselineDataMode.REFERENCE_ONLY
    payload: dict[str, Any] = {
        "kind": "baseline_sharing_projection",
        "projection_version": SHARING_PROJECTION_VERSION,
        "data_mode": mode.value,
        "baseline_id": manifest.baseline_id,
        "version": manifest.version,
        "status": manifest.status.value,
        "supersedes": _ref_payload(manifest.supersedes),
        "superseded_by": _ref_payload(manifest.superseded_by),
        "characteristics": _characteristics_payload(manifest.characteristics),
        "analysis_method": manifest.analysis_method,
        "analysis_method_version": manifest.analysis_method_version,
    }
    if include_summaries and manifest.embedded_summary_json is not None:
        payload["embedded_summary"] = manifest.embedded_summary
    return _dump_payload(payload)


# --------------------------------------------------------------------------- content digest

_LIFECYCLE_KEYS = frozenset(
    {"status", "approver", "approved_at", "superseded_by", "retired_at", "content_digest"}
)


def compute_content_digest(manifest: BaselineManifest) -> str:
    """SHA-256 over the canonical JSON of the content fields, excluding lifecycle fields."""
    content = {
        key: value
        for key, value in baseline_to_payload(manifest).items()
        if key not in _LIFECYCLE_KEYS
    }
    text = json.dumps(
        content, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def verify_content_digest(manifest: BaselineManifest) -> None:
    """Raise BaselineValidationError unless the stored digest matches the content.

    Drafts carry no digest. Approved, superseded and retired-after-approval manifests must
    carry the digest computed at approval. This detects accidental or casual edits; it is not
    authentication, because someone who edits a file can also recompute the digest.
    """
    approved_once = manifest.approver is not None
    if not approved_once:
        if manifest.content_digest is not None:
            raise _fail("A manifest that was never approved carries no content digest.")
        return
    _pattern(manifest.content_digest, "content_digest", _SHA256)
    if manifest.content_digest != compute_content_digest(manifest):
        raise _fail("The content digest does not match the manifest content.")


def _validate_content_digest(m: BaselineManifest) -> None:
    verify_content_digest(m)


def _decode_characteristics(value: object) -> tuple[BaselineCharacteristic, ...]:
    if not isinstance(value, list):
        raise _fail("characteristics must be a list.")
    items = []
    for entry in value:
        if not isinstance(entry, dict) or set(entry) != {"name", "unit", "mapping_id"}:
            raise _fail("Each characteristic needs exactly name, unit and mapping_id.")
        items.append(BaselineCharacteristic(entry["name"], entry["unit"], entry["mapping_id"]))
    return tuple(items)


def _decode_envelope(data: object) -> dict[str, Any]:
    if not isinstance(data, (bytes, bytearray)):
        raise _fail("Manifest data must be bytes.")
    if len(data) > MAX_MANIFEST_BYTES:
        raise _fail(f"The manifest is larger than {MAX_MANIFEST_BYTES} bytes.")
    try:
        text = bytes(data).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _fail("The manifest is not valid UTF-8.") from exc
    payload = _parse_json(text)
    if not isinstance(payload, dict):
        raise _fail("The manifest must be a JSON object.")
    version = payload.get("format_version")
    if not _is_int(version):
        raise _fail("format_version must be an integer.")
    if version != BASELINE_FORMAT_VERSION:
        raise UnsupportedBaselineVersionError(
            f"Baseline manifest format_version {version} is not supported."
        )
    if difference := sorted((set(payload) - _OPTIONAL_TOP_LEVEL_KEYS) ^ _TOP_LEVEL_KEYS):
        raise _fail(f"The manifest has unknown or missing keys: {difference}.")
    return payload


def load_baseline_manifest(data: bytes) -> BaselineManifest:
    """Parse and strictly validate serialized manifest bytes. Executes nothing."""
    payload = _decode_envelope(data)
    summary = payload["embedded_summary"]
    return BaselineManifest(
        baseline_id=payload["baseline_id"],
        version=payload["version"],
        status=payload["status"],
        created_at=payload["created_at"],
        creator=payload["creator"],
        data_mode=payload["data_mode"],
        dataset_fingerprint=payload["dataset_fingerprint"],
        schema_fingerprint=payload["schema_fingerprint"],
        characteristics=_decode_characteristics(payload["characteristics"]),
        analysis_method=payload["analysis_method"],
        analysis_method_version=payload["analysis_method_version"],
        filters_json=to_json_text(payload["filters"], "filters"),
        grouping_json=to_json_text(payload["grouping"], "grouping"),
        run_receipt_id=payload["run_receipt_id"],
        embedded_summary_json=_optional_summary_text(summary),
        approver=payload["approver"],
        approved_at=payload["approved_at"],
        supersedes=payload["supersedes"],
        superseded_by=payload["superseded_by"],
        retired_at=payload["retired_at"],
        content_digest=payload["content_digest"],
        data_from=_decode_stored_data_time(payload, "data_from"),
        data_through=_decode_stored_data_time(payload, "data_through"),
    )
