"""Declarative parser profile runtime and approval store.

Self-service parser creation uses data-only YAML profiles interpreted by trusted
Metroliza code. Generated Python plugins remain an operator-only extension path.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
import stat
from typing import Any, Iterable
from uuid import uuid4

import yaml

from metroliza.parsing.base_report_parser import BaseReportParser
from metroliza.parsing.parser_plugin_contracts import (
    BaseReportParserPlugin,
    MeasurementBlockV2,
    MeasurementV2,
    ParseMetaV2,
    ParseResultV2,
    PluginManifest,
    ProbeContext,
    ProbeOutcome,
    ProbeResult,
    ReportInfoV2,
    infer_source_format,
)
from metroliza.parsing.source_inspection import SourceInspectionContext
from metroliza.parsing.parser_plugin_paths import (
    default_external_plugin_dir,
    disabled_plugin_ids,
    invalidate_parser_plugin_runtime,
    parser_profile_store_lock,
)
from metroliza.parsing.parser_plugin_validation import (
    ValidationReport,
    validate_plugin_contract,
)
from metroliza.shared.path_checks import path_exists, path_is_dir, path_is_file


PROFILE_SCHEMA_VERSION = 1
_SOURCE_UNIT_PROFILE_SCHEMA_VERSION = 2
PROFILE_APPROVAL_SCHEMA_VERSION = 1
PROFILE_STORE_SUBDIR = "profiles"
PROFILE_APPROVED_SUBDIR = "approved"
PROFILE_DISABLED_SUBDIR = "disabled"
PROFILE_INCOMING_SUBDIR = "incoming"
PROFILE_QUARANTINE_SUBDIR = "quarantine"
PROFILE_BACKUP_SUBDIR = "backups"
PROFILE_FILE_NAME = "profile.yaml"
APPROVAL_FILE_NAME = "approval.json"
SUPPORTED_SOURCE_FORMATS = {"pdf", "excel", "csv"}
PLUGIN_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]{2,63}$")
VERSION_PATTERN = re.compile(r"^\d+\.\d+\.\d+(?:[-+][A-Za-z0-9_.-]+)?$")
MAX_PROFILE_REGEX_LENGTH = 750
MAX_PROFILE_SOURCE_TEXT_CHARS = 2_000_000
MAX_PROFILE_INPUT_LINES = 100_000
MAX_PROFILE_LINE_CHARS = 20_000
MAX_PROFILE_ROW_SPECS = 32
MAX_PROFILE_ROW_MATCHES_PER_BLOCK = 10_000
MAX_PROFILE_TOTAL_ROW_MATCHES = 25_000
PROFILE_SOURCE_TEXT_CACHE_KEY = "declarative_profile_source_text"
DANGEROUS_NESTED_REPEAT_PATTERN = re.compile(
    r"\((?:\?:|\?P<[^>]+>)?[^)]*(?:[+*]|\{\d*,?\d*\})[^)]*\)\s*(?:[+*]|\{\d*,?\d*\})"
)
BACKREFERENCE_PATTERN = re.compile(r"(?:\\[1-9]|\\g<[^>]+>|\(\?P=[^)]+\))")
UNBOUNDED_DOT_PATTERN = re.compile(r"(?<!\\)\.(?:\*|\+)")


@dataclass(frozen=True)
class ProfileCheck:
    name: str
    passed: bool
    detail: str = ""


@dataclass(frozen=True)
class ProfileValidationReport:
    plugin_id: str
    passed: bool
    checks: tuple[ProfileCheck, ...]
    contract_reports: tuple[ValidationReport, ...] = ()


@dataclass(frozen=True)
class ProfileInstallResult:
    plugin_id: str
    approved_dir: Path
    profile_path: Path
    approval_path: Path
    backup_dir: Path | None
    sha256: str


@dataclass(frozen=True)
class InstalledProfile:
    plugin_id: str
    profile_path: Path
    approval_path: Path | None
    enabled: bool
    approved: bool
    detail: str = ""


def _check(name: str, passed: bool, detail: str = "") -> ProfileCheck:
    return ProfileCheck(name=name, passed=passed, detail=detail)


def _validate_plugin_id_for_store(plugin_id: str) -> str:
    normalized = str(plugin_id or "").strip()
    if not PLUGIN_ID_PATTERN.fullmatch(normalized):
        raise ValueError("plugin_id must match ^[a-z][a-z0-9_]{2,63}$")
    return normalized


def profile_store_root(*, home: Path | None = None) -> Path:
    return default_external_plugin_dir(home=home) / PROFILE_STORE_SUBDIR


def profile_state_dir(state: str, *, home: Path | None = None) -> Path:
    return profile_store_root(home=home) / state


def approved_profiles_dir(*, home: Path | None = None) -> Path:
    return profile_state_dir(PROFILE_APPROVED_SUBDIR, home=home)


def disabled_profiles_dir(*, home: Path | None = None) -> Path:
    return profile_state_dir(PROFILE_DISABLED_SUBDIR, home=home)


def incoming_profiles_dir(*, home: Path | None = None) -> Path:
    return profile_state_dir(PROFILE_INCOMING_SUBDIR, home=home)


def quarantine_profiles_dir(*, home: Path | None = None) -> Path:
    return profile_state_dir(PROFILE_QUARANTINE_SUBDIR, home=home)


def profile_backups_dir(*, home: Path | None = None) -> Path:
    return profile_state_dir(PROFILE_BACKUP_SUBDIR, home=home)


def ensure_profile_store_dirs(*, home: Path | None = None) -> None:
    for state in (
        PROFILE_APPROVED_SUBDIR,
        PROFILE_DISABLED_SUBDIR,
        PROFILE_INCOMING_SUBDIR,
        PROFILE_QUARANTINE_SUBDIR,
        PROFILE_BACKUP_SUBDIR,
    ):
        profile_state_dir(state, home=home).mkdir(parents=True, exist_ok=True)


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_profile_payload(path: str | Path) -> dict[str, Any]:
    return _decode_profile(Path(path).read_bytes())


def _decode_profile(content: bytes) -> dict[str, Any]:
    payload = yaml.safe_load(content.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Profile must be a YAML mapping.")
    return payload


def _string_tuple(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        iterable = (value,)
    elif isinstance(value, Iterable):
        iterable = tuple(value)
    else:
        iterable = (value,)
    return tuple(str(item).strip() for item in iterable if str(item).strip())


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _plugin_section(payload: dict[str, Any]) -> dict[str, Any]:
    return _mapping(payload.get("plugin"))


def profile_plugin_id(payload: dict[str, Any]) -> str:
    return str(_plugin_section(payload).get("plugin_id") or "").strip()


def profile_display_name(payload: dict[str, Any]) -> str:
    plugin = _plugin_section(payload)
    display_name = str(plugin.get("display_name") or "").strip()
    return display_name or profile_plugin_id(payload)


def profile_version(payload: dict[str, Any]) -> str:
    return str(_plugin_section(payload).get("version") or "").strip()


def profile_source_format(payload: dict[str, Any]) -> str:
    return str(_plugin_section(payload).get("source_format") or "").strip().lower()


def profile_template_ids(payload: dict[str, Any]) -> tuple[str, ...]:
    return _string_tuple(_plugin_section(payload).get("template_ids"))


def profile_priority(payload: dict[str, Any]) -> int:
    raw_priority = _plugin_section(payload).get("priority", 100)
    try:
        return int(raw_priority)
    except (TypeError, ValueError):
        return 100


def profile_manifest(payload: dict[str, Any]) -> PluginManifest:
    plugin = _plugin_section(payload)
    return PluginManifest(
        plugin_id=profile_plugin_id(payload),
        display_name=profile_display_name(payload),
        version=profile_version(payload),
        supported_formats=(profile_source_format(payload),),
        supported_locales=_string_tuple(plugin.get("supported_locales")) or ("*",),
        template_ids=profile_template_ids(payload),
        priority=profile_priority(payload),
        capabilities={"declarative_profile": True},
        interface_version=plugin.get("interface_version", 1),
    )


def _uses_declared_source_units(schema_version: object) -> bool:
    return type(schema_version) is int and schema_version == _SOURCE_UNIT_PROFILE_SCHEMA_VERSION


def _profile_policy_checks(payload: dict[str, Any]) -> list[ProfileCheck]:
    checks: list[ProfileCheck] = []
    schema_version = payload.get("schema_version")
    plugin = _plugin_section(payload)
    probe = _mapping(payload.get("probe"))
    extraction = _mapping(payload.get("extraction"))

    plugin_id = profile_plugin_id(payload)
    source_format = profile_source_format(payload)
    version = profile_version(payload)
    priority = profile_priority(payload)
    template_ids = profile_template_ids(payload)
    required_markers = _string_tuple(probe.get("required_markers"))
    row_patterns = _row_specs(payload)
    report_fields = _mapping(extraction.get("report_fields"))

    checks.append(
        _check(
            "schema_version_supported",
            type(schema_version) is int and schema_version in (PROFILE_SCHEMA_VERSION, _SOURCE_UNIT_PROFILE_SCHEMA_VERSION),
            f"expected {PROFILE_SCHEMA_VERSION} or {_SOURCE_UNIT_PROFILE_SCHEMA_VERSION} (integers), got {schema_version!r}",
        )
    )
    checks.append(_check("plugin_section_present", bool(plugin), "plugin section is required"))
    interface = plugin.get("interface_version", 1)
    checks.append(_check("interface_version_supported", type(interface) is int and interface in (1, 2),
                         "Parser interface version must be integer 1 or 2."))
    checks.append(
        _check(
            "plugin_id_slug",
            bool(PLUGIN_ID_PATTERN.match(plugin_id)),
            "plugin_id must match ^[a-z][a-z0-9_]{2,63}$",
        )
    )
    checks.append(_check("display_name_present", bool(profile_display_name(payload)), "display_name is required"))
    checks.append(_check("version_semver", bool(VERSION_PATTERN.match(version)), "version must look like 1.2.3"))
    checks.append(
        _check(
            "source_format_supported",
            source_format in SUPPORTED_SOURCE_FORMATS,
            f"source_format must be one of {', '.join(sorted(SUPPORTED_SOURCE_FORMATS))}",
        )
    )
    checks.append(_check("template_ids_present", bool(template_ids), "at least one template id is required"))
    checks.append(_check("priority_range", 0 <= priority <= 1000, "priority must be between 0 and 1000"))
    checks.append(_check("probe_required_markers_present", bool(required_markers), "probe.required_markers is required"))

    confidence = _probe_confidence(payload)
    checks.append(_check("probe_confidence_range", 80 <= confidence <= 100, "probe.confidence must be 80-100"))

    required_report_fields = ("reference", "report_date", "sample_number")
    missing_fields = [field for field in required_report_fields if field not in report_fields]
    checks.append(
        _check(
            "report_field_patterns_present",
            not missing_fields,
            "" if not missing_fields else f"missing fields: {', '.join(missing_fields)}",
        )
    )
    checks.append(_check("row_patterns_present", bool(row_patterns), "at least one extraction block/row pattern is required"))
    checks.append(
        _check(
            "row_pattern_count_within_limit",
            len(row_patterns) <= MAX_PROFILE_ROW_SPECS,
            f"declarative profiles allow at most {MAX_PROFILE_ROW_SPECS} row patterns",
        )
    )

    for field, pattern in report_fields.items():
        checks.append(_regex_check(f"report_field_{field}_regex_compiles", pattern))
        checks.append(_regex_safety_check(f"report_field_{field}_regex_safe", pattern))
    for index, spec in enumerate(row_patterns):
        checks.append(_regex_check(f"row_pattern_{index}_regex_compiles", spec.get("pattern")))
        checks.append(_regex_safety_check(f"row_pattern_{index}_regex_safe", spec.get("pattern"), row_pattern=True))

    return checks


def _regex_check(name: str, pattern: Any) -> ProfileCheck:
    if not isinstance(pattern, str) or not pattern.strip():
        return _check(name, False, "regex pattern must be a non-empty string")
    try:
        re.compile(pattern)
    except re.error as exc:
        return _check(name, False, f"invalid regex: {exc}")
    return _check(name, True)


def _regex_safety_check(name: str, pattern: Any, *, row_pattern: bool = False) -> ProfileCheck:
    if not isinstance(pattern, str) or not pattern.strip():
        return _check(name, False, "regex pattern must be a non-empty string")
    if len(pattern) > MAX_PROFILE_REGEX_LENGTH:
        return _check(name, False, f"regex pattern must be at most {MAX_PROFILE_REGEX_LENGTH} characters")
    if BACKREFERENCE_PATTERN.search(pattern):
        return _check(name, False, "backreferences are not allowed in declarative profiles")
    if UNBOUNDED_DOT_PATTERN.search(pattern):
        return _check(name, False, "use explicit character classes instead of unbounded dot wildcards")
    if DANGEROUS_NESTED_REPEAT_PATTERN.search(pattern):
        return _check(name, False, "nested repeating groups are not allowed in declarative profiles")
    if _has_dangerous_quantified_group(pattern):
        return _check(
            name,
            False,
            "repeating groups containing alternation or another repeat are not allowed",
        )
    if row_pattern and not pattern.lstrip().startswith("^"):
        return _check(name, False, "row patterns must be line-anchored with ^")
    return _check(name, True)


def _quantifier_at(pattern: str, index: int) -> tuple[int, bool] | None:
    if index >= len(pattern):
        return None
    token = pattern[index]
    if token in {"*", "+"}:
        return index + 1, True
    if token == "?":
        return index + 1, False
    if token != "{":
        return None
    match = re.match(r"\{(\d+)(?:,(\d*)?)?\}", pattern[index:])
    if match is None:
        return None
    lower = int(match.group(1))
    upper_text = match.group(2)
    has_comma = "," in match.group(0)
    repeats_many = lower > 1 or (has_comma and (upper_text == "" or int(upper_text) > 1))
    return index + len(match.group(0)), repeats_many


def _has_dangerous_quantified_group(pattern: str) -> bool:
    """Conservatively reject repeated groups with ambiguous or nested repetition."""

    frames: list[dict[str, bool]] = [{"alternation": False, "repeat": False}]
    last_atom = {"alternation": False, "repeat": False}
    index = 0
    while index < len(pattern):
        token = pattern[index]
        if token == "\\":
            index += 2
            last_atom = {"alternation": False, "repeat": False}
            continue
        if token == "[":
            index += 1
            while index < len(pattern):
                if pattern[index] == "\\":
                    index += 2
                    continue
                if pattern[index] == "]":
                    index += 1
                    break
                index += 1
            last_atom = {"alternation": False, "repeat": False}
            continue
        if token == "(":
            frames.append({"alternation": False, "repeat": False})
            last_atom = {"alternation": False, "repeat": False}
            index += 1
            continue
        if token == "|":
            frames[-1]["alternation"] = True
            last_atom = {"alternation": False, "repeat": False}
            index += 1
            continue
        if token == ")" and len(frames) > 1:
            completed = frames.pop()
            frames[-1]["alternation"] |= completed["alternation"]
            frames[-1]["repeat"] |= completed["repeat"]
            last_atom = completed
            index += 1
            continue
        quantifier = _quantifier_at(pattern, index)
        if quantifier is not None:
            next_index, repeats_many = quantifier
            if repeats_many and (last_atom["alternation"] or last_atom["repeat"]):
                return True
            if repeats_many:
                frames[-1]["repeat"] = True
                last_atom = {"alternation": False, "repeat": True}
            index = next_index
            continue
        last_atom = {"alternation": False, "repeat": False}
        index += 1
    return False


def _probe_confidence(payload: dict[str, Any]) -> int:
    raw_confidence = _mapping(payload.get("probe")).get("confidence", 80)
    try:
        return max(0, min(100, int(raw_confidence)))
    except (TypeError, ValueError):
        return 0


def _row_specs(payload: dict[str, Any]) -> tuple[dict[str, Any], ...]:
    extraction = _mapping(payload.get("extraction"))
    rows = extraction.get("blocks", extraction.get("rows", ()))
    if isinstance(rows, dict):
        rows = (rows,)
    if not isinstance(rows, Iterable) or isinstance(rows, (str, bytes)):
        return ()
    specs: list[dict[str, Any]] = []
    for item in rows:
        if isinstance(item, dict):
            specs.append(dict(item))
    return tuple(specs)


def _source_limit_error(path: Path, max_chars: int) -> ValueError:
    return ValueError(f"{path} exceeds the declarative profile limit of {max_chars} characters")


def _append_bounded_text(
    parts: list[str],
    value: str,
    *,
    current_chars: int,
    max_chars: int,
    source_path: Path,
) -> int:
    next_chars = current_chars + (1 if parts else 0) + len(value)
    if next_chars > max_chars:
        raise _source_limit_error(source_path, max_chars)
    parts.append(value)
    return next_chars


def _read_source_text(path: str | Path, max_chars: int = MAX_PROFILE_SOURCE_TEXT_CHARS) -> str:
    source_path = Path(path)
    if source_path.suffix.lower() == ".pdf":
        inspection = SourceInspectionContext.from_path(source_path, source_format="pdf")
        return inspection.get_pdf_text(max_chars=max_chars)
    if source_path.suffix.lower() in {".xlsx", ".xls"}:
        return _read_excel_source_text(source_path, max_chars=max_chars)
    with source_path.open("r", encoding="utf-8", errors="ignore") as handle:
        text = handle.read(max_chars + 1)
    _ensure_text_within_profile_limits(text, source_path, max_chars=max_chars)
    return text


def _read_excel_source_text(path: Path, *, max_chars: int) -> str:
    suffix = path.suffix.lower()
    try:
        if suffix == ".xlsx":
            return _read_xlsx_source_text(path, max_chars=max_chars)
        if suffix == ".xls":
            return _read_xls_source_text(path, max_chars=max_chars)
    except Exception as exc:
        raise ValueError(f"failed to read Excel workbook {path}: {exc}") from exc
    raise ValueError(f"unsupported Excel workbook extension for {path}")


def _read_xlsx_source_text(path: Path, *, max_chars: int) -> str:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:  # pragma: no cover - dependency hygiene gate covers runtime install.
        raise ValueError("Excel parser profiles require openpyxl for .xlsx files") from exc

    workbook = load_workbook(path, read_only=True, data_only=True)
    lines: list[str] = []
    current_chars = 0
    try:
        for worksheet in workbook.worksheets:
            current_chars = _append_bounded_text(
                lines,
                f"SHEET {worksheet.title}",
                current_chars=current_chars,
                max_chars=max_chars,
                source_path=path,
            )
            for row in worksheet.iter_rows(values_only=True):
                cells = _source_text_cells(row)
                if cells:
                    current_chars = _append_bounded_text(
                        lines,
                        " ".join(cells),
                        current_chars=current_chars,
                        max_chars=max_chars,
                        source_path=path,
                    )
    finally:
        workbook.close()
    return "\n".join(lines)


def _read_xls_source_text(path: Path, *, max_chars: int) -> str:
    try:
        import xlrd
    except ImportError as exc:  # pragma: no cover - dependency hygiene gate covers runtime install.
        raise ValueError("Excel parser profiles require xlrd for .xls files") from exc

    workbook = xlrd.open_workbook(str(path), on_demand=True)
    lines: list[str] = []
    current_chars = 0
    try:
        for sheet_name in workbook.sheet_names():
            sheet = workbook.sheet_by_name(sheet_name)
            current_chars = _append_bounded_text(
                lines,
                f"SHEET {sheet_name}",
                current_chars=current_chars,
                max_chars=max_chars,
                source_path=path,
            )
            for row_index in range(sheet.nrows):
                cells = _source_text_cells(sheet.row_values(row_index))
                if cells:
                    current_chars = _append_bounded_text(
                        lines,
                        " ".join(cells),
                        current_chars=current_chars,
                        max_chars=max_chars,
                        source_path=path,
                    )
    finally:
        workbook.release_resources()
    return "\n".join(lines)


def _source_text_cells(values: Iterable[Any]) -> list[str]:
    cells: list[str] = []
    for value in values:
        if value is None:
            continue
        text = str(value).strip()
        if text:
            cells.append(text)
    return cells


def _ensure_text_within_profile_limits(text: str, source_path: Path, *, max_chars: int) -> None:
    if len(text) > max_chars:
        raise _source_limit_error(source_path, max_chars)


def _source_text_for_inspection(
    path: str | Path,
    source_inspection: SourceInspectionContext | None,
) -> str:
    inspection = source_inspection or SourceInspectionContext.from_path(
        path,
        source_format=infer_source_format(path),
    )
    source_format = (inspection.source_format or infer_source_format(path)).strip().lower()
    if source_format == "pdf":
        return inspection.get_pdf_text(max_chars=MAX_PROFILE_SOURCE_TEXT_CHARS)
    return inspection.get_extracted_text(
        cache_key=PROFILE_SOURCE_TEXT_CACHE_KEY,
        max_chars=MAX_PROFILE_SOURCE_TEXT_CHARS,
        loader=_read_source_text,
    )


def _marker_found(text: str, marker: str) -> bool:
    return marker.casefold() in text.casefold()


def profile_probe(payload: dict[str, Any], input_ref: str | Path, context: ProbeContext) -> ProbeResult:
    manifest = profile_manifest(payload)
    source_format = (context.source_format or infer_source_format(input_ref)).lower()
    if source_format not in manifest.supported_formats:
        return ProbeResult(
            plugin_id=manifest.plugin_id,
            can_parse=False,
            confidence=0,
            reasons=("unsupported_source_format",),
            outcome=ProbeOutcome.NO_MATCH,
            semantic_row_count=0,
        )

    probe = _mapping(payload.get("probe"))
    required_markers = _string_tuple(probe.get("required_markers"))
    reject_markers = _string_tuple(probe.get("reject_markers"))
    try:
        text = _source_text_for_inspection(input_ref, context.source_inspection)
    except (OSError, ValueError) as exc:
        return ProbeResult(
            plugin_id=manifest.plugin_id,
            can_parse=False,
            confidence=0,
            reasons=("content_inspection_failed",),
            warnings=(str(exc),),
            outcome=ProbeOutcome.INSPECTION_ERROR,
            semantic_row_count=0,
        )

    if not text.strip():
        return ProbeResult(
            plugin_id=manifest.plugin_id,
            can_parse=False,
            confidence=0,
            reasons=("empty_embedded_text",),
            outcome=ProbeOutcome.NO_MATCH,
            semantic_row_count=0,
        )

    missing = tuple(marker for marker in required_markers if not _marker_found(text, marker))
    rejected = tuple(marker for marker in reject_markers if _marker_found(text, marker))
    if missing:
        return ProbeResult(
            plugin_id=manifest.plugin_id,
            can_parse=False,
            confidence=0,
            reasons=("missing_required_markers",),
            warnings=tuple(f"missing marker: {marker}" for marker in missing),
            outcome=ProbeOutcome.NO_MATCH,
            semantic_row_count=0,
        )
    if rejected:
        return ProbeResult(
            plugin_id=manifest.plugin_id,
            can_parse=False,
            confidence=0,
            reasons=("reject_marker_found",),
            warnings=tuple(f"reject marker: {marker}" for marker in rejected),
            outcome=ProbeOutcome.NO_MATCH,
            semantic_row_count=0,
        )

    try:
        row_matches = _collect_profile_row_matches(payload, _bounded_regex_lines(text))
    except (OSError, ValueError, re.error) as exc:
        return ProbeResult(
            plugin_id=manifest.plugin_id,
            can_parse=False,
            confidence=0,
            reasons=("content_inspection_failed", "semantic_preflight_failed"),
            warnings=(str(exc),),
            outcome=ProbeOutcome.INSPECTION_ERROR,
            semantic_row_count=0,
        )

    semantic_row_count = sum(len(block_matches) for block_matches in row_matches)
    if semantic_row_count == 0:
        return ProbeResult(
            plugin_id=manifest.plugin_id,
            can_parse=False,
            confidence=0,
            reasons=("required_markers_found", "no_semantic_measurements"),
            outcome=ProbeOutcome.NO_MATCH,
            semantic_row_count=0,
        )

    template_ids = manifest.template_ids
    return ProbeResult(
        plugin_id=manifest.plugin_id,
        can_parse=True,
        confidence=_probe_confidence(payload),
        matched_template_id=template_ids[0] if template_ids else None,
        reasons=("required_markers_found", "semantic_measurements_found"),
        outcome=ProbeOutcome.MATCH,
        semantic_row_count=semantic_row_count,
    )


def _bounded_regex_lines(text: str) -> tuple[str, ...]:
    lines = tuple(text.splitlines())
    if len(lines) > MAX_PROFILE_INPUT_LINES:
        raise ValueError(f"declarative profile input exceeds {MAX_PROFILE_INPUT_LINES} lines")
    for line_number, line in enumerate(lines, start=1):
        if len(line) > MAX_PROFILE_LINE_CHARS:
            raise ValueError(
                f"declarative profile input line {line_number} exceeds "
                f"{MAX_PROFILE_LINE_CHARS} characters"
            )
    return lines


def _collect_profile_row_matches(
    payload: dict[str, Any],
    lines: tuple[str, ...],
) -> tuple[tuple[tuple[int, re.Match[str]], ...], ...]:
    """Collect the bounded row matches shared by semantic probing and parsing."""

    manifest = profile_manifest(payload)
    row_specs = _row_specs(payload)
    if len(row_specs) > MAX_PROFILE_ROW_SPECS:
        raise ValueError(
            f"profile {manifest.plugin_id} exceeds {MAX_PROFILE_ROW_SPECS} row patterns"
        )

    matches_by_block: list[tuple[tuple[int, re.Match[str]], ...]] = []
    total_row_matches = 0
    for block_index, spec in enumerate(row_specs):
        compiled_pattern = re.compile(str(spec.get("pattern") or ""))
        block_matches: list[tuple[int, re.Match[str]]] = []
        for line_number, line in enumerate(lines, start=1):
            match = compiled_pattern.match(line)
            if match is None:
                continue
            if len(block_matches) >= MAX_PROFILE_ROW_MATCHES_PER_BLOCK:
                raise ValueError(
                    f"profile {manifest.plugin_id} exceeded "
                    f"{MAX_PROFILE_ROW_MATCHES_PER_BLOCK} row matches in block {block_index}"
                )
            if total_row_matches >= MAX_PROFILE_TOTAL_ROW_MATCHES:
                raise ValueError(
                    f"profile {manifest.plugin_id} exceeded "
                    f"{MAX_PROFILE_TOTAL_ROW_MATCHES} total row matches"
                )
            block_matches.append((line_number, match))
            total_row_matches += 1
        matches_by_block.append(tuple(block_matches))
    return tuple(matches_by_block)


def _extract_value(pattern: str, text: str) -> str:
    match = re.search(pattern, text, flags=re.MULTILINE)
    if match is None:
        return ""
    if "value" in match.groupdict():
        return str(match.group("value")).strip()
    if match.groups():
        return str(match.group(1)).strip()
    return str(match.group(0)).strip()


def _parse_float(value: Any, *, decimal_separator: str = ".") -> float | None:
    return _parse_float_with_missing_tokens(
        value,
        decimal_separator=decimal_separator,
        missing_value_tokens=(),
    )


def _parse_float_with_missing_tokens(
    value: Any,
    *,
    decimal_separator: str = ".",
    missing_value_tokens: Iterable[str] = (),
) -> float | None:
    if value is None:
        return None
    text = str(value).strip()
    default_missing_tokens = {"", "-", "none", "null", "na", "n/a", "nan"}
    configured_missing_tokens = {str(token).strip().casefold() for token in missing_value_tokens}
    if text.casefold() in default_missing_tokens | configured_missing_tokens:
        return None
    text = text.replace(" ", "").replace("_", "").replace("'", "")
    if decimal_separator == ",":
        text = text.replace(".", "").replace(",", ".")
    elif "," in text and "." not in text:
        text = text.replace(",", ".")
    else:
        text = text.replace(",", "")
    try:
        return float(text)
    except ValueError:
        return None


def _normalize_date_value(value: str, date_formats: Iterable[str]) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    for date_format in date_formats:
        try:
            parsed = datetime.strptime(text, str(date_format))
        except ValueError:
            continue
        return parsed.date().isoformat()
    return text


def parse_profile_result(
    payload: dict[str, Any],
    source_path: str | Path,
    *,
    source_inspection: SourceInspectionContext | None = None,
) -> ParseResultV2:
    manifest = profile_manifest(payload)
    path = Path(source_path)
    inspection = source_inspection or SourceInspectionContext.from_path(
        path,
        source_format=profile_source_format(payload),
    )
    text = _source_text_for_inspection(path, inspection)
    lines = _bounded_regex_lines(text)
    extraction = _mapping(payload.get("extraction"))
    normalization = _mapping(payload.get("normalization"))
    decimal_separator = str(normalization.get("decimal_separator") or ".")
    date_formats = _string_tuple(normalization.get("date_formats"))
    missing_value_tokens = _string_tuple(normalization.get("missing_value_tokens"))

    report_fields = _mapping(extraction.get("report_fields"))
    reference = _extract_value(str(report_fields.get("reference", "")), text)
    report_date = _normalize_date_value(
        _extract_value(str(report_fields.get("report_date", "")), text),
        date_formats,
    )
    sample_number = _extract_value(str(report_fields.get("sample_number", "")), text)

    row_specs = _row_specs(payload)
    row_matches = _collect_profile_row_matches(payload, lines)
    uses_source_units = _uses_declared_source_units(payload.get("schema_version"))

    blocks: list[MeasurementBlockV2] = []
    for block_index, (spec, block_matches) in enumerate(zip(row_specs, row_matches)):
        header = str(spec.get("header") or spec.get("header_normalized") or f"Block {block_index + 1}").strip()
        dimensions: list[MeasurementV2] = []
        for line_number, match in block_matches:
            group = match.groupdict()
            source_unit = (group.get("source_unit") or "") if uses_source_units else ""

            def numeric(name: str) -> float | None:
                return _parse_float_with_missing_tokens(
                    group.get(name),
                    decimal_separator=decimal_separator,
                    missing_value_tokens=missing_value_tokens,
                )

            dimensions.append(
                MeasurementV2(
                    axis_code=str(group.get("axis_code") or "").strip(),
                    nominal=numeric("nominal"),
                    tol_plus=numeric("tol_plus"),
                    tol_minus=numeric("tol_minus"),
                    bonus=numeric("bonus"),
                    measured=numeric("measured"),
                    deviation=numeric("deviation"),
                    out_of_tolerance=numeric("out_of_tolerance"),
                    raw_tokens=tuple(str(value) for value in match.groups() if value is not None),
                    raw_line_refs=(line_number,),
                    source_unit=source_unit if source_unit.strip() else None,
                )
            )
        blocks.append(
            MeasurementBlockV2(
                header_raw=(header,),
                header_normalized=header,
                dimensions=tuple(dimensions),
                block_index=block_index,
            )
        )

    probe = profile_probe(
        payload,
        path,
        ProbeContext(
            source_path=str(path),
            source_format=infer_source_format(path),
            source_inspection=inspection,
        ),
    )
    template_id = probe.matched_template_id
    timestamp = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    return ParseResultV2(
        meta=ParseMetaV2(
            source_file=str(path),
            source_format=profile_source_format(payload),
            plugin_id=manifest.plugin_id,
            plugin_version=manifest.version,
            template_id=template_id,
            parse_timestamp=timestamp,
            locale_detected=None,
            confidence=probe.confidence,
        ),
        report=ReportInfoV2(
            reference=reference,
            report_date=report_date,
            sample_number=sample_number,
            file_name=path.name,
            file_path=str(path.parent),
        ),
        blocks=tuple(blocks),
    )


def build_parser_class_from_profile(payload: dict[str, Any], *, origin_path: str | Path | None = None) -> type:
    plugin_manifest = profile_manifest(payload)
    class_name = "".join(part.capitalize() for part in plugin_manifest.plugin_id.split("_")) + "DeclarativeParser"

    class DeclarativeProfileParser(BaseReportParser, BaseReportParserPlugin):
        profile_payload = payload
        profile_origin_path = str(origin_path or "")

        @classmethod
        def probe(cls, input_ref: str | Path, context: ProbeContext) -> ProbeResult:
            return profile_probe(cls.profile_payload, input_ref, context)

        def open_report(self):
            inspection = getattr(self, "source_inspection_context", None)
            if inspection is None:
                inspection = SourceInspectionContext.from_path(
                    self.source_path,
                    source_format=profile_source_format(self.profile_payload),
                )
                self.source_inspection_context = inspection
            self.raw_text = _source_text_for_inspection(self.source_path, inspection).splitlines()

        def split_text_to_blocks(self):
            parse_result = self.parse_to_v2()
            self.reference = parse_result.report.reference
            self.date = parse_result.report.report_date
            self.sample_number = parse_result.report.sample_number
            self.blocks_text = self.to_legacy_blocks(parse_result)

        def parse_to_v2(self) -> ParseResultV2:
            inspection = getattr(self, "source_inspection_context", None)
            if inspection is None:
                inspection = SourceInspectionContext.from_path(
                    self.source_path,
                    source_format=profile_source_format(self.profile_payload),
                )
                self.source_inspection_context = inspection
            return parse_profile_result(
                self.profile_payload,
                self.source_path,
                source_inspection=inspection,
            )

        @staticmethod
        def to_legacy_blocks(parse_result_v2: ParseResultV2):
            legacy_blocks = []
            for block in parse_result_v2.blocks:
                rows = [
                    [
                        row.axis_code,
                        row.nominal,
                        row.tol_plus,
                        row.tol_minus,
                        row.bonus,
                        row.measured,
                        row.deviation,
                        row.out_of_tolerance,
                    ]
                    for row in block.dimensions
                ]
                legacy_blocks.append([[list(block.header_raw)], rows])
            return legacy_blocks

    DeclarativeProfileParser.__name__ = class_name
    DeclarativeProfileParser.__qualname__ = class_name
    DeclarativeProfileParser.manifest = plugin_manifest
    return DeclarativeProfileParser


def validate_profile_payload(
    payload: dict[str, Any],
    *,
    sample_paths: Iterable[str | Path] = (),
    expected_results_ref: str | Path | None = None,
    origin_path: str | Path | None = None,
) -> ProfileValidationReport:
    checks = _profile_policy_checks(payload)
    plugin_id = profile_plugin_id(payload) or "unknown"
    contract_reports: list[ValidationReport] = []
    parser_cls: type | None = None
    if all(check.passed for check in checks):
        try:
            parser_cls = build_parser_class_from_profile(payload, origin_path=origin_path)
        except Exception as exc:
            checks.append(_check("profile_parser_class_builds", False, str(exc)))

    normalized_sample_paths = tuple(Path(path) for path in sample_paths)
    if parser_cls is not None:
        if normalized_sample_paths:
            for sample_path in normalized_sample_paths:
                report = validate_plugin_contract(
                    parser_cls,
                    sample_input_ref=sample_path,
                    parse_invoker=lambda parser: parser.parse_to_v2(),
                    expected_results_ref=expected_results_ref,
                )
                contract_reports.append(report)
                checks.append(
                    _check(
                        f"sample_{sample_path.name}_contract_validation",
                        report.passed,
                        "contract and expected-results validation",
                    )
                )
                probe = parser_cls.probe(
                    sample_path,
                    ProbeContext(source_path=str(sample_path), source_format=infer_source_format(sample_path)),
                )
                checks.append(
                    _check(
                        f"sample_{sample_path.name}_profile_probe_selected",
                        probe.can_parse and probe.confidence >= 80,
                        f"can_parse={probe.can_parse}, confidence={probe.confidence}",
                    )
                )
        else:
            report = validate_plugin_contract(parser_cls)
            contract_reports.append(report)
            checks.append(_check("profile_contract_validation", report.passed, "structural contract validation"))

    passed = all(check.passed for check in checks) and all(report.passed for report in contract_reports)
    return ProfileValidationReport(
        plugin_id=plugin_id,
        passed=passed,
        checks=tuple(checks),
        contract_reports=tuple(contract_reports),
    )


def validate_profile_file(
    path: str | Path,
    *,
    sample_paths: Iterable[str | Path] = (),
    expected_results_ref: str | Path | None = None,
) -> ProfileValidationReport:
    profile_path = Path(path)
    try:
        payload = load_profile_payload(profile_path)
    except Exception as exc:
        return ProfileValidationReport(
            plugin_id="unknown",
            passed=False,
            checks=(_check("profile_yaml_readable", False, str(exc)),),
        )
    checks = [_check("profile_yaml_readable", True)]
    report = validate_profile_payload(
        payload,
        sample_paths=sample_paths,
        expected_results_ref=expected_results_ref,
        origin_path=profile_path,
    )
    return ProfileValidationReport(
        plugin_id=report.plugin_id,
        passed=report.passed and all(check.passed for check in checks),
        checks=tuple(checks) + report.checks,
        contract_reports=report.contract_reports,
    )


def expected_sample_paths(workspace_dir: str | Path, expected_results_ref: str | Path) -> tuple[Path, ...]:
    workspace_path = Path(workspace_dir)
    samples_root = (workspace_path / "samples").resolve(strict=False)
    expected_path = Path(expected_results_ref)
    sample_names: list[str] = []
    with expected_path.open("r", encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            sample_name = str(row.get("sample_file") or "").strip()
            if sample_name and sample_name not in sample_names:
                sample_names.append(sample_name)
    paths: list[Path] = []
    for sample_name in sample_names:
        sample_ref = Path(sample_name)
        if sample_ref.is_absolute() or ".." in sample_ref.parts:
            raise ValueError("expected-results sample_file entries must stay under samples/")
        candidate = (samples_root / sample_ref).resolve(strict=False)
        try:
            candidate.relative_to(samples_root)
        except ValueError as exc:
            raise ValueError("expected-results sample_file entries must stay under samples/") from exc
        paths.append(candidate)
    return tuple(paths)


def _approval_payload(
    *,
    profile_path: Path,
    validation_report: ProfileValidationReport,
    expected_results_ref: str | Path | None,
    sample_paths: Iterable[str | Path],
    approved_by: str,
) -> dict[str, Any]:
    profile_payload = load_profile_payload(profile_path)
    expected_hash = sha256_file(expected_results_ref) if expected_results_ref else None
    return {
        "schema_version": PROFILE_APPROVAL_SCHEMA_VERSION,
        "plugin_id": validation_report.plugin_id,
        "version": profile_version(profile_payload),
        "sha256": sha256_file(profile_path),
        "approved_by": approved_by,
        "approved_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "validation_passed": validation_report.passed,
        "validation_checks": [
            {"name": check.name, "passed": check.passed, "detail": check.detail}
            for check in validation_report.checks
        ],
        "sample_count": len(tuple(sample_paths)),
        "expected_results_sha256": expected_hash,
        "source_path": str(profile_path),
    }


def _new_profile_backup_dir(
    plugin_id: str,
    *,
    home: Path | None,
    label: str = "",
) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    label_segment = f"-{label}" if label else ""
    return profile_backups_dir(home=home) / (
        f"{plugin_id}{label_segment}-{stamp}-{uuid4().hex[:8]}"
    )


def _staged_profile_dir(plugin_id: str, *, home: Path | None) -> Path:
    staging_root = approved_profiles_dir(home=home) / ".staging"
    staging_root.mkdir(parents=True, exist_ok=True)
    return staging_root / f"{plugin_id}-{uuid4().hex}"


def _write_staged_profile_generation(
    staging_dir: Path,
    *,
    source_profile_path: Path,
    approval_payload: dict[str, Any],
) -> None:
    staging_dir.mkdir(parents=False, exist_ok=False)
    staged_profile = staging_dir / PROFILE_FILE_NAME
    staged_approval = staging_dir / APPROVAL_FILE_NAME
    shutil.copy2(source_profile_path, staged_profile)
    staged_approval.write_text(
        json.dumps(approval_payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    approved, detail = _approval_matches(staged_profile, staged_approval)
    if not approved:
        raise ValueError(f"staged profile generation is not approved: {detail}")


def _replace_profile_generation(
    incoming_dir: Path,
    target_dir: Path,
    *,
    current_backup_dir: Path | None,
) -> None:
    target_existed = path_exists(target_dir)
    try:
        if target_existed:
            if current_backup_dir is None:
                raise ValueError("current_backup_dir is required when replacing an approved profile")
            current_backup_dir.parent.mkdir(parents=True, exist_ok=True)
            target_dir.replace(current_backup_dir)
        incoming_dir.replace(target_dir)
    except BaseException:
        if current_backup_dir is not None and path_exists(current_backup_dir):
            if path_exists(target_dir) and not path_exists(incoming_dir):
                target_dir.replace(incoming_dir)
            current_backup_dir.replace(target_dir)
        elif not target_existed and path_exists(target_dir) and not path_exists(incoming_dir):
            target_dir.replace(incoming_dir)
        raise


def install_profile(
    profile_path: str | Path,
    *,
    sample_paths: Iterable[str | Path] = (),
    expected_results_ref: str | Path | None = None,
    approved_by: str = "operator",
    home: Path | None = None,
    dry_run: bool = False,
) -> ProfileInstallResult:
    source_profile_path = Path(profile_path)
    normalized_sample_paths = tuple(Path(path) for path in sample_paths)
    if expected_results_ref is None:
        raise ValueError("profile install requires an expected-results CSV")
    expected_results_path = Path(expected_results_ref)
    if not path_is_file(expected_results_path):
        raise ValueError(f"expected-results CSV not found: {expected_results_path}")
    if not normalized_sample_paths:
        raise ValueError("profile install requires at least one sample report")
    missing_samples = [str(path) for path in normalized_sample_paths if not path_is_file(path)]
    if missing_samples:
        raise ValueError(f"profile install sample reports not found: {', '.join(missing_samples)}")

    validation_report = validate_profile_file(
        source_profile_path,
        sample_paths=normalized_sample_paths,
        expected_results_ref=expected_results_path,
    )
    if not validation_report.passed:
        raise ValueError(f"profile validation failed for {validation_report.plugin_id}")

    plugin_id = validation_report.plugin_id
    target_dir = approved_profiles_dir(home=home) / plugin_id
    target_profile = target_dir / PROFILE_FILE_NAME
    target_approval = target_dir / APPROVAL_FILE_NAME
    backup_dir = _new_profile_backup_dir(plugin_id, home=home) if path_exists(target_dir) else None

    approval_payload = _approval_payload(
        profile_path=source_profile_path,
        validation_report=validation_report,
        expected_results_ref=expected_results_path,
        sample_paths=normalized_sample_paths,
        approved_by=approved_by,
    )
    profile_hash = approval_payload["sha256"]

    if dry_run:
        return ProfileInstallResult(plugin_id, target_dir, target_profile, target_approval, backup_dir, profile_hash)

    with parser_profile_store_lock(home=home):
        ensure_profile_store_dirs(home=home)
        backup_dir = _new_profile_backup_dir(plugin_id, home=home) if path_exists(target_dir) else None
        staging_dir = _staged_profile_dir(plugin_id, home=home)
        try:
            _write_staged_profile_generation(
                staging_dir,
                source_profile_path=source_profile_path,
                approval_payload=approval_payload,
            )
            _replace_profile_generation(
                staging_dir,
                target_dir,
                current_backup_dir=backup_dir,
            )
        finally:
            if path_exists(staging_dir):
                shutil.rmtree(staging_dir)
    invalidate_parser_plugin_runtime()
    return ProfileInstallResult(plugin_id, target_dir, target_profile, target_approval, backup_dir, profile_hash)


def _approval_matches(
    profile_path: Path, approval_path: Path, *, content: bytes | None = None,
) -> tuple[bool, str]:
    if not path_exists(approval_path):
        return False, "approval sidecar missing"
    try:
        payload = json.loads(approval_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return False, f"approval sidecar is not valid JSON: {exc}"
    if not isinstance(payload, dict):
        return False, "approval sidecar must be an object"
    version = payload.get("schema_version")
    if type(version) is not int or version != PROFILE_APPROVAL_SCHEMA_VERSION:
        return False, "approval schema version is unsupported"
    if payload.get("validation_passed") is not True:
        return False, "approval does not record a passing validation"
    try:
        if content is None:
            content = profile_path.read_bytes()
        profile_payload = _decode_profile(content)
    except Exception as exc:
        return False, f"profile YAML is unreadable: {exc}"
    if str(payload.get("plugin_id") or "") != profile_plugin_id(profile_payload):
        return False, "approval plugin id does not match profile"
    expected_hash = str(payload.get("sha256") or "")
    actual_hash = hashlib.sha256(content).hexdigest()
    if expected_hash != actual_hash:
        return False, "approval checksum mismatch"
    return True, "approved"


def _approved_profile_paths_unlocked(*, home: Path | None = None) -> tuple[Path, ...]:
    root = approved_profiles_dir(home=home)
    if not path_exists(root):
        return ()
    paths: list[Path] = []
    for item in sorted(root.iterdir()):
        if path_is_dir(item) and path_is_file(item / PROFILE_FILE_NAME):
            paths.append(item / PROFILE_FILE_NAME)
        elif path_is_file(item) and item.suffix in {".yaml", ".yml"}:
            paths.append(item)
    return tuple(paths)


def approved_profile_paths(*, home: Path | None = None) -> tuple[Path, ...]:
    if not path_exists(profile_store_root(home=home)):
        return ()
    with parser_profile_store_lock(home=home):
        return _approved_profile_paths_unlocked(home=home)


def _list_profiles_unlocked(*, home: Path | None = None) -> tuple[InstalledProfile, ...]:
    installed: list[InstalledProfile] = []
    disabled_ids = disabled_plugin_ids()
    for profile_path in _approved_profile_paths_unlocked(home=home):
        approval_path = profile_path.parent / APPROVAL_FILE_NAME
        try:
            payload = load_profile_payload(profile_path)
            plugin_id = profile_plugin_id(payload)
        except Exception as exc:
            installed.append(
                InstalledProfile(
                    plugin_id=profile_path.parent.name,
                    profile_path=profile_path,
                    approval_path=approval_path if path_exists(approval_path) else None,
                    enabled=False,
                    approved=False,
                    detail=str(exc),
                )
            )
            continue
        approved, detail = _approval_matches(profile_path, approval_path)
        installed.append(
            InstalledProfile(
                plugin_id=plugin_id,
                profile_path=profile_path,
                approval_path=approval_path if path_exists(approval_path) else None,
                enabled=approved and plugin_id not in disabled_ids,
                approved=approved,
                detail=detail,
            )
        )
    disabled_root = disabled_profiles_dir(home=home)
    if path_exists(disabled_root):
        for item in sorted(disabled_root.iterdir()):
            profile_path = item / PROFILE_FILE_NAME if path_is_dir(item) else item
            if not path_is_file(profile_path) or profile_path.suffix not in {".yaml", ".yml"}:
                continue
            approval_path = profile_path.parent / APPROVAL_FILE_NAME
            try:
                plugin_id = profile_plugin_id(load_profile_payload(profile_path))
            except Exception:
                plugin_id = item.stem
            approved, detail = _approval_matches(profile_path, approval_path)
            installed.append(
                InstalledProfile(
                    plugin_id=plugin_id,
                    profile_path=profile_path,
                    approval_path=approval_path if path_exists(approval_path) else None,
                    enabled=False,
                    approved=approved,
                    detail="disabled" if approved else f"disabled: {detail}",
                )
            )
    return tuple(installed)


def list_profiles(*, home: Path | None = None) -> tuple[InstalledProfile, ...]:
    if not path_exists(profile_store_root(home=home)):
        return ()
    with parser_profile_store_lock(home=home):
        return _list_profiles_unlocked(home=home)


def disable_profile(plugin_id: str, *, home: Path | None = None) -> Path:
    plugin_id = _validate_plugin_id_for_store(plugin_id)
    with parser_profile_store_lock(home=home):
        ensure_profile_store_dirs(home=home)
        source_dir = approved_profiles_dir(home=home) / plugin_id
        target_dir = disabled_profiles_dir(home=home) / plugin_id
        if not path_exists(source_dir):
            raise FileNotFoundError(f"approved profile not found: {plugin_id}")
        if path_exists(target_dir):
            shutil.rmtree(target_dir)
        source_dir.replace(target_dir)
    invalidate_parser_plugin_runtime()
    return target_dir


def enable_profile(plugin_id: str, *, home: Path | None = None) -> Path:
    plugin_id = _validate_plugin_id_for_store(plugin_id)
    with parser_profile_store_lock(home=home):
        ensure_profile_store_dirs(home=home)
        source_dir = disabled_profiles_dir(home=home) / plugin_id
        target_dir = approved_profiles_dir(home=home) / plugin_id
        if not path_exists(source_dir):
            raise FileNotFoundError(f"disabled profile not found: {plugin_id}")
        if path_exists(target_dir):
            raise FileExistsError(f"approved profile already exists: {plugin_id}")
        source_dir.replace(target_dir)
    invalidate_parser_plugin_runtime()
    return target_dir


def _is_managed_profile_directory(path: Path) -> bool:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(metadata.st_mode) or getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("The parser profile store requires ordinary directories for removal.")
    return True


def _verify_uninstall_profile_identity(generation: Path, plugin_id: str) -> None:
    profile = generation / PROFILE_FILE_NAME
    info = profile.lstat()
    if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("Removal requires a regular local profile.yaml file.")
    try:
        payload = load_profile_payload(profile)
    except (ValueError, yaml.YAMLError) as error:
        raise ValueError("Removal requires a readable profile with a declared plugin ID.") from error
    if profile_plugin_id(payload) != plugin_id:
        raise ValueError("The declared plugin ID does not match the selected profile directory.")


def uninstall_profile(plugin_id: str, *, state: str | None = None, home: Path | None = None) -> Path:
    """Remove one managed generation from resolution and keep its recovery copy."""
    plugin_id = _validate_plugin_id_for_store(plugin_id)
    locations = (PROFILE_APPROVED_SUBDIR, PROFILE_DISABLED_SUBDIR)
    if state is not None and state not in locations:
        raise ValueError("Choose the approved or disabled profile state.")

    with parser_profile_store_lock(home=home):
        if not _is_managed_profile_directory(profile_store_root(home=home)):
            raise FileNotFoundError(f"Installed profile not found: {plugin_id}")
        candidates = []
        for location in locations if state is None else (state,):
            parent = profile_state_dir(location, home=home)
            if _is_managed_profile_directory(parent) and _is_managed_profile_directory(parent / plugin_id):
                candidates.append(parent / plugin_id)
        if not candidates:
            raise FileNotFoundError(f"Installed profile not found: {plugin_id}")
        if len(candidates) != 1:
            raise ValueError("Both approved and disabled generations exist. Choose which state to remove.")
        source, = candidates
        _verify_uninstall_profile_identity(source, plugin_id)

        backup_root = profile_backups_dir(home=home)
        backup_root.mkdir(exist_ok=True)
        _is_managed_profile_directory(backup_root)
        archive = _new_profile_backup_dir(plugin_id, home=home, label="removed")
        try:
            archive.lstat()
        except FileNotFoundError:
            pass
        else:
            raise FileExistsError("The recovery copy already exists. Retry removal.")
        source.rename(archive)
    invalidate_parser_plugin_runtime()
    return archive


def approved_profile_backups(plugin_id: str, *, home: Path | None = None) -> tuple[str, ...]:
    """Return intact backups that belong to this exact profile."""
    plugin_id = _validate_plugin_id_for_store(plugin_id)
    with parser_profile_store_lock(home=home):
        return tuple(path.name for path in _matching_profile_backups(plugin_id, home=home))


def _matching_profile_backups(plugin_id, *, home, include_removed=False):
    result = []
    for path in sorted(profile_backups_dir(home=home).glob(f"{plugin_id}-*"), reverse=True):
        if path.is_symlink() or not path_is_dir(path) or "-rollback-current-" in path.name:
            continue
        if not include_removed and "-removed-" in path.name:
            continue
        profile = path / PROFILE_FILE_NAME
        approval = path / APPROVAL_FILE_NAME
        if profile.is_symlink() or approval.is_symlink():
            continue
        try:
            accepted, _detail = _approval_matches(profile, approval)
            if accepted and profile_plugin_id(load_profile_payload(profile)) == plugin_id:
                result.append(path)
        except (OSError, ValueError):
            continue
    return result


def _latest_generated_profile_backup(plugin_id, *, home):
    prefix = f"{plugin_id}-"
    root = profile_backups_dir(home=home)
    return max(
        (path for path in root.glob(f"{prefix}*")
         if re.fullmatch(r"[0-9]{8}T[0-9]{12}Z-[a-f0-9]{8}", path.name.removeprefix(prefix))),
        default=None,
    )


def rollback_profile(plugin_id: str, *, backup_name: str | None = None, home: Path | None = None) -> Path:
    plugin_id = _validate_plugin_id_for_store(plugin_id)
    with parser_profile_store_lock(home=home):
        ensure_profile_store_dirs(home=home)
        candidates = _matching_profile_backups(plugin_id, home=home, include_removed=bool(backup_name))
        if backup_name:
            candidates = [path for path in candidates if path.name == backup_name]
        else:
            newest = _latest_generated_profile_backup(plugin_id, home=home)
            if newest is not None and (not candidates or newest.name > candidates[0].name):
                raise ValueError(
                    f"The latest backup for {plugin_id} cannot be verified. "
                    "Select an older verified backup explicitly."
                )
        if not candidates:
            raise FileNotFoundError(f"No intact backup is available for {plugin_id}")
        backup_dir = candidates[0]
        target_dir = approved_profiles_dir(home=home) / plugin_id
        current_backup_dir = (
            _new_profile_backup_dir(plugin_id, home=home, label="rollback-current")
            if path_exists(target_dir)
            else None
        )
        _replace_profile_generation(
            backup_dir,
            target_dir,
            current_backup_dir=current_backup_dir,
        )
        restored, restored_detail = _approval_matches(
            target_dir / PROFILE_FILE_NAME,
            target_dir / APPROVAL_FILE_NAME,
        )
        if not restored:
            raise ValueError(f"restored profile is not approved: {restored_detail}")
    invalidate_parser_plugin_runtime()
    return target_dir


def _load_approved_profile_parsers_unlocked(
    *,
    home: Path | None = None,
) -> tuple[tuple[str, type], tuple[str, ...]]:
    disabled_ids = disabled_plugin_ids()
    loaded: list[tuple[str, type]] = []
    errors: list[str] = []
    for profile_path in _approved_profile_paths_unlocked(home=home):
        approval_path = profile_path.parent / APPROVAL_FILE_NAME
        try:
            content = profile_path.read_bytes()
            approved, detail = _approval_matches(profile_path, approval_path, content=content)
            if not approved:
                errors.append(f"{profile_path}: {detail}")
                continue
            payload = _decode_profile(content)
            plugin_id = profile_plugin_id(payload)
            if plugin_id in disabled_ids:
                continue
            report = validate_profile_payload(payload, origin_path=profile_path)
            if not report.passed:
                failed = ", ".join(check.name for check in report.checks if not check.passed)
                errors.append(f"{profile_path}: validation failed: {failed}")
                continue
            parser = build_parser_class_from_profile(payload, origin_path=profile_path)
            parser.manifest = replace(parser.manifest, content_sha256=hashlib.sha256(content).hexdigest())
            loaded.append((plugin_id, parser))
        except Exception as exc:
            errors.append(f"{profile_path}: {exc}")
    return tuple(loaded), tuple(errors)


def load_approved_profile_parsers(
    *,
    home: Path | None = None,
) -> tuple[tuple[str, type], tuple[str, ...]]:
    if not path_exists(profile_store_root(home=home)):
        return (), ()
    with parser_profile_store_lock(home=home):
        return _load_approved_profile_parsers_unlocked(home=home)


def _profile_store_signature_unlocked(
    *,
    home: Path | None = None,
) -> tuple[tuple[str, str, str], ...]:
    """Return checksum metadata for approved declarative profiles."""

    signature: list[tuple[str, str, str]] = []
    for profile_path in _approved_profile_paths_unlocked(home=home):
        approval_path = profile_path.parent / APPROVAL_FILE_NAME
        try:
            payload = load_profile_payload(profile_path)
            plugin_id = profile_plugin_id(payload) or profile_path.parent.name
            profile_hash = sha256_file(profile_path)
            approval_hash = sha256_file(approval_path) if path_exists(approval_path) else "missing"
        except OSError as exc:
            signature.append((profile_path.parent.name, "unreadable", str(exc)))
            continue
        except Exception as exc:
            signature.append((profile_path.parent.name, "invalid", str(exc)))
            continue
        signature.append((plugin_id, profile_hash, approval_hash))
    return tuple(sorted(signature))


def profile_store_signature(*, home: Path | None = None) -> tuple[tuple[str, str, str], ...]:
    """Return checksum metadata for one complete approved profile generation."""

    if not path_exists(profile_store_root(home=home)):
        return ()
    with parser_profile_store_lock(home=home):
        return _profile_store_signature_unlocked(home=home)


def render_profile_template(*, plugin_id: str, display_name: str, source_format: str = "pdf") -> str:
    safe_plugin_id = re.sub(r"[^a-z0-9_]+", "_", plugin_id.strip().casefold()).strip("_")
    if not safe_plugin_id or not safe_plugin_id[0].isalpha():
        safe_plugin_id = f"supplier_{safe_plugin_id or 'profile'}"
    if len(safe_plugin_id) < 3:
        safe_plugin_id = f"{safe_plugin_id}_profile"
    payload = {
        "schema_version": PROFILE_SCHEMA_VERSION,
        "plugin": {
            "plugin_id": safe_plugin_id[:64],
            "display_name": display_name,
            "version": "0.1.0",
            "source_format": source_format,
            "supported_locales": ["*"],
            "template_ids": ["default_template"],
            "priority": 900,
        },
        "probe": {
            "required_markers": ["SUPPLIER TEMPLATE MARKER"],
            "reject_markers": [],
            "confidence": 90,
        },
        "extraction": {
            "report_fields": {
                "reference": r"Reference:\s*(?P<value>\S+)",
                "report_date": r"Date:\s*(?P<value>\d{4}-\d{2}-\d{2})",
                "sample_number": r"Sample:\s*(?P<value>\S+)",
            },
            "blocks": [
                {
                    "header": "MAIN FEATURE",
                    "pattern": (
                        r"^DIM\s+(?P<axis_code>\w+)\s+(?P<nominal>[-0-9.,]+)\s+"
                        r"(?P<tol_plus>[-0-9.,]+)\s+(?P<tol_minus>[-0-9.,]+)\s+"
                        r"(?P<bonus>[-0-9.,]+|-)\s+(?P<measured>[-0-9.,]+)\s+"
                        r"(?P<deviation>[-0-9.,]+)\s+(?P<out_of_tolerance>[-0-9.,]+)$"
                    ),
                }
            ],
        },
        "normalization": {
            "decimal_separator": ".",
            "date_formats": ["%Y-%m-%d"],
            "missing_value_tokens": ["", "-", "NA", "N/A"],
        },
    }
    return yaml.safe_dump(payload, sort_keys=False, allow_unicode=True)


__all__ = [
    "APPROVAL_FILE_NAME",
    "PROFILE_FILE_NAME",
    "InstalledProfile",
    "ProfileCheck",
    "ProfileInstallResult",
    "ProfileValidationReport",
    "approved_profile_paths",
    "approved_profiles_dir",
    "build_parser_class_from_profile",
    "disable_profile",
    "enable_profile",
    "ensure_profile_store_dirs",
    "expected_sample_paths",
    "install_profile",
    "list_profiles",
    "load_approved_profile_parsers",
    "load_profile_payload",
    "profile_probe",
    "profile_store_signature",
    "profile_store_root",
    "render_profile_template",
    "rollback_profile",
    "sha256_file",
    "uninstall_profile",
    "validate_profile_file",
    "validate_profile_payload",
]
