"""Build a baseline comparison for a saved Reports database selection."""

from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
from math import isfinite
import re
import sqlite3
from sys import float_info

from hexafe_groupstats import AnalysisConfig, analyze_metric

from metroliza.analytics import baseline_comparison as bc
from metroliza.analytics import baseline_manifest as bm
from metroliza.app.baseline_store import select_stored_baselines
from metroliza.recipes.contracts import ReportBaselineError, StepKind
from metroliza.reports.db import SQLiteFileBinding, SQLiteSnapshotBinding, sqlite_readonly_connection_scope


_MAX_ROWS = 100_000
_METHOD = "group-descriptive"
_METHOD_VERSION = 1


def resolve_report_baseline(plan, config):
    if type(config) is not dict or config.keys() != {"baseline_id", "version", "band", "alpha"}:
        raise ReportBaselineError("baseline_comparison_invalid")
    baseline_id, version, band, alpha = (config[key] for key in ("baseline_id", "version", "band", "alpha"))
    if (type(baseline_id) is not str or not re.fullmatch(r"[a-f0-9]{32}", baseline_id)
            or type(version) is not int or version < 1
            or (band is not None and (type(band) not in (int, float) or not 0 <= band <= float_info.max))
            or type(alpha) not in (int, float) or not 0 < alpha < 1
            or plan.definition.steps[0].kind is not StepKind.OPEN_DATABASE):
        raise ReportBaselineError("baseline_comparison_invalid")
    manifest = next((item for item in select_stored_baselines() if item.ref == (baseline_id, version)), None)
    if manifest is None:
        raise ReportBaselineError("baseline_unavailable")
    if manifest.embedded_summary is None:
        raise ReportBaselineError("baseline_comparison_invalid")
    return manifest, band, alpha


def _selected_rows(database, query):
    with sqlite_readonly_connection_scope(database) as connection:
        with closing(connection.execute(f"""
            SELECT s.sha256, q.PAGE_NUMBER, q.ROW_ORDER, q.DATE, q.REFERENCE, q.HEADER, q.AX,
                   CASE WHEN json_valid(m.raw_measurement_json)
                        THEN json_extract(m.raw_measurement_json, '$.source_unit') END AS unit,
                   q.MEAS
            FROM ({query}) AS q
            JOIN report_measurements AS m ON m.id = q.MEASUREMENT_ID
            JOIN parsed_reports AS p ON p.id = m.report_id
            JOIN source_files AS s ON s.id = p.source_file_id
            WHERE q.MEAS IS NOT NULL
            ORDER BY 1, 2, 3, 4, 5, 6, 7, 8, 9
            LIMIT ?
        """, (_MAX_ROWS + 1,))) as cursor:
            return cursor.fetchall()


def build_report_baseline(database, query, configuration) -> tuple[bc.ComparisonResult, SQLiteSnapshotBinding]:
    manifest, band, alpha = configuration
    try:
        source = SQLiteSnapshotBinding.from_binding(SQLiteFileBinding.capture(database))
        rows = _selected_rows(database, query)
        source.require(database)
        if not rows or len(rows) > _MAX_ROWS or len({row[4] for row in rows}) != 1 or not rows[0][4]:
            raise ReportBaselineError("baseline_comparison_invalid")
        characteristics, samples, dates = {}, {}, set()
        digest = sha256()
        for row in rows:
            _, _, _, date, _, header, axis, unit, value = row
            name = f"{header} - {axis}"
            mapping = json.dumps([header, axis], ensure_ascii=False, separators=(",", ":"))
            characteristic = bm.BaselineCharacteristic(name, unit, mapping)
            if not header or not unit or not isfinite(value) or characteristics.setdefault(name, characteristic) != characteristic:
                raise ReportBaselineError("baseline_comparison_invalid")
            dates.add(datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=timezone.utc))
            samples.setdefault(name, []).append(value)
            digest.update((json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n").encode())
        dataset = bm.DatasetDescriptor(
            tuple(characteristics.values()), dataset_fingerprint=digest.hexdigest(),
            data_from=min(dates), data_through=max(dates), analysis_method=_METHOD,
            analysis_method_version=_METHOD_VERSION,
        )
        stats_config = AnalysisConfig(backend="python")
        current = {name: analyze_metric(name, {"selected": samples[name]}, config=stats_config).descriptive_stats[0]
                   for name in samples.keys() & {item.name for item in manifest.characteristics}}
        provenance = sha256(query.encode()).hexdigest()
        inputs = bc.ComparisonInputs.from_analysis(
            manifest, dataset, provenance, current, bands=dict.fromkeys(current, band), alpha=alpha,
        )
        return bc.compare_baseline(inputs), source
    except ReportBaselineError:
        raise
    except (sqlite3.Error, ValueError, TypeError, OverflowError) as exc:
        raise ReportBaselineError("baseline_comparison_invalid") from exc
