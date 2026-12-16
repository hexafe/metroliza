"""Bind canonical typed filters to one loaded CSV or Excel source snapshot."""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
import json
from pathlib import Path

from metroliza.reports.db import (
    QueryScope, count_query_scope_rows, read_query_scope_result, sqlite_readonly_connection_scope,
)
from metroliza.shared.grouping_filter_core import DataFrameFilterSpec, FilterExpressionGroup
from metroliza.shared.typed_filter import (
    CompiledSqliteFilter, FilterField, FilterPreview, PandasFilterAdapter, PreparedFilter,
    compile_typed_filter_sqlite, install_typed_filter_sqlite, parse_typed_filter,
)
from metroliza.tabular.tabular_analytics_service import (
    TabularAnalyticsLoadResult, _require_tabular_source_revision, _tabular_source_revision,
)

_ROW_ID = "source_row_number"
_PREVIEW_LIMIT = 20
STALE_TYPED_FILTER = "The typed filter needs a new preview for these rows. Open Filters or clear the filter."
TYPED_FILTER_COMBINATION = (
    "Clear the existing row filters and manual groups, including auto-created file groups, "
    "before using a typed expression."
)


def _industrial_view(loaded):
    store = loaded.sqlite_store
    return (store is not None and not store.owns_file and not store.indexable
            and loaded.csv_config.get("source") == "industrial_cache"
            and store.table_name.startswith("industrial_tabular_rows_"))


def supports_tabular_typed_filter(loaded: TabularAnalyticsLoadResult | None) -> bool:
    if not isinstance(loaded, TabularAnalyticsLoadResult):
        return False
    if _industrial_view(loaded):
        return bool(loaded.source_column_identities)
    if not loaded.source_snapshots:
        return False
    columns = loaded.source_column_identities.values()
    if not columns or not all(snapshot.file_identity is not None for snapshot in loaded.source_snapshots):
        return False
    store = loaded.sqlite_store
    if store is not None:
        return store.owns_file and store.typed_source_values_column is not None
    return loaded.dataframe is not None and _ROW_ID in loaded.dataframe.columns


def tabular_file_group_rule_columns(loaded: TabularAnalyticsLoadResult) -> tuple[str, ...]:
    """Return loaded source columns, including the file label for multi-file imports."""
    store = loaded.sqlite_store
    columns = store.columns if store is not None else loaded.dataframe.columns
    source_columns = store.source_columns if store is not None else tuple(loaded.source_column_identities.values())
    if len(loaded.source_snapshots) > 1 and "source_file" in columns:
        return (*source_columns, "source_file")
    return source_columns


def _field_bindings(loaded):
    if not supports_tabular_typed_filter(loaded):
        raise ValueError("Load CSV, Excel or industrial cache rows before using a typed expression.")
    store = loaded.sqlite_store
    metrics = store.metric_columns if store is not None else tuple(c.field_name for c in loaded.metric_candidates)
    if _industrial_view(loaded):
        metrics = tuple(candidate.field_name for candidate in loaded.metric_candidates)
    dates = store.date_filter_columns if store is not None else (loaded.timestamp_column,)
    identities = loaded.source_column_identities
    field_ids = {(raw, occurrence): _field_id(raw, occurrence) for raw, occurrence in identities}
    labels = _field_labels(field_ids)
    for identity, column in identities.items():
        raw, occurrence = identity
        kind = loaded.column_types.get((raw, occurrence))
        if kind is None:
            if column in metrics:
                kind = "number"
            elif column in dates:
                kind = "date"
            else:
                kind = "text"
        yield FilterField(field_ids[identity], kind, labels[identity], "csv_summary"), column


def _field_id(raw: str, occurrence: int) -> str:
    digest = sha256(raw.encode("utf-8")).hexdigest()[:20]
    return f"csv_{digest}_{occurrence}"


def _field_labels(field_ids: dict[tuple[str, int], str]) -> dict[tuple[str, int], str]:
    raw_names = Counter(raw.strip().casefold() for raw, _ in field_ids)
    candidates: dict[tuple[str, int], str] = {}
    for raw, occurrence in field_ids:
        stem = raw.strip() or "Unnamed column"
        if raw_names[raw.strip().casefold()] > 1 or not raw.strip():
            stem = f"{stem} (occurrence {occurrence})"
        candidates[(raw, occurrence)] = stem

    counts = Counter(label.casefold() for label in candidates.values())
    reserved_ids = {field_id.casefold() for field_id in field_ids.values()}
    labels = {
        identity: label for identity, label in candidates.items()
        if counts[label.casefold()] == 1 and label.casefold() not in reserved_ids
    }
    # Reserve literal and synthesized headings before allocating any replacements.
    used = reserved_ids | counts.keys()
    for raw, occurrence in sorted(candidates.keys() - labels.keys()):
        heading = json.dumps(raw, ensure_ascii=False)
        stem = f"Heading {heading} (occurrence {occurrence})"
        label = stem
        discriminator = 2
        while label.casefold() in used:
            label = f"{stem} [{discriminator}]"
            discriminator += 1
        labels[(raw, occurrence)] = label
        used.add(label.casefold())
    return labels


def tabular_typed_filter_fields(loaded: TabularAnalyticsLoadResult) -> tuple[FilterField, ...]:
    return tuple(item for item, _ in _field_bindings(loaded))


