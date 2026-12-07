from __future__ import annotations

import hashlib
import io
import json
import math
import os
import sys
from importlib.machinery import ExtensionFileLoader, ModuleSpec
from pathlib import Path
from types import SimpleNamespace
from urllib.error import URLError

import pytest

from scripts import (
    benchmark_comparison_stats,
    benchmark_distribution_fit_batch,
    benchmark_openvino_tuning_matrix,
    build_pdf_corpus_manifest,
    check_release_hygiene,
    compare_header_ocr_crop_results,
    compare_ocr_metadata_benchmarks,
    diagnose_header_ocr_metadata,
    fetch_rapidocr_models,
    inspect_ocr_benchmark_results,
    release_only_google_conversion_smoke,
    validate_qt_runtime,
    windows_ocr_runtime_diagnostics,
)


def _write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_build_pdf_corpus_manifest_deduplicates_and_groups_pdfs(tmp_path: Path) -> None:
    alpha_dir = tmp_path / "alpha"
    nested_dir = tmp_path / "nested"
    alpha_dir.mkdir()
    nested_dir.mkdir()
    first_pdf = alpha_dir / "first.pdf"
    duplicate_pdf = alpha_dir / "duplicate.pdf"
    nested_pdf = nested_dir / "second.pdf"
    ignored_txt = nested_dir / "notes.txt"
    first_pdf.write_bytes(b"same")
    duplicate_pdf.write_bytes(b"same")
    nested_pdf.write_bytes(b"different")
    ignored_txt.write_text("not a pdf", encoding="utf-8")

    manifest = build_pdf_corpus_manifest.build_manifest([str(alpha_dir), str(nested_pdf)])

    assert manifest["pdf_count"] == 3
    assert manifest["unique_sha256_count"] == 2
    assert manifest["duplicate_sha256_count"] == 1
    assert manifest["group_counts"] == {"alpha": 2, "nested": 1}
    assert [entry["index"] for entry in manifest["entries"]] == [0, 1, 2]
    assert {entry["relative_path"] for entry in manifest["entries"]} == {
        "duplicate.pdf",
        "first.pdf",
        ".",
    }


def test_build_pdf_corpus_manifest_main_writes_json(tmp_path: Path) -> None:
    pdf_path = tmp_path / "report.pdf"
    output_path = tmp_path / "out" / "manifest.json"
    pdf_path.write_bytes(b"%PDF fixture")

    result = build_pdf_corpus_manifest.main([str(pdf_path), "--output", str(output_path)])

    payload = json.loads(output_path.read_text(encoding="utf-8"))
    assert result == 0
    assert payload["pdf_count"] == 1
    assert payload["entries"][0]["path"] == str(pdf_path.resolve())


def test_compare_header_ocr_crop_results_reports_text_and_speed_diffs(tmp_path: Path) -> None:
    left_path = tmp_path / "left.json"
    right_path = tmp_path / "right.json"
    _write_json(
        left_path,
        {
            "rows": [
                {
                    "ok": True,
                    "image_path": "a.png",
                    "pdf_path": "a.pdf",
                    "ocr_s": 4.0,
                    "records": [{"text": "REF123"}, {"text": "DATE"}],
                },
                {"ok": True, "image_path": "left-only.png", "ocr_s": 1.0, "records": []},
                {"ok": False, "image_path": "ignored.png"},
            ]
        },
    )
    _write_json(
        right_path,
        {
            "rows": [
                {
                    "ok": True,
                    "image_path": "a.png",
                    "pdf_path": "a.pdf",
                    "ocr_s": 2.0,
                    "records": [{"text": "REF123"}, {"text": "TIME"}],
                },
                {"ok": True, "image_path": "right-only.png", "ocr_s": 3.0, "records": []},
            ]
        },
    )

    comparison = compare_header_ocr_crop_results.compare(str(left_path), str(right_path))

    assert comparison["common_count"] == 1
    assert comparison["left_only_count"] == 1
    assert comparison["right_only_count"] == 1
    assert comparison["speedup_ratio"] == 2.0
    assert comparison["text_diff_files"] == 1
    assert comparison["diff_examples"][0]["left_texts"] == ["REF123", "DATE"]


def test_compare_header_ocr_crop_results_main_writes_output(tmp_path: Path) -> None:
    left_path = tmp_path / "left.json"
    right_path = tmp_path / "right.json"
    output_path = tmp_path / "comparison.json"
    _write_json(left_path, {"rows": [{"ok": True, "image_path": "a.png", "records": []}]})
    _write_json(right_path, {"rows": [{"ok": True, "image_path": "a.png", "records": []}]})

    result = compare_header_ocr_crop_results.main(
        ["--left", str(left_path), "--right", str(right_path), "--output", str(output_path)]
    )

    assert result == 0
    assert json.loads(output_path.read_text(encoding="utf-8"))["common_count"] == 1


