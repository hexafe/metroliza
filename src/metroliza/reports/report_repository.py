"""Transactional repository helpers for report ingestion storage."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields, is_dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from pathlib import Path
import hashlib
import json
import os
from typing import Any, Callable, Iterable

from metroliza.reports.db import (
    is_unopened_import_database_absent,
    run_transaction_with_retry,
    sqlite_connection_scope,
    sqlite_readonly_connection_scope,
)
import math
import re
from metroliza.reports.import_persist_profile import measure_persist_stage, persist_stage
from metroliza.reports.report_curation import StoredOcrApproval, read_deferred_ocr_approval, read_stored_ocr_receipt
from metroliza.reports.report_identity import build_report_identity_hash
from metroliza.reports.report_metadata_models import (
    CanonicalReportMetadata,
    MetadataCandidate,
    SAMPLE_NUMBER_PROJECTION_WARNING_CODE,
    USER_SOURCE_TYPE,
)
from metroliza.reports.report_metadata_review import (
    OCR_ACCEPTED, SAMPLE_NUMBER_COMMENT_WARNING_CODE, accepted_ocr_fields,
    reviewed_ocr_sample_kind, sample_number_source_warnings,
)
from metroliza.reports.report_schema import (
    is_report_schema_ready,
    is_report_schema_ready_cached,
    ensure_report_schema,
    upsert_report_parse_state,
)
from metroliza.shared.path_checks import path_is_file


SEMANTIC_DUPLICATE_WARNING_CODE = "semantic_duplicate_identity_hash_detected"
_UNSET = object()
REPORT_METADATA_EDITABLE_FIELDS = frozenset(
    {
        "reference",
        "report_date",
        "report_time",
        "part_name",
        "revision",
        "sample_number",
        "operator_name",
        "comment",
        "stats_count_raw",
        "stats_count_int",
    }
)
REPORT_IDENTITY_FIELDS = frozenset(
    {
        "reference",
        "report_date",
        "report_time",
        "part_name",
        "revision",
        "sample_number",
    }
)
MEASUREMENT_EDITABLE_FIELDS = frozenset(
    {
        "header",
        "section_name",
        "feature_label",
        "characteristic_name",
        "characteristic_family",
        "description",
        "ax",
        "nominal",
        "tol_plus",
        "tol_minus",
        "bonus",
        "meas",
        "dev",
        "outtol",
        "page_number",
        "row_order",
        "status_code",
        "is_nok",
        "raw_measurement_json",
    }
)
MEASUREMENT_FLOAT_FIELDS = frozenset({"nominal", "tol_plus", "tol_minus", "bonus", "meas", "dev", "outtol"})
MEASUREMENT_INT_FIELDS = frozenset({"page_number", "row_order"})
MEASUREMENT_STATUS_CODES = frozenset({"ok", "nok", "unknown"})
REPORT_METADATA_FIELD_UPDATE_SQL = {
    "reference": "UPDATE report_metadata SET reference = ? WHERE report_id = ?",
    "report_date": "UPDATE report_metadata SET report_date = ? WHERE report_id = ?",
    "report_time": "UPDATE report_metadata SET report_time = ? WHERE report_id = ?",
    "part_name": "UPDATE report_metadata SET part_name = ? WHERE report_id = ?",
    "revision": "UPDATE report_metadata SET revision = ? WHERE report_id = ?",
    "sample_number": "UPDATE report_metadata SET sample_number = ? WHERE report_id = ?",
    "operator_name": "UPDATE report_metadata SET operator_name = ? WHERE report_id = ?",
    "comment": "UPDATE report_metadata SET comment = ? WHERE report_id = ?",
    "stats_count_raw": "UPDATE report_metadata SET stats_count_raw = ? WHERE report_id = ?",
    "stats_count_int": "UPDATE report_metadata SET stats_count_int = ? WHERE report_id = ?",
}
MEASUREMENT_FIELD_UPDATE_SQL = {
    "header": "UPDATE report_measurements SET header = ? WHERE id = ?",
    "section_name": "UPDATE report_measurements SET section_name = ? WHERE id = ?",
    "feature_label": "UPDATE report_measurements SET feature_label = ? WHERE id = ?",
    "characteristic_name": "UPDATE report_measurements SET characteristic_name = ? WHERE id = ?",
    "characteristic_family": "UPDATE report_measurements SET characteristic_family = ? WHERE id = ?",
    "description": "UPDATE report_measurements SET description = ? WHERE id = ?",
    "ax": "UPDATE report_measurements SET ax = ? WHERE id = ?",
    "nominal": "UPDATE report_measurements SET nominal = ? WHERE id = ?",
    "tol_plus": "UPDATE report_measurements SET tol_plus = ? WHERE id = ?",
    "tol_minus": "UPDATE report_measurements SET tol_minus = ? WHERE id = ?",
    "bonus": "UPDATE report_measurements SET bonus = ? WHERE id = ?",
    "meas": "UPDATE report_measurements SET meas = ? WHERE id = ?",
    "dev": "UPDATE report_measurements SET dev = ? WHERE id = ?",
    "outtol": "UPDATE report_measurements SET outtol = ? WHERE id = ?",
    "page_number": "UPDATE report_measurements SET page_number = ? WHERE id = ?",
    "row_order": "UPDATE report_measurements SET row_order = ? WHERE id = ?",
    "status_code": "UPDATE report_measurements SET status_code = ? WHERE id = ?",
    "is_nok": "UPDATE report_measurements SET is_nok = ? WHERE id = ?",
    "raw_measurement_json": (
        "UPDATE report_measurements SET raw_measurement_json = ? WHERE id = ?"
    ),
}


@dataclass(frozen=True)
class SourceFileRecord:
    """Physical source-file descriptor keyed by content hash."""

    id: int
    sha256: str
    absolute_path: str
    directory_path: str
    file_name: str
    file_extension: str
    source_format: str


class ReportImportDisposition(Enum):
    """Closed result of one repository-owned no-clobber import transaction."""

    IMPORTED = "imported"
    ALREADY_PRESENT = "already_present"


@dataclass(frozen=True)
class ReportEnrichmentApproval:
    """Immutable target expectation and trusted live, exception-based verifier.

    The caller owns source/parser/cancellation checks; the repository owns when
    they run. This is checkpoint verification, not a cross-resource lock.
    """

    expected_source_sha256: str
    verify_live: Callable[[], None]

    def __post_init__(self) -> None:
        digest = self.expected_source_sha256
        if (
            not isinstance(digest, str)
            or len(digest) != 64
            or any(char not in "0123456789abcdefABCDEF" for char in digest)
            or not callable(self.verify_live)
        ):
            raise ValueError("Enrichment approval requires an expected SHA-256 and verifier")

    @staticmethod
    def validate_connection(connection) -> None:
        # commit()/rollback() cannot own explicit transactions in autocommit=True.
        # Legacy isolation_level=None remains supported by those methods.
        if connection is not None and (
            connection.in_transaction or getattr(connection, "autocommit", None) is True
        ):
            raise ValueError("Guarded enrichment requires an idle borrowed connection with commit/rollback ownership")

    def validate_entry(self, database: str, connection=None) -> None:
        """Reject before opening a missing destination or taking caller ownership."""
        self.validate_connection(connection)
        if connection is None and not path_is_file(database):
            raise ValueError("Guarded enrichment requires an existing destination")
        self.verify_live()


@dataclass(frozen=True)
class ReportImportPolicy:
    """Mode-specific rules for deciding whether an existing report is accepted."""

    metadata_parsing_mode: str = "complete"
    refreshable_parser_id: str | None = None
    refreshable_parser_version: str | None = None
    preserve_existing: bool = False
    on_import_committed: Callable[[int, str], None] | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.metadata_parsing_mode not in {"light", "complete"}:
            raise ValueError("metadata_parsing_mode must be 'light' or 'complete'")


@dataclass(frozen=True)
class _SourceFileObservation:
    path: Path
    digest: str
    source_format: str
    file_size_bytes: int | None
    file_modified_at: str | None
    discovered_at: str


def utc_timestamp() -> str:
    """Return an ISO-8601 UTC timestamp suitable for SQLite text columns."""

    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def compute_sha256(file_path: str | Path, *, chunk_size: int = 1024 * 1024) -> str:
    """Compute the SHA-256 digest for a file path."""

    digest = hashlib.sha256()
    with open(file_path, "rb") as file_obj:
        for chunk in iter(lambda: file_obj.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def infer_source_format(file_path: str | Path) -> str:
    """Infer a neutral source format from a file suffix."""

    suffix = Path(file_path).suffix.lower().lstrip(".")
    return suffix or "unknown"


# ``json.dumps(..., ensure_ascii=False, sort_keys=True)`` builds a new encoder per call;
# one shared instance produces the same text without that per-row construction.
_JSON_ENCODER = json.JSONEncoder(ensure_ascii=False, sort_keys=True)


def _to_json(value: Any) -> str | None:
    if value is None:
        return None
    if type(value) is not dict and is_dataclass(value):
        value = asdict(value)
    return _JSON_ENCODER.encode(value)


def _as_mapping(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, dict):
        return dict(value)
    if is_dataclass(value):
        return asdict(value)

    result: dict[str, Any] = {}
    for name in dir(value):
        if name.startswith("_"):
            continue
        try:
            attr_value = getattr(value, name)
        except Exception:
            continue
        if callable(attr_value):
            continue
        result[name] = attr_value
    return result


def _get_value(value: Any, key: str, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value.get(key, default)
    return getattr(value, key, default)


def _coerce_bool_int(value: Any) -> int:
    return 1 if bool(value) else 0


def _metadata_candidate_evidence(candidate: Any) -> tuple[Any, ...]:
    return (
        _get_value(candidate, "field_name"),
        _get_value(candidate, "raw_value"),
        _get_value(candidate, "normalized_value"),
        _get_value(candidate, "source_type"),
        _get_value(candidate, "source_detail"),
        _get_value(candidate, "page_number"),
        _get_value(candidate, "region_name"),
        _get_value(candidate, "label_text"),
        _get_value(candidate, "rule_id"),
        float(_get_value(candidate, "confidence", 0.0)),
        _get_value(candidate, "evidence_text"),
    )


def _metadata_candidate_selected(candidate: Any) -> int:
    return _coerce_bool_int(_get_value(candidate, "selected", _get_value(candidate, "is_selected", False)))


def _manual_enrichment_candidates(metadata: Any) -> dict[str, MetadataCandidate | None]:
    metadata_json = _json_object(_get_value(metadata, "metadata_json"))
    overrides = _json_object(metadata_json.get("manual_overrides"))
    result = {}
    for name in sorted(REPORT_METADATA_EDITABLE_FIELDS.intersection(overrides)):
        source = _get_value(overrides[name], "source")
        if source not in ("manual", USER_SOURCE_TYPE, "metadata_review"):
            continue
        value = _get_value(metadata, name)
        result[name] = (
            None if value in (None, "") else MetadataCandidate.from_manual_edit(name, str(value), source_detail=source)
        )
    return result


def _coerce_float(value: Any) -> float | None:
    if type(value) is float:
        return value
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def validate_manual_number(value: Any, *, integer: bool = False) -> float | int | None:
    """Normalize manual numeric edits; only an explicit empty value clears a cell.

    Import coercion deliberately remains tolerant. Manual edits accept a single decimal
    comma or dot, never mixed/grouped separators, infinities or NaNs.
    """
    if value is None or value == "":
        return None
    text = str(value).strip()
    mantissa = re.split(r"[eE]", text, maxsplit=1)[0]
    if re.fullmatch(r"[+-]?[1-9]\d{0,2},\d{3}", mantissa, flags=re.ASCII):
        raise ValueError(f"Invalid number {value!r}; ambiguous: use 1.234 or 1234")
    exponent = r"" if integer else r"(?:[eE][+-]?\d{1,3})?"
    pattern = r"[+-]?(?:\d+(?:[.,]\d*)?|[.,]\d+)" + exponent
    if not re.fullmatch(pattern, text, flags=re.ASCII):
        raise ValueError(f"Invalid number {value!r}; use a decimal dot or comma without thousands separators")
    if integer:
        number = Decimal(text.replace(",", "."))
        if not number.is_finite() or number != number.to_integral_value():
            raise ValueError(f"Invalid number {value!r}; an integer is required")
        return int(number)
    number = float(text.replace(",", "."))
    if not math.isfinite(number):
        raise ValueError(f"Invalid number {value!r}; a finite number is required")
    return number


def _coerce_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _from_json(value: Any) -> Any:
    if value is None or value == "":
        return None
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None


def _json_object(value: Any) -> dict[str, Any]:
    decoded = _from_json(value)
    return dict(decoded) if isinstance(decoded, dict) else {}


def _manual_source(source: str | None) -> str:
    return str(source).strip() if source and str(source).strip() else "manual"


def _coerce_status_code(value: Any) -> str:
    status_code = str(value).strip().lower() if value is not None else ""
    if status_code not in MEASUREMENT_STATUS_CODES:
        raise ValueError(f"status_code must be one of {sorted(MEASUREMENT_STATUS_CODES)}")
    return status_code


def _status_from_outtol(outtol: float | None) -> tuple[int, str]:
    is_nok = bool(outtol is not None and outtol > 0)
    return _coerce_bool_int(is_nok), "nok" if is_nok else "ok"


def _measurement_status_values(measurement: Any, outtol: float | None) -> tuple[int, str]:
    status_code = _get_value(measurement, "status_code")
    if status_code not in (None, ""):
        normalized_status = _coerce_status_code(status_code)
        return _coerce_bool_int(normalized_status == "nok"), normalized_status

    is_nok = _get_value(measurement, "is_nok")
    if is_nok is not None:
        normalized_is_nok = _coerce_bool_int(is_nok)
        return normalized_is_nok, "nok" if normalized_is_nok else "ok"

    return _status_from_outtol(outtol)


def _metadata_persistence_values(metadata: Any) -> tuple[dict[str, Any], Any, str | None]:
    """Return ``(mapping, metadata_json, metadata_json_text)`` for the metadata row.

    A dataclass whose ``metadata_json`` is a plain dict is read field by field: the row
    stores only its scalar fields and that dict, so deep-copying everything else (the
    warnings, with their detail dicts) is wasted work. Whenever the dict cannot be encoded
    as it is (a nested dataclass, a circular reference), the generic path below runs
    exactly as before and produces the same result or the same error.
    """

    if (
        is_dataclass(metadata)
        and not isinstance(metadata, type)
        and type(getattr(metadata, "metadata_json", None)) is dict
    ):
        try:
            shallow = {item.name: getattr(metadata, item.name) for item in fields(metadata)}
            shallow_text = _to_json(shallow["metadata_json"])
        except (TypeError, ValueError):
            pass
        else:
            return shallow, shallow["metadata_json"], shallow_text
    metadata_map = _as_mapping(metadata)
    metadata_json = metadata_map.get("metadata_json")
    if metadata_json is None:
        metadata_json = {
            key: value
            for key, value in metadata_map.items()
            if key not in {"warnings"}
            and isinstance(value, (str, int, float, bool, type(None), list, tuple, dict))
        }
    return metadata_map, metadata_json, _to_json(metadata_json)


def _mapping_measurement_row(report_id: int, row_order: int, measurement: dict) -> tuple[Any, ...]:
    """Row tuple for a dict measurement; same values as the generic attribute path."""

    get = measurement.get
    explicit_order = get("row_order")
    outtol = _coerce_float(get("outtol"))
    status_code = get("status_code")
    if status_code not in (None, ""):
        status_code = _coerce_status_code(status_code)
        is_nok = 1 if status_code == "nok" else 0
    else:
        raw_is_nok = get("is_nok")
        if raw_is_nok is not None:
            is_nok = 1 if raw_is_nok else 0
            status_code = "nok" if is_nok else "ok"
        else:
            is_nok, status_code = _status_from_outtol(outtol)
    raw = get("raw_measurement_json", _UNSET)
    return (
        report_id,
        _coerce_int(get("page_number")),
        int(explicit_order if explicit_order is not None else row_order),
        get("header"),
        get("section_name"),
        get("feature_label"),
        get("characteristic_name"),
        get("characteristic_family"),
        get("description"),
        get("ax"),
        _coerce_float(get("nominal", get("nom"))),
        _coerce_float(get("tol_plus")),
        _coerce_float(get("tol_minus")),
        _coerce_float(get("bonus")),
        _coerce_float(get("meas")),
        _coerce_float(get("dev")),
        outtol,
        is_nok,
        status_code,
        _to_json(_as_mapping(measurement) if raw is _UNSET else raw),
    )


@dataclass(frozen=True)
class _PreparedMeasurementRows:
    """Legacy pickled state; cached tuples are ignored in favor of live source rows."""

    version: int
    source: list | tuple
    source_key: bytes
    rows: tuple[tuple[Any, ...], ...]

    def __iter__(self):
        return iter(self.source)


def _freeze_measurements(measurements):
    if type(measurements) is _PreparedMeasurementRows:
        measurements = measurements.source
    return tuple(measurements)


class ReportRepository:
    """Persistence facade for the report metadata schema."""

    def __init__(self, database: str, *, connection=None):
        self.database = database
        self.connection = connection
        self.join_edit_transaction = False

    def ensure_schema(self) -> None:
        ensure_report_schema(self.database, connection=self.connection)

    def _import_schema_is_ready(self) -> bool:
        if self.connection is not None:
            if is_unopened_import_database_absent(self.connection):
                return False
            return is_report_schema_ready_cached(self.connection)
        if path_is_file(self.database):
            try:
                with sqlite_readonly_connection_scope(self.database) as connection:
                    return is_report_schema_ready(connection)
            except OSError:
                pass
        return False

    @persist_stage("schema_probe")
    def _ensure_import_schema(self) -> None:
        if self._import_schema_is_ready():
            return
        self.ensure_schema()
        if not self._import_schema_is_ready():
            raise RuntimeError("Report schema is not ready after the existing migration")

    @staticmethod
    def _source_file_observation(
        source_path: str | Path,
        *,
        digest: str,
        source_format: str | None = None,
        discovered_at: str | None = None,
    ) -> _SourceFileObservation:
        path = Path(source_path).resolve()
        stat_result = path.stat() if path_is_file(path) else None
        modified_at = (
            datetime.fromtimestamp(stat_result.st_mtime, timezone.utc)
            .replace(microsecond=0)
            .isoformat()
            .replace("+00:00", "Z")
            if stat_result is not None
            else None
        )
        return _SourceFileObservation(
            path=path,
            digest=digest,
            source_format=source_format or infer_source_format(path),
            file_size_bytes=stat_result.st_size if stat_result is not None else None,
            file_modified_at=modified_at,
            discovered_at=discovered_at or utc_timestamp(),
        )

    @staticmethod
    def _upsert_source_file_observation(
        cursor,
        observation: _SourceFileObservation,
        *,
        ingested_at: str | None = None,
    ) -> SourceFileRecord:
        path = observation.path
        cursor.execute(
            """
            INSERT INTO source_files (
                sha256, file_size_bytes, source_format, discovered_at, ingested_at, is_active
            )
            VALUES (?, ?, ?, ?, ?, 1)
            ON CONFLICT(sha256) DO UPDATE SET
                file_size_bytes = excluded.file_size_bytes,
                source_format = excluded.source_format,
                discovered_at = excluded.discovered_at,
                ingested_at = COALESCE(excluded.ingested_at, source_files.ingested_at),
                is_active = 1
            """,
            (
                observation.digest,
                observation.file_size_bytes,
                observation.source_format,
                observation.discovered_at,
                ingested_at,
            ),
        )
        cursor.execute("SELECT id FROM source_files WHERE sha256 = ?", (observation.digest,))
        source_file_id = int(cursor.fetchone()[0])
        cursor.execute(
            """
            UPDATE source_file_locations
            SET is_active = 0
            WHERE absolute_path = ?
              AND source_file_id <> ?
              AND is_active = 1
            """,
            (str(path), source_file_id),
        )
        cursor.execute(
            """
            INSERT INTO source_file_locations (
                source_file_id,
                absolute_path,
                directory_path,
                file_name,
                file_extension,
                file_modified_at,
                discovered_at,
                is_active
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 1)
            ON CONFLICT(source_file_id, absolute_path) DO UPDATE SET
                directory_path = excluded.directory_path,
                file_name = excluded.file_name,
                file_extension = excluded.file_extension,
                file_modified_at = excluded.file_modified_at,
                discovered_at = excluded.discovered_at,
                is_active = 1
            """,
            (
                source_file_id,
                str(path),
                str(path.parent),
                path.name,
                path.suffix.lower(),
                observation.file_modified_at,
                observation.discovered_at,
            ),
        )
        return SourceFileRecord(
            id=source_file_id,
            sha256=observation.digest,
            absolute_path=str(path),
            directory_path=str(path.parent),
            file_name=path.name,
            file_extension=path.suffix.lower(),
            source_format=observation.source_format,
        )

    def upsert_source_file(
        self,
        source_path: str | Path,
        *,
        sha256: str | None = None,
        source_format: str | None = None,
        discovered_at: str | None = None,
        ingested_at: str | None = None,
    ) -> SourceFileRecord:
        """Insert or refresh source content and its path location."""

        path = Path(source_path).resolve()
        digest = sha256 or (
            compute_sha256(path)
            if path_is_file(path)
            else hashlib.sha256(str(path).encode("utf-8")).hexdigest()
        )
        observation = self._source_file_observation(
            path,
            digest=digest,
            source_format=source_format,
            discovered_at=discovered_at,
        )

        def _upsert(cursor) -> SourceFileRecord:
            return self._upsert_source_file_observation(
                cursor,
                observation,
                ingested_at=ingested_at,
            )

        return run_transaction_with_retry(self.database, _upsert, connection=self.connection)

    def upsert_parsed_report(
        self,
        *,
        source_file_id: int,
        parser_id: str,
        template_family: str,
        parse_status: str,
        parser_version: str | None = None,
        template_variant: str | None = None,
        parse_started_at: str | None = None,
        parse_finished_at: str | None = None,
        parse_duration_ms: int | None = None,
        page_count: int | None = None,
        measurement_count: int = 0,
        has_nok: bool = False,
        nok_count: int = 0,
        metadata_confidence: float | None = None,
        identity_hash: str | None = None,
        raw_report_json: Any = None,
    ) -> int:
        """Create or replace the parsed-report process row for one source file."""

        now = utc_timestamp()

        def _upsert(cursor) -> int:
            return self._upsert_parsed_report(
                cursor,
                source_file_id=source_file_id,
                parser_id=parser_id,
                parser_version=parser_version,
                template_family=template_family,
                template_variant=template_variant,
                parse_status=parse_status,
                parse_started_at=parse_started_at,
                parse_finished_at=parse_finished_at,
                parse_duration_ms=parse_duration_ms,
                page_count=page_count,
                measurement_count=measurement_count,
                has_nok=has_nok,
                nok_count=nok_count,
                metadata_confidence=metadata_confidence,
                identity_hash=identity_hash,
                raw_report_json=raw_report_json,
                now=now,
            )

        return run_transaction_with_retry(self.database, _upsert, connection=self.connection)

    def _upsert_parsed_report(self, cursor, **report_values: Any) -> int:
        """Compatibility full-replace helper that also clears dependent rows."""

        report_id = self._apply_parsed_report_row(cursor, **report_values)
        self._clear_full_report_replacement_children(cursor, report_id)
        return report_id

    def _apply_parsed_report_row(
        self,
        cursor,
        *,
        source_file_id: int,
        parser_id: str,
        template_family: str,
        parse_status: str,
        parser_version: str | None = None,
        template_variant: str | None = None,
        parse_started_at: str | None = None,
        parse_finished_at: str | None = None,
        parse_duration_ms: int | None = None,
        page_count: int | None = None,
        measurement_count: int = 0,
        has_nok: bool = False,
        nok_count: int = 0,
        metadata_confidence: float | None = None,
        identity_hash: str | None = None,
        raw_report_json: Any = None,
        now: str | None = None,
    ) -> int:
        now = now or utc_timestamp()
        cursor.execute(
            """
            INSERT INTO parsed_reports (
                source_file_id,
                parser_id,
                parser_version,
                template_family,
                template_variant,
                parse_status,
                parse_started_at,
                parse_finished_at,
                parse_duration_ms,
                page_count,
                measurement_count,
                has_nok,
                nok_count,
                metadata_confidence,
                identity_hash,
                raw_report_json,
                created_at,
                updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source_file_id) DO UPDATE SET
                parser_id = excluded.parser_id,
                parser_version = excluded.parser_version,
                template_family = excluded.template_family,
                template_variant = excluded.template_variant,
                parse_status = excluded.parse_status,
                parse_started_at = excluded.parse_started_at,
                parse_finished_at = excluded.parse_finished_at,
                parse_duration_ms = excluded.parse_duration_ms,
                page_count = excluded.page_count,
                measurement_count = excluded.measurement_count,
                has_nok = excluded.has_nok,
                nok_count = excluded.nok_count,
                metadata_confidence = excluded.metadata_confidence,
                identity_hash = excluded.identity_hash,
                raw_report_json = excluded.raw_report_json,
                updated_at = excluded.updated_at
            """,
            (
                int(source_file_id),
                parser_id,
                parser_version,
                template_family,
                template_variant,
                parse_status,
                parse_started_at,
                parse_finished_at,
                parse_duration_ms,
                page_count,
                int(measurement_count),
                _coerce_bool_int(has_nok),
                int(nok_count),
                metadata_confidence,
                identity_hash,
                _to_json(raw_report_json),
                now,
                now,
            ),
        )
        cursor.execute("SELECT id FROM parsed_reports WHERE source_file_id = ?", (int(source_file_id),))
        return int(cursor.fetchone()[0])

    @staticmethod
    def _clear_full_report_replacement_children(cursor, report_id: int) -> None:
        cursor.execute("DELETE FROM report_measurements WHERE report_id = ?", (report_id,))
        cursor.execute("DELETE FROM report_metadata_candidates WHERE report_id = ?", (report_id,))
        cursor.execute("DELETE FROM report_metadata_warnings WHERE report_id = ?", (report_id,))

    def _replace_report_metadata(
        self,
        cursor,
        report_id: int,
        metadata: Any,
        *,
        metadata_version: str,
        metadata_profile_id: str | None = None,
        metadata_profile_version: str | None = None,
    ) -> None:
        metadata_map, metadata_json, metadata_json_text = _metadata_persistence_values(metadata)

        cursor.execute(
            """
            INSERT INTO report_metadata (
                report_id,
                reference,
                reference_raw,
                report_date,
                report_time,
                part_name,
                revision,
                sample_number,
                sample_number_kind,
                stats_count_raw,
                stats_count_int,
                operator_name,
                comment,
                metadata_version,
                metadata_profile_id,
                metadata_profile_version,
                metadata_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(report_id) DO UPDATE SET
                reference = excluded.reference,
                reference_raw = excluded.reference_raw,
                report_date = excluded.report_date,
                report_time = excluded.report_time,
                part_name = excluded.part_name,
                revision = excluded.revision,
                sample_number = excluded.sample_number,
                sample_number_kind = excluded.sample_number_kind,
                stats_count_raw = excluded.stats_count_raw,
                stats_count_int = excluded.stats_count_int,
                operator_name = excluded.operator_name,
                comment = excluded.comment,
                metadata_version = excluded.metadata_version,
                metadata_profile_id = excluded.metadata_profile_id,
                metadata_profile_version = excluded.metadata_profile_version,
                metadata_json = excluded.metadata_json
            """,
            (
                int(report_id),
                metadata_map.get("reference"),
                metadata_map.get("reference_raw"),
                metadata_map.get("report_date"),
                metadata_map.get("report_time"),
                metadata_map.get("part_name"),
                metadata_map.get("revision"),
                metadata_map.get("sample_number"),
                metadata_map.get("sample_number_kind"),
                metadata_map.get("stats_count_raw"),
                metadata_map.get("stats_count_int"),
                metadata_map.get("operator_name"),
                metadata_map.get("comment"),
                metadata_version,
                metadata_profile_id,
                metadata_profile_version,
                metadata_json_text,
            ),
        )
        upsert_report_parse_state(cursor, int(report_id), metadata_json)

    def replace_report_metadata(
        self,
        report_id: int,
        metadata: Any,
        *,
        metadata_version: str,
        metadata_profile_id: str | None = None,
        metadata_profile_version: str | None = None,
    ) -> None:
        """Replace canonical selected metadata for a parsed report."""

        def _replace(cursor) -> None:
            self._replace_report_metadata(
                cursor,
                report_id,
                metadata,
                metadata_version=metadata_version,
                metadata_profile_id=metadata_profile_id,
                metadata_profile_version=metadata_profile_version,
            )

        run_transaction_with_retry(self.database, _replace, connection=self.connection)

    def _persist_metadata_candidates(
        self, cursor, report_id: int, candidates: Iterable[Any], *, created_at: str, replace: bool = False,
    ) -> None:
        rows = [
            (int(report_id), *_metadata_candidate_evidence(candidate), _metadata_candidate_selected(candidate), created_at)
            for candidate in candidates
        ]

        if replace:
            cursor.execute("DELETE FROM report_metadata_candidates WHERE report_id = ?", (int(report_id),))
        self._insert_metadata_candidate_rows(cursor, rows)

    @staticmethod
    def _insert_metadata_candidate_rows(cursor, rows) -> None:
        cursor.executemany(
            """
            INSERT INTO report_metadata_candidates (
                report_id,
                field_name,
                raw_value,
                normalized_value,
                source_type,
                source_detail,
                page_number,
                region_name,
                label_text,
                rule_id,
                confidence,
                evidence_text,
                is_selected,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )

    def _replace_metadata_candidates(self, cursor, report_id: int, candidates: Iterable[Any]) -> None:
        self._persist_metadata_candidates(
            cursor, report_id, candidates, created_at=utc_timestamp(), replace=True,
        )

    @staticmethod
    def _changed_manual_metadata_fields(cursor, report, fields):
        updates, candidate_values = {}, {}
        for name, value in fields.items():
            selected_value = value
            if name != "stats_count_int" and type(value) in (bool, int, float):
                # Match SQLite's TEXT affinity without changing the caller's JSON value.
                selected_value = cursor.execute("SELECT CAST(? AS TEXT)", (value,)).fetchone()[0]
            if report[name] != selected_value:
                updates[name] = value
                candidate_values[name] = selected_value
        return updates, candidate_values

    def _update_manual_metadata_candidates(
        self, cursor, report_id: int, fields: dict[str, Any], *, source: str, now: str,
    ) -> None:
        cursor.executemany(
            """
            UPDATE report_metadata_candidates
            SET is_selected = 0
            WHERE report_id = ? AND field_name = ? AND is_selected = 1
            """,
            ((int(report_id), name) for name in fields),
        )
        candidates = (
            MetadataCandidate.from_manual_edit(name, str(value), source_detail=source)
            for name, value in fields.items()
            if value not in (None, "")
        )
        self._persist_metadata_candidates(cursor, report_id, candidates, created_at=now)

    def replace_metadata_candidates(self, report_id: int, candidates: Iterable[Any]) -> None:
        """Replace persisted metadata candidates for a parsed report."""

        def _replace(cursor) -> None:
            self._replace_metadata_candidates(cursor, report_id, candidates)

        run_transaction_with_retry(self.database, _replace, connection=self.connection)

    def _replace_metadata_warnings(self, cursor, report_id: int, warnings: Iterable[Any]) -> None:
        rows = []
        created_at = utc_timestamp()
        for warning in warnings:
            details = _get_value(warning, "details", _get_value(warning, "details_json"))
            rows.append(
                (
                    int(report_id),
                    _get_value(warning, "code"),
                    _get_value(warning, "field_name"),
                    _get_value(warning, "severity", "warning"),
                    _get_value(warning, "message"),
                    _to_json(details),
                    created_at,
                )
            )

        cursor.execute("DELETE FROM report_metadata_warnings WHERE report_id = ?", (int(report_id),))
        cursor.executemany(
            """
            INSERT INTO report_metadata_warnings (
                report_id,
                code,
                field_name,
                severity,
                message,
                details_json,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )

    def replace_metadata_warnings(self, report_id: int, warnings: Iterable[Any]) -> None:
        """Replace persisted metadata warnings for a parsed report."""

        def _replace(cursor) -> None:
            self._replace_metadata_warnings(cursor, report_id, warnings)

        run_transaction_with_retry(self.database, _replace, connection=self.connection)

    def replace_report_metadata_enrichment(
        self,
        report_id: int,
        metadata: Any,
        *,
        candidates: Iterable[Any],
        warnings: Iterable[Any],
        metadata_version: str,
        metadata_profile_id: str | None = None,
        metadata_profile_version: str | None = None,
        parse_status: str | None = None,
        metadata_confidence: float | None = None,
        identity_hash: str | None | object = _UNSET,
        recompute_identity_hash: bool = False,
        raw_report_json: Any = _UNSET,
        approval: ReportEnrichmentApproval | None = None,
        expected_metadata_json: str | None | object = _UNSET,
    ) -> None:
        """Replace enrichment; optional approval guards every transaction attempt.

        Guarded calls own the transaction on an owned or idle borrowed connection.
        An already-active borrowed transaction is rejected without committing or
        rolling back its caller's work. Unguarded callers retain legacy behavior.
        The complete OCR workflow binds its metadata snapshot before replacing
        candidates and retains evidence for manual edits and accepted OCR fields.
        """

        if recompute_identity_hash and identity_hash is not _UNSET:
            raise ValueError("Specify an identity hash or ask to recompute it")
        if approval is not None:
            if not isinstance(approval, ReportEnrichmentApproval):
                raise TypeError("Invalid enrichment approval")
            approval.validate_entry(self.database, self.connection)
        candidate_values, warning_values = tuple(candidates), tuple(warnings)
        now = utc_timestamp()

        def _replace(cursor) -> None:
            self._validate_enrichment_target(cursor, report_id, approval)
            if expected_metadata_json is not _UNSET:
                self._verify_enrichment_metadata_snapshot(cursor, report_id, expected_metadata_json)

            self._replace_report_metadata(
                cursor,
                report_id,
                metadata,
                metadata_version=metadata_version,
                metadata_profile_id=metadata_profile_id,
                metadata_profile_version=metadata_profile_version,
            )
            self._replace_enrichment_candidates(
                cursor, report_id, metadata, candidate_values, now,
                expected_metadata_json=expected_metadata_json,
            )
            self._replace_metadata_warnings(cursor, report_id, warning_values)

            cursor.execute(
                "UPDATE parsed_reports SET updated_at = ? WHERE id = ?",
                (now, int(report_id)),
            )
            if parse_status is not None:
                cursor.execute(
                    "UPDATE parsed_reports SET parse_status = ? WHERE id = ?",
                    (parse_status, int(report_id)),
                )
            if metadata_confidence is not None:
                cursor.execute(
                    "UPDATE parsed_reports SET metadata_confidence = ? WHERE id = ?",
                    (float(metadata_confidence), int(report_id)),
                )
            self._update_enrichment_identity(cursor, report_id, metadata, identity_hash, recompute_identity_hash)
            if raw_report_json is not _UNSET:
                cursor.execute(
                    "UPDATE parsed_reports SET raw_report_json = ? WHERE id = ?",
                    (_to_json(raw_report_json), int(report_id)),
                )
            if approval is not None:
                # Last substantive operation before the helper commits. Any
                # rejection propagates and rolls back every enrichment mutation.
                approval.verify_live()

        run_transaction_with_retry(self.database, _replace, connection=self.connection)

    @staticmethod
    def _update_enrichment_identity(
        cursor, report_id: int, metadata: Any, identity_hash, recompute: bool,
    ) -> None:
        if recompute:
            # Format fields continue to describe the existing measurement parse.
            parser_id, family, variant, pages = cursor.execute(
                "SELECT parser_id, template_family, template_variant, page_count FROM parsed_reports WHERE id = ?",
                (int(report_id),),
            ).fetchone()
            identity_hash = build_report_identity_hash(replace(
                metadata, parser_id=parser_id, template_family=family, template_variant=variant, page_count=pages,
            ))
        if identity_hash is not _UNSET:
            cursor.execute(
                "UPDATE parsed_reports SET identity_hash = ? WHERE id = ?",
                (identity_hash, int(report_id)),
            )

    @staticmethod
    def _verify_enrichment_metadata_snapshot(cursor, report_id: int, expected) -> None:
        if not cursor.connection.in_transaction:
            cursor.execute("BEGIN IMMEDIATE")
        row = cursor.execute(
            "SELECT metadata_json FROM report_metadata WHERE report_id = ?", (int(report_id),),
        ).fetchone()
        if (row[0] if row else None) != expected:
            raise ValueError("Report metadata changed before enrichment could be applied")

    def _replace_enrichment_candidates(
        self, cursor, report_id: int, metadata, candidates, now: str, *, expected_metadata_json,
    ) -> None:
        if expected_metadata_json is _UNSET:
            self._replace_metadata_candidates(cursor, report_id, candidates)
            return
        manual = _manual_enrichment_candidates(metadata)
        reviewed = accepted_ocr_fields(_json_object(expected_metadata_json)) - manual.keys()
        if not manual and not reviewed:
            self._replace_metadata_candidates(cursor, report_id, candidates)
            return

        retained_fields = {}
        metadata_json = _json_object(_get_value(metadata, "metadata_json"))
        sources = _json_object(metadata_json.get("field_sources"))
        if "stats_count_int" in manual and "stats_count_raw" not in manual:
            # Retain raw evidence even when fresh OCR agrees with the canonical value.
            # Selection still requires a candidate for the merged value and its recorded source.
            raw_value = _get_value(metadata, "stats_count_raw")
            raw_source = sources.get("stats_count_raw")
            retained_fields["stats_count_raw"] = (raw_value, raw_source) if raw_value and raw_source else None
        selections = {
            name: (candidate.normalized_value, USER_SOURCE_TYPE) if candidate is not None else None
            for name, candidate in manual.items()
        }
        selections.update(retained_fields)
        selections.update({name: (_get_value(metadata, name), sources.get(name)) for name in reviewed})
        selected_fields, known_evidence = self._retain_enrichment_candidate_history(
            cursor, report_id, selections, reviewed,
        )
        rows = []
        for candidate in candidates:
            evidence = _metadata_candidate_evidence(candidate)
            name = evidence[0]
            if name in selections:
                if evidence in known_evidence:
                    continue
                known_evidence.add(evidence)
                selected = name not in selected_fields and evidence[2:4] == retained_fields.get(name)
                if selected:
                    selected_fields.add(name)
                rows.append((int(report_id), *evidence, int(selected), now))
            else:
                rows.append((int(report_id), *evidence, _metadata_candidate_selected(candidate), now))
        for name, candidate in manual.items():
            if candidate is not None and name not in selected_fields:
                rows.append((int(report_id), *_metadata_candidate_evidence(candidate), 1, now))
        self._insert_metadata_candidate_rows(cursor, rows)

    @staticmethod
    def _retain_enrichment_candidate_history(cursor, report_id: int, selections, reviewed):
        previous = cursor.execute(
            """
            SELECT id, is_selected, field_name, raw_value, normalized_value, source_type,
                   source_detail, page_number, region_name, label_text, rule_id, confidence, evidence_text
            FROM report_metadata_candidates
            WHERE report_id = ?
            ORDER BY is_selected DESC, id DESC
            """,
            (int(report_id),),
        ).fetchall()
        replaced_fields, selected_fields, evidence_seen = set(), set(), set()
        selection_changes = []
        for candidate_id, was_selected, *evidence in previous:
            name, _raw, normalized, source, *_details = evidence
            if name not in selections:
                replaced_fields.add(name)
                continue
            evidence_seen.add(tuple(evidence))
            selected = (
                name not in selected_fields and (normalized, source) == selections[name]
                and (name not in reviewed or was_selected)
            )
            if selected:
                selected_fields.add(name)
            if was_selected != selected:
                selection_changes.append((int(selected), int(report_id), candidate_id))
        cursor.executemany(
            "DELETE FROM report_metadata_candidates WHERE report_id = ? AND field_name = ?",
            ((int(report_id), name) for name in replaced_fields),
        )
        cursor.executemany(
            "UPDATE report_metadata_candidates SET is_selected = ? WHERE report_id = ? AND id = ?",
            selection_changes,
        )
        return selected_fields, evidence_seen

    @staticmethod
    def _validate_enrichment_target(cursor, report_id: int, approval: ReportEnrichmentApproval | None) -> None:
        if approval is None:
            cursor.execute("SELECT id FROM parsed_reports WHERE id = ?", (int(report_id),))
            if cursor.fetchone() is None:
                raise ValueError(f"Report {report_id} does not exist")
            return
        cursor.execute("BEGIN IMMEDIATE")
        cursor.execute(
            "SELECT sf.sha256 FROM parsed_reports pr "
            "JOIN source_files sf ON sf.id = pr.source_file_id WHERE pr.id = ?",
            (int(report_id),),
        )
        target = cursor.fetchone()
        if target is None or str(target[0]).casefold() != approval.expected_source_sha256.casefold():
            raise ValueError("Enrichment target no longer matches approved source")
        approval.verify_live()

    def append_metadata_warning(self, report_id: int, warning: Any) -> None:
        """Append one metadata warning without replacing existing warning rows."""

        created_at = utc_timestamp()
        details = _get_value(warning, "details", _get_value(warning, "details_json"))

        def _insert(cursor) -> None:
            cursor.execute(
                """
                INSERT INTO report_metadata_warnings (
                    report_id,
                    code,
                    field_name,
                    severity,
                    message,
                    details_json,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(report_id),
                    _get_value(warning, "code"),
                    _get_value(warning, "field_name"),
                    _get_value(warning, "severity", "warning"),
                    _get_value(warning, "message"),
                    _to_json(details),
                    created_at,
                ),
            )

        run_transaction_with_retry(self.database, _insert, connection=self.connection)

    def replace_measurements(self, report_id: int, measurements: Iterable[Any]) -> None:
        """Replace flat measurements and refresh report-level summaries atomically."""

        rows = self._measurement_rows(report_id, measurements)
        now = utc_timestamp()

        def _replace(cursor) -> None:
            self._replace_measurements(cursor, report_id, rows)
            self._refresh_measurement_summary(cursor, report_id, now=now)

        run_transaction_with_retry(self.database, _replace, connection=self.connection)

    @persist_stage("row_building")
    def _measurement_rows(self, report_id: int, measurements: Iterable[Any]) -> list[tuple[Any, ...]]:
        report_id = int(report_id)
        if type(measurements) is _PreparedMeasurementRows:
            measurements = measurements.source
        rows = []
        for row_order, measurement in enumerate(measurements, start=1):
            if isinstance(measurement, dict):
                rows.append(_mapping_measurement_row(report_id, row_order, measurement))
                continue
            explicit_order = _get_value(measurement, "row_order")
            outtol = _coerce_float(_get_value(measurement, "outtol"))
            is_nok, status_code = _measurement_status_values(measurement, outtol)
            rows.append(
                (
                    report_id,
                    _coerce_int(_get_value(measurement, "page_number")),
                    int(explicit_order if explicit_order is not None else row_order),
                    _get_value(measurement, "header"),
                    _get_value(measurement, "section_name"),
                    _get_value(measurement, "feature_label"),
                    _get_value(measurement, "characteristic_name"),
                    _get_value(measurement, "characteristic_family"),
                    _get_value(measurement, "description"),
                    _get_value(measurement, "ax"),
                    _coerce_float(_get_value(measurement, "nominal", _get_value(measurement, "nom"))),
                    _coerce_float(_get_value(measurement, "tol_plus")),
                    _coerce_float(_get_value(measurement, "tol_minus")),
                    _coerce_float(_get_value(measurement, "bonus")),
                    _coerce_float(_get_value(measurement, "meas")),
                    _coerce_float(_get_value(measurement, "dev")),
                    outtol,
                    is_nok,
                    status_code,
                    _to_json(_get_value(measurement, "raw_measurement_json", _as_mapping(measurement))),
                )
            )
        return rows

    def _replace_measurements(self, cursor, report_id: int, rows: Iterable[tuple[Any, ...]]) -> None:
        cursor.execute("DELETE FROM report_measurements WHERE report_id = ?", (int(report_id),))
        cursor.executemany(
            """
            INSERT INTO report_measurements (
                report_id,
                page_number,
                row_order,
                header,
                section_name,
                feature_label,
                characteristic_name,
                characteristic_family,
                description,
                ax,
                nominal,
                tol_plus,
                tol_minus,
                bonus,
                meas,
                dev,
                outtol,
                is_nok,
                status_code,
                raw_measurement_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )

    def _refresh_measurement_summary(
        self,
        cursor,
        report_id: int,
        *,
        now: str | None = None,
    ) -> tuple[int, int, int]:
        """Refresh and return ``(measurement_count, has_nok, nok_count)``."""

        cursor.execute(
            """
            SELECT COUNT(*), COALESCE(SUM(CASE WHEN is_nok = 1 THEN 1 ELSE 0 END), 0)
            FROM report_measurements
            WHERE report_id = ?
            """,
            (int(report_id),),
        )
        measurement_count, nok_count = (int(value) for value in cursor.fetchone())
        has_nok = _coerce_bool_int(nok_count > 0)
        cursor.execute(
            """
            UPDATE parsed_reports
            SET measurement_count = ?,
                has_nok = ?,
                nok_count = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (measurement_count, has_nok, nok_count, now or utc_timestamp(), int(report_id)),
        )
        if cursor.rowcount != 1:
            raise ValueError(f"Report {report_id} does not exist")
        return measurement_count, has_nok, nok_count

    def _apply_report_metadata_updates(
        self, cursor, report_id: int, report: dict[str, Any], updates: dict[str, Any], *,
        source: str, reason: str | None, now: str,
    ) -> tuple[dict[str, Any], dict[str, Any]] | None:
        candidate_values = {}
        if source in {"manual", USER_SOURCE_TYPE}:
            updates, candidate_values = self._changed_manual_metadata_fields(cursor, report, updates)
            if not updates:
                return None

        metadata_json = _json_object(report.get("metadata_json"))
        field_sources = dict(metadata_json.get("field_sources") or {})
        manual_overrides = dict(metadata_json.get("manual_overrides") or {})
        for field_name, value in updates.items():
            metadata_json[field_name] = value
            field_sources[field_name] = source
            override = {"value": value, "source": source, "updated_at": now}
            if reason:
                override["reason"] = reason
            manual_overrides[field_name] = override
            report[field_name] = value
        metadata_json["field_sources"] = field_sources
        metadata_json["manual_overrides"] = manual_overrides

        if "sample_number" in candidate_values:
            report["sample_number_kind"] = "unknown"
            metadata_json["sample_number_provenance"] = source
            cursor.execute("UPDATE report_metadata SET sample_number_kind = 'unknown' WHERE report_id = ?", (int(report_id),))
            self._clear_sample_source_warnings(cursor, report_id)
        for field_name, value in updates.items():
            cursor.execute(REPORT_METADATA_FIELD_UPDATE_SQL[field_name], (value, int(report_id)))
        cursor.execute(
            "UPDATE report_metadata SET metadata_json = ? WHERE report_id = ?",
            (_to_json(metadata_json), int(report_id)),
        )
        upsert_report_parse_state(cursor, int(report_id), metadata_json)
        if candidate_values:
            self._update_manual_metadata_candidates(cursor, report_id, candidate_values, source=source, now=now)
        return metadata_json, updates

    @staticmethod
    def _clear_sample_source_warnings(cursor, report_id: int) -> None:
        cursor.execute(
            "DELETE FROM report_metadata_warnings WHERE report_id = ? AND field_name = 'sample_number' "
            "AND code IN (?, ?)",
            (int(report_id), SAMPLE_NUMBER_PROJECTION_WARNING_CODE, SAMPLE_NUMBER_COMMENT_WARNING_CODE),
        )

    def accept_deferred_ocr(self, approval: StoredOcrApproval) -> None:
        """Promote the exact candidate approved in Report details within one guarded edit."""
        if not isinstance(approval, StoredOcrApproval) or approval.database.identity is None or self.connection is not None:
            raise ValueError("Accepting stored OCR requires an approved report in an existing database.")
        binding = approval.database
        binding.require(self.database)
        database = str(binding.path)

        def apply(cursor):
            cursor.execute("BEGIN IMMEDIATE")
            binding.require(self.database)
            receipt = read_stored_ocr_receipt(cursor, approval.report_id)
            if receipt is None:
                raise ValueError("The stored OCR suggestion changed. Reopen Report details and review it again.")
            metadata_json, records = receipt
            current = read_deferred_ocr_approval(
                cursor, binding, approval.report_id, approval.field_name, records.get(approval.field_name),
            )
            if current != approval:
                raise ValueError("The stored OCR suggestion changed. Reopen Report details and review it again.")
            self._persist_deferred_ocr_acceptance(cursor, current, metadata_json, records)
            binding.require(self.database)

        with sqlite_connection_scope(database, initialize_wal=False, existing_identity=binding.identity) as connection:
            run_transaction_with_retry(database, apply, connection=connection)

    def _persist_deferred_ocr_acceptance(self, cursor, approval, metadata_json: dict, records: dict) -> None:
        report_id, name, value = approval.report_id, approval.field_name, approval.normalized_value
        source, now = approval.source_type, utc_timestamp()
        report = self._load_report_for_metadata_update(cursor, report_id)
        report[name] = metadata_json[name] = value
        field_sources = _json_object(metadata_json.get("field_sources"))
        field_sources[name] = source
        metadata_json["field_sources"] = field_sources
        manual = _json_object(metadata_json.get("manual_overrides"))
        manual.pop(name, None)
        metadata_json["manual_overrides"] = manual

        review = metadata_json["metadata_review"]
        review["accepted_ocr_fields"] = sorted(accepted_ocr_fields(metadata_json) | {name})
        prior_fields = review.get("ocr_fields")
        prior_fields = {item for item in prior_fields if isinstance(item, str)} if isinstance(prior_fields, list) else set()
        review["ocr_fields"] = sorted(prior_fields | {name})
        records[name].update(decision=OCR_ACCEPTED, candidate_id=approval.candidate_id, accepted_at=now)

        cursor.execute(REPORT_METADATA_FIELD_UPDATE_SQL[name], (value, report_id))
        if name == "sample_number":
            self._apply_reviewed_sample_source(cursor, report, metadata_json, report_id, source, now)
        cursor.execute("UPDATE report_metadata SET metadata_json = ? WHERE report_id = ?", (_to_json(metadata_json), report_id))
        upsert_report_parse_state(cursor, report_id, metadata_json)
        cursor.execute(
            "UPDATE report_metadata_candidates SET is_selected = (id = ?) WHERE report_id = ? AND field_name = ? "
            "AND is_selected <> (id = ?)", (approval.candidate_id, report_id, name, approval.candidate_id),
        )
        self._finalize_report_metadata_update(cursor, report_id, report, metadata_json, {name: value}, now)

    def _apply_reviewed_sample_source(self, cursor, report, metadata_json, report_id, source, now):
        report["sample_number_kind"] = reviewed_ocr_sample_kind(source)
        metadata_json["sample_number_provenance"] = source
        cursor.execute("UPDATE report_metadata SET sample_number_kind = ? WHERE report_id = ?",
                       (report["sample_number_kind"], report_id))
        self._clear_sample_source_warnings(cursor, report_id)
        for warning in sample_number_source_warnings((), source):
            cursor.execute(
                "INSERT INTO report_metadata_warnings (report_id, code, field_name, severity, message, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (report_id, warning.code, warning.field_name, warning.severity, warning.message, now),
            )

    @staticmethod
    def _load_report_for_metadata_update(cursor, report_id: int) -> dict[str, Any]:
        cursor.execute(
            """
            SELECT
                pr.id,
                pr.parser_id,
                pr.template_family,
                pr.template_variant,
                pr.metadata_confidence,
                pr.page_count,
                pr.identity_hash,
                rm.report_id AS metadata_report_id,
                rm.reference,
                rm.reference_raw,
                rm.report_date,
                rm.report_time,
                rm.part_name,
                rm.revision,
                rm.sample_number,
                rm.sample_number_kind,
                rm.stats_count_raw,
                rm.stats_count_int,
                rm.operator_name,
                rm.comment,
                rm.metadata_json
            FROM parsed_reports pr
            LEFT JOIN report_metadata rm ON rm.report_id = pr.id
            WHERE pr.id = ?
            """,
            (int(report_id),),
        )
        row = cursor.fetchone()
        if row is None:
            raise ValueError(f"Report {report_id} does not exist")

        columns = [description[0] for description in cursor.description]
        report = dict(zip(columns, row))
        if report["metadata_report_id"] is None:
            raise ValueError(f"Report {report_id} has no metadata row to update")
        return report

    def _finalize_report_metadata_update(self, cursor, report_id, report, metadata_json, updates, now):
        identity_changed = bool(REPORT_IDENTITY_FIELDS.intersection(updates))
        new_identity_hash = report["identity_hash"]
        if identity_changed:
            metadata = CanonicalReportMetadata(
                parser_id=report["parser_id"],
                template_family=report["template_family"],
                template_variant=report["template_variant"],
                metadata_confidence=report["metadata_confidence"] or 0.0,
                reference=report.get("reference"),
                reference_raw=report.get("reference_raw"),
                report_date=report.get("report_date"),
                report_time=report.get("report_time"),
                part_name=report.get("part_name"),
                revision=report.get("revision"),
                sample_number=report.get("sample_number"),
                sample_number_kind=report.get("sample_number_kind"),
                stats_count_raw=report.get("stats_count_raw"),
                stats_count_int=report.get("stats_count_int"),
                operator_name=report.get("operator_name"),
                comment=report.get("comment"),
                page_count=report.get("page_count"),
                metadata_json=metadata_json,
                warnings=(),
            )
            new_identity_hash = build_report_identity_hash(metadata)
            cursor.execute(
                """
                UPDATE parsed_reports
                SET identity_hash = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_identity_hash, now, int(report_id)),
            )
            cursor.execute(
                """
                DELETE FROM report_metadata_warnings
                WHERE report_id = ?
                  AND code = ?
                """,
                (int(report_id), SEMANTIC_DUPLICATE_WARNING_CODE),
            )
        else:
            cursor.execute(
                "UPDATE parsed_reports SET updated_at = ? WHERE id = ?",
                (now, int(report_id)),
            )

        if identity_changed and new_identity_hash:
            self._persist_semantic_duplicate_warnings(cursor, int(report_id), new_identity_hash)

    def update_report_metadata_fields(
        self,
        report_id: int,
        fields: dict[str, Any],
        *,
        source: str | None = None,
        reason: str | None = None,
    ) -> None:
        """Update selected report metadata fields and refresh identity-derived warnings."""

        if not fields:
            return
        unknown_fields = set(fields) - REPORT_METADATA_EDITABLE_FIELDS
        if unknown_fields:
            raise ValueError(f"Unsupported report metadata fields: {sorted(unknown_fields)}")

        normalized_fields = dict(fields)
        if "stats_count_int" in normalized_fields:
            normalized_fields["stats_count_int"] = validate_manual_number(normalized_fields["stats_count_int"], integer=True)
        elif "stats_count_raw" in normalized_fields:
            normalized_fields["stats_count_int"] = _coerce_int(normalized_fields["stats_count_raw"])

        now = utc_timestamp()
        source_value = _manual_source(source)

        def _update(cursor) -> None:
            report = self._load_report_for_metadata_update(cursor, report_id)
            applied = self._apply_report_metadata_updates(
                cursor, report_id, report, normalized_fields, source=source_value, reason=reason, now=now,
            )
            if applied is None:
                return
            metadata_json, updates = applied

            self._finalize_report_metadata_update(cursor, report_id, report, metadata_json, updates, now)

        run_transaction_with_retry(
            self.database, _update, connection=self.connection,
            join_transaction=self.join_edit_transaction,
        )

    @staticmethod
    def _prepare_measurement_field_updates(fields: dict[str, Any]) -> dict[str, Any]:
        unknown_fields = set(fields) - MEASUREMENT_EDITABLE_FIELDS
        if unknown_fields:
            raise ValueError(f"Unsupported measurement fields: {sorted(unknown_fields)}")

        normalized_fields = dict(fields)
        for field_name in MEASUREMENT_FLOAT_FIELDS.intersection(normalized_fields):
            normalized_fields[field_name] = validate_manual_number(normalized_fields[field_name])
        for field_name in MEASUREMENT_INT_FIELDS.intersection(normalized_fields):
            normalized_fields[field_name] = validate_manual_number(normalized_fields[field_name], integer=True)
        if "row_order" in normalized_fields and normalized_fields["row_order"] is None:
            raise ValueError("row_order must be an integer")
        if "is_nok" in normalized_fields:
            normalized_fields["is_nok"] = _coerce_bool_int(normalized_fields["is_nok"])
        if "status_code" in normalized_fields:
            normalized_fields["status_code"] = _coerce_status_code(normalized_fields["status_code"])
        return normalized_fields

    @staticmethod
    def _load_measurement_for_update(cursor, measurement_id: int) -> dict[str, Any]:
        cursor.execute(
            """
            SELECT
                id,
                report_id,
                page_number,
                row_order,
                header,
                section_name,
                feature_label,
                characteristic_name,
                characteristic_family,
                description,
                ax,
                nominal,
                tol_plus,
                tol_minus,
                bonus,
                meas,
                dev,
                outtol,
                is_nok,
                status_code,
                raw_measurement_json
            FROM report_measurements
            WHERE id = ?
            """,
            (int(measurement_id),),
        )
        row = cursor.fetchone()
        if row is None:
            raise ValueError(f"Measurement {measurement_id} does not exist")
        columns = [description[0] for description in cursor.description]
        return dict(zip(columns, row))

    @staticmethod
    def _prepare_measurement_update_values(
        measurement: dict[str, Any],
        normalized_fields: dict[str, Any],
        *,
        source_value: str,
        reason: str | None,
        now: str,
    ) -> dict[str, Any]:
        old_header = measurement.get("header")
        update_values = dict(normalized_fields)

        if "header" in update_values:
            new_header = update_values["header"]
            for dependent_field in ("section_name", "feature_label", "description"):
                if dependent_field in update_values:
                    continue
                current_value = measurement.get(dependent_field)
                if current_value in (None, "", old_header):
                    update_values[dependent_field] = new_header

        if "status_code" in update_values:
            update_values["is_nok"] = 1 if update_values["status_code"] == "nok" else 0
        elif "is_nok" in update_values:
            update_values["status_code"] = "nok" if update_values["is_nok"] else "ok"
        elif "outtol" in update_values:
            is_nok, status_code = _status_from_outtol(update_values["outtol"])
            update_values["is_nok"] = is_nok
            update_values["status_code"] = status_code

        if "raw_measurement_json" in update_values:
            raw_measurement_json = update_values.pop("raw_measurement_json")
            raw_json = _json_object(raw_measurement_json)
        else:
            raw_json = _json_object(measurement.get("raw_measurement_json"))
            if "header" in update_values:
                raw_json["header"] = update_values["header"]
            manual_overrides = dict(raw_json.get("manual_overrides") or {})
            for field_name, value in update_values.items():
                if field_name in raw_json or field_name == "header":
                    raw_json[field_name] = value
                override_record = {
                    "value": value,
                    "source": source_value,
                    "updated_at": now,
                }
                if reason:
                    override_record["reason"] = reason
                manual_overrides[field_name] = override_record
            raw_json["manual_overrides"] = manual_overrides

        update_values["raw_measurement_json"] = _to_json(raw_json)
        return update_values

    @staticmethod
    def _apply_measurement_field_updates(
        cursor,
        measurement_id: int,
        update_values: dict[str, Any],
    ) -> None:
        for field_name, value in update_values.items():
            cursor.execute(
                MEASUREMENT_FIELD_UPDATE_SQL[field_name],
                (value, int(measurement_id)),
            )

    def update_measurement_fields(
        self,
        measurement_id: int,
        fields: dict[str, Any],
        *,
        source: str | None = None,
        reason: str | None = None,
    ) -> None:
        """Update selected measurement fields and keep status/raw JSON coherent."""

        if not fields:
            return
        normalized_fields = self._prepare_measurement_field_updates(fields)
        now = utc_timestamp()
        source_value = _manual_source(source)

        def _update(cursor) -> None:
            measurement = self._load_measurement_for_update(cursor, measurement_id)
            update_values = self._prepare_measurement_update_values(
                measurement,
                normalized_fields,
                source_value=source_value,
                reason=reason,
                now=now,
            )
            self._apply_measurement_field_updates(cursor, measurement_id, update_values)
            self._refresh_measurement_summary(cursor, int(measurement["report_id"]), now=now)

        run_transaction_with_retry(
            self.database, _update, connection=self.connection,
            join_transaction=self.join_edit_transaction,
        )

    def _persist_semantic_duplicate_warnings(self, cursor, report_id: int, identity_hash: str | None) -> int:
        if not identity_hash:
            return 0

        created_at = utc_timestamp()
        cursor.execute(
            """
            SELECT other.id
            FROM parsed_reports current
            JOIN parsed_reports other
              ON other.identity_hash = current.identity_hash
             AND other.id <> current.id
             AND other.source_file_id <> current.source_file_id
            WHERE current.id = ?
              AND current.identity_hash = ?
            """,
            (int(report_id), identity_hash),
        )
        duplicate_ids = [int(row[0]) for row in cursor.fetchall()]
        if not duplicate_ids:
            return 0

        cursor.execute(
            """
            DELETE FROM report_metadata_warnings
            WHERE report_id = ?
              AND code = ?
            """,
            (int(report_id), SEMANTIC_DUPLICATE_WARNING_CODE),
        )
        cursor.execute(
            """
            INSERT INTO report_metadata_warnings (
                report_id,
                code,
                field_name,
                severity,
                message,
                details_json,
                created_at
            )
            VALUES (?, ?, NULL, 'warning', ?, ?, ?)
            """,
            (
                int(report_id),
                SEMANTIC_DUPLICATE_WARNING_CODE,
                "Semantic report identity matches another parsed report.",
                _to_json({"identity_hash": identity_hash, "duplicate_report_ids": duplicate_ids}),
                created_at,
            ),
        )
        return len(duplicate_ids)

    def persist_semantic_duplicate_warnings(self, report_id: int, identity_hash: str | None) -> int:
        """Persist duplicate semantic identity warnings for same-hash reports."""

        if not identity_hash:
            return 0

        def _persist(cursor) -> int:
            return self._persist_semantic_duplicate_warnings(cursor, int(report_id), identity_hash)

        return run_transaction_with_retry(self.database, _persist, connection=self.connection)

    def _replace_full_report_payload(
        self,
        cursor,
        report_id: int,
        *,
        metadata: Any,
        candidates: Iterable[Any],
        warnings: Iterable[Any],
        measurements: Iterable[Any],
        metadata_version: str,
        metadata_profile_id: str | None,
        metadata_profile_version: str | None,
        identity_hash: str | None,
        now: str,
    ) -> None:
        """Apply all dependent rows for one full-report replacement transaction."""

        self._replace_report_metadata(
            cursor,
            report_id,
            metadata,
            metadata_version=metadata_version,
            metadata_profile_id=metadata_profile_id,
            metadata_profile_version=metadata_profile_version,
        )
        self._replace_metadata_candidates(cursor, report_id, candidates)
        self._replace_metadata_warnings(cursor, report_id, warnings)
        measurement_rows = self._measurement_rows(report_id, measurements)
        self._replace_measurements(cursor, report_id, measurement_rows)
        self._refresh_measurement_summary(cursor, report_id, now=now)
        self._persist_semantic_duplicate_warnings(cursor, report_id, identity_hash)

    @staticmethod
    @persist_stage("hash")
    def _verify_import_source_digest(
        source_path: str | Path,
        *,
        expected_sha256: str | None,
        source_digest_verifier: Callable[[], str | None] | None,
    ) -> str:
        current_sha256 = (
            source_digest_verifier()
            if source_digest_verifier is not None
            else compute_sha256(source_path)
        )
        if current_sha256 is None:
            raise ValueError(f"Could not verify source digest before import: {source_path}")
        if expected_sha256 is not None and expected_sha256.casefold() != current_sha256.casefold():
            raise ValueError(
                "Explicit source digest does not match the final source digest: "
                f"{source_path}"
            )
        return current_sha256

    def _accepted_report_id(
        self,
        cursor,
        digest: str,
        policy: ReportImportPolicy,
    ) -> int | None:
        if policy.preserve_existing:
            row = cursor.execute(
                """
                SELECT pr.id
                FROM source_files sf
                JOIN parsed_reports pr ON pr.source_file_id = sf.id
                WHERE sf.sha256 = ? AND sf.is_active = 1
                """,
                (digest,),
            ).fetchone()
            return int(row[0]) if row is not None else None
        refreshable_parser_id = policy.refreshable_parser_id
        refreshable_parser_version = policy.refreshable_parser_version
        cursor.execute(
            """
            SELECT pr.id
            FROM source_files sf
            JOIN parsed_reports pr ON pr.source_file_id = sf.id
            JOIN report_metadata rm ON rm.report_id = pr.id
            JOIN report_parse_state rps ON rps.report_id = pr.id
            WHERE sf.sha256 = ?
              AND sf.is_active = 1
              AND pr.parse_status IN ('parsed', 'parsed_with_warnings')
              AND pr.measurement_count > 0
              AND pr.measurement_count = (
                  SELECT COUNT(*)
                  FROM report_measurements measurement
                  WHERE measurement.report_id = pr.id
              )
              AND (
                  ? IS NULL
                  OR pr.parser_id <> ?
                  OR (
                      ? = 'light'
                      AND pr.parser_version = ?
                  )
                  OR (
                      ? = 'complete'
                      AND pr.parser_version = ?
                      AND rps.header_extraction_mode IS NOT NULL
                      AND rps.header_extraction_mode <> 'none'
                      AND rps.header_ocr_error_code IS NULL
                      AND COALESCE(rps.reference_source, '') <> 'filename_candidate'
                      AND COALESCE(rps.report_date_source, '') <> 'filename_candidate'
                      AND COALESCE(rps.stats_count_source, '') <> 'filename_candidate'
                  )
              )
            LIMIT 1
            """,
            (
                digest,
                refreshable_parser_id,
                refreshable_parser_id,
                policy.metadata_parsing_mode,
                refreshable_parser_version,
                policy.metadata_parsing_mode,
                refreshable_parser_version,
            ),
        )
        row = cursor.fetchone()
        return int(row[0]) if row is not None else None

    def _prepare_import_schema_and_digest(self, policy, source_path, digest, verifier):
        if policy.preserve_existing:
            if not self._import_schema_is_ready():
                raise ValueError("The selected database must already have the current Reports schema.")
            return digest

        if verifier is None or not self._import_schema_is_ready():
            # Reject stale content before schema creation/migration can commit.
            # Keep this probe separate from the final verification under the write lock.
            with measure_persist_stage("pre_schema_hash"):
                digest = type(self)._verify_import_source_digest.__wrapped__(
                    source_path, expected_sha256=digest, source_digest_verifier=verifier,
                )
        self._ensure_import_schema()
        return digest

    @persist_stage("persist")
    def import_report_if_absent(
        self,
        *,
        source_path: str | Path,
        source_sha256: str | None = None,
        source_digest_verifier: Callable[[], str | None] | None = None,
        import_policy: ReportImportPolicy | None = None,
        parser_id: str,
        template_family: str,
        parse_status: str,
        metadata: Any,
        candidates: Iterable[Any],
        warnings: Iterable[Any],
        measurements: Iterable[Any],
        metadata_version: str,
        parser_version: str | None = None,
        template_variant: str | None = None,
        metadata_profile_id: str | None = None,
        metadata_profile_version: str | None = None,
        parse_started_at: str | None = None,
        parse_finished_at: str | None = None,
        parse_duration_ms: int | None = None,
        page_count: int | None = None,
        measurement_count: int = 0,
        has_nok: bool = False,
        nok_count: int = 0,
        metadata_confidence: float | None = None,
        identity_hash: str | None = None,
        raw_report_json: Any = None,
    ) -> ReportImportDisposition:
        """Atomically import one complete report graph without replacing accepted data."""

        del measurement_count, has_nok, nok_count
        policy = import_policy or ReportImportPolicy()
        # Content is authoritative after the write lock is acquired, including
        # when BEGIN IMMEDIATE waited and an unchanged file's mtime moved.
        source_sha256 = self._prepare_import_schema_and_digest(
            policy, source_path, source_sha256, source_digest_verifier,
        )
        now = utc_timestamp()
        measurement_values = _freeze_measurements(measurements)
        candidate_values = tuple(candidates)
        warning_values = tuple(warnings)

        def _import(cursor) -> tuple[int, str] | None:
            cursor.execute("BEGIN IMMEDIATE")
            verified_digest = self._verify_import_source_digest(
                source_path,
                expected_sha256=source_sha256,
                source_digest_verifier=source_digest_verifier,
            )
            if self._accepted_report_id(cursor, verified_digest, policy) is not None:
                return None

            source_record = self._upsert_source_file_observation(
                cursor,
                self._source_file_observation(source_path, digest=verified_digest),
            )
            report_id = self._apply_parsed_report_row(
                cursor,
                source_file_id=source_record.id,
                parser_id=parser_id,
                parser_version=parser_version,
                template_family=template_family,
                template_variant=template_variant,
                parse_status=parse_status,
                parse_started_at=parse_started_at,
                parse_finished_at=parse_finished_at,
                parse_duration_ms=parse_duration_ms,
                page_count=page_count,
                measurement_count=0,
                has_nok=False,
                nok_count=0,
                metadata_confidence=metadata_confidence,
                identity_hash=identity_hash,
                raw_report_json=raw_report_json,
                now=now,
            )
            self._replace_full_report_payload(
                cursor,
                report_id,
                metadata=metadata,
                candidates=candidate_values,
                warnings=warning_values,
                measurements=measurement_values,
                metadata_version=metadata_version,
                metadata_profile_id=metadata_profile_id,
                metadata_profile_version=metadata_profile_version,
                identity_hash=identity_hash,
                now=now,
            )
            return report_id, verified_digest

        committed = run_transaction_with_retry(self.database, _import, connection=self.connection)
        if committed is None:
            return ReportImportDisposition.ALREADY_PRESENT
        if policy.on_import_committed is not None:
            policy.on_import_committed(*committed)
        return ReportImportDisposition.IMPORTED

    def replace_existing_report(self, **report_values: Any) -> int:
        """Deliberately replace a report graph through the compatibility persistence contract."""

        return self.persist_parsed_report(**report_values)

    def persist_parsed_report(
        self,
        *,
        source_path: str | Path,
        source_sha256: str | None = None,
        parser_id: str,
        template_family: str,
        parse_status: str,
        metadata: Any,
        candidates: Iterable[Any],
        warnings: Iterable[Any],
        measurements: Iterable[Any],
        metadata_version: str,
        parser_version: str | None = None,
        template_variant: str | None = None,
        metadata_profile_id: str | None = None,
        metadata_profile_version: str | None = None,
        parse_started_at: str | None = None,
        parse_finished_at: str | None = None,
        parse_duration_ms: int | None = None,
        page_count: int | None = None,
        measurement_count: int = 0,
        has_nok: bool = False,
        nok_count: int = 0,
        metadata_confidence: float | None = None,
        identity_hash: str | None = None,
        raw_report_json: Any = None,
    ) -> int:
        """Persist a full report, deriving measurement summaries from normalized rows.

        The count arguments remain accepted for compatibility but are not authoritative.
        """

        self.ensure_schema()
        source_record = self.upsert_source_file(source_path, sha256=source_sha256)
        now = utc_timestamp()
        measurement_values = _freeze_measurements(measurements)
        candidate_values = tuple(candidates)
        warning_values = tuple(warnings)

        def _persist(cursor) -> int:
            report_id = self._apply_parsed_report_row(
                cursor,
                source_file_id=source_record.id,
                parser_id=parser_id,
                parser_version=parser_version,
                template_family=template_family,
                template_variant=template_variant,
                parse_status=parse_status,
                parse_started_at=parse_started_at,
                parse_finished_at=parse_finished_at,
                parse_duration_ms=parse_duration_ms,
                page_count=page_count,
                measurement_count=0,
                has_nok=False,
                nok_count=0,
                metadata_confidence=metadata_confidence,
                identity_hash=identity_hash,
                raw_report_json=raw_report_json,
                now=now,
            )
            self._replace_full_report_payload(
                cursor,
                report_id,
                metadata=metadata,
                candidates=candidate_values,
                warnings=warning_values,
                measurements=measurement_values,
                metadata_version=metadata_version,
                metadata_profile_id=metadata_profile_id,
                metadata_profile_version=metadata_profile_version,
                identity_hash=identity_hash,
                now=now,
            )
            return report_id

        return run_transaction_with_retry(self.database, _persist, connection=self.connection)


def source_path_exists(path: str | Path) -> bool:
    """Return True when a source path exists and is a regular file."""

    try:
        return path_is_file(path)
    except (OSError, ValueError):
        return False


def source_file_size(path: str | Path) -> int | None:
    """Return a source file size or None when unavailable."""

    try:
        return os.stat(path).st_size
    except (OSError, ValueError):
        return None
