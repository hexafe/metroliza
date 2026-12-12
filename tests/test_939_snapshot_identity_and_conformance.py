"""Regression coverage for Issue #939 snapshot reuse and typed filters."""

from dataclasses import replace
import os

from openpyxl import Workbook
import pandas as pd
import pytest

from metroliza.industrial import industrial_analytics_workflow as workflow
from metroliza.shared.typed_filter import FilterPreview, load_typed_filter
from metroliza.tabular.tabular_analytics_service import (
    cleanup_tabular_load_result,
    load_tabular_analytics_file,
    load_tabular_analytics_files,
    materialize_tabular_dataframe,
)
from metroliza.tabular.tabular_typed_filter import _compile_tabular_typed_filter, _field_bindings
from tests.typed_filter_conformance import GROUPED_CASE, OPERATOR_CASES, ROWS, condition, document


@pytest.mark.parametrize("multiple", [False, True], ids=["single", "multiple"])
def test_export_reuses_unchanged_snapshot_and_rejects_same_size_same_mtime(tmp_path, monkeypatch, multiple):
    source = tmp_path / "first.csv"
    source.write_bytes(b"Part,Length\nA,10\nB,20\n")
    paths = [source]
    if multiple:
        second = tmp_path / "second.csv"
        second.write_bytes(b"Part,Length\nC,30\nD,40\n")
        paths.append(second)
    loaded = load_tabular_analytics_files(paths)
    output = tmp_path / "report.html"
    materialized = []
    original_materialize = workflow.materialize_tabular_dataframe

    def observe_snapshot(candidate, **kwargs):
        materialized.append(candidate)
        return original_materialize(candidate, **kwargs)

    monkeypatch.setattr(workflow, "materialize_tabular_dataframe", observe_snapshot)
    monkeypatch.setattr(workflow, "load_tabular_analytics_file", lambda *a, **k: pytest.fail("snapshot reloaded"))
    request = dict(input_file=str(source), output_dashboard_file=str(output), tabular_load_result=loaded)
    try:
        workflow.run_tabular_file_analytics(**request)
        assert len(materialized) == 1 and materialized[0] is loaded
        prior_output = output.read_bytes()

        changed = paths[-1]
        before = changed.stat()
        replacement = tmp_path / "replacement.csv"
        replacement.write_bytes(b"Part,Length\nE,50\nF,60\n")
        os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
        replacement.replace(changed)
        after = changed.stat()
        assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)

        with pytest.raises(ValueError, match="The source file changed since it was loaded"):
            workflow.run_tabular_file_analytics(**request)
        assert len(materialized) == 1
        assert output.read_bytes() == prior_output
    finally:
        cleanup_tabular_load_result(loaded)


@pytest.fixture(scope="module")
def tabular_loads(tmp_path_factory):
    path = tmp_path_factory.mktemp("tabular-conformance") / "canonical.xlsx"
    book = Workbook()
    book.active.append(("n", "d", "label"))
    for _, *cells in ROWS:
        book.active.append(cells)
    book.save(path)
    book.close()
    loaded = load_tabular_analytics_file(path, timestamp_column="d", column_types={("n", 1): "number"})
    # This checkout loads files into SQLite even for small inputs. The in-memory
    # entry point consumes an already populated TabularAnalyticsLoadResult.
    memory = replace(loaded, sqlite_store=None, storage_mode="dataframe", dataframe=pd.DataFrame(
        ROWS, columns=("source_row_number", "n", "d", "label"), dtype=object,
    ))
    try:
        yield {"dataframe": memory, "sqlite": loaded}
    finally:
        cleanup_tabular_load_result(loaded)


@pytest.mark.parametrize("backend", ["dataframe", "sqlite"])
@pytest.mark.parametrize(
    ("rule", "expected"), [
        pytest.param(document(condition(field, kind, op, *values)), expected, id=f"{field}-{op}")
        for field, kind, op, values, expected in OPERATOR_CASES
    ] + [pytest.param(*GROUPED_CASE, id="nested-mixed-types")],
)
def test_tabular_typed_filter_matches_canonical_fixture(tabular_loads, backend, rule, expected):
    loaded = tabular_loads[backend]
    bindings = {item.field_id: (item, column) for item, column in _field_bindings(loaded)}
    remap = {column: item.field_id for item, column in bindings.values()}
    expression = load_typed_filter(rule, (item for item, _ in bindings.values()), remap=remap)
    scope = _compile_tabular_typed_filter(loaded, bindings, expression, text="")
    assert scope.preview() == FilterPreview(len(expected), tuple(expected))
    result = materialize_tabular_dataframe(loaded, typed_scope=scope, required_columns=("source_row_number",))
    assert tuple(result.dataframe["source_row_number"]) == tuple(expected)