def test_inspect_ocr_benchmark_results_summarizes_modes(tmp_path: Path) -> None:
    payload = {
        "input": "manifest.json",
        "environment": {"engine": "openvino"},
        "summary": {"pdfs_selected": 2},
        "results": [
            {
                "mode": "complete",
                "ok": True,
                "wall_s": 1.25,
                "header_diagnostics": {
                    "header_ocr_runtime_s": 0.5,
                    "header_extraction_mode": "ocr",
                    "header_ocr_error": "",
                },
                "metadata": {
                    "reference": "REF123",
                    "report_date": "",
                    "warnings": ["weak_reference"],
                },
            },
            {
                "mode": "complete",
                "ok": False,
                "wall_s": 0.75,
                "header_diagnostics": {
                    "header_ocr_runtime_s": 0.25,
                    "header_extraction_mode": "filename",
                    "header_ocr_error": "header_ocr_disabled",
                },
                "metadata": {},
            },
            {"mode": "light", "ok": True, "wall_s": 0.5, "header_diagnostics": {}},
        ],
    }

    summary = inspect_ocr_benchmark_results.summarize(payload)

    complete = summary["by_mode"]["complete"]
    assert complete["count"] == 2
    assert complete["ok_count"] == 1
    assert complete["error_count"] == 1
    assert complete["avg_header_ocr_runtime_s"] == 0.375
    assert complete["header_ocr_errors"]["header_ocr_disabled"] == 1
    assert complete["field_null_counts"]["report_date"] == 2
    assert complete["warning_counts"] == {"weak_reference": 1}


def test_inspect_ocr_benchmark_results_main_writes_output(tmp_path: Path) -> None:
    input_path = tmp_path / "benchmark.json"
    output_path = tmp_path / "summary.json"
    _write_json(input_path, {"results": [{"mode": "light", "ok": True, "wall_s": 1.0}]})

    result = inspect_ocr_benchmark_results.main([str(input_path), "--output", str(output_path)])

    assert result == 0
    assert json.loads(output_path.read_text(encoding="utf-8"))["by_mode"]["light"]["count"] == 1


def test_compare_ocr_metadata_benchmarks_counts_field_differences(tmp_path: Path) -> None:
    left_path = tmp_path / "light.json"
    right_path = tmp_path / "complete.json"
    _write_json(
        left_path,
        {
            "results": [
                {
                    "ok": True,
                    "pdf_path": "a.pdf",
                    "metadata": {
                        "reference": "",
                        "report_date": "2026-01-01",
                        "field_sources": {"reference": "filename", "report_date": "text"},
                    },
                },
                {"ok": True, "pdf_path": "left-only.pdf", "metadata": {}},
            ]
        },
    )
    _write_json(
        right_path,
        {
            "results": [
                {
                    "ok": True,
                    "pdf_path": "a.pdf",
                    "metadata": {
                        "reference": "REF123",
                        "report_date": "",
                        "field_sources": {"reference": "ocr", "report_date": "text"},
                    },
                },
                {"ok": True, "pdf_path": "right-only.pdf", "metadata": {}},
            ]
        },
    )

    comparison = compare_ocr_metadata_benchmarks.compare(str(left_path), str(right_path))

    reference = comparison["field_summary"]["reference"]
    report_date = comparison["field_summary"]["report_date"]
    assert comparison["common_count"] == 1
    assert comparison["left_only"] == ["left-only.pdf"]
    assert comparison["right_only"] == ["right-only.pdf"]
    assert reference["different"] == 1
    assert reference["left_empty_right_filled"] == 1
    assert reference["source_changed"] == 1
    assert report_date["left_filled_right_empty"] == 1
    assert comparison["examples"]["reference"][0]["right"] == "REF123"


def test_compare_ocr_metadata_benchmarks_main_prints_json(tmp_path: Path, capsys) -> None:
    left_path = tmp_path / "left.json"
    right_path = tmp_path / "right.json"
    _write_json(left_path, {"results": [{"ok": True, "pdf_path": "a.pdf", "metadata": {}}]})
    _write_json(right_path, {"results": [{"ok": True, "pdf_path": "a.pdf", "metadata": {}}]})

    result = compare_ocr_metadata_benchmarks.main(
        ["--left", str(left_path), "--right", str(right_path)]
    )

    assert result == 0
    assert json.loads(capsys.readouterr().out)["common_count"] == 1


