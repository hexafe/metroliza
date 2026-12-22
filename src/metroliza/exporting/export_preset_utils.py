from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import re
import tempfile
from typing import TYPE_CHECKING

from metroliza.shared.path_checks import path_is_file

if TYPE_CHECKING:
    from metroliza.reports.report_grouping_rules import ReportGroupingSource

logger = logging.getLogger(__name__)


EXPORT_PRESET_FAST_DIAGNOSTICS = "fast_diagnostics"
EXPORT_PRESET_FULL_REPORT = "full_report"
EXPORT_PRESET_HTML_DASHBOARD_ONLY = "html_dashboard_only"
EXPORT_PRESET_DEFAULT = EXPORT_PRESET_FAST_DIAGNOSTICS

_EXPORT_PRESET_DEFINITIONS = {
    EXPORT_PRESET_FAST_DIAGNOSTICS: {
        'label': 'Main plots',
        'description': 'Exports core charts for fast day-to-day review.',
        'intended_use': 'Use when you need the standard report quickly.',
        'options': {
            'export_type': 'line',
            'export_target': 'excel_xlsx',
            'sorting_parameter': 'date',
            'violin_plot_min_samplesize': 8,
            'summary_plot_scale': 0,
            'hide_ok_results': False,
            'generate_summary_sheet': False,
            'generate_html_dashboard': False,
        },
    },
    EXPORT_PRESET_FULL_REPORT: {
        'label': 'Extended plots',
        'description': 'Includes the core charts plus extended summary outputs.',
        'intended_use': 'Use for deeper analysis and handoff-ready reporting.',
        'options': {
            'export_type': 'line',
            'export_target': 'excel_xlsx',
            'sorting_parameter': 'date',
            'violin_plot_min_samplesize': 6,
            'summary_plot_scale': 0,
            'hide_ok_results': False,
            'generate_summary_sheet': True,
            'generate_html_dashboard': False,
        },
    },
    EXPORT_PRESET_HTML_DASHBOARD_ONLY: {
        'label': 'HTML dashboard only',
        'description': 'Builds the browser dashboard with extended charts and no workbook.',
        'intended_use': 'Use when you want a standalone dashboard instead of an .xlsx file.',
        'options': {
            'export_type': 'line',
            'export_target': 'html_dashboard',
            'sorting_parameter': 'date',
            'violin_plot_min_samplesize': 6,
            'summary_plot_scale': 0,
            'hide_ok_results': False,
            'generate_summary_sheet': True,
            'generate_html_dashboard': True,
        },
    },
}


def get_export_preset_ids():
    return list(_EXPORT_PRESET_DEFINITIONS.keys())


def get_export_preset_label(preset_id):
    return _EXPORT_PRESET_DEFINITIONS[resolve_export_preset_id(preset_id)]['label']


def get_export_preset_labels():
    return [get_export_preset_label(preset_id) for preset_id in get_export_preset_ids()]


def get_export_preset_id_for_label(label):
    for preset_id, payload in _EXPORT_PRESET_DEFINITIONS.items():
        if payload.get('label') == label:
            return preset_id
    return EXPORT_PRESET_DEFAULT


def get_export_preset_description(preset_id):
    return _EXPORT_PRESET_DEFINITIONS[resolve_export_preset_id(preset_id)].get('description', '')


def get_export_preset_intended_use(preset_id):
    return _EXPORT_PRESET_DEFINITIONS[resolve_export_preset_id(preset_id)].get('intended_use', '')


def resolve_export_preset_id(preset_id):
    normalized = str(preset_id or '').strip().lower()
    return normalized if normalized in _EXPORT_PRESET_DEFINITIONS else EXPORT_PRESET_DEFAULT


def build_export_options_for_preset(preset_id):
    normalized = resolve_export_preset_id(preset_id)
    return dict(_EXPORT_PRESET_DEFINITIONS[normalized]['options'])


