"""Portable Reports run evidence. Keep private locators and user text outside this schema."""

from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import date, datetime, timezone
from functools import lru_cache
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import platform
import re
from time import monotonic
from uuid import uuid4

from metroliza.app.build_provenance import load_build_provenance, runtime_mode
from metroliza.app.version import RELEASE_VERSION
from metroliza.shared.capability_provenance import CAPABILITY_METHOD_VERSION
from metroliza.shared.path_checks import path_is_file


_DIGEST = re.compile("[0-9a-f]{64}")
_ID = re.compile("[0-9a-f]{32}")
_STAGES = ("export", "local_export", "html_dashboard", "summary_charts", "group_analysis", "google_conversion")
_TIMINGS = ("summary_stat_retrieval", "transform_grouping", "worksheet_writes", "chart_rendering",
            "group_analysis_payload", "workbook_close", "dashboard_finalization")
_SUCCESS = {"reports": ("complete",), "selection": ("ready", "descriptive_only"),
            "snapshot": ("ready", "descriptive_only")}


def _utc():
    return datetime.now(timezone.utc).isoformat()


def _encode(value):
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value, date):
        return value.isoformat()
    raise TypeError("Unsupported identity field.")


def fingerprint(value):
    """Hash canonical JSON incrementally, never serialize a repr or silently drop a field."""
    digest = sha256()
    encoder = json.JSONEncoder(sort_keys=True, separators=(",", ":"), allow_nan=False, default=_encode)
    try:
        for chunk in encoder.iterencode(value):
            digest.update(chunk.encode("ascii"))
    except (TypeError, ValueError, RecursionError):
        return None
    return digest.hexdigest()


def report_date(value):
    try:
        return date.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        return None


@lru_cache(maxsize=3)
def _source_implementation(workflow):
    # Source builds have no embedded commit. Identify the installed calculation modules
    # once per process, independently of cwd, output location or Git availability.
    root = Path(__file__).parent.parent
    modules = (
        "analytics/group_analysis_service.py", "analytics/comparison_stats.py",
        "analytics/distribution_fit_service.py", "exporting/report_group_analysis.py",
        "exporting/export_data_thread.py" if workflow == "reports" else "app/report_analysis_cli.py",
    )
    digest = sha256()
    try:
        for module in modules:
            with (root / module).open("rb") as stream:
                digest.update(sha256(stream.read(2**21)).digest())
                if stream.read(1):
                    return None
    except OSError:
        return None
    return digest.hexdigest()


def _implementation(build, workflow):
    if runtime_mode() == "source":
        return _source_implementation(workflow)
    if build.dirty is False and build.git_sha != "unknown":
        return fingerprint([build.git_sha, build.built_at_utc])
    return None


@dataclass(frozen=True)
class RunStart:
    """Allocated before dispatch. Derived consumers can supply the originating run ID."""

    parent_run_id: str | None = None
    run_id: str = field(default_factory=lambda: uuid4().hex, init=False)
    started_at: str = field(default_factory=_utc, init=False)
    clock: float = field(default_factory=monotonic, init=False)

    def __post_init__(self):
        if self.parent_run_id is not None and not _ID.fullmatch(self.parent_run_id):
            raise ValueError("Invalid parent run ID.")

    def finish(self, workflow, outcome, *, input_sha256, config_sha256, warning_count,
               method_version=1, data_through=None, parser_sha256=None, source_schema=None, import_versions_sha256=None):
        build = load_build_provenance()
        return {
            "schema_version": 1, "run_id": self.run_id, "parent_run_id": self.parent_run_id,
            "workflow": workflow, "application_version": RELEASE_VERSION,
            "run_receipt_id": None, "source_changed_during_run": False,
            "build": {"git_sha": build.git_sha, "dirty": build.dirty, "packager": build.packager,
                      "built_at": build.built_at_utc, "python": platform.python_version()},
            "method_version": method_version, "capability_version": CAPABILITY_METHOD_VERSION,
            "implementation_sha256": _implementation(build, workflow),
            "source_schema": source_schema, "parser_sha256": parser_sha256,
            "import_versions_sha256": import_versions_sha256,
            "input_sha256": input_sha256, "config_sha256": config_sha256,
            "data_through": report_date(data_through),
            "analysis_started_at": self.started_at, "analysis_finished_at": _utc(),
            "elapsed_seconds": round(monotonic() - self.clock, 6), "stage_seconds": {},
            "outcome": outcome, "warning_count": warning_count, "fallback": False,
            "stages": {}, "artifacts": [], "counts": {},
        }


def _config_identity(request):
    comparison = request.baseline_comparison
    return fingerprint({
        "options": request.options, "filter": request.filter_query,
        "typed_filter": request.typed_report_scope.state if request.typed_report_scope else None,
        "groups": request.grouping_df, "approved_reports": request.approved_report_ids,
        "approved_sources": request.approved_source_digests, "recipe": request.recipe_identity,
        "comparison": comparison.fingerprint if comparison else None,
    })