def test_openvino_tuning_matrix_summarizes_variant_payload(tmp_path: Path) -> None:
    payload_path = tmp_path / "variant.json"
    _write_json(
        payload_path,
        {
            "summary": {
                "error_count": 0,
                "pdfs_selected": 3,
                "completed_mode_pdf_runs": 3,
                "by_mode": {"complete": {"total_wall_s": 9.0, "avg_wall_s": 3.0}},
            },
            "environment": {"header_ocr_runtime_config": {"engine": "openvino"}},
            "results": [
                {"header_diagnostics": {"header_ocr_runtime_s": 1.0}},
                {"header_diagnostics": {"header_ocr_runtime_s": 2.0}},
            ],
        },
    )

    row = benchmark_openvino_tuning_matrix._variant_summary("openvino_t4_default", payload_path, 0)

    assert row["ok"] is True
    assert row["pdfs_selected"] == 3
    assert row["sum_header_ocr_runtime_s"] == 3.0
    assert row["avg_header_ocr_runtime_s"] == 1.5
    assert row["runtime_config"] == {"engine": "openvino"}


def test_openvino_tuning_matrix_main_uses_selected_variant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    def fake_run_variant(*, variant, manifest, limit, output_dir, progress_every):
        assert manifest == "manifest.json"
        assert limit == 7
        assert progress_every == 2
        assert output_dir == tmp_path
        return {
            "variant": variant["name"],
            "ok": True,
            "total_wall_s": 4.0,
            "sum_header_ocr_runtime_s": 3.0,
        }

    monkeypatch.setattr(benchmark_openvino_tuning_matrix, "run_variant", fake_run_variant)

    result = benchmark_openvino_tuning_matrix.main(
        [
            "--manifest",
            "manifest.json",
            "--limit",
            "7",
            "--progress-every",
            "2",
            "--output-dir",
            str(tmp_path),
            "--variant",
            "openvino_t4_default",
        ]
    )

    summary = json.loads((tmp_path / "matrix_summary.json").read_text(encoding="utf-8"))
    assert result == 0
    assert summary["variant_count"] == 1
    assert summary["ok_count"] == 1
    assert summary["fastest_wall_variant"] == "openvino_t4_default"
    assert json.loads(capsys.readouterr().out)["fastest_ocr_variant"] == "openvino_t4_default"