def _referenced_fields(expression):
    if isinstance(expression, FilterExpressionGroup):
        for child in expression.children:
            yield from _referenced_fields(child)
    else:
        yield expression.column


@dataclass(frozen=True, eq=False)
class TabularTypedFilterScope:
    """Internal compiled rule and its owner. A reload requires explicit re-preview."""

    text: str = field(repr=False)
    expression: DataFrameFilterSpec = field(repr=False)
    _loaded: TabularAnalyticsLoadResult = field(repr=False)
    _store_revision: tuple[int, int, int, int, int] | None = field(default=None, repr=False)
    _compiled: CompiledSqliteFilter | None = field(default=None, repr=False)
    _prepared_memory: PreparedFilter | None = field(default=None, repr=False)
    _wal_revision: tuple[int, ...] | None = field(default=None, repr=False)

    def matches_loaded(self, loaded: TabularAnalyticsLoadResult | None) -> bool:
        return loaded is self._loaded

    def require_loaded(self, loaded: TabularAnalyticsLoadResult | None) -> None:
        if not self.matches_loaded(loaded):
            raise ValueError(STALE_TYPED_FILTER)

    def _require_source_revision(self):
        for snapshot in self._loaded.source_snapshots:
            snapshot.require_current()
        if self._store_revision is not None:
            _require_tabular_source_revision(Path(self._loaded.sqlite_store.path), self._store_revision)
            if self._wal_revision != _industrial_wal_revision(self._loaded):
                raise ValueError(STALE_TYPED_FILTER)

    def filter_memory_frame(self):
        self._require_source_revision()
        frame = self._loaded.dataframe
        ids = tuple(self._prepared_memory.iter_row_ids())
        self._require_source_revision()
        return frame.set_index(_ROW_ID, drop=False).loc[list(ids)].reset_index(drop=True)

    @contextmanager
    def read_connection(self, loaded, *, cancel_check=None):
        self.require_loaded(loaded)
        self._require_source_revision()
        with sqlite_readonly_connection_scope(loaded.sqlite_store.path) as connection:
            if cancel_check is not None:
                connection.set_progress_handler(lambda: int(cancel_check()), 1000)
            connection.execute("BEGIN")
            install_typed_filter_sqlite(connection)
            yield connection
        self._require_source_revision()

    def query(self, columns: tuple[str, ...] | list[str] | None, *, limit: int | None = None) -> QueryScope:
        return self._loaded.sqlite_store.query_scope(columns=columns, limit=limit, _typed_filter=self._compiled)

    def preview(self, *, cancel_check=None) -> FilterPreview:
        if self._prepared_memory is not None:
            self._require_source_revision()
            preview = self._prepared_memory.preview(_PREVIEW_LIMIT)
            self._require_source_revision()
            return preview
        loaded = self._loaded
        path = loaded.sqlite_store.path
        with self.read_connection(loaded, cancel_check=cancel_check) as connection:
            count = count_query_scope_rows(path, self.query((_ROW_ID,)), connection=connection)
            sample = read_query_scope_result(
                path, self.query((_ROW_ID,), limit=_PREVIEW_LIMIT), connection=connection,
            ).rows if count else ()
        return FilterPreview(count, tuple(row[0] for row in sample))


def prepare_tabular_typed_filter(loaded: TabularAnalyticsLoadResult, text: str) -> TabularTypedFilterScope:
    bindings = {item.field_id: (item, column) for item, column in _field_bindings(loaded)}
    expression = parse_typed_filter(text, (item for item, _ in bindings.values()))
    if expression is None:
        raise ValueError("Enter a typed filter expression.")
    return _compile_tabular_typed_filter(loaded, bindings, expression, text=text.strip())


def _industrial_wal_revision(loaded):
    if _industrial_view(loaded):
        try:
            revision = _tabular_source_revision(Path(str(loaded.sqlite_store.path) + "-wal"))
            return revision if revision[3] else None
        except FileNotFoundError:
            pass
    return None


def _compile_tabular_typed_filter(loaded, bindings, expression, *, text) -> TabularTypedFilterScope:
    store = loaded.sqlite_store
    columns = {field_id: bindings[field_id][1] for field_id in dict.fromkeys(_referenced_fields(expression))}
    if store is None:
        frame = loaded.dataframe.loc[:, [_ROW_ID, *columns.values()]]
        frame.columns = [_ROW_ID, *columns]
        prepared = PandasFilterAdapter(frame, _ROW_ID).prepare(expression)
        return TabularTypedFilterScope(text, expression, loaded, _prepared_memory=prepared)
    numeric_shadows = {}
    for field_id, column in columns.items():
        kind = bindings[field_id][0].kind
        if kind == "number" and column in store.numeric_filter_columns:
            numeric_shadows[field_id] = store.numeric_filter_columns[column]
    compiled = compile_typed_filter_sqlite(
        expression, columns, table_alias=store.table_name,
        numeric_shadows=numeric_shadows, source_values_column=store.typed_source_values_column,
    )
    revision = _tabular_source_revision(Path(store.path))
    return TabularTypedFilterScope(text, expression, loaded, revision,
                                   _wal_revision=_industrial_wal_revision(loaded), _compiled=compiled)