@dataclass(frozen=True)
class ExportPresetPreview:
    """Blocking conflicts and presentation limits for the exact proposed settings."""

    conflicts: tuple[str, ...] = ()
    notices: tuple[str, ...] = ()
    grouping: ReportGroupingSource | None = None
    retryable: bool = False

    def feedback(self, *, attempted=False):
        if self.conflicts:
            prefix = "Preset not applied. " if attempted else "Incompatible preset. "
            return prefix + " ".join((*self.conflicts, *self.notices))
        if self.notices:
            return ("Preset applied. " if attempted else "") + " ".join(self.notices)
        return ""

    def apply(self, install, workspace_context):
        """Install all validated options together or leave the active draft untouched."""
        if self.conflicts:
            return False
        install(self.grouping)
        if workspace_context is not None:
            workspace_context.mark_preset_changed()
        return True


def _supported_columns(columns, conflicts):
    from metroliza.reports.report_grouping_rules import GROUPING_COLUMNS

    seen = set()
    for column in columns:
        if column not in GROUPING_COLUMNS:
            conflicts.append(f"Unsupported grouping column {column}.")
        elif column in seen:
            conflicts.append(f"Duplicate grouping column {column}.")
        seen.add(column)
    return tuple(dict.fromkeys(column for column in columns if column in GROUPING_COLUMNS))


def typed_preset_conflicts(preset_id, typed_filter):
    if typed_filter and preset_id != EXPORT_PRESET_FAST_DIAGNOSTICS:
        return ("Typed filters require Main plots.",)
    return ()


def read_preset_source(profile, database, filter_query, columns):
    """Read only the source-dependent part of a preview, with no widget access."""
    import sqlite3
    from metroliza.reports.db import sqlite_readonly_connection_scope
    from metroliza.reports.report_grouping_rules import ReportGroupingSource, preview_column_grouping
    from metroliza.reports.report_query_service import require_export_columns

    # Date sorting also uses the sample number as its stable tie breaker.
    sort = ("DATE", "SAMPLE_NUMBER") if profile.sorting_parameter.strip().lower() == "date" else ("SAMPLE_NUMBER",)
    operation = f"group by {', '.join(columns)}" if columns else f"sort by {', '.join(sort)}"
    try:
        if columns:
            if database:
                source = ReportGroupingSource.capture(database, filter_query)
                return ExportPresetPreview(grouping=preview_column_grouping(columns, source, sort_columns=sort))
            raise ValueError("Select a Reports database first.")
        # A chart-only profile can be configured before choosing an input.
        if database and path_is_file(database):
            with sqlite_readonly_connection_scope(str(database), timeout_s=0.10) as connection:
                require_export_columns(connection, filter_query, sort)
    except (OSError, sqlite3.Error, ValueError) as exc:
        # Grouping wraps SQLite failures in ValueError. Extended SQLite codes
        # retain their primary result code in the low byte.
        cause = exc.__cause__ if isinstance(exc, ValueError) else exc
        if getattr(cause, "sqlite_errorcode", 0) & 0xff in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return ExportPresetPreview(
                (f"Cannot {operation}. The Reports database is busy. Choose Apply preset to retry.",),
                retryable=True,
            )
        detail = str(exc) if isinstance(exc, ValueError) else "The Reports projection is unavailable."
        return ExportPresetPreview((f"Cannot {operation}. {detail}",))
    return ExportPresetPreview()


def _target_notices(profile, html_only, grouped):
    notices = []
    if html_only:
        if profile.local_html:
            notices.append("Optional HTML cannot create a second dashboard in HTML-only mode.")
        if profile.hide_ok_results:
            notices.append("Hide OK results only affects workbook columns.")
        if profile.industrial_context:
            notices.append("The industrial context worksheet requires a workbook.")
        if profile.export_type.strip().lower() != "line":
            notices.append("The chart type only affects workbook measurement charts.")
    elif grouped and not profile.local_html:
        notices.append("Grouping requires HTML even though optional HTML is off.")
    elif profile.base_preset == EXPORT_PRESET_FAST_DIAGNOSTICS and not profile.local_html:
        notices.append("Violin minimum and summary scale are retained for extended plots or an HTML dashboard.")
    return tuple(notices)