def test_release_hygiene_collects_only_existing_blocked_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blocked = tmp_path / "coverage.xml"
    missing = tmp_path / "missing.pdf"
    allowed = tmp_path / "README.md"
    blocked.write_text("<coverage />", encoding="utf-8")
    allowed.write_text("ok", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    violations = check_release_hygiene._collect_violations(
        [blocked.name, missing.name, allowed.name],
        label="tracked",
    )

    assert violations == ["tracked: coverage.xml (generated release report)"]


def test_release_hygiene_main_reports_violations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    (tmp_path / "coverage.xml").write_text("<coverage />", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        check_release_hygiene,
        "_git_lines",
        lambda *args: ["coverage.xml"] if args == ("ls-files",) else [],
    )

    result = check_release_hygiene.main()

    output = capsys.readouterr().out
    assert result == 1
    assert "Release hygiene check failed:" in output
    assert "tracked: coverage.xml" in output


def test_validate_qt_runtime_success_payload_includes_library_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class LibraryPath:
        PrefixPath = object()
        BinariesPath = object()
        LibrariesPath = object()
        PluginsPath = object()

    class QLibraryInfo:
        @staticmethod
        def path(enum_value):
            return {
                LibraryPath.PrefixPath: "/qt",
                LibraryPath.BinariesPath: "/qt/bin",
                LibraryPath.LibrariesPath: "/qt/lib",
                LibraryPath.PluginsPath: "/qt/plugins",
            }[enum_value]

    QLibraryInfo.LibraryPath = LibraryPath

    class QtCoreStub:
        QT_VERSION_STR = "6.6.1"
        PYQT_VERSION_STR = "6.6.1"

        @staticmethod
        def qVersion():
            return "6.6.1"

    QtCoreStub.QLibraryInfo = QLibraryInfo

    monkeypatch.setattr(validate_qt_runtime, "_import_pyqt_modules", lambda: (QtCoreStub, object()))
    monkeypatch.setattr(
        validate_qt_runtime,
        "_distribution_version",
        lambda name: {
            "PyQt6": "6.6.1",
            "PyQt6-Qt6": "6.6.1",
            "PyQt6-sip": "13.6.0",
        }.get(name),
    )

    payload = validate_qt_runtime.build_payload()

    assert payload["ok"] is True
    assert payload["pyqt"]["import_ok"] is True
    assert payload["pyqt"]["library_paths"]["PluginsPath"] == "/qt/plugins"


def test_validate_qt_runtime_main_writes_compact_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(validate_qt_runtime, "build_payload", lambda: {"ok": False, "pyqt": {}})
    output_path = tmp_path / "qt.json"

    result = validate_qt_runtime.main(["--compact", "--output", str(output_path)])

    assert result == 1
    assert output_path.read_text(encoding="utf-8") == '{"ok": false, "pyqt": {}}\n'


def test_benchmark_comparison_stats_main_writes_payload(tmp_path, monkeypatch, capsys):
    benchmark = benchmark_comparison_stats
    backend_env = benchmark._BACKEND_ENV
    monkeypatch.setenv(backend_env[0], 'native')
    monkeypatch.delenv(backend_env[1], raising=False)
    monkeypatch.setattr(benchmark, '_compiled_native_available', lambda: False)
    output_path = tmp_path / 'comparison.json'
    assert benchmark.main([
        '--groups', '2', '--samples', '3', '--ci-iterations', '2',
        '--marshal-repeats', '3', '--output-json', str(output_path),
    ]) == 0

    payload = json.loads(output_path.read_text(encoding='utf-8'))
    assert payload['config']['group_sample_counts'] == {'G00': 3, 'G01': 3}
    assert payload['native_parity'] == 'unavailable'
    ci, pairwise, marshaling = payload['results']
    assert ci['scenario'] == 'comparison_stats_ci_flow'
    assert pairwise['scenario'] == 'comparison_stats_pairwise_flow'
    assert ci['wall_time_s'] == ci['stage_timings_s']['python_ci_seconds']
    assert pairwise['wall_time_s'] == pairwise['stage_timings_s']['python_pairwise_seconds']
    assert 'native_ci_seconds' not in ci['stage_timings_s']
    assert 'native_pairwise_seconds' not in pairwise['stage_timings_s']
    stages = marshaling['stage_timings_s']
    assert stages['list_input_seconds_per_call'] == stages['list_input_seconds'] / 3
    assert stages['ndarray_input_seconds_per_call'] == stages['ndarray_input_seconds'] / 3
    assert 'compute_share' not in stages
    assert 'comparison_stats_ci_python_seconds=' in capsys.readouterr().out
    assert os.environ.get(backend_env[0]) == 'native'
    assert backend_env[1] not in os.environ


@pytest.mark.parametrize('wrapped', [False, True])
def test_benchmark_comparison_stats_accepts_compiled_bridge_layouts(monkeypatch, wrapped):
    benchmark = benchmark_comparison_stats
    package = benchmark._NATIVE_MODULE
    nested = f'{package}.{package}'
    monkeypatch.setitem(sys.modules, package, SimpleNamespace() if wrapped else math)
    if wrapped:
        monkeypatch.setitem(sys.modules, nested, math)
    else:
        monkeypatch.delitem(sys.modules, nested, raising=False)
    # Model extension loader metadata and use real C builtins for endpoint identity.
    # The interpreter itself may compile math into the executable.
    monkeypatch.setattr(math, '__spec__', ModuleSpec('math', ExtensionFileLoader('math', 'math.so')))
    for symbol, function in zip(benchmark._NATIVE_ENTRY_POINTS, (math.sin, math.cos, math.tan), strict=True):
        monkeypatch.setattr(math, symbol, function, raising=False)
        monkeypatch.setattr(benchmark.native_bridge, f'_native_{symbol}', function)
    assert benchmark._compiled_native_available()

    monkeypatch.setattr(benchmark.native_bridge, '_native_pairwise_stats', lambda *_: [])
    assert not benchmark._compiled_native_available()


def test_benchmark_comparison_stats_rejects_noncompiled_backend(tmp_path, monkeypatch, capsys):
    benchmark = benchmark_comparison_stats
    package = benchmark._NATIVE_MODULE
    # The wrapper and bridge both expose callable symbols, all backed by Python.
    python_functions = dict.fromkeys(benchmark._NATIVE_ENTRY_POINTS, lambda *_: [])
    monkeypatch.setitem(sys.modules, package, SimpleNamespace(**python_functions))
    monkeypatch.delitem(sys.modules, f'{package}.{package}', raising=False)
    for symbol, function in python_functions.items():
        monkeypatch.setattr(benchmark.native_bridge, f'_native_{symbol}', function)
    output_path = tmp_path / 'comparison.json'
    output_path.write_bytes(b'prior receipt')
    with pytest.raises(SystemExit) as error:
        benchmark.main(['--require-native', '--output-json', str(output_path)])
    assert error.value.code == 2
    assert 'compiled comparison-stats extension' in capsys.readouterr().err
    assert output_path.read_bytes() == b'prior receipt'


@pytest.mark.parametrize('defect', [None, 'changed_p_value', 'changed_timed_p_value', 'missing_ci_result'])
def test_benchmark_comparison_stats_checks_native_results(tmp_path, monkeypatch, capsys, defect):
    benchmark = benchmark_comparison_stats
    bridge = benchmark.native_bridge
    core = '_native_pairwise_stats'
    batch = '_native_bootstrap_percentile_ci_batch'
    monkeypatch.setattr(benchmark, '_compiled_native_available', lambda: True)
    monkeypatch.setattr(bridge, core, lambda *_: [{'p_value': 0.7 if defect == 'changed_p_value' else 0.2}])
    monkeypatch.setattr(bridge, batch, lambda *_: None if defect == 'missing_ci_result' else [(-0.2, 0.3)])
    monkeypatch.setenv(benchmark._BACKEND_ENV[0], 'auto')
    monkeypatch.delenv(benchmark._BACKEND_ENV[1], raising=False)
    backend_calls = []

    def compare_rows(metric, groups, *, config):
        core_choice, ci_choice = (os.environ[name] for name in benchmark._BACKEND_ENV)
        assert core_choice == ci_choice
        backend_calls.append((metric, core_choice))
        labels, values = list(groups), list(groups.values())
        row = {'group_a': labels[0], 'group_b': labels[1], 'test_used': 'Welch t-test', 'p_value': 0.2}
        if core_choice == 'native':
            row.update(getattr(bridge, core)(labels, values)[0])
            if defect == 'changed_timed_p_value' and len(backend_calls) == 4:
                row['p_value'] = 0.7
        if config.include_effect_size_ci:
            row['effect_size_ci'] = (-0.2, 0.3)
            if ci_choice == 'native':
                getattr(bridge, batch)('cohen_d', values)
        return [row]

    monkeypatch.setattr(benchmark, 'compute_metric_pairwise_stats', compare_rows)
    output_path = tmp_path / 'comparison.json'
    args = ['--require-native', '--groups', '2', '--samples', '3', '--marshal-repeats', '2',
            '--output-json', str(output_path)]
    if defect:
        output_path.write_bytes(b'prior receipt')
        with pytest.raises(SystemExit) as error:
            benchmark.main(args)
        assert error.value.code == 2
        assert output_path.read_bytes() == b'prior receipt'
        expected = 'returned no native result' if defect == 'missing_ci_result' else 'differs in p_value'
        assert expected in capsys.readouterr().err
        repetitions = 2 if defect == 'changed_timed_p_value' else 1
        assert backend_calls == [('METRIC_CI', 'python'), ('METRIC_CI', 'native')] * repetitions
    else:
        assert benchmark.main(args) == 0
        payload = json.loads(output_path.read_text(encoding='utf-8'))
        assert payload['native_parity'] == 'passed'
        assert 'native_ci_seconds' in payload['results'][0]['stage_timings_s']
        assert 'native_pairwise_seconds' in payload['results'][1]['stage_timings_s']
        assert backend_calls == [
            (metric, backend)
            for metric in ('METRIC_CI', 'METRIC_PAIRWISE')
            for backend in ('python', 'native', 'python', 'native')
        ]
    assert os.environ.get(benchmark._BACKEND_ENV[0]) == 'auto'
    assert benchmark._BACKEND_ENV[1] not in os.environ


def test_benchmark_distribution_fit_main_covers_optional_branches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    output_path = tmp_path / "distribution.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "benchmark_distribution_fit_batch.py",
            "--metrics",
            "1",
            "--groups",
            "2",
            "--samples",
            "3",
            "--marshal-repeats",
            "1",
            "--candidate-kernel-benchmark",
            "--batch-native-benchmark",
            "--output-json",
            str(output_path),
        ],
    )
    monkeypatch.setattr(
        benchmark_distribution_fit_batch,
        "_build_fixture",
        lambda metrics, groups, samples, seed: {"M": {"G": [1.0, 2.0]}},
    )
    monkeypatch.setattr(
        benchmark_distribution_fit_batch,
        "_run_marshaling_benchmark",
        lambda **_kwargs: {
            "list_input_seconds": 2.0,
            "ndarray_input_seconds": 1.0,
            "ndarray_vs_list_speedup_ratio": 2.0,
        },
    )
    monkeypatch.setattr(
        benchmark_distribution_fit_batch,
        "_run_legacy_per_group",
        lambda fixture: (4.0, {"baseline": True}),
    )
    monkeypatch.setattr(
        benchmark_distribution_fit_batch,
        "_run_batch",
        lambda fixture, **_kwargs: (2.0, {"candidate": True}),
    )
    monkeypatch.setattr(benchmark_distribution_fit_batch, "_validate_parity", lambda *a, **k: [])
    monkeypatch.setattr(
        benchmark_distribution_fit_batch,
        "native_candidate_metrics_backend_available",
        lambda: False,
    )

    benchmark_distribution_fit_batch.main()

    payload = json.loads(output_path.read_text(encoding="utf-8"))
    result = payload["results"][0]
    assert result["candidate_kernel"]["ranking_parity_mismatches"] == 0
    assert result["batch_native"]["ranking_parity_mismatches"] == 0
    assert "candidate_kernel_ranking_parity_mismatches=0" in capsys.readouterr().out