def _small_closed_input(path, stamp):
    """Compatibility for callers without a snapshot worker. Never scan a large or live DB here."""
    from metroliza.reports.db import capture_sqlite_source_stamp

    if not stamp or stamp[1] or not 0 < stamp[0][2] <= 1024**2:
        return None
    try:
        if not path_is_file(path) or capture_sqlite_source_stamp(path) != stamp:
            return None
        with Path(path).open("rb") as stream:
            data = stream.read(stamp[0][2] + 1)
    except OSError:
        return None
    if len(data) != stamp[0][2] or capture_sqlite_source_stamp(path) != stamp:
        return None
    return sha256(data).hexdigest()


def export_manifest(start, request, stamp, result, scope, metadata, timings):
    """Project typed terminal facts only. Never copy SQL, warnings, labels, URLs or options."""
    from metroliza.exporting.report_export_context import terminal_warning_count
    from metroliza.reports.report_schema import SCHEMA_VERSION

    settings = dict(scope.entries) if scope else {}
    parsers = settings.get("Parser IDs")
    method = settings.get("Analysis method version")
    snapshot = "report_snapshot_sha256" in metadata
    identity = metadata["report_snapshot_sha256"] if snapshot else _small_closed_input(request.paths.db_file, stamp)
    if not isinstance(identity, str) or not _DIGEST.fullmatch(identity):
        identity = None
    manifest = start.finish(
        "reports", result.status.value, input_sha256=identity,
        config_sha256=_config_identity(request), source_schema=SCHEMA_VERSION,
        method_version=method if type(method) is int else None,
        data_through=settings.get("Data through (report date)"),
        parser_sha256=fingerprint(parsers) if parsers and parsers != "Unavailable" else None,
        warning_count=terminal_warning_count(metadata, scope),
        import_versions_sha256=scope.import_versions_sha256 if scope else None,
    )
    manifest["input_basis"] = "report-selection-v1" if snapshot else "closed-file-v1"
    manifest["counts"] = {
        key: settings[key] for key in ("Selected source reports", "Analysed measurement rows")
        if type(settings.get(key)) is int
    }
    manifest["fallback"] = bool(metadata.get("fallback_message")) or any(
        item.artifact_id == "google_sheet" and item.status.value == "omitted" for item in result.artifacts
    )
    manifest["stages"] = {item.stage_id: item.status.value for item in result.stages if item.stage_id in _STAGES}
    manifest["stage_seconds"] = {
        key: round(value, 6) for key, value in timings.items()
        if key in _TIMINGS and type(value) in (float, int) and isfinite(value) and value > 0
    }
    return manifest


def artifact_manifest(entries, hashes):
    """Ordinal references resolve against the private receipt, including dashboard assets."""
    return [
        {"ref": index, "type": Path(name).suffix.lower()[1:] if "/" not in name else "resource",
         "sha256": hashes[name], "validation": "hashed",
         "generated_at": datetime.fromtimestamp(stamp[3] / 1e9, timezone.utc).isoformat()}
        for index, (name, _, stamp) in enumerate(entries)
    ]


def _valid_method_identity(run):
    build = run.get("build")
    if not isinstance(build, dict) or not all(isinstance(build.get(key), str) and build[key]
                                              for key in ("git_sha", "packager", "python")):
        return False
    schema = run.get("source_schema")
    return (
        all(type(run.get(key)) is int and run[key] > 0 for key in ("method_version", "capability_version"))
        and isinstance(run.get("application_version"), str) and bool(run["application_version"])
        and type(schema) in (str, int) and bool(schema)
    )


def _comparable(run):
    if not isinstance(run, dict) or type(run.get("schema_version")) is not int or run["schema_version"] != 1:
        return False
    workflow = run.get("workflow")
    if not isinstance(workflow, str) or run.get("outcome") not in _SUCCESS.get(workflow, ()):
        return False
    if not isinstance(run.get("run_id"), str) or not _ID.fullmatch(run["run_id"]):
        return False
    if not all(isinstance(run.get(key), str) and _DIGEST.fullmatch(run[key])
               for key in ("input_sha256", "config_sha256", "implementation_sha256")):
        return False
    return run.get("source_changed_during_run") is False and _valid_method_identity(run)


def compare_runs(previous, current):
    """Compare two completed executions. Never assume a legacy or incomplete run matches."""
    if not _comparable(previous) or not _comparable(current) or previous["workflow"] != current["workflow"]:
        return "unavailable"
    if previous["workflow"] == "reports" and (
        previous.get("input_basis") not in ("report-selection-v1", "closed-file-v1")
        or previous["input_basis"] != current.get("input_basis")
    ):
        return "unavailable"
    if previous["input_sha256"] != current["input_sha256"]:
        return "changed-input"
    if previous["config_sha256"] != current["config_sha256"]:
        return "changed-config"
    keys = ("method_version", "capability_version", "application_version", "build", "source_schema",
            "import_versions_sha256", "parser_sha256", "implementation_sha256")
    if any(previous.get(key) != current.get(key) for key in keys):
        return "changed-method"
    return "equivalent"