def _option_conflicts(profile, typed_filter, rule_grouping, grouped, conflicts):
    columns = profile.grouping_columns
    html_only = profile.base_preset == EXPORT_PRESET_HTML_DASHBOARD_ONLY
    if profile.google_sheets and html_only:
        conflicts.append("Google Sheets requires a workbook and cannot be used with HTML only.")
    conflicts.extend(typed_preset_conflicts(profile.base_preset, typed_filter))
    if typed_filter and profile.local_html:
        conflicts.append("Optional HTML is unavailable with typed filters.")
    if columns and grouped:
        conflicts.append(f"Clear the current grouping before grouping by {', '.join(columns)}.")
    if columns or rule_grouping or typed_filter:
        if profile.google_sheets:
            conflicts.append("Google Sheets is unavailable with rule grouping or typed filters.")
        if profile.industrial_context:
            conflicts.append("Industrial context is unavailable with rule grouping or typed filters.")


def preview_export_preset(profile, *, database, filter_query, whole_database=True,
                          typed_filter=False, rule_grouping=False, grouped=False,
                          editors_open=False, unknown_options=(), source_reader=read_preset_source):
    """Check all independent incompatibilities before admitting any mutation."""
    conflicts = list(unknown_options)
    try:
        profile.validate()
    except ValueError as exc:
        return ExportPresetPreview((*conflicts, str(exc)))
    _option_conflicts(profile, typed_filter, rule_grouping, grouped, conflicts)
    columns = profile.grouping_columns
    html_only = profile.base_preset == EXPORT_PRESET_HTML_DASHBOARD_ONLY
    supported = _supported_columns(columns, conflicts)
    eligible = whole_database and not typed_filter
    result = ExportPresetPreview()
    if supported and (not eligible or editors_open):
        conflicts.append(f"Grouping by {', '.join(supported)} requires Whole database without a typed filter or open scope editors.")
    elif eligible:
        result = source_reader(profile, database, filter_query, supported)
        if result is None:  # Asynchronous reader has not completed yet.
            return None
        conflicts.extend(result.conflicts)
    notices = _target_notices(profile, html_only, grouped or bool(columns))
    return ExportPresetPreview(tuple(conflicts), notices, result.grouping if not conflicts else None,
                               retryable=result.retryable)


def legacy_surface_name(value):
    """Recognize legacy page or preset identifiers, never arbitrary labels or paths."""
    if isinstance(value, str):
        name = re.sub(r"[ _-]", "", value.strip().casefold())
        if name in {"groupcomparison", "groupcomparisonsheet"}:
            return "Group Comparison"
        if name in {"bom", "bommanager"}:
            return "BOM Manager"
    return None


def _unique_settings(pairs):
    settings = dict(pairs)
    if len(settings) != len(pairs):
        raise ValueError("Duplicate export preference.")
    return settings


def load_export_dialog_config(config_path, *, strict=False):
    """In strict mode report malformed JSON objects so the dialog can explain recovery."""
    path = Path(config_path)
    try:
        with path.open('r', encoding='utf-8') as handle:
            payload = json.load(handle, object_pairs_hook=_unique_settings if strict else None)
    except FileNotFoundError:
        return {}
    except (ValueError, OSError, RecursionError) as exc:
        if strict:
            raise
        logger.warning(
            "Failed to load export dialog config from %s (%s): %s",
            path,
            exc.__class__.__name__,
            exc,
        )
        return {}

    if strict and not isinstance(payload, dict):
        raise ValueError("Invalid export preferences.")
    return payload if isinstance(payload, dict) else {}


def migrate_export_dialog_config(config_payload):
    if not isinstance(config_payload, dict):
        return {'selected_preset': EXPORT_PRESET_DEFAULT}, True

    original = config_payload.get('selected_preset')
    migrated = {**config_payload, 'selected_preset': resolve_export_preset_id(original)}
    if legacy_surface_name(original):
        # Keep a restored identifier even if an earlier migration already used this key.
        key = "legacy_selected_preset"
        suffix = 1
        while key in migrated and migrated[key] != original:
            suffix += 1
            key = f"legacy_selected_preset_{suffix}"
        migrated[key] = original

    return migrated, migrated != config_payload


def save_export_dialog_config(config_path, config_payload):
    path = Path(config_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False,
        ) as handle:
            staged = Path(handle.name)
            json.dump(config_payload, handle, indent=2, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(staged, path)
        staged = None
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)