def test_diagnose_header_ocr_metadata_classifies_runtime_issues() -> None:
    assert diagnose_header_ocr_metadata._classify_runtime_issue(
        {"header_extraction_mode": "ocr"}, {},
    ) == "metadata_absent"
    assert diagnose_header_ocr_metadata._classify_runtime_issue(
        {"header_ocr_error": "header_ocr_models_missing:model.onnx"}, {},
    ) == "extraction_failed"
    assert diagnose_header_ocr_metadata._classify_runtime_issue(
        {"header_ocr_error": "header_ocr_disabled"}, {},
    ) == "ocr_disabled"
    assert diagnose_header_ocr_metadata._classify_runtime_issue(
        {}, {"reference": "filename_candidate"},
    ) == "ok"


def test_diagnose_header_ocr_metadata_loads_existing_database_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "reports.sqlite"
    import sqlite3

    connection = sqlite3.connect(db_file)
    try:
        connection.executescript(
            """
            CREATE TABLE source_files (
                id INTEGER PRIMARY KEY,
                absolute_path TEXT,
                sha256 TEXT,
                is_active INTEGER
            );
            CREATE TABLE parsed_reports (
                id INTEGER PRIMARY KEY,
                source_file_id INTEGER,
                parser_id TEXT,
                parser_version TEXT,
                template_family TEXT,
                template_variant TEXT,
                parse_status TEXT
            );
            CREATE TABLE report_metadata (
                report_id INTEGER,
                reference TEXT,
                report_date TEXT,
                sample_number TEXT,
                metadata_json TEXT
            );
            """
        )
        connection.execute(
            "INSERT INTO source_files VALUES (1, '/tmp/report.pdf', 'abc123', 1)"
        )
        connection.execute(
            "INSERT INTO parsed_reports VALUES (2, 1, 'cmm', '1.0', 'family', 'v1', 'ok')"
        )
        connection.execute(
            "INSERT INTO report_metadata VALUES (2, 'REF123', '2026-01-01', 'S1', ?)",
            (json.dumps({"field_sources": {"reference": "ocr"}}),),
        )
        connection.commit()
    finally:
        connection.close()

    real_connect = sqlite3.connect

    closed_connections = []

    class TrackingConnection(sqlite3.Connection):
        def close(self):
            closed_connections.append(self)
            super().close()

    def tracking_connect(*args, **kwargs):
        kwargs["factory"] = TrackingConnection
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(
        diagnose_header_ocr_metadata.sqlite3,
        "connect",
        tracking_connect,
    )
    rows = diagnose_header_ocr_metadata._source_rows_for_sha(db_file, "abc123")

    assert rows["status"] == "pass"
    assert rows["facts"] == {"matching_rows": 1}
    assert len(closed_connections) == 1
    assert diagnose_header_ocr_metadata._source_rows_for_sha(tmp_path / "missing.sqlite", "abc123")["reason"] == "database_missing"



def test_fetch_rapidocr_model_reuses_verified_existing_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output_dir = tmp_path / "models"
    output_dir.mkdir()
    model_path = output_dir / "model.onnx"
    model_path.write_bytes(b"model-bytes")
    expected_sha = fetch_rapidocr_models._sha256(model_path)

    result = fetch_rapidocr_models.fetch_model(
        "model.onnx",
        url="https://example.invalid/model.onnx",
        expected_sha256=expected_sha,
        output_dir=output_dir,
        force=False,
    )

    assert result == model_path
    assert "ok existing" in capsys.readouterr().out


def test_fetch_rapidocr_model_rejects_existing_hash_mismatch(tmp_path: Path) -> None:
    output_dir = tmp_path / "models"
    output_dir.mkdir()
    (output_dir / "model.onnx").write_bytes(b"wrong")

    with pytest.raises(SystemExit, match="exists but has SHA256"):
        fetch_rapidocr_models.fetch_model(
            "model.onnx",
            url="https://example.invalid/model.onnx",
            expected_sha256="0" * 64,
            output_dir=output_dir,
            force=False,
        )


@pytest.mark.parametrize(
    ("failure_stage", "failure"),
    [
        ("url", URLError("synthetic URL failure")),
        ("read", TimeoutError("synthetic read timeout")),
        ("write", OSError("synthetic write failure")),
        ("interrupt", KeyboardInterrupt("synthetic interruption")),
        ("digest", SystemExit("SHA256 mismatch")),
        ("replace", PermissionError("synthetic replace failure")),
        ("cleanup", TimeoutError("synthetic read timeout")),
    ],
    ids=["url", "read-timeout", "write", "interrupt", "hash-mismatch", "replace", "cleanup"],
)
def test_fetch_rapidocr_model_failed_download_preserves_existing_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_stage: str,
    failure: BaseException,
) -> None:
    model_path = tmp_path / "model.onnx"
    prior_bytes = b"previously verified model"
    model_path.write_bytes(prior_bytes)
    unrelated_stage = tmp_path / "model.onnx.tmp"
    unrelated_stage.write_bytes(b"unrelated file")
    downloaded = b"verified model update"
    expected = b"other bytes" if failure_stage == "digest" else downloaded

    class Response(io.BytesIO):
        def read(self, size: int = -1) -> bytes:
            if self.tell() and failure_stage in {"read", "interrupt", "cleanup"}:
                raise failure
            return super().read(4)

    def urlopen(url: str, *, timeout: int):
        assert url == "https://example.invalid/model.onnx"
        assert timeout == 120
        if failure_stage == "url":
            raise failure
        return Response(downloaded)

    monkeypatch.setattr(fetch_rapidocr_models, "urlopen", urlopen)

    if failure_stage == "write":
        real_open = Path.open

        def open_with_failed_write(path, mode="r", *args, **kwargs):
            handle = real_open(path, mode, *args, **kwargs)
            if path.suffix == ".tmp" and mode in {"wb", "xb"}:
                write = handle.write

                def failed_write(data):
                    write(data)
                    raise failure

                handle.write = failed_write
            return handle

        monkeypatch.setattr(Path, "open", open_with_failed_write)

    if failure_stage == "replace":
        def failed_replace(path, target):
            assert target == model_path
            assert path.read_bytes() == downloaded
            raise failure

        monkeypatch.setattr(Path, "replace", failed_replace)

    failed_cleanup = []
    real_unlink = Path.unlink
    if failure_stage == "cleanup":
        def failed_unlink(path, *, missing_ok=False):
            failed_cleanup.append(path)
            raise PermissionError("synthetic cleanup failure")

        monkeypatch.setattr(Path, "unlink", failed_unlink)

    with pytest.raises(type(failure), match=str(failure)) as caught:
        fetch_rapidocr_models.fetch_model(
            model_path.name,
            url="https://example.invalid/model.onnx",
            expected_sha256=hashlib.sha256(expected).hexdigest(),
            output_dir=tmp_path,
            force=True,
        )

    if failure_stage != "digest":
        assert caught.value is failure
    if failure_stage == "cleanup":
        (staged_path,) = failed_cleanup
        assert staged_path.parent == tmp_path
        assert staged_path.read_bytes() == downloaded[:4]
        real_unlink(staged_path)
    assert set(tmp_path.iterdir()) == {model_path, unrelated_stage}
    assert model_path.read_bytes() == prior_bytes
    assert unrelated_stage.read_bytes() == b"unrelated file"


def test_fetch_rapidocr_model_verifies_before_publishing_with_closed_handles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    model_path = tmp_path / "model.onnx"
    model_path.write_bytes(b"previously verified model")
    downloaded = b"verified model update"
    response = io.BytesIO(downloaded)
    real_open = Path.open
    real_replace = Path.replace
    staged_handles = []

    def track_stage_open(path, mode="r", *args, **kwargs):
        handle = real_open(path, mode, *args, **kwargs)
        if path.suffix == ".tmp":
            staged_handles.append(handle)
        return handle

    def check_before_publish(path, target):
        assert target == model_path
        assert path.parent == model_path.parent
        assert model_path.read_bytes() == b"previously verified model"
        assert response.closed
        assert staged_handles and all(handle.closed for handle in staged_handles)
        assert path.read_bytes() == downloaded
        return real_replace(path, target)

    monkeypatch.setattr(fetch_rapidocr_models, "urlopen", lambda *args, **kwargs: response)
    monkeypatch.setattr(Path, "open", track_stage_open)
    monkeypatch.setattr(Path, "replace", check_before_publish)

    result = fetch_rapidocr_models.fetch_model(
        model_path.name,
        url="https://example.invalid/model.onnx",
        expected_sha256=hashlib.sha256(downloaded).hexdigest(),
        output_dir=tmp_path,
        force=True,
    )

    assert result == model_path
    assert list(tmp_path.iterdir()) == [model_path]
    assert model_path.read_bytes() == downloaded
    assert capsys.readouterr().out.splitlines() == [f"fetch {model_path.name}", f"ok fetched {model_path}"]


def test_fetch_rapidocr_model_leaves_an_unowned_staging_file_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_path = tmp_path / "model.onnx"
    stage_id = "1" * 32
    other_stage = tmp_path / f".{model_path.name}.{stage_id}.tmp"
    other_stage.write_bytes(b"another attempt")

    def unexpected_url(*args, **kwargs):
        pytest.fail("an attempt without a staging file must not start a download")

    monkeypatch.setattr(fetch_rapidocr_models, "uuid4", lambda: SimpleNamespace(hex=stage_id), raising=False)
    monkeypatch.setattr(fetch_rapidocr_models, "urlopen", unexpected_url)

    with pytest.raises(FileExistsError):
        fetch_rapidocr_models.fetch_model(
            model_path.name,
            url="https://example.invalid/model.onnx",
            expected_sha256="0" * 64,
            output_dir=tmp_path,
            force=False,
        )

    assert list(tmp_path.iterdir()) == [other_stage]
    assert other_stage.read_bytes() == b"another attempt"


def test_google_conversion_smoke_local_preconditions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(release_only_google_conversion_smoke.SMOKE_OPT_IN_ENV, raising=False)
    with pytest.raises(release_only_google_conversion_smoke.SmokeConfigError):
        release_only_google_conversion_smoke._require_opt_in()

    monkeypatch.setenv(release_only_google_conversion_smoke.SMOKE_OPT_IN_ENV, "1")
    release_only_google_conversion_smoke._require_opt_in()

    credentials = tmp_path / "credentials.json"
    token = tmp_path / "token.json"
    credentials.write_text("{}", encoding="utf-8")
    token.write_text("{}", encoding="utf-8")
    monkeypatch.setenv(
        release_only_google_conversion_smoke.SMOKE_CREDENTIALS_PATH_ENV,
        str(credentials),
    )
    monkeypatch.setenv(release_only_google_conversion_smoke.SMOKE_TOKEN_PATH_ENV, str(token))

    assert release_only_google_conversion_smoke._resolve_secret_file(
        release_only_google_conversion_smoke.SMOKE_CREDENTIALS_PATH_ENV,
        default_path="credentials.json",
        expected_name="credentials.json",
    ) == credentials.resolve()
    assert (
        release_only_google_conversion_smoke._extract_sheet_id(
            "https://docs.google.com/spreadsheets/d/sheet_123-ABC/edit"
        )
        == "sheet_123-ABC"
    )
    assert release_only_google_conversion_smoke._extract_sheet_id("https://example.com") is None


def test_google_conversion_smoke_creates_minimal_workbook(tmp_path: Path) -> None:
    workbook_path = tmp_path / "smoke.xlsx"

    sheet_names = release_only_google_conversion_smoke._create_minimal_workbook(workbook_path)

    assert sheet_names == ["MEASUREMENTS", "REF_A"]
    assert workbook_path.stat().st_size > 0


def test_google_conversion_smoke_validates_expected_sheet_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    credentials = tmp_path / "credentials.json"
    token = tmp_path / "token.json"
    credentials.write_text("{}", encoding="utf-8")
    token.write_text("{}", encoding="utf-8")
    monkeypatch.setenv(release_only_google_conversion_smoke.SMOKE_OPT_IN_ENV, "1")
    monkeypatch.setenv(
        release_only_google_conversion_smoke.SMOKE_CREDENTIALS_PATH_ENV,
        str(credentials),
    )
    monkeypatch.setenv(release_only_google_conversion_smoke.SMOKE_TOKEN_PATH_ENV, str(token))
    monkeypatch.setattr(
        release_only_google_conversion_smoke,
        "validate_example_credentials_template_hygiene",
        lambda: None,
    )
    captured = {}

    def fake_upload(workbook_path, **kwargs):
        captured["workbook_path"] = workbook_path
        captured.update(kwargs)
        return SimpleNamespace(
            file_id="sheet_123-ABC",
            web_url="https://docs.google.com/spreadsheets/d/sheet_123-ABC/edit",
            warnings=(),
        )

    monkeypatch.setattr(
        release_only_google_conversion_smoke,
        "upload_and_convert_workbook",
        fake_upload,
    )

    release_only_google_conversion_smoke.run_google_conversion_smoke_check()

    assert captured["expected_sheet_names"] == ["MEASUREMENTS", "REF_A"]
    assert not Path(captured["workbook_path"]).exists()


def test_windows_ocr_runtime_diagnostics_main_rejects_raw_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output_path = tmp_path / "diagnostics.json"
    monkeypatch.setattr(windows_ocr_runtime_diagnostics, "build_payload", lambda *args: {"private_path": "SYNTHETIC_PRIVATE", "smoke_tests": []})
    assert windows_ocr_runtime_diagnostics.main(["--output", str(output_path)]) != 0
    payload = json.loads(output_path.read_text(encoding="utf-8"))
    assert payload["checks"][0]["reason"] == "protocol_error"
    assert "SYNTHETIC_PRIVATE" not in output_path.read_text()
