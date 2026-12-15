"""CSV/Excel analytics source helpers for the shared production analytics workflow."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
import json
import math
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import time
import uuid
from typing import TYPE_CHECKING, Any

from metroliza.exporting.export_grouping_utils import get_default_group_label
from metroliza.analytics.row_table import RowTable, coerce_to_row_table
from metroliza.reports.db import (
    SQLITE_CASEFOLD_FUNCTION,
    QueryResult,
    QueryScope,
    RowBatch,
    iter_query_scope_batches,
    quote_identifier as _quote_identifier,
    read_query_scope_result,
    count_query_scope_rows,
    sqlite_connection_scope,
)
from metroliza.shared.excel_sheet_utils import unique_sheet_name
from metroliza.shared.datetime_parsing import parse_datetime_literal
from metroliza.shared.finite_numeric import (
    finite_numeric_source, parse_numeric_literal,
    sqlite_numeric_filter, sqlite_numeric_membership, sqlite_prefer_integer_source,
)

from metroliza.industrial.industrial_analytics_state import (
    ProductionChartSelection,
    ProductionMetricSelection,
)
from metroliza.shared.lazy_modules import LazyPandas as _LazyPandas
from metroliza.tabular.column_types import ColumnIdentity, ColumnType, normalize_column_types
from metroliza.tabular.csv_source_numbers import (
    CsvSourceNumbers,
    is_csv_identifier_header,
    iter_csv_source_rows,
    sample_csv_sources,
    validate_csv_width,
)

try:
    from metroliza.shared.grouping_filter_core import (
        parse_filter_expression as _parse_grouping_filter_expression,
    )
except ImportError:  # pragma: no cover - compatibility for older forks without the shared core.
    _parse_grouping_filter_expression = None

if TYPE_CHECKING:
    from metroliza.shared.typed_filter import CompiledSqliteFilter
    from metroliza.tabular.tabular_typed_filter import TabularTypedFilterScope

    from metroliza.industrial.industrial_analytics_service import (
        ProductionAggregationResult,
        ProductionGroupstatsResult,
    )


_SAFE_COLUMN_RE = re.compile(r"[^A-Za-z0-9_]+")
_IDENTIFIER_INTEGER_RE = re.compile(r"[+-]?\d+")
_TIMESTAMP_HINTS = (
    "timestamp",
    "time_stamp",
    "datetime",
    "date",
    "created",
    "created_at",
    "process_datetime",
    "process_timestamp",
    "event_at",
)
_REFERENCE_HINTS = ("reference", "ref", "part", "part_number", "id", "serial")
TABULAR_GROUP_COLUMN = "GROUP"
TABULAR_DEFAULT_GROUP = "POPULATION"
TABULAR_EXCEL_SUFFIXES = frozenset({".xlsx", ".xls"})
TABULAR_INPUT_SUFFIXES = TABULAR_EXCEL_SUFFIXES | {".csv"}
_INTERNAL_COLUMNS = frozenset(
    {
        "source_row_number",
        "source_file",
        "source_sheet",
        "process_datetime",
        "reference",
        TABULAR_GROUP_COLUMN,
    }
)
TABULAR_SQLITE_SIZE_THRESHOLD_BYTES = 150 * 1024 * 1024
TABULAR_SQLITE_ROW_THRESHOLD = 150_000
TABULAR_SQLITE_CHUNK_ROWS = 50_000
TABULAR_SQLITE_PREVIEW_ROWS = 5_000
_TABULAR_SQLITE_TABLE = "tabular_rows"
_TYPED_SOURCE_VALUES = "__typed_source_values"
_TABULAR_NUMERIC_OPERATORS = frozenset({"=", "!=", ">", ">=", "<", "<="})
_TABULAR_NUMERIC_ALIASES = {"=": "eq", "!=": "ne", ">": "gt", ">=": "gte", "<": "lt", "<=": "lte"}
_TABULAR_DATE_OPERATORS = _TABULAR_NUMERIC_OPERATORS
_SQLITE_TEXT_FILTER_OPERATORS = frozenset(
    {
        "contains",
        "not_contains",
        "equals",
        "eq",
        "not_equals",
        "ne",
        "starts_with",
        "ends_with",
        "is_blank",
        "is_not_blank",
    }
)
_SQLITE_NUMBER_OPERATOR_SQL = {
    "equals": "=",
    "eq": "=",
    "not_equals": "!=",
    "ne": "!=",
    "greater_than": ">",
    "gt": ">",
    "greater_or_equal": ">=",
    "gte": ">=",
    "less_than": "<",
    "lt": "<",
    "less_or_equal": "<=",
    "lte": "<=",
}
_SQLITE_DATE_OPERATOR_SQL = {
    "on": "=",
    "equals": "=",
    "eq": "=",
    "not_on": "!=",
    "not_equals": "!=",
    "ne": "!=",
    "before": "<",
    "lt": "<",
    "on_or_before": "<=",
    "lte": "<=",
    "after": ">",
    "gt": ">",
    "on_or_after": ">=",
    "gte": ">=",
}
_COMPILED_SQLITE_FILTER_SQL_ATTRS = ("clause", "where_sql", "sqlite_where_sql", "sql")
_COMPILED_SQLITE_FILTER_COLUMN_ATTRS = ("columns", "referenced_columns", "source_columns")
TabularProgressCallback = Callable[[dict[str, Any]], None]
TabularCancelCheck = Callable[[], bool]
_HeaderIdentity = tuple[str, int]


pd = _LazyPandas()


class TabularLoadCancelled(Exception):
    """Raised when a cancellable CSV/Excel analytics load is stopped by the caller."""


@dataclass(frozen=True)
class ProductionAnalyticsDiagnostic:
    """Structured diagnostic message for tabular production analytics calls."""

    severity: str
    code: str
    message: str
    context: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ProductionMetricCandidate:
    """Numeric-looking tabular field available for analysis."""

    field_name: str
    display_label: str
    source_kind: str
    non_null_count: int
    numeric_count: int
    numeric_ratio: float
    sample_values: tuple[str, ...] = ()
    source_profile_ids: tuple[int, ...] = ()
    warning_flags: tuple[str, ...] = ()

    def to_selection(self) -> ProductionMetricSelection:
        return ProductionMetricSelection(
            field_name=self.field_name,
            display_label=self.display_label,
            source_kind=self.source_kind,  # type: ignore[arg-type]
        )


@dataclass(frozen=True)
class TabularSourceSnapshot:
    """Source-file fingerprint captured when a tabular analytics input is loaded."""

    path: str
    name: str
    size: int
    mtime_ns: int
    row_count: int
    csv_config: dict[str, Any] = field(default_factory=dict)
    file_identity: tuple[int, int, int] | None = None
    sheet_name: str | None = None
    display_name: str = ""

    def require_current(self) -> None:
        if self.file_identity is None:
            raise ValueError("The snapshot has no source identity.")
        _require_tabular_source_revision(
            Path(self.path), (*self.file_identity, self.size, self.mtime_ns),
            message="The source file changed since it was loaded. Reload it.",
        )


@dataclass(frozen=True)
class TabularSqliteFilterExpression:
    """Safe SQLite predicate fragment for shared inline grouping filters.

    Expected integration points:
    - pass this object as ``grouping_filter`` after compiling shared filter specs;
    - pass a shared ``ParsedFilterExpression`` or spec iterable as ``grouping_filter``;
    - pass raw ``grouping_filter_expression`` plus aliases and let this module parse it.
    """

    clause: str = ""
    params: tuple[Any, ...] = ()
    columns: tuple[str, ...] = ()


@dataclass(frozen=True)
class TabularSqliteStore:
    """File-backed row store for multi-file or large CSV Summary inputs."""

    path: str
    table_name: str
    columns: tuple[str, ...]
    source_columns: tuple[str, ...]
    row_count: int
    date_filter_columns: dict[str, str] = field(default_factory=dict)
    numeric_filter_columns: dict[str, str] = field(default_factory=dict)
    metric_columns: tuple[str, ...] = ()
    owns_file: bool = True
    indexable: bool = True
    cleanup_sql: tuple[str, ...] = ()
    value_facet_table: str | None = None
    value_facet_scope_key: str | None = None
    typed_source_values_column: str | None = None
    _grouping_index_columns: set[str] = field(default_factory=set, init=False, repr=False, compare=False)

    def cleanup(self) -> None:
        if self.cleanup_sql:
            try:
                with sqlite_connection_scope(self.path) as connection:
                    for statement in self.cleanup_sql:
                        connection.execute(statement)
            except OSError:
                pass
        if not self.owns_file:
            return
        for candidate in (Path(self.path), Path(f"{self.path}-wal"), Path(f"{self.path}-shm")):
            try:
                candidate.unlink(missing_ok=True)
            except OSError:
                pass

    def read_dataframe(
        self,
        *,
        filter_columns: tuple[str, ...] | list[str] | None = None,
        selected_filter_keys: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | None = None,
        base_column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filter_match_mode: str = "and",
        columns: tuple[str, ...] | list[str] | None = None,
        limit: int | None = None,
        grouping_filter: Any = None,
        grouping_filter_expression: str | None = None,
        grouping_filter_aliases: Mapping[str, str] | None = None,
        progress_callback: TabularProgressCallback | None = None,
        cancel_check: TabularCancelCheck | None = None,
    ) -> pd.DataFrame:
        scope = self.query_scope(
            filter_columns=filter_columns, selected_filter_keys=selected_filter_keys,
            base_column_filters=base_column_filters,
            column_filters=column_filters,
            column_filter_match_mode=column_filter_match_mode,
            columns=columns, limit=limit,
            grouping_filter=grouping_filter,
            grouping_filter_expression=grouping_filter_expression,
            grouping_filter_aliases=grouping_filter_aliases,
        )
        dataframe = pd.DataFrame(_read_analysis_rows(self, scope, progress_callback, cancel_check), columns=scope.columns)
        return _restore_sqlite_dataframe(dataframe, metric_columns=self.metric_columns)

    def query_scope(
        self,
        *,
        filter_columns: tuple[str, ...] | list[str] | None = None,
        selected_filter_keys: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | None = None,
        base_column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filter_match_mode: str = "and",
        columns: tuple[str, ...] | list[str] | None = None,
        limit: int | None = None,
        grouping_filter: Any = None,
        grouping_filter_expression: str | None = None,
        grouping_filter_aliases: Mapping[str, str] | None = None,
        _typed_filter: CompiledSqliteFilter | None = None,
    ) -> QueryScope:
        """Return a reusable SQLite query scope for selected tabular rows."""

        select_columns = _normalized_tabular_required_columns(self.columns, columns)
        if _typed_filter is None:
            where_sql, params = self._where_clause(
                filter_columns=filter_columns,
                selected_filter_keys=selected_filter_keys,
                base_column_filters=base_column_filters,
                column_filters=column_filters,
                column_filter_match_mode=column_filter_match_mode,
                grouping_filter=grouping_filter,
                grouping_filter_expression=grouping_filter_expression,
                grouping_filter_aliases=grouping_filter_aliases,
            )
        else:
            if any((filter_columns, selected_filter_keys, base_column_filters, column_filters,
                    grouping_filter is not None, grouping_filter_expression)):
                raise ValueError("A typed filter scope cannot include legacy filters.")
            typed_source_columns = (self.typed_source_values_column,) if self.typed_source_values_column else ()
            validated = _validate_compiled_sqlite_filter(
                TabularSqliteFilterExpression(clause=_typed_filter.sql, params=_typed_filter.parameters),
                columns=(*self.columns, self.table_name, *typed_source_columns), aliases={},
                date_filter_columns=self.date_filter_columns, numeric_filter_columns=self.numeric_filter_columns,
            )
            where_sql, params = f" WHERE {validated.clause}", validated.params
        query = (
            f"SELECT {', '.join(self._select_column_expression(column) for column in select_columns)} "
            f"FROM {_quote_identifier(self.table_name)}{where_sql}"
        )
        if _typed_filter is not None:
            query += ' ORDER BY "source_row_number"'
        if limit is not None and int(limit) >= 0:
            query = f"{query} LIMIT {int(limit)}"
            row_count_sql = f"SELECT COUNT(*) FROM ({query}) AS limited_scope"
        else:
            row_count_sql = f"SELECT COUNT(*) FROM {_quote_identifier(self.table_name)}{where_sql}"
        return QueryScope(
            sql=query,
            params=tuple(params),
            columns=tuple(select_columns),
            row_count_sql=row_count_sql,
        )

    def _select_column_expression(self, column: str) -> str:
        if column in self.metric_columns and column in self.numeric_filter_columns:
            return (
                f"{_quote_identifier(self.numeric_filter_columns[column])} "
                f"AS {_quote_identifier(column)}"
            )
        return _quote_identifier(column)

    def read_query_result(
        self,
        **scope_kwargs: Any,
    ) -> QueryResult:
        """Read selected rows into the pandas-free ``QueryResult`` contract."""

        scope = self.query_scope(**scope_kwargs)
        return read_query_scope_result(self.path, scope)

    def read_row_table(self, **scope_kwargs: Any) -> RowTable:
        """Read selected rows through the pandas-free runtime table contract."""

        result = self.read_query_result(**scope_kwargs)
        table = coerce_to_row_table(result)
        return _restore_sqlite_row_table(table, metric_columns=self.metric_columns)

    def iter_row_batches(
        self,
        *,
        batch_size: int = TABULAR_SQLITE_CHUNK_ROWS,
        **scope_kwargs: Any,
    ) -> Iterable[RowBatch]:
        """Stream selected rows in bounded batches without DataFrame materialization."""

        scope = self.query_scope(**scope_kwargs)
        yield from iter_query_scope_batches(self.path, scope, batch_size=batch_size)

    def aggregate_numeric_columns(
        self,
        metric_columns: tuple[str, ...] | list[str],
        *,
        group_columns: tuple[str, ...] | list[str] | None = None,
        filter_columns: tuple[str, ...] | list[str] | None = None,
        selected_filter_keys: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | None = None,
        base_column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filter_match_mode: str = "and",
        grouping_filter: Any = None,
        grouping_filter_expression: str | None = None,
        grouping_filter_aliases: Mapping[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """Aggregate numeric metrics in SQLite and return compact summary rows."""

        metrics = tuple(dict.fromkeys(str(column) for column in metric_columns if str(column) in self.columns))
        groups = tuple(dict.fromkeys(str(column) for column in (group_columns or ()) if str(column) in self.columns))
        if not metrics:
            return []

        where_sql, where_params = self._where_clause(
            filter_columns=filter_columns,
            selected_filter_keys=selected_filter_keys,
            base_column_filters=base_column_filters,
            column_filters=column_filters,
            column_filter_match_mode=column_filter_match_mode,
            grouping_filter=grouping_filter,
            grouping_filter_expression=grouping_filter_expression,
            grouping_filter_aliases=grouping_filter_aliases,
        )
        group_aliases = tuple(f"group_{index}" for index, _column in enumerate(groups))
        group_select = [
            f"{_sqlite_normalized_value_expr(column)} AS {_quote_identifier(alias)}"
            for column, alias in zip(groups, group_aliases, strict=False)
        ]
        group_select_sql = f"{', '.join(group_select)}, " if group_select else ""
        group_by_sql = (
            f" GROUP BY {', '.join(_quote_identifier(alias) for alias in group_aliases)}"
            if group_aliases
            else ""
        )
        order_by_sql = (
            f" ORDER BY {', '.join(_quote_identifier(alias) for alias in group_aliases)}"
            if group_aliases
            else ""
        )

        aggregate_selects: list[str] = []
        metric_layout: list[tuple[str, int]] = []
        field_index = len(group_aliases)
        for metric_index, metric in enumerate(metrics):
            numeric_expr, numeric_guard = _sqlite_stored_numeric_expr_and_guard(
                metric,
                self.numeric_filter_columns,
            )
            prefix = f"m{metric_index}"
            metric_layout.append((metric, field_index))
            number = f"CASE WHEN {numeric_guard} THEN {numeric_expr} END"
            aggregate_selects.extend(
                (
                    f"COUNT({number}) AS {_quote_identifier(f'{prefix}_n')}",
                    f"sample_moments({number}) AS {_quote_identifier(f'{prefix}_moments')}",
                    f"MIN({number}) AS {_quote_identifier(f'{prefix}_min')}",
                    f"MAX({number}) AS {_quote_identifier(f'{prefix}_max')}",
                )
            )
            # One pair of moments per group, independent of the number of input rows.
            field_index += 4

        query = (
            f"SELECT {group_select_sql}{', '.join(aggregate_selects)} "
            f"FROM {_quote_identifier(self.table_name)}{where_sql}{group_by_sql}{order_by_sql}"
        )
        summaries: list[dict[str, Any]] = []
        if groups:
            self._ensure_grouping_column_indexes(groups)
        with sqlite_connection_scope(self.path) as connection:
            connection.create_aggregate("sample_moments", 1, _SampleMoments)
            budget = _AnalysisBudget(len(groups) + 6)
            for record in connection.execute(query, where_params):
                group_values = {
                    column: record[index]
                    for index, column in enumerate(groups)
                }
                for metric, offset in metric_layout:
                    n = int(record[offset] or 0)
                    mean, stddev = (
                        json.loads(record[offset + 1])
                        if n
                        else (None, None)
                    )
                    row = dict(group_values)
                    row.update(
                        {
                            "metric": metric,
                            "n": n,
                            "mean": mean,
                            "min": record[offset + 2],
                            "max": record[offset + 3],
                            "stddev": stddev,
                        }
                    )
                    budget.include(1, row.values())
                    summaries.append(row)
        return summaries

    def count_rows(
        self,
        *,
        filter_columns: tuple[str, ...] | list[str] | None = None,
        selected_filter_keys: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | None = None,
        base_column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filter_match_mode: str = "and",
        grouping_filter: Any = None,
        grouping_filter_expression: str | None = None,
        grouping_filter_aliases: Mapping[str, str] | None = None,
    ) -> int:
        where_sql, params = self._where_clause(
            filter_columns=filter_columns,
            selected_filter_keys=selected_filter_keys,
            base_column_filters=base_column_filters,
            column_filters=column_filters,
            column_filter_match_mode=column_filter_match_mode,
            grouping_filter=grouping_filter,
            grouping_filter_expression=grouping_filter_expression,
            grouping_filter_aliases=grouping_filter_aliases,
        )
        query = f"SELECT COUNT(*) FROM {_quote_identifier(self.table_name)}{where_sql}"
        with sqlite_connection_scope(self.path) as connection:
            value = connection.execute(query, params).fetchone()[0]
        return int(value or 0)

    def has_rows(
        self,
        *,
        filter_columns: tuple[str, ...] | list[str] | None = None,
        selected_filter_keys: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | None = None,
        base_column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filter_match_mode: str = "and",
        grouping_filter: Any = None,
        grouping_filter_expression: str | None = None,
        grouping_filter_aliases: Mapping[str, str] | None = None,
    ) -> bool:
        where_sql, params = self._where_clause(
            filter_columns=filter_columns,
            selected_filter_keys=selected_filter_keys,
            base_column_filters=base_column_filters,
            column_filters=column_filters,
            column_filter_match_mode=column_filter_match_mode,
            grouping_filter=grouping_filter,
            grouping_filter_expression=grouping_filter_expression,
            grouping_filter_aliases=grouping_filter_aliases,
        )
        query = f"SELECT 1 FROM {_quote_identifier(self.table_name)}{where_sql} LIMIT 1"
        with sqlite_connection_scope(self.path) as connection:
            return connection.execute(query, params).fetchone() is not None

    def row_ids(
        self,
        *,
        filter_columns: tuple[str, ...] | list[str] | None = None,
        selected_filter_keys: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | None = None,
        base_column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filter_match_mode: str = "and",
        grouping_filter: Any = None,
        grouping_filter_expression: str | None = None,
        grouping_filter_aliases: Mapping[str, str] | None = None,
    ) -> list[int]:
        query, params = self.source_row_number_query(
            filter_columns=filter_columns,
            selected_filter_keys=selected_filter_keys,
            base_column_filters=base_column_filters,
            column_filters=column_filters,
            column_filter_match_mode=column_filter_match_mode,
            grouping_filter=grouping_filter,
            grouping_filter_expression=grouping_filter_expression,
            grouping_filter_aliases=grouping_filter_aliases,
            order_by=True,
        )
        with sqlite_connection_scope(self.path) as connection:
            return [int(row[0]) for row in connection.execute(query, params).fetchall()]

    def source_row_number_query(
        self,
        *,
        filter_columns: tuple[str, ...] | list[str] | None = None,
        selected_filter_keys: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | None = None,
        base_column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filter_match_mode: str = "and",
        grouping_filter: Any = None,
        grouping_filter_expression: str | None = None,
        grouping_filter_aliases: Mapping[str, str] | None = None,
        order_by: bool = False,
    ) -> tuple[str, list[Any]]:
        where_sql, params = self._where_clause(
            filter_columns=filter_columns,
            selected_filter_keys=selected_filter_keys,
            base_column_filters=base_column_filters,
            column_filters=column_filters,
            column_filter_match_mode=column_filter_match_mode,
            grouping_filter=grouping_filter,
            grouping_filter_expression=grouping_filter_expression,
            grouping_filter_aliases=grouping_filter_aliases,
        )
        row_column = _quote_identifier("source_row_number")
        query = (
            f"SELECT {row_column} "
            f"FROM {_quote_identifier(self.table_name)}{where_sql}"
        )
        if order_by:
            query = f"{query} ORDER BY {row_column}"
        return query, params

    def preview_value_rows(
        self,
        column: str,
        *,
        search_text: str = "",
        limit: int | None = None,
        grouping_filter: Any = None,
        grouping_filter_expression: str | None = None,
        grouping_filter_aliases: Mapping[str, str] | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        if column not in self.columns:
            return [], 0
        cached = self._preview_value_rows_from_facets(
            column,
            search_text=search_text,
            limit=limit,
            grouping_filter=grouping_filter,
            grouping_filter_expression=grouping_filter_expression,
            grouping_filter_aliases=grouping_filter_aliases,
        )
        if cached is not None:
            return cached
        self._ensure_grouping_column_indexes((column,))
        value_expr = _sqlite_normalized_value_expr(column)
        where_parts: list[str] = []
        filter_where, params = self._where_clause(
            grouping_filter=grouping_filter,
            grouping_filter_expression=grouping_filter_expression,
            grouping_filter_aliases=grouping_filter_aliases,
        )
        filter_clause = filter_where.removeprefix(" WHERE ")
        if filter_clause:
            where_parts.append(filter_clause)
        search = str(search_text or "").strip().casefold()
        if search:
            where_parts.append(f"LOWER({value_expr}) LIKE ? ESCAPE '\\'")
            params.append(_sqlite_like_pattern(search))
        where_sql = f" WHERE {' AND '.join(where_parts)}" if where_parts else ""
        grouped_query = (
            f"SELECT {value_expr} AS label, COUNT(*) AS row_count "
            f"FROM {_quote_identifier(self.table_name)}{where_sql} "
            "GROUP BY label"
        )
        query = (
            "SELECT label, row_count, COUNT(*) OVER () AS __total_rows "
            f"FROM ({grouped_query}) ORDER BY label COLLATE NOCASE"
        )
        if limit is not None and int(limit) >= 0:
            query = f"{query} LIMIT {int(limit)}"
        with sqlite_connection_scope(self.path) as connection:
            records = connection.execute(query, params).fetchall()
        total = int(records[0][2] or 0) if records else 0
        rows = [
            {
                "key": (str(label),),
                "label": str(label),
                "row_count": int(row_count or 0),
            }
            for label, row_count, _total_rows in records
        ]
        return rows, total

    def preview_group_keys(
        self,
        columns: tuple[str, ...] | list[str],
        *,
        base_column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filter_match_mode: str = "and",
        grouping_filter: Any = None,
        grouping_filter_expression: str | None = None,
        grouping_filter_aliases: Mapping[str, str] | None = None,
    ) -> tuple[tuple[str, ...], ...]:
        normalized_columns = tuple(str(column) for column in columns if str(column) in self.columns)
        if not normalized_columns:
            return ()
        self._ensure_grouping_column_indexes(normalized_columns)
        expressions = [
            f"{_sqlite_normalized_value_expr(column)} AS {_quote_identifier(f'key_{index}')}"
            for index, column in enumerate(normalized_columns)
        ]
        where_sql, params = self._where_clause(
            base_column_filters=base_column_filters,
            column_filters=column_filters,
            column_filter_match_mode=column_filter_match_mode,
            grouping_filter=grouping_filter,
            grouping_filter_expression=grouping_filter_expression,
            grouping_filter_aliases=grouping_filter_aliases,
        )
        query = (
            f"SELECT DISTINCT {', '.join(expressions)} "
            f"FROM {_quote_identifier(self.table_name)}{where_sql} "
            f"ORDER BY {', '.join(_quote_identifier(f'key_{index}') for index in range(len(expressions)))}"
        )
        with sqlite_connection_scope(self.path) as connection:
            records = connection.execute(query, params).fetchall()
        return tuple(tuple(str(part) for part in record) for record in records)

    def preview_group_rows(
        self,
        columns: tuple[str, ...] | list[str],
        *,
        filter_columns: tuple[str, ...] | list[str] | None = None,
        selected_filter_keys: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | None = None,
        base_column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filter_match_mode: str = "and",
        search_text: str = "",
        offset: int = 0,
        limit: int | None = None,
        grouping_filter: Any = None,
        grouping_filter_expression: str | None = None,
        grouping_filter_aliases: Mapping[str, str] | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        normalized_columns = tuple(str(column) for column in columns if str(column) in self.columns)
        if not normalized_columns:
            return [], 0
        cached = self._preview_group_rows_from_facets(
            normalized_columns,
            search_text=search_text,
            offset=offset,
            limit=limit,
            filter_columns=filter_columns,
            selected_filter_keys=selected_filter_keys,
            base_column_filters=base_column_filters,
            column_filters=column_filters,
            column_filter_match_mode=column_filter_match_mode,
            grouping_filter=grouping_filter,
            grouping_filter_expression=grouping_filter_expression,
            grouping_filter_aliases=grouping_filter_aliases,
        )
        if cached is not None:
            return cached
        self._ensure_grouping_column_indexes(normalized_columns)
        aliases = tuple(f"key_{index}" for index, _column in enumerate(normalized_columns))
        select_exprs = [
            f"{_sqlite_normalized_value_expr(column)} AS {_quote_identifier(alias)}"
            for alias, column in zip(aliases, normalized_columns, strict=False)
        ]
        where_sql, params = self._where_clause(
            filter_columns=filter_columns,
            selected_filter_keys=selected_filter_keys,
            base_column_filters=base_column_filters,
            column_filters=column_filters,
            column_filter_match_mode=column_filter_match_mode,
            grouping_filter=grouping_filter,
            grouping_filter_expression=grouping_filter_expression,
            grouping_filter_aliases=grouping_filter_aliases,
        )
        inner_query = (
            f"SELECT {', '.join(select_exprs)} "
            f"FROM {_quote_identifier(self.table_name)}{where_sql}"
        )
        label_expr = " || ' | ' || ".join(_quote_identifier(alias) for alias in aliases)
        grouped_query = (
            f"SELECT {', '.join(_quote_identifier(alias) for alias in aliases)}, "
            f"COUNT(*) AS row_count, {label_expr} AS label "
            f"FROM ({inner_query}) "
            f"GROUP BY {', '.join(_quote_identifier(alias) for alias in aliases)}"
        )
        search = str(search_text or "").strip().casefold()
        outer_where = ""
        outer_params: list[Any] = []
        if search:
            outer_where = " WHERE LOWER(label) LIKE ? ESCAPE '\\'"
            outer_params.append(_sqlite_like_pattern(search))
        count_query = f"SELECT COUNT(*) FROM ({grouped_query}){outer_where}"
        query = (
            f"SELECT *, COUNT(*) OVER () AS __total_rows FROM ({grouped_query}){outer_where} "
            "ORDER BY label COLLATE NOCASE"
        )
        offset = max(0, int(offset or 0))
        if limit is not None and int(limit) >= 0:
            query = f"{query} LIMIT {int(limit)} OFFSET {offset}"
        elif offset:
            query = f"{query} LIMIT -1 OFFSET {offset}"
        with sqlite_connection_scope(self.path) as connection:
            records = connection.execute(query, [*params, *outer_params]).fetchall()
            total = (
                int(records[0][len(aliases) + 2] or 0)
                if records
                else int(connection.execute(count_query, [*params, *outer_params]).fetchone()[0] or 0)
            )
        rows: list[dict[str, Any]] = []
        for record in records:
            key = tuple(str(record[index]) for index in range(len(aliases)))
            rows.append(
                {
                    "key": key,
                    "label": str(record[len(aliases) + 1]),
                    "row_count": int(record[len(aliases)] or 0),
                }
            )
        return rows, total

    def count_rows_for_group_search(
        self,
        columns: tuple[str, ...] | list[str],
        *,
        search_text: str = "",
        filter_columns: tuple[str, ...] | list[str] | None = None,
        selected_filter_keys: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | None = None,
        base_column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filter_match_mode: str = "and",
        grouping_filter: Any = None,
        grouping_filter_expression: str | None = None,
        grouping_filter_aliases: Mapping[str, str] | None = None,
    ) -> int:
        grouped_query, params = self._grouped_search_query(
            columns,
            filter_columns=filter_columns,
            selected_filter_keys=selected_filter_keys,
            base_column_filters=base_column_filters,
            column_filters=column_filters,
            column_filter_match_mode=column_filter_match_mode,
            grouping_filter=grouping_filter,
            grouping_filter_expression=grouping_filter_expression,
            grouping_filter_aliases=grouping_filter_aliases,
        )
        search = str(search_text or "").strip().casefold()
        if not grouped_query or not search:
            return self.count_rows(
                filter_columns=filter_columns,
                selected_filter_keys=selected_filter_keys,
                base_column_filters=base_column_filters,
                column_filters=column_filters,
                column_filter_match_mode=column_filter_match_mode,
                grouping_filter=grouping_filter,
                grouping_filter_expression=grouping_filter_expression,
                grouping_filter_aliases=grouping_filter_aliases,
            )
        query = (
            f"SELECT COALESCE(SUM(row_count), 0) FROM ({grouped_query}) "
            "WHERE LOWER(label) LIKE ? ESCAPE '\\'"
        )
        with sqlite_connection_scope(self.path) as connection:
            return int(connection.execute(query, [*params, _sqlite_like_pattern(search)]).fetchone()[0] or 0)

    def has_rows_for_group_search(
        self,
        columns: tuple[str, ...] | list[str],
        *,
        search_text: str = "",
        filter_columns: tuple[str, ...] | list[str] | None = None,
        selected_filter_keys: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | None = None,
        base_column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filter_match_mode: str = "and",
        grouping_filter: Any = None,
        grouping_filter_expression: str | None = None,
        grouping_filter_aliases: Mapping[str, str] | None = None,
    ) -> bool:
        grouped_query, params = self._grouped_search_query(
            columns,
            filter_columns=filter_columns,
            selected_filter_keys=selected_filter_keys,
            base_column_filters=base_column_filters,
            column_filters=column_filters,
            column_filter_match_mode=column_filter_match_mode,
            grouping_filter=grouping_filter,
            grouping_filter_expression=grouping_filter_expression,
            grouping_filter_aliases=grouping_filter_aliases,
            **({"_group_rows": False} if type(self) is TabularSqliteStore else {}),
        )
        search = str(search_text or "").strip().casefold()
        if not grouped_query or not search:
            return self.has_rows(
                filter_columns=filter_columns,
                selected_filter_keys=selected_filter_keys,
                base_column_filters=base_column_filters,
                column_filters=column_filters,
                column_filter_match_mode=column_filter_match_mode,
                grouping_filter=grouping_filter,
                grouping_filter_expression=grouping_filter_expression,
                grouping_filter_aliases=grouping_filter_aliases,
            )
        query = f"SELECT 1 FROM ({grouped_query}) WHERE LOWER(label) LIKE ? ESCAPE '\\' LIMIT 1"
        with sqlite_connection_scope(self.path) as connection:
            return connection.execute(query, [*params, _sqlite_like_pattern(search)]).fetchone() is not None

    def row_ids_for_group_search(
        self,
        columns: tuple[str, ...] | list[str],
        *,
        search_text: str = "",
        filter_columns: tuple[str, ...] | list[str] | None = None,
        selected_filter_keys: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | None = None,
        base_column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filter_match_mode: str = "and",
        grouping_filter: Any = None,
        grouping_filter_expression: str | None = None,
        grouping_filter_aliases: Mapping[str, str] | None = None,
    ) -> list[int]:
        query, params = self.source_row_number_query_for_group_search(
            columns,
            search_text=search_text,
            filter_columns=filter_columns,
            selected_filter_keys=selected_filter_keys,
            base_column_filters=base_column_filters,
            column_filters=column_filters,
            column_filter_match_mode=column_filter_match_mode,
            grouping_filter=grouping_filter,
            grouping_filter_expression=grouping_filter_expression,
            grouping_filter_aliases=grouping_filter_aliases,
            order_by=True,
        )
        if not query:
            return []
        with sqlite_connection_scope(self.path) as connection:
            return [int(row[0]) for row in connection.execute(query, params).fetchall()]

    def source_row_number_query_for_group_search(
        self,
        columns: tuple[str, ...] | list[str],
        *,
        search_text: str = "",
        filter_columns: tuple[str, ...] | list[str] | None = None,
        selected_filter_keys: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | None = None,
        base_column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filter_match_mode: str = "and",
        grouping_filter: Any = None,
        grouping_filter_expression: str | None = None,
        grouping_filter_aliases: Mapping[str, str] | None = None,
        order_by: bool = False,
    ) -> tuple[str, list[Any]]:
        normalized_columns = tuple(str(column) for column in columns if str(column) in self.columns)
        search = str(search_text or "").strip().casefold()
        if not normalized_columns:
            return "", []
        if not search:
            return self.source_row_number_query(
                filter_columns=filter_columns,
                selected_filter_keys=selected_filter_keys,
                base_column_filters=base_column_filters,
                column_filters=column_filters,
                column_filter_match_mode=column_filter_match_mode,
                grouping_filter=grouping_filter,
                grouping_filter_expression=grouping_filter_expression,
                grouping_filter_aliases=grouping_filter_aliases,
                order_by=order_by,
            )
        self._ensure_grouping_column_indexes(normalized_columns)
        aliases = tuple(f"key_{index}" for index, _column in enumerate(normalized_columns))
        select_exprs = [
            f"{_sqlite_normalized_value_expr(column)} AS {_quote_identifier(alias)}"
            for alias, column in zip(aliases, normalized_columns, strict=False)
        ]
        where_sql, params = self._where_clause(
            filter_columns=filter_columns,
            selected_filter_keys=selected_filter_keys,
            base_column_filters=base_column_filters,
            column_filters=column_filters,
            column_filter_match_mode=column_filter_match_mode,
            grouping_filter=grouping_filter,
            grouping_filter_expression=grouping_filter_expression,
            grouping_filter_aliases=grouping_filter_aliases,
        )
        row_column = _quote_identifier("source_row_number")
        base_query = (
            f"SELECT {row_column}, {', '.join(select_exprs)} "
            f"FROM {_quote_identifier(self.table_name)}{where_sql}"
        )
        label_expr = " || ' | ' || ".join(_quote_identifier(alias) for alias in aliases)
        grouped_keys = ", ".join(_quote_identifier(alias) for alias in aliases)
        grouped_query = (
            f"SELECT {grouped_keys}, {label_expr} AS label "
            f"FROM base_rows GROUP BY {grouped_keys}"
        )
        join_clause = " AND ".join(
            f"base_rows.{_quote_identifier(alias)} = matching_groups.{_quote_identifier(alias)}"
            for alias in aliases
        )
        order_sql = f" ORDER BY base_rows.{row_column}" if order_by else ""
        query = (
            "WITH base_rows AS ("
            f"{base_query}"
            "), matching_groups AS ("
            f"SELECT {grouped_keys} FROM ({grouped_query}) "
            "WHERE LOWER(label) LIKE ? ESCAPE '\\'"
            ") "
            f"SELECT base_rows.{row_column} "
            "FROM base_rows JOIN matching_groups ON "
            f"{join_clause}{order_sql}"
        )
        return query, [*params, _sqlite_like_pattern(search)]

    def row_ids_for_group_keys(
        self,
        columns: tuple[str, ...] | list[str],
        selected_group_keys: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | set[tuple[str, ...]],
        *,
        filter_columns: tuple[str, ...] | list[str] | None = None,
        selected_filter_keys: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | None = None,
        base_column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filter_match_mode: str = "and",
        grouping_filter: Any = None,
        grouping_filter_expression: str | None = None,
        grouping_filter_aliases: Mapping[str, str] | None = None,
    ) -> list[int]:
        where_sql, params = self._where_clause_for_group_keys(
            columns,
            selected_group_keys,
            filter_columns=filter_columns,
            selected_filter_keys=selected_filter_keys,
            base_column_filters=base_column_filters,
            column_filters=column_filters,
            column_filter_match_mode=column_filter_match_mode,
            grouping_filter=grouping_filter,
            grouping_filter_expression=grouping_filter_expression,
            grouping_filter_aliases=grouping_filter_aliases,
        )
        if not where_sql:
            return []
        query = (
            f"SELECT {_quote_identifier('source_row_number')} "
            f"FROM {_quote_identifier(self.table_name)}{where_sql} "
            f"ORDER BY {_quote_identifier('source_row_number')}"
        )
        with sqlite_connection_scope(self.path) as connection:
            return [int(row[0]) for row in connection.execute(query, params).fetchall()]

    def count_rows_for_group_keys(
        self,
        columns: tuple[str, ...] | list[str],
        selected_group_keys: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | set[tuple[str, ...]],
        *,
        filter_columns: tuple[str, ...] | list[str] | None = None,
        selected_filter_keys: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | None = None,
        base_column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filter_match_mode: str = "and",
        grouping_filter: Any = None,
        grouping_filter_expression: str | None = None,
        grouping_filter_aliases: Mapping[str, str] | None = None,
    ) -> int:
        where_sql, params = self._where_clause_for_group_keys(
            columns,
            selected_group_keys,
            filter_columns=filter_columns,
            selected_filter_keys=selected_filter_keys,
            base_column_filters=base_column_filters,
            column_filters=column_filters,
            column_filter_match_mode=column_filter_match_mode,
            grouping_filter=grouping_filter,
            grouping_filter_expression=grouping_filter_expression,
            grouping_filter_aliases=grouping_filter_aliases,
        )
        if not where_sql:
            return 0
        query = f"SELECT COUNT(*) FROM {_quote_identifier(self.table_name)}{where_sql}"
        with sqlite_connection_scope(self.path) as connection:
            return int(connection.execute(query, params).fetchone()[0] or 0)

    def count_source_row_numbers(
        self,
        row_ids: tuple[int, ...] | list[int] | set[int],
        *,
        filter_columns: tuple[str, ...] | list[str] | None = None,
        selected_filter_keys: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | None = None,
        base_column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filter_match_mode: str = "and",
        grouping_filter: Any = None,
        grouping_filter_expression: str | None = None,
        grouping_filter_aliases: Mapping[str, str] | None = None,
    ) -> int:
        normalized_ids = tuple(
            dict.fromkeys(
                int(row_id)
                for row_id in row_ids
                if pd.notna(row_id)
            )
        )
        if not normalized_ids:
            return 0
        filter_where, filter_params = self._where_clause(
            filter_columns=filter_columns,
            selected_filter_keys=selected_filter_keys,
            base_column_filters=base_column_filters,
            column_filters=column_filters,
            column_filter_match_mode=column_filter_match_mode,
            grouping_filter=grouping_filter,
            grouping_filter_expression=grouping_filter_expression,
            grouping_filter_aliases=grouping_filter_aliases,
        )
        filter_clause = filter_where.removeprefix(" WHERE ")
        row_column = _quote_identifier("source_row_number")
        with sqlite_connection_scope(self.path) as connection:
            if type(self) is not TabularSqliteStore:
                return _count_sqlite_source_id_chunks(
                    connection, self.table_name, row_column, normalized_ids, filter_clause, filter_params,
                )
            # A keyed relation avoids repeating the source/filter scan for every
            # parameter chunk, including wide industrial views without row indexes.
            table = _quote_identifier(f"temp_source_rows_{uuid.uuid4().hex}")
            try:
                connection.execute(f"CREATE TEMP TABLE {table} (row_id INTEGER PRIMARY KEY)")
                connection.executemany(
                    f"INSERT INTO {table} (row_id) VALUES (?)",
                    ((row_id,) for row_id in normalized_ids),
                )
                # IN-list parameters have no affinity. Unary + preserves that
                # comparison contract for TEXT/BLOB-backed custom row scopes.
                row_clause = f"{row_column} IN (SELECT +row_id FROM {table})"
                where_parts = [part for part in (filter_clause, row_clause) if part]
                query = (
                    f"SELECT COUNT(*) FROM {_quote_identifier(self.table_name)} "
                    f"WHERE {' AND '.join(where_parts)}"
                )
                return int(connection.execute(query, filter_params).fetchone()[0] or 0)
            finally:
                connection.execute(f"DROP TABLE IF EXISTS {table}")

    def _sqlite_column_filter_clause(
        self,
        column_filter: "TabularColumnFilter",
    ) -> tuple[str, list[Any]]:
        filter_clauses: list[str] = []
        params: list[Any] = []
        if column_filter.selected_values:
            placeholders = ", ".join("?" for _value in column_filter.selected_values)
            filter_clauses.append(
                f"{_sqlite_normalized_value_expr(column_filter.column)} IN ({placeholders})"
            )
            params.extend(column_filter.selected_values)
        if column_filter.has_date_filter:
            date_expr = self._sqlite_date_filter_expr(column_filter.column)
            date_operator = str(column_filter.date_operator or "").strip()
            date_value = _parse_tabular_filter_date(column_filter.date_value)
            if date_operator in _TABULAR_DATE_OPERATORS and date_value is not None:
                filter_clauses.append(f"{date_expr} {date_operator} date(?)")
                params.append(date_value.isoformat())
            else:
                lower = _parse_tabular_filter_date(column_filter.date_from)
                upper = _parse_tabular_filter_date(column_filter.date_to)
                if column_filter.date_mode in {"from", "between"} and lower is not None:
                    filter_clauses.append(f"{date_expr} >= date(?)")
                    params.append(lower.isoformat())
                if column_filter.date_mode in {"to", "between"} and upper is not None:
                    filter_clauses.append(f"{date_expr} <= date(?)")
                    params.append(upper.isoformat())
        if column_filter.has_numeric_filter:
            numeric_value = _parse_tabular_filter_number(column_filter.numeric_value)
            if numeric_value is not None and column_filter.numeric_operator in _TABULAR_NUMERIC_OPERATORS:
                source = _sqlite_numeric_filter_source(
                    column_filter.column,
                    self.numeric_filter_columns,
                )
                # Column filters exclude invalid sources even for !=; grouping
                # expressions deliberately use the shared predicate's total NE.
                comparison = sqlite_numeric_filter(
                    source, _TABULAR_NUMERIC_ALIASES[column_filter.numeric_operator],
                    numeric_value, params=params, exclude_invalid=True,
                )
                filter_clauses.append(comparison)
        if not filter_clauses:
            return "", []
        return f"({' AND '.join(filter_clauses)})", params

    def is_date_filterable(self, column: str) -> bool:
        if column not in self.columns:
            return False
        if column in self.date_filter_columns:
            return True
        column_key = column.casefold()
        if not any(token in column_key for token in ("date", "time", "timestamp", "created", "updated")):
            return False
        query = (
            f"SELECT {_quote_identifier(column)} FROM {_quote_identifier(self.table_name)} "
            f"WHERE {_quote_identifier(column)} IS NOT NULL "
            f"AND TRIM(CAST({_quote_identifier(column)} AS TEXT)) != '' LIMIT 200"
        )
        with sqlite_connection_scope(self.path) as connection:
            values = [row[0] for row in connection.execute(query).fetchall()]
        if not values:
            return False
        parsed = pd.to_datetime(pd.Series(values), errors="coerce")
        return bool(parsed.notna().mean() >= 0.6)

    def date_bounds(self, column: str) -> tuple[date, date] | None:
        if column not in self.columns:
            return None
        date_expr = self._sqlite_date_filter_expr(column)
        raw_guard = ""
        if (
            type(self) is TabularSqliteStore and type(column) is str
            and type(self.date_filter_columns) is dict
            and all(type(key) is str and type(value) is str for key, value in self.date_filter_columns.items())
        ):
            raw_guard = f"{_quote_identifier(self.date_filter_columns.get(column, column))} IS NOT NULL AND "
        query = (
            f"SELECT MIN({date_expr}), MAX({date_expr}) "
            f"FROM {_quote_identifier(self.table_name)} "
            f"WHERE {raw_guard}{date_expr} IS NOT NULL"
        )
        with sqlite_connection_scope(self.path) as connection:
            lower, upper = connection.execute(query).fetchone()
        parsed_lower = pd.to_datetime(lower, errors="coerce")
        parsed_upper = pd.to_datetime(upper, errors="coerce")
        if pd.isna(parsed_lower) or pd.isna(parsed_upper):
            return None
        return parsed_lower.date(), parsed_upper.date()

    def _where_clause(
        self,
        *,
        filter_columns: tuple[str, ...] | list[str] | None = None,
        selected_filter_keys: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | None = None,
        base_column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filter_match_mode: str = "and",
        grouping_filter: Any = None,
        grouping_filter_expression: str | None = None,
        grouping_filter_aliases: Mapping[str, str] | None = None,
    ) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        normalized_base_filters = _normalized_tabular_column_filters_for_columns(
            self.columns,
            base_column_filters,
        )
        if normalized_base_filters:
            self._ensure_grouping_column_indexes(
                tuple(column_filter.column for column_filter in normalized_base_filters)
            )
        for column_filter in normalized_base_filters:
            filter_clause, filter_params = self._sqlite_column_filter_clause(column_filter)
            if filter_clause:
                clauses.append(filter_clause)
                params.extend(filter_params)

        normalized_filters = _normalized_tabular_column_filters_for_columns(self.columns, column_filters)
        if normalized_filters:
            self._ensure_grouping_column_indexes(
                tuple(column_filter.column for column_filter in normalized_filters)
            )
            filter_mode = "or" if str(column_filter_match_mode or "").strip().casefold() == "or" else "and"
            grouped_clauses: list[str] = []
            grouped_params: list[Any] = []
            for column_filter in normalized_filters:
                filter_clause, filter_params = self._sqlite_column_filter_clause(column_filter)
                if filter_clause:
                    grouped_clauses.append(filter_clause)
                    grouped_params.extend(filter_params)
            if grouped_clauses:
                joiner = " OR " if filter_mode == "or" else " AND "
                clauses.append(f"({joiner.join(grouped_clauses)})")
                params.extend(grouped_params)

        compiled_grouping_filter = self._sqlite_grouping_filter(
            grouping_filter=grouping_filter,
            grouping_filter_expression=grouping_filter_expression,
            grouping_filter_aliases=grouping_filter_aliases,
        )
        if compiled_grouping_filter.clause:
            clauses.append(compiled_grouping_filter.clause)
            params.extend(compiled_grouping_filter.params)
            self._ensure_grouping_column_indexes(compiled_grouping_filter.columns)

        columns = tuple(str(column) for column in (filter_columns or ()) if str(column) in self.columns)
        selected_keys = tuple(
            tuple(str(part) for part in key)
            for key in (selected_filter_keys or ())
            if isinstance(key, (list, tuple)) and len(key) == len(columns)
        )
        if columns and selected_keys:
            self._ensure_grouping_column_indexes(columns)
            clauses.append(_sqlite_group_key_predicate(columns, selected_keys, params))
        return (f" WHERE {' AND '.join(clauses)}" if clauses else ""), params

    def _where_clause_for_group_keys(
        self,
        columns: tuple[str, ...] | list[str],
        selected_group_keys: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | set[tuple[str, ...]],
        *,
        filter_columns: tuple[str, ...] | list[str] | None = None,
        selected_filter_keys: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | None = None,
        base_column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filter_match_mode: str = "and",
        grouping_filter: Any = None,
        grouping_filter_expression: str | None = None,
        grouping_filter_aliases: Mapping[str, str] | None = None,
    ) -> tuple[str, list[Any]]:
        normalized_columns = tuple(str(column) for column in columns if str(column) in self.columns)
        selected_keys = tuple(
            tuple(str(part) for part in key)
            for key in (selected_group_keys or ())
            if isinstance(key, (list, tuple)) and len(key) == len(normalized_columns)
        )
        if not normalized_columns or not selected_keys:
            return "", []
        self._ensure_grouping_column_indexes(normalized_columns)
        filter_where, params = self._where_clause(
            filter_columns=filter_columns,
            selected_filter_keys=selected_filter_keys,
            base_column_filters=base_column_filters,
            column_filters=column_filters,
            column_filter_match_mode=column_filter_match_mode,
            grouping_filter=grouping_filter,
            grouping_filter_expression=grouping_filter_expression,
            grouping_filter_aliases=grouping_filter_aliases,
        )
        clauses: list[str] = []
        if filter_where:
            clauses.append(filter_where.removeprefix(" WHERE "))
        clauses.append(_sqlite_group_key_predicate(normalized_columns, selected_keys, params))
        return f" WHERE {' AND '.join(clauses)}", params

    def _sqlite_date_filter_expr(self, column: str) -> str:
        return f"date({_quote_identifier(self.date_filter_columns.get(column, column))})"

    def _grouped_search_query(
        self,
        columns: tuple[str, ...] | list[str],
        *,
        filter_columns: tuple[str, ...] | list[str] | None = None,
        selected_filter_keys: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | None = None,
        base_column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filter_match_mode: str = "and",
        grouping_filter: Any = None,
        grouping_filter_expression: str | None = None,
        grouping_filter_aliases: Mapping[str, str] | None = None,
        _group_rows: bool = True,
    ) -> tuple[str, list[Any]]:
        normalized_columns = tuple(str(column) for column in columns if str(column) in self.columns)
        if not normalized_columns:
            return "", []
        self._ensure_grouping_column_indexes(normalized_columns)
        aliases = tuple(f"key_{index}" for index, _column in enumerate(normalized_columns))
        select_exprs = [
            f"{_sqlite_normalized_value_expr(column)} AS {_quote_identifier(alias)}"
            for alias, column in zip(aliases, normalized_columns, strict=False)
        ]
        where_sql, params = self._where_clause(
            filter_columns=filter_columns,
            selected_filter_keys=selected_filter_keys,
            base_column_filters=base_column_filters,
            column_filters=column_filters,
            column_filter_match_mode=column_filter_match_mode,
            grouping_filter=grouping_filter,
            grouping_filter_expression=grouping_filter_expression,
            grouping_filter_aliases=grouping_filter_aliases,
        )
        inner_query = (
            f"SELECT {', '.join(select_exprs)} "
            f"FROM {_quote_identifier(self.table_name)}{where_sql}"
        )
        label_expr = " || ' | ' || ".join(_quote_identifier(alias) for alias in aliases)
        if not _group_rows:
            return f"SELECT {label_expr} AS label FROM ({inner_query})", params
        grouped_query = (
            f"SELECT {', '.join(_quote_identifier(alias) for alias in aliases)}, "
            f"COUNT(*) AS row_count, {label_expr} AS label "
            f"FROM ({inner_query}) "
            f"GROUP BY {', '.join(_quote_identifier(alias) for alias in aliases)}"
        )
        return grouped_query, params

    def _sqlite_grouping_filter(
        self,
        *,
        grouping_filter: Any = None,
        grouping_filter_expression: str | None = None,
        grouping_filter_aliases: Mapping[str, str] | None = None,
    ) -> TabularSqliteFilterExpression:
        return compile_tabular_sqlite_grouping_filter(
            self.columns,
            grouping_filter,
            grouping_filter_expression=grouping_filter_expression,
            grouping_filter_aliases=grouping_filter_aliases,
            date_filter_columns=self.date_filter_columns,
            numeric_filter_columns=self.numeric_filter_columns,
            unicode_casefold=True,
        )

    def _preview_value_rows_from_facets(
        self,
        column: str,
        *,
        search_text: str = "",
        limit: int | None = None,
        offset: int = 0,
        grouping_filter: Any = None,
        grouping_filter_expression: str | None = None,
        grouping_filter_aliases: Mapping[str, str] | None = None,
    ) -> tuple[list[dict[str, Any]], int] | None:
        if (
            not self.value_facet_table
            or not self.value_facet_scope_key
            or grouping_filter is not None
            or grouping_filter_expression
            or grouping_filter_aliases
        ):
            return None
        where_parts = ["scope_key = ?", "column_name = ?"]
        params: list[Any] = [self.value_facet_scope_key, column]
        search = str(search_text or "").strip().casefold()
        if search:
            where_parts.append("normalized_value LIKE ? ESCAPE '\\'")
            params.append(_sqlite_like_pattern(search))
        where_sql = f"WHERE {' AND '.join(where_parts)}"
        query = (
            "SELECT display_value, row_count, COUNT(*) OVER () AS __total_rows "
            f"FROM {_quote_identifier(self.value_facet_table)} {where_sql} "
            "ORDER BY normalized_value COLLATE NOCASE, display_value COLLATE NOCASE"
        )
        offset = max(0, int(offset or 0))
        if limit is not None and int(limit) >= 0:
            query = f"{query} LIMIT {int(limit)} OFFSET {offset}"
        elif offset:
            query = f"{query} LIMIT -1 OFFSET {offset}"
        with sqlite_connection_scope(self.path) as connection:
            records = connection.execute(query, params).fetchall()
        if not records:
            # Distinguish an absent scope cache from a search/page with no hits.
            # Missing derived facets fall back to the current Summary view.
            count_query = (
                "SELECT COUNT(*), "
                f"(SELECT 1 FROM {_quote_identifier(self.value_facet_table)} "
                "WHERE scope_key = ? LIMIT 1) "
                f"FROM {_quote_identifier(self.value_facet_table)} {where_sql}"
            )
            with sqlite_connection_scope(self.path) as connection:
                total, available = connection.execute(
                    count_query, (self.value_facet_scope_key, *params),
                ).fetchone()
            if available is None:
                return None
            return [], int(total or 0)
        total = int(records[0][2] or 0)
        rows = [
            {
                "key": (str(label),),
                "label": str(label),
                "row_count": int(row_count or 0),
            }
            for label, row_count, _total_rows in records
        ]
        return rows, total

    def _preview_group_rows_from_facets(
        self,
        columns: tuple[str, ...],
        *,
        search_text: str = "",
        offset: int = 0,
        limit: int | None = None,
        filter_columns: tuple[str, ...] | list[str] | None = None,
        selected_filter_keys: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | None = None,
        base_column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filters: tuple["TabularColumnFilter", ...] | list["TabularColumnFilter"] | None = None,
        column_filter_match_mode: str = "and",
        grouping_filter: Any = None,
        grouping_filter_expression: str | None = None,
        grouping_filter_aliases: Mapping[str, str] | None = None,
    ) -> tuple[list[dict[str, Any]], int] | None:
        if (
            len(columns) != 1
            or filter_columns
            or selected_filter_keys
            or base_column_filters
            or column_filters
            or column_filter_match_mode != "and"
        ):
            return None
        return self._preview_value_rows_from_facets(
            columns[0],
            search_text=search_text,
            limit=limit,
            offset=offset,
            grouping_filter=grouping_filter,
            grouping_filter_expression=grouping_filter_expression,
            grouping_filter_aliases=grouping_filter_aliases,
        )

    def _ensure_grouping_column_indexes(self, columns: tuple[str, ...] | list[str]) -> None:
        if not self.indexable:
            return
        normalized_columns = tuple(
            dict.fromkeys(str(column) for column in columns if str(column) in self.columns)
        )
        pending = tuple(
            column for column in normalized_columns if column not in self._grouping_index_columns
        )
        if not pending:
            return
        with sqlite_connection_scope(self.path) as connection:
            _create_sqlite_grouping_indexes(connection, self.table_name, pending)
        self._grouping_index_columns.update(pending)


@dataclass(frozen=True)
class TabularAnalyticsLoadResult:
    """Loaded CSV/Excel table normalized for shared analytics."""

    dataframe: Any
    metric_candidates: tuple[ProductionMetricCandidate, ...]
    diagnostics: tuple[ProductionAnalyticsDiagnostic, ...] = ()
    column_mapping: dict[str, str] = field(default_factory=dict)
    source_file: str = ""
    sheet_name: str | None = None
    timestamp_column: str | None = None
    reference_column: str | None = None
    csv_config: dict[str, Any] = field(default_factory=dict)
    source_size: int | None = None
    source_mtime_ns: int | None = None
    source_files: tuple[str, ...] = ()
    source_snapshots: tuple[TabularSourceSnapshot, ...] = ()
    storage_mode: str = "dataframe"
    sqlite_store: TabularSqliteStore | None = None
    row_count: int | None = None
    load_timings_s: dict[str, float] = field(default_factory=dict)
    row_table: RowTable | None = None
    source_column_identities: dict[_HeaderIdentity, str] = field(default_factory=dict)
    column_types: dict[ColumnIdentity, ColumnType] = field(default_factory=dict)
    inferred_metric_columns: tuple[str, ...] = ()
    invalid_numeric_counts: dict[str, int] = field(default_factory=dict)
    unavailable_column_types: tuple[ColumnIdentity, ...] = ()


@dataclass(frozen=True)
class TabularAnalyticsWorkbookResult:
    """Workbook export result for tabular analytics."""

    output_file: str
    sheet_names: tuple[str, ...]
    parameter_sheet_count: int


@dataclass(frozen=True)
class TabularGroupingResult:
    """CSV/Excel analytics frame after optional manual grouping assignments."""

    dataframe: pd.DataFrame
    diagnostics: tuple[ProductionAnalyticsDiagnostic, ...] = ()
    applied: bool = False
    group_count: int = 0
    custom_group_count: int = 0
    group_colors: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class TabularFilterResult:
    """CSV/Excel analytics frame after optional visual row filtering."""

    dataframe: pd.DataFrame
    diagnostics: tuple[ProductionAnalyticsDiagnostic, ...] = ()
    applied: bool = False
    input_row_count: int = 0
    output_row_count: int = 0


@dataclass(frozen=True)
class TabularColumnFilter:
    """One CSV/Excel row-filter rule scoped to one source column."""

    column: str
    selected_values: tuple[str, ...] = ()
    date_mode: str = "any"
    date_from: str | None = None
    date_to: str | None = None
    date_operator: str | None = None
    date_value: str | None = None
    numeric_operator: str | None = None
    numeric_value: float | int | str | None = None

    @property
    def has_value_filter(self) -> bool:
        return bool(self.selected_values)

    @property
    def has_date_filter(self) -> bool:
        has_range = self.date_mode in {"from", "to", "between"} and bool(self.date_from or self.date_to)
        has_operator = (
            str(self.date_operator or "").strip() in _TABULAR_DATE_OPERATORS
            and _parse_tabular_filter_date(self.date_value) is not None
        )
        return has_range or has_operator

    @property
    def has_numeric_filter(self) -> bool:
        return (
            str(self.numeric_operator or "").strip() in _TABULAR_NUMERIC_OPERATORS
            and _parse_tabular_filter_number(self.numeric_value) is not None
        )

    @property
    def is_active(self) -> bool:
        return bool(self.column and (self.has_value_filter or self.has_date_filter or self.has_numeric_filter))


def _excel_safe_dataframe(dataframe: pd.DataFrame) -> pd.DataFrame:
    safe_frame = dataframe.copy()
    for column in safe_frame.columns:
        dtype = safe_frame[column].dtype
        if isinstance(dtype, pd.DatetimeTZDtype):
            safe_frame[column] = safe_frame[column].dt.tz_convert(None)
    return safe_frame


def list_tabular_excel_sheets(input_file: str | Path) -> tuple[str, ...]:
    """Return workbook sheet names for a CSV/Excel analytics input file."""

    path = Path(input_file)
    suffix = path.suffix.lower()
    if suffix == ".xlsx":
        from openpyxl import load_workbook

        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            return tuple(str(sheet) for sheet in workbook.sheetnames)
        finally:
            workbook.close()
    if suffix == ".xls":
        import xlrd

        workbook = xlrd.open_workbook(path, on_demand=True)
        try:
            return tuple(str(sheet) for sheet in workbook.sheet_names())
        finally:
            workbook.release_resources()
    if suffix not in {".xlsx", ".xls"}:
        return ()
    return ()


def selectable_tabular_source_columns(
    dataframe: pd.DataFrame,
    *,
    normalized_source_columns: set[str] | tuple[str, ...] | list[str] | None = None,
) -> list[str]:
    """Return user-facing CSV/Excel source columns, excluding analytics helper fields."""

    if not isinstance(dataframe, pd.DataFrame):
        return []
    known_sources = {str(column) for column in (normalized_source_columns or ())}
    excluded = set(_INTERNAL_COLUMNS)
    excluded.update({"GROUP_KEY", "GROUP_COLOR"})
    excluded_lookup = {column.casefold() for column in excluded}
    columns: list[str] = []
    for column in dataframe.columns:
        column_name = str(column)
        if known_sources:
            if column_name in known_sources and column_name.casefold() not in excluded_lookup:
                columns.append(column_name)
            continue
        if column_name.casefold() not in excluded_lookup and not column_name.startswith("__"):
            columns.append(column_name)
    return columns


def load_tabular_analytics_files(
    input_files: tuple[str | Path, ...] | list[str | Path],
    *,
    sheet_name: str | int | None = None,
    timestamp_column: str | None = None,
    reference_column: str | None = None,
    numeric_threshold: float = 0.8,
    min_numeric_count: int = 2,
    force_sqlite: bool | None = None,
    progress_callback: TabularProgressCallback | None = None,
    cancel_check: TabularCancelCheck | None = None,
    column_types: Mapping[ColumnIdentity, str] | None = None,
) -> TabularAnalyticsLoadResult:
    """Load CSV and Excel in selection order, using the first sheet of each workbook in a batch."""

    paths = tuple(Path(path) for path in input_files or ())
    _raise_if_tabular_load_cancelled(cancel_check)
    if not paths:
        raise ValueError("Select at least one CSV or Excel file.")
    for path in paths:
        if not path.is_file():
            raise FileNotFoundError(str(path))
        if path.suffix.lower() not in TABULAR_INPUT_SUFFIXES:
            raise ValueError("Unsupported analytics file type. Use CSV or Excel.")

    if len(paths) > 1 and sheet_name is not None and any(path.suffix.lower() in TABULAR_EXCEL_SUFFIXES for path in paths):
        raise ValueError("Choose a sheet only for a single Excel workbook. Batch loading uses each workbook's first sheet.")

    return _load_tabular_files_into_sqlite(
        paths,
        sheet_name=sheet_name,
        timestamp_column=timestamp_column,
        reference_column=reference_column,
        numeric_threshold=numeric_threshold,
        min_numeric_count=min_numeric_count,
        progress_callback=progress_callback,
        cancel_check=cancel_check,
        column_types=column_types,
    )


def load_tabular_analytics_file(
    input_file: str | Path,
    *,
    sheet_name: str | int | None = None,
    timestamp_column: str | None = None,
    reference_column: str | None = None,
    numeric_threshold: float = 0.8,
    min_numeric_count: int = 2,
    force_sqlite: bool | None = None,
    progress_callback: TabularProgressCallback | None = None,
    cancel_check: TabularCancelCheck | None = None,
    column_types: Mapping[ColumnIdentity, str] | None = None,
) -> TabularAnalyticsLoadResult:
    """Load CSV/Excel data and normalize it to the production analytics dataframe shape."""

    path = Path(input_file)
    _raise_if_tabular_load_cancelled(cancel_check)
    if not path.exists():
        raise FileNotFoundError(str(path))
    suffix = path.suffix.lower()
    if suffix not in TABULAR_INPUT_SUFFIXES:
        raise ValueError("Unsupported analytics file type. Use CSV or Excel.")
    return _load_tabular_files_into_sqlite(
        (path,),
        sheet_name=sheet_name,
        timestamp_column=timestamp_column,
        reference_column=reference_column,
        numeric_threshold=numeric_threshold,
        min_numeric_count=min_numeric_count,
        progress_callback=progress_callback,
        cancel_check=cancel_check,
        column_types=column_types,
    )


def _should_use_sqlite_for_paths(
    paths: tuple[Path, ...],
    *,
    force_sqlite: bool | None,
) -> bool:
    if force_sqlite is True:
        return True
    if force_sqlite is False:
        return False
    if len(paths) > 1:
        return True
    path = paths[0]
    if path.suffix.lower() != ".csv":
        return False
    try:
        if path.stat().st_size >= TABULAR_SQLITE_SIZE_THRESHOLD_BYTES:
            return True
    except OSError:
        return False
    return _estimate_csv_data_rows(path) >= TABULAR_SQLITE_ROW_THRESHOLD


def _estimate_csv_data_rows(path: Path) -> int:
    try:
        newline_count = 0
        with path.open("rb") as handle:
            while chunk := handle.read(1024 * 1024):
                newline_count += chunk.count(b"\n")
        return max(0, newline_count - 1)
    except OSError:
        return 0


def _tabular_source_revision(path: Path) -> tuple[int, int, int, int, int]:
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size, info.st_mtime_ns


def _require_tabular_source_revision(
    path: Path,
    expected: tuple[int, int, int, int, int],
    *,
    message: str = "A selected source changed while loading. Reload the source and try again.",
) -> None:
    try:
        current = _tabular_source_revision(path)
    except FileNotFoundError as exc:
        raise ValueError(message) from exc
    if current != expected:
        raise ValueError(message)


def _load_tabular_files_into_sqlite(
    paths: tuple[Path, ...],
    *,
    sheet_name: str | int | None,
    timestamp_column: str | None,
    reference_column: str | None,
    numeric_threshold: float,
    min_numeric_count: int,
    progress_callback: TabularProgressCallback | None = None,
    cancel_check: TabularCancelCheck | None = None,
    column_types: Mapping[ColumnIdentity, str] | None = None,
) -> TabularAnalyticsLoadResult:
    load_started_at = time.perf_counter()
    load_timings: dict[str, float] = {}
    source_revisions = {path: _tabular_source_revision(path) for path in paths}

    def _record_load_timing(name: str, started_at: float) -> None:
        load_timings[name] = load_timings.get(name, 0.0) + (time.perf_counter() - started_at)

    diagnostics: list[ProductionAnalyticsDiagnostic] = []
    sampled_specs: list[dict[str, Any]] = []
    file_specs: list[dict[str, Any]] = []
    global_header_identities: list[_HeaderIdentity] = []
    seen_header_identities: set[_HeaderIdentity] = set()
    date_filter_source_columns: set[str] = set()
    timestamp_field: str | None = None
    reference_field: str | None = None
    for path, display_name in zip(paths, tabular_source_display_names(paths), strict=True):
        sampling_started_at = time.perf_counter()
        _raise_if_tabular_load_cancelled(cancel_check)
        _emit_tabular_load_progress(
            progress_callback,
            stage="sampling",
            file=str(path),
            file_name=display_name,
            rows_loaded=0,
        )
        sampled = _sample_tabular_source(path, sheet_name=sheet_name)
        header_identities = _header_identities(sampled["header"])
        for identity in header_identities:
            if identity in seen_header_identities:
                continue
            seen_header_identities.add(identity)
            global_header_identities.append(identity)
        sampled_specs.append({"path": path, "display_name": display_name, "header_identities": header_identities, **sampled})
        _record_load_timing("sampling", sampling_started_at)

    identity_mapping = _reserve_internal_column_names(
        _normalize_header_identities(global_header_identities)
    )
    global_mapping = _first_raw_label_aliases(global_header_identities, identity_mapping)
    source_columns = [identity_mapping[identity] for identity in global_header_identities]
    requested_types = normalize_column_types(column_types)
    effective_types = {key: kind for key, kind in requested_types.items() if key in identity_mapping}
    types_by_column = {identity_mapping[key]: kind for key, kind in effective_types.items()}

    for sampled_spec in sampled_specs:
        header = tuple(str(column) for column in sampled_spec["header"])
        header_identities = tuple(sampled_spec["header_identities"])
        normalized_columns = tuple(identity_mapping[identity] for identity in header_identities)
        mapping = _first_raw_label_aliases(header_identities, identity_mapping)
        normalized_sample_rows = [
            _normalize_raw_row(normalized_columns, row) for row in sampled_spec["sample_rows"]
        ]
        file_timestamp_field = _resolve_requested_column(timestamp_column, mapping, normalized_columns)
        if file_timestamp_field is None:
            file_timestamp_field = _infer_timestamp_column_from_rows(
                normalized_sample_rows,
                normalized_columns,
                hints=_TIMESTAMP_HINTS,
            )
        file_reference_field = _resolve_requested_or_inferred_column(
            reference_column,
            mapping,
            normalized_columns,
            hints=_REFERENCE_HINTS,
        )
        if timestamp_field is None and file_timestamp_field is not None:
            timestamp_field = file_timestamp_field
        if reference_field is None and file_reference_field is not None:
            reference_field = file_reference_field
        date_filter_source_columns.update(
            _sqlite_date_filter_source_columns_from_rows(
                normalized_sample_rows,
                normalized_columns,
                timestamp_field=file_timestamp_field,
            )
        )
        csv_sample = sampled_spec.get("csv_sample")
        csv_numbers = None
        if csv_sample is None:
            csv_config = sampled_spec["csv_config"]
        else:
            text_fields = frozenset(
                index
                for index, column in enumerate(normalized_columns)
                if column in (file_timestamp_field, file_reference_field)
                or types_by_column.get(column) == "text"
                or (types_by_column.get(column) != "number" and is_csv_identifier_header(header[index]))
            )
            conventions, _numeric_counts = csv_sample.evidence(text_fields)
            csv_config = csv_sample.config(conventions)
            csv_numbers = CsvSourceNumbers(conventions, text_fields)
        file_specs.append(
            {
                "path": sampled_spec["path"],
                "display_name": sampled_spec["display_name"],
                "csv_config": csv_config,
                "csv_numbers": csv_numbers,
                "header": header,
                "mapping": mapping,
                "normalized_columns": normalized_columns,
                "timestamp_field": file_timestamp_field,
                "reference_field": file_reference_field,
                "sheet_name": sampled_spec["sheet_name"],
            }
        )

    sqlite_setup_started_at = time.perf_counter()
    if timestamp_field is None:
        diagnostics.append(
            ProductionAnalyticsDiagnostic(
                severity="info",
                code="tabular_timestamp_not_selected",
                message="No timestamp column was selected or inferred for these source file(s).",
            )
        )
    if reference_field is None:
        diagnostics.append(
            ProductionAnalyticsDiagnostic(
                severity="info",
                code="tabular_reference_not_selected",
                message="No reference/id column was selected or inferred for these source file(s).",
            )
        )

    temp_file = tempfile.NamedTemporaryFile(
        prefix="metroliza_csv_summary_",
        suffix=".sqlite",
        delete=False,
    )
    db_path = Path(temp_file.name)
    temp_file.close()
    include_source_sheet = any(spec["sheet_name"] is not None for spec in file_specs)
    table_columns = (
        "source_row_number",
        "source_file",
        *(("source_sheet",) if include_source_sheet else ()),
        "process_datetime",
        "reference",
        *source_columns,
    )
    date_filter_columns = _sqlite_date_filter_storage_columns(
        tuple(source_columns),
        date_filter_source_columns,
        table_columns,
    )
    numeric_filter_columns = _sqlite_numeric_filter_storage_columns(
        tuple(source_columns),
        (*table_columns, *date_filter_columns.values()),
    )
    storage_columns = (
        *table_columns,
        *date_filter_columns.values(),
        *numeric_filter_columns.values(),
        _TYPED_SOURCE_VALUES,
    )
    row_number = 0
    bad_timestamp_count = 0
    metric_stats: dict[str, dict[str, Any]] = {}
    snapshots: list[TabularSourceSnapshot] = []

    try:
        with sqlite_connection_scope(str(db_path)) as connection:
            _create_sqlite_table(
                connection,
                _TABULAR_SQLITE_TABLE,
                storage_columns,
                numeric_columns=tuple(numeric_filter_columns.values()),
            )
            insert_sql = (
                f"INSERT INTO {_quote_identifier(_TABULAR_SQLITE_TABLE)} "
                f"({', '.join(_quote_identifier(column) for column in storage_columns)}) "
                f"VALUES ({', '.join('?' for _column in storage_columns)})"
            )
            _record_load_timing("sqlite_setup", sqlite_setup_started_at)
            for file_index, spec in enumerate(file_specs, start=1):
                _raise_if_tabular_load_cancelled(cancel_check)
                path = spec["path"]
                display_name = spec["display_name"]
                csv_config = spec["csv_config"]
                decimal = str(csv_config.get("decimal") or ".")
                reserved = {
                    "source_row_number", "source_file", "source_sheet", "process_datetime", "reference",
                    spec["timestamp_field"], spec["reference_field"],
                }
                prepared_metric_stats = [
                    (column, metric_stats.get(column))
                    for column in source_columns if column not in reserved
                ]
                file_row_count = 0
                _emit_tabular_load_progress(
                    progress_callback,
                    stage="loading_file",
                    file=str(path),
                    file_name=display_name,
                    file_index=file_index,
                    file_count=len(file_specs),
                    rows_loaded=row_number,
                )
                batch: list[tuple[Any, ...]] = []
                for normalized_row, parsed_numeric_values, source_row in _iter_normalized_numeric_rows(
                    _iter_tabular_source_rows(
                        path, csv_config=csv_config, sheet_name=spec["sheet_name"],
                    ),
                    normalized_columns=spec["normalized_columns"],
                    decimal=decimal,
                    csv_numbers=spec["csv_numbers"],
                    cancel_check=cancel_check,
                    record_timing=_record_load_timing,
                ):
                    _raise_if_tabular_load_cancelled(cancel_check)
                    row_started_at = time.perf_counter()
                    row_number += 1
                    file_row_count += 1
                    timestamp_value = (
                        normalized_row.get(spec["timestamp_field"])
                        if spec["timestamp_field"] is not None
                        else None
                    )
                    parsed_timestamp = _parse_tabular_datetime(timestamp_value)
                    if spec["timestamp_field"] is not None and parsed_timestamp is None:
                        bad_timestamp_count += 1
                    row_data: dict[str, Any] = {
                        "source_row_number": row_number,
                        "source_file": display_name,
                        "process_datetime": _sqlite_datetime_text_value(parsed_timestamp),
                        "reference": _normalized_cell_text(
                            normalized_row.get(spec["reference_field"])
                            if spec["reference_field"] is not None
                            else ""
                        ),
                    }
                    if include_source_sheet:
                        row_data["source_sheet"] = str(spec["sheet_name"] or "")
                    for column in source_columns:
                        raw_text = _normalized_cell_text(normalized_row.get(column))
                        parsed_number = parsed_numeric_values.get(column)
                        row_data[column] = raw_text or None
                        numeric_storage_column = numeric_filter_columns.get(column)
                        if numeric_storage_column is not None:
                            row_data[numeric_storage_column] = parsed_number
                    typed_values = {
                        column: value
                        for column, cell in zip(spec["normalized_columns"], source_row, strict=False)
                        if (value := _typed_source_cell(cell, row_data[column])) != row_data[column]
                    }
                    if typed_values:
                        row_data[_TYPED_SOURCE_VALUES] = json.dumps(typed_values, allow_nan=False, separators=(",", ":"))
                    for column, storage_column in date_filter_columns.items():
                        value = normalized_row.get(column)
                        row_data[storage_column] = _sqlite_datetime_text_value(
                            parsed_timestamp
                            if column == spec["timestamp_field"] and (type(value) is str or value is None)
                            else _parse_tabular_datetime(value)
                        )
                    metric_stats_started_at = time.perf_counter()
                    _update_prepared_metric_stats(
                        prepared_metric_stats,
                        metric_stats,
                        row_data,
                        numeric_values=parsed_numeric_values,
                    )
                    _record_load_timing("metric_stats", metric_stats_started_at)
                    batch.append(tuple(row_data.get(column) for column in storage_columns))
                    _record_load_timing("chunk_build_rows", row_started_at)
                    if len(batch) >= TABULAR_SQLITE_CHUNK_ROWS:
                        write_started_at = time.perf_counter()
                        connection.executemany(insert_sql, batch)
                        _record_load_timing("sqlite_write", write_started_at)
                        _emit_tabular_load_progress(
                            progress_callback,
                            stage="chunk_loaded",
                            file=str(path),
                            file_name=display_name,
                            file_index=file_index,
                            file_count=len(file_specs),
                            chunk_rows=len(batch),
                            file_rows_loaded=file_row_count,
                            rows_loaded=row_number,
                        )
                        batch = []
                if batch:
                    write_started_at = time.perf_counter()
                    connection.executemany(insert_sql, batch)
                    _record_load_timing("sqlite_write", write_started_at)
                    _emit_tabular_load_progress(
                        progress_callback,
                        stage="chunk_loaded",
                        file=str(path),
                        file_name=display_name,
                        file_index=file_index,
                        file_count=len(file_specs),
                        chunk_rows=len(batch),
                        file_rows_loaded=file_row_count,
                        rows_loaded=row_number,
                    )

                revision = source_revisions[path]
                _require_tabular_source_revision(path, revision)
                device, inode, changed_ns, size, modified_ns = revision
                snapshots.append(
                    TabularSourceSnapshot(
                        path=str(path),
                        name=path.name,
                        size=size,
                        mtime_ns=modified_ns,
                        row_count=file_row_count,
                        csv_config=csv_config,
                        file_identity=(device, inode, changed_ns),
                        sheet_name=spec["sheet_name"],
                        display_name=display_name,
                    )
                )
            _raise_if_tabular_load_cancelled(cancel_check)
            _emit_tabular_load_progress(
                progress_callback,
                stage="indexing",
                rows_loaded=row_number,
                file_count=len(file_specs),
            )
            indexing_started_at = time.perf_counter()
            _create_sqlite_indexes(
                connection,
                _TABULAR_SQLITE_TABLE,
                tuple(
                    dict.fromkeys(
                        column
                        for column in (
                            "source_row_number",
                            "source_file",
                            *(("source_sheet",) if include_source_sheet else ()),
                            "process_datetime",
                            "reference",
                            *date_filter_columns.values(),
                            timestamp_field,
                            reference_field,
                        )
                        if column is not None
                    )
                ),
            )
            _record_load_timing("indexing", indexing_started_at)
            connection.commit()

        _raise_if_tabular_load_cancelled(cancel_check)
        if timestamp_field is not None and bad_timestamp_count:
            diagnostics.append(
                ProductionAnalyticsDiagnostic(
                    severity="warning",
                    code="tabular_bad_timestamps",
                    message=f"{bad_timestamp_count} table row(s) have invalid timestamps.",
                    context={
                        "timestamp_column": timestamp_field,
                        "bad_timestamp_count": bad_timestamp_count,
                    },
                )
            )
        diagnostics.append(
            ProductionAnalyticsDiagnostic(
                severity="info",
                code="tabular_sqlite_store_created",
                message=(
                    f"CSV Summary loaded {row_number} row(s) from {len(paths)} source file(s) "
                    "through a temporary SQLite store."
                ),
                context={
                    "row_count": row_number,
                    "source_file_count": len(paths),
                    "sqlite_path": str(db_path),
                },
            )
        )
        metric_candidates_started_at = time.perf_counter()
        # An identifier with an ambiguous reading must remain a raw column,
        # even if the other values could make it look like a numeric metric.
        for spec in file_specs:
            numbers = spec["csv_numbers"]
            if numbers is not None:
                for index in numbers.ambiguous_text_fields:
                    metric_stats.pop(spec["normalized_columns"][index], None)
        inferred_candidates = _metric_candidates_from_stats(
            metric_stats,
            numeric_threshold=numeric_threshold,
            min_numeric_count=min_numeric_count,
        )
        metric_candidates = _metric_candidates_from_stats(
            metric_stats, numeric_threshold=numeric_threshold, min_numeric_count=min_numeric_count,
            column_types=types_by_column,
        ) if types_by_column else inferred_candidates
        invalid_numeric_counts = _invalid_numeric_counts(metric_stats, types_by_column, diagnostics)
        _record_load_timing("metric_candidates", metric_candidates_started_at)
        if not metric_candidates:
            diagnostics.append(
                ProductionAnalyticsDiagnostic(
                    severity="warning",
                    code="tabular_no_numeric_metrics",
                    message="No numeric columns were detected in the selected source file(s).",
                )
            )
        store = TabularSqliteStore(
            path=str(db_path),
            table_name=_TABULAR_SQLITE_TABLE,
            columns=table_columns,
            source_columns=tuple(source_columns),
            row_count=row_number,
            date_filter_columns=dict(date_filter_columns),
            numeric_filter_columns=dict(numeric_filter_columns),
            typed_source_values_column=_TYPED_SOURCE_VALUES,
            metric_columns=tuple(candidate.field_name for candidate in metric_candidates),
        )
        _emit_tabular_load_progress(
            progress_callback,
            stage="preview",
            rows_loaded=row_number,
            file_count=len(file_specs),
        )
        _raise_if_tabular_load_cancelled(cancel_check)
        preview_started_at = time.perf_counter()
        preview_rows = store.read_row_table(limit=TABULAR_SQLITE_PREVIEW_ROWS)
        preview = _legacy_preview_if_pandas_is_already_loaded(preview_rows)
        for path, revision in source_revisions.items():
            _require_tabular_source_revision(path, revision)
        _record_load_timing("preview", preview_started_at)
        _emit_tabular_load_progress(
            progress_callback,
            stage="complete",
            rows_loaded=row_number,
            file_count=len(file_specs),
            sqlite_path=str(db_path),
        )
        first_snapshot = snapshots[0] if len(snapshots) == 1 else None
        csv_config: dict[str, Any]
        if len(snapshots) == 1:
            csv_config = dict(snapshots[0].csv_config)
        else:
            csv_config = {
                "files": {snapshot.path: dict(snapshot.csv_config) for snapshot in snapshots},
                "storage": "sqlite",
            }
        load_timings["total"] = time.perf_counter() - load_started_at
        return TabularAnalyticsLoadResult(
            dataframe=preview,
            metric_candidates=metric_candidates,
            row_table=preview_rows,
            diagnostics=tuple(diagnostics),
            column_mapping=global_mapping,
            source_file=str(paths[0]),
            sheet_name=first_snapshot.sheet_name if first_snapshot is not None else None,
            timestamp_column=timestamp_field,
            reference_column=reference_field,
            csv_config=csv_config,
            source_size=first_snapshot.size if first_snapshot is not None else None,
            source_mtime_ns=first_snapshot.mtime_ns if first_snapshot is not None else None,
            source_files=tuple(str(path) for path in paths),
            source_snapshots=tuple(snapshots),
            storage_mode="sqlite",
            sqlite_store=store,
            row_count=row_number,
            load_timings_s=dict(load_timings),
            source_column_identities=identity_mapping,
            column_types=effective_types,
            inferred_metric_columns=tuple(candidate.field_name for candidate in inferred_candidates),
            invalid_numeric_counts=invalid_numeric_counts,
            unavailable_column_types=tuple(key for key in requested_types if key not in effective_types),
        )
    except Exception:
        for candidate in (db_path, Path(f"{db_path}-wal"), Path(f"{db_path}-shm")):
            try:
                candidate.unlink(missing_ok=True)
            except OSError:
                pass
        raise


def _sample_tabular_source(path: Path, *, sheet_name: str | int | None) -> dict[str, Any]:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        sample = sample_csv_sources(path)[0]
        return {
            "csv_sample": sample,
            "header": sample.header,
            "sample_rows": sample.rows,
            "sheet_name": None,
        }
    if suffix in {".xlsx", ".xls"}:
        resolved_sheet = _resolve_excel_sheet_name(path, sheet_name)
        header, sample_rows = _read_excel_header_and_sample(
            path,
            sheet_name=resolved_sheet,
            sample_size=200,
        )
        return {
            "csv_config": {"storage": "sqlite", "format": suffix.removeprefix(".")},
            "header": header,
            "sample_rows": sample_rows,
            "sheet_name": resolved_sheet,
        }
    raise ValueError("Unsupported analytics file type. Use CSV or Excel.")


def _iter_tabular_source_rows(
    path: Path,
    *,
    csv_config: Mapping[str, Any],
    sheet_name: str | int | None,
) -> Iterable[tuple[Any, ...]]:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        delimiter = str(csv_config.get("delimiter") or ",")
        yield from (tuple(row) for row in iter_csv_source_rows(path, delimiter))
        return
    yield from _iter_excel_rows(path, sheet_name=sheet_name)


def _resolve_excel_sheet_name(path: Path, sheet_name: str | int | None) -> str:
    names = list_tabular_excel_sheets(path)
    if not names:
        raise ValueError(f"Workbook has no readable sheets: {path}")
    if sheet_name is None:
        return names[0]
    if isinstance(sheet_name, int):
        try:
            return names[int(sheet_name)]
        except IndexError as exc:
            raise ValueError(f"Excel sheet index is out of range: {sheet_name}") from exc
    requested = str(sheet_name)
    if requested in names:
        return requested
    raise ValueError(f"Excel sheet not found: {requested}")


def _read_excel_header_and_sample(
    path: Path,
    *,
    sheet_name: str,
    sample_size: int,
) -> tuple[tuple[str, ...], list[tuple[Any, ...]]]:
    iterator = _iter_excel_rows(path, sheet_name=sheet_name, include_header=True)
    try:
        header = tuple(str(column) for column in next(iterator))
    except StopIteration:
        return (), []
    rows = [tuple(row) for _index, row in zip(range(sample_size), iterator, strict=False)]
    return header, rows


def _iter_excel_rows(
    path: Path,
    *,
    sheet_name: str | int | None,
    include_header: bool = False,
) -> Iterable[tuple[Any, ...]]:
    suffix = path.suffix.lower()
    if suffix == ".xlsx":
        from openpyxl import load_workbook

        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            worksheet = workbook[str(sheet_name)]
            rows = worksheet.iter_rows()
            if not include_header:
                next(rows, None)
            for row in rows:
                yield tuple(
                    _display_cell_text(cell.value) if include_header else
                    ("" if cell.value is None and cell.data_type == "inlineStr" else cell.value)
                    for cell in row
                )
        finally:
            workbook.close()
        return
    if suffix == ".xls":
        import xlrd

        workbook = xlrd.open_workbook(path, on_demand=True)
        try:
            worksheet = workbook.sheet_by_name(str(sheet_name))
            start = 0 if include_header else 1
            for row_index in range(start, worksheet.nrows):
                yield tuple(
                    _display_xlrd_cell(
                        xlrd,
                        workbook,
                        worksheet,
                        path=path,
                        row_index=row_index,
                        column_index=column_index,
                        preserve_type=not include_header,
                    )
                    for column_index in range(worksheet.ncols)
                )
        finally:
            workbook.release_resources()
        return
    raise ValueError("Unsupported analytics file type. Use CSV or Excel.")


def _display_xlrd_cell(
    xlrd_module: Any,
    workbook: Any,
    worksheet: Any,
    *,
    path: Path,
    row_index: int,
    column_index: int,
    preserve_type: bool = False,
) -> Any:
    """Render one BIFF cell, preserving Excel date semantics and workbook epoch."""

    cell = worksheet.cell(row_index, column_index)
    value = cell.value
    if cell.ctype == xlrd_module.XL_CELL_DATE:
        try:
            value = xlrd_module.xldate_as_datetime(value, workbook.datemode)
        except (TypeError, ValueError, OverflowError) as exc:
            sheet_name = str(getattr(worksheet, "name", "") or "<unknown>")
            raise ValueError(
                f"Invalid Excel date in {path.name!r}, sheet {sheet_name!r}, "
                f"row {row_index + 1}, column {column_index + 1}: {exc}"
            ) from exc
    if preserve_type:
        if cell.ctype in (xlrd_module.XL_CELL_EMPTY, xlrd_module.XL_CELL_BLANK):
            return None
        return value
    return _display_cell_text(value)


def _header_identities(columns: Iterable[Any]) -> tuple[_HeaderIdentity, ...]:
    """Identify duplicate headers by raw label and left-to-right occurrence."""

    occurrences: dict[str, int] = {}
    identities: list[_HeaderIdentity] = []
    for column in columns:
        raw_label = str(column)
        occurrence = occurrences.get(raw_label, 0) + 1
        occurrences[raw_label] = occurrence
        identities.append((raw_label, occurrence))
    return tuple(identities)


def _normalize_header_identities(
    identities: Iterable[_HeaderIdentity],
) -> dict[_HeaderIdentity, str]:
    mapping: dict[_HeaderIdentity, str] = {}
    used: set[str] = set()
    for index, identity in enumerate(identities, start=1):
        original, _occurrence = identity
        candidate = _safe_column_name(original, fallback=f"column_{index}")
        base = candidate
        suffix = 1
        while candidate.casefold() in used:
            suffix += 1
            candidate = f"{base}_{suffix}"
        used.add(candidate.casefold())
        mapping[identity] = candidate
    return mapping


def _normalize_column_names(columns: Iterable[Any]) -> dict[str, str]:
    """Return legacy first-label aliases for a positionally normalized header."""

    identities = _header_identities(columns)
    normalized = _normalize_header_identities(identities)
    return _first_raw_label_aliases(identities, normalized)


def _first_raw_label_aliases(
    identities: Iterable[_HeaderIdentity],
    mapping: Mapping[_HeaderIdentity, str],
) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for identity in identities:
        aliases.setdefault(identity[0], mapping[identity])
    return aliases


def _reserve_internal_column_names(mapping: dict[Any, str]) -> dict[Any, str]:
    used = {value.casefold() for value in mapping.values()}
    internal_names = {name.casefold() for name in _INTERNAL_COLUMNS}
    renamed: dict[Any, str] = {}
    for original, normalized in mapping.items():
        if normalized.casefold() not in internal_names:
            renamed[original] = normalized
            continue
        base = f"input_{normalized}"
        candidate = base
        suffix = 1
        while candidate.casefold() in used:
            suffix += 1
            candidate = f"{base}_{suffix}"
        used.add(candidate.casefold())
        renamed[original] = candidate
    return renamed


def _normalize_raw_row(
    normalized_columns: Iterable[str],
    row: Iterable[Any],
) -> dict[str, str | None]:
    values = tuple(row)
    normalized: dict[str, str | None] = {}
    for index, column in enumerate(normalized_columns):
        value = values[index] if index < len(values) else None
        normalized[column] = _display_cell_text(value) if value is not None else None
    return normalized


def _display_cell_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _normalized_cell_text(value: Any) -> str:
    """Reuse plain text already normalized by the row reader; retain other coercions."""
    return value if type(value) is str else _display_cell_text(value)


def _typed_source_cell(value: Any, display: str | None) -> str | int | float | None:
    """Retain source values only when the stored columns lose filter meaning."""
    if value is None or type(value) is str:
        return value
    if isinstance(value, date):
        return str(value)
    # Number filters already read exact display integers and the numeric shadow.
    # For text and date filters, preserve native numbers when normalizing their
    # text changes it or when that text would be mistaken for an ISO date.
    if type(value) is int and -(2**63) <= value < 2**63 and _numeric_display_is_iso_date(display):
        return value
    if type(value) is float and math.isfinite(value):
        if str(value) != display or _numeric_display_is_iso_date(display):
            return value
    return display


def _numeric_display_is_iso_date(display: str | None) -> bool:
    # A numeric spelling can also be compact YYYYMMDD or a datetime using a
    # decimal point as the ISO date/time separator (for example 20260215.12).
    if display is None or len(display) < 8 or not display[:8].isdigit():
        return False
    try:
        datetime.fromisoformat(display)
    except ValueError:
        return False
    return True


def _infer_timestamp_column_from_rows(
    rows: Iterable[Mapping[str, Any]],
    columns: Iterable[str],
    *,
    hints: tuple[str, ...],
) -> str | None:
    for column in columns:
        column_key = column.casefold()
        if not any(_column_name_matches_hint(column_key, hint) for hint in hints):
            continue
        if _row_values_look_like_timestamp(rows, column):
            return column
    return None


def _sqlite_date_filter_source_columns_from_rows(
    rows: Iterable[Mapping[str, Any]],
    columns: tuple[str, ...],
    *,
    timestamp_field: str | None,
) -> set[str]:
    candidates: set[str] = set()
    row_tuple = tuple(rows)
    for column in columns:
        column_key = column.casefold()
        if column == timestamp_field:
            candidates.add(column)
            continue
        if not any(token in column_key for token in ("date", "time", "timestamp", "created", "updated")):
            continue
        if _row_values_look_like_timestamp(row_tuple, column):
            candidates.add(column)
    return candidates


def _row_values_look_like_timestamp(rows: Iterable[Mapping[str, Any]], column: str) -> bool:
    values = [
        row.get(column)
        for row in rows
        if _display_cell_text(row.get(column)).strip()
    ][:200]
    if not values:
        return False
    parsed_count = sum(1 for value in values if _parse_tabular_datetime(value) is not None)
    return (parsed_count / len(values)) >= 0.6


def _parse_tabular_datetime(value: Any, *, dayfirst: bool = False) -> datetime | None:
    return parse_datetime_literal(_display_cell_text(value), dayfirst=dayfirst)


def _sqlite_datetime_text_value(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.strftime("%Y-%m-%d %H:%M:%S")


def _parse_tabular_number(value: Any, *, decimal: str = ".") -> float | None:
    text = _display_cell_text(value)
    if not text:
        return None
    if decimal == ",":
        text = text.replace(".", "").replace(",", ".")
    else:
        text = text.replace(",", "")
    try:
        parsed = float(text)
    except ValueError:
        return None
    return parsed if math.isfinite(parsed) else None


def _parse_tabular_numbers(texts: list[str | None], *, decimal: str) -> list[float | None]:
    """Parse primitive cells once; retain NumPy/scalar dispatch for other inputs.

    Primitive strings retain float's binary64, locale, blank and non-finite
    rules without restarting a mixed column. Other input types keep the original
    NumPy attempt and scalar fallback, including their callback/error order.
    """
    import numpy as np

    if type(texts) is list and type(decimal) is str and all(
        value is None or type(value) is str for value in texts
    ):
        return _parse_normalized_number_texts(texts, decimal=decimal)

    original_texts = texts
    # Keep Python strings: fixed-width NumPy strings discard trailing NULs,
    # which float() must reject just as the scalar parser does.
    if decimal == ",":
        texts = [value.replace(".", "").replace(",", ".") if value is not None else None
                 for value in texts]
    elif any("," in value for value in texts if value is not None):
        texts = [value.replace(",", "") if value is not None else None for value in texts]
    text = np.asarray(texts, dtype=object)
    try:
        with np.errstate(over="ignore", invalid="ignore"):
            numbers = text.astype(np.float64)
    except ValueError:
        return [_parse_tabular_number(value, decimal=decimal) for value in original_texts]
    result = numbers.astype(object)
    result[~np.isfinite(numbers)] = None
    return result.tolist()


def _parse_normalized_number_texts(texts: list[str | None], *, decimal: str) -> list[float | None]:
    """A bad primitive cell does not restart conversion of the complete column."""
    if decimal == ",":
        texts = [value.replace(".", "").replace(",", ".") if value is not None else None
                 for value in texts]
    else:
        texts = [value.replace(",", "") if value is not None else None for value in texts]
    result: list[float | None] = []
    for text in texts:
        try:
            number = float(text) if text is not None else math.nan
        except ValueError:
            result.append(None)
        else:
            result.append(number if math.isfinite(number) else None)
    return result


def _iter_normalized_numeric_rows(
    rows: Iterable[tuple[Any, ...]], *, normalized_columns: tuple[str, ...],
    decimal: str, cancel_check: TabularCancelCheck | None,
    record_timing: Callable[[str, float], None],
    csv_numbers: CsvSourceNumbers | None = None,
):
    """Bound conversion memory independently of source size and SQLite batches."""
    from itertools import islice

    iterator = iter(rows)
    while True:
        _raise_if_tabular_load_cancelled(cancel_check)
        read_started_at = time.perf_counter()
        chunk = list(islice(iterator, min(TABULAR_SQLITE_CHUNK_ROWS, 4096)))
        record_timing("chunk_read", read_started_at)
        if not chunk:
            return
        normalize_started_at = time.perf_counter()
        if csv_numbers is not None:
            for row in chunk:
                validate_csv_width(row, len(normalized_columns))
        normalized = [_normalize_raw_row(normalized_columns, row) for row in chunk]
        if csv_numbers is None:
            numeric_columns = [
                _parse_tabular_numbers([row[column] for row in normalized], decimal=decimal)
                for column in normalized_columns
            ]
        else:
            numeric_columns = [
                csv_numbers.parse_column(index, [row[column] for row in normalized])
                for index, column in enumerate(normalized_columns)
            ]
        record_timing("chunk_normalize", normalize_started_at)
        if not normalized_columns:
            for row, source_row in zip(normalized, chunk, strict=True):
                yield row, {}, source_row
            continue
        for row, numbers, source_row in zip(normalized, zip(*numeric_columns), chunk, strict=True):
            yield row, dict(zip(normalized_columns, numbers, strict=True)), source_row


def _looks_like_identifier_number(value: str) -> bool:
    text = str(value or "").strip()
    if type(text) is not str:
        if not _IDENTIFIER_INTEGER_RE.fullmatch(text):
            return False
        digits = text.lstrip("+-")
        return (len(digits) > 1 and digits.startswith("0")) or len(digits) > 15
    return _normalized_text_looks_like_identifier(text)


def _normalized_text_looks_like_identifier(text: str) -> bool:
    digits = text.lstrip("+-")
    if not ((len(digits) > 1 and digits.startswith("0")) or len(digits) > 15):
        return False
    return _IDENTIFIER_INTEGER_RE.fullmatch(text) is not None


def _update_prepared_metric_stats(
    prepared: list[tuple[str, dict[str, Any] | None]],
    metric_stats: dict[str, dict[str, Any]],
    row: Mapping[str, Any],
    *,
    numeric_values: Mapping[str, float | None],
) -> None:
    """Keep row/sample order while reusing each file's metric columns and counters."""
    for index, (column, stats) in enumerate(prepared):
        text = _normalized_cell_text(row.get(column))
        if not text:
            continue
        if stats is None:
            stats = {"non_null_count": 0, "numeric_count": 0, "sample_values": [], "sample_value_set": set()}
            metric_stats[column] = stats
            prepared[index] = (column, stats)
        stats["non_null_count"] += 1
        identifier = (_normalized_text_looks_like_identifier if type(text) is str else _looks_like_identifier_number)
        if numeric_values.get(column) is not None and not identifier(text):
            stats["numeric_count"] += 1
        _append_metric_sample_text(stats, text)


def _update_metric_stats_from_row(
    metric_stats: dict[str, dict[str, Any]],
    row: Mapping[str, Any],
    *,
    source_columns: tuple[str, ...],
    reserved_columns: tuple[str, ...],
    decimal: str,
    numeric_values: Mapping[str, float | None] | None = None,
) -> None:
    reserved = {
        "source_row_number",
        "source_file",
        "source_sheet",
        "process_datetime",
        "reference",
        *reserved_columns,
    }
    for column in source_columns:
        if column in reserved:
            continue
        text = _display_cell_text(row.get(column))
        if not text:
            continue
        stats = metric_stats.setdefault(
            column,
            {"non_null_count": 0, "numeric_count": 0, "sample_values": [], "sample_value_set": set()},
        )
        stats["non_null_count"] += 1
        parsed_number = (
            numeric_values.get(column)
            if numeric_values is not None and column in numeric_values
            else _parse_tabular_number(text, decimal=decimal)
        )
        if parsed_number is not None and not _looks_like_identifier_number(text):
            stats["numeric_count"] += 1
        _append_metric_sample_text(stats, text)


def _append_metric_sample_text(stats: dict[str, Any], text: str) -> None:
    sample_values = stats["sample_values"]
    if len(sample_values) >= 5:
        return
    sample_value_set = stats.setdefault("sample_value_set", set(sample_values))
    if text not in sample_value_set:
        sample_values.append(text)
        sample_value_set.add(text)


def _legacy_filter_csv_summary_by_group_keys(dataframe, columns, selected_keys):
    from metroliza.tabular.csv_summary_utils import filter_csv_summary_by_group_keys

    return filter_csv_summary_by_group_keys(dataframe, columns, selected_keys)


def _raise_if_tabular_load_cancelled(cancel_check: TabularCancelCheck | None) -> None:
    if cancel_check is not None and cancel_check():
        raise TabularLoadCancelled("CSV/Excel loading was canceled.")


def _emit_tabular_load_progress(
    progress_callback: TabularProgressCallback | None,
    **payload: Any,
) -> None:
    if progress_callback is None:
        return
    progress_callback(dict(payload))


def _sqlite_date_filter_source_columns(
    dataframe: pd.DataFrame,
    columns: tuple[str, ...],
    *,
    timestamp_field: str | None,
) -> set[str]:
    candidates: set[str] = set()
    for column in columns:
        if column not in dataframe.columns:
            continue
        column_key = column.casefold()
        if column == timestamp_field:
            candidates.add(column)
            continue
        if not any(token in column_key for token in ("date", "time", "timestamp", "created", "updated")):
            continue
        if _looks_like_timestamp_column(dataframe[column]):
            candidates.add(column)
    return candidates


def _sqlite_date_filter_storage_columns(
    source_columns: tuple[str, ...],
    date_filter_source_columns: set[str],
    table_columns: tuple[str, ...],
) -> dict[str, str]:
    used = {column.casefold() for column in table_columns}
    storage_columns: dict[str, str] = {}
    for column in source_columns:
        if column not in date_filter_source_columns:
            continue
        base = f"__date_filter_{_safe_column_name(column, fallback='column')}"
        candidate = base
        suffix = 1
        while candidate.casefold() in used:
            suffix += 1
            candidate = f"{base}_{suffix}"
        used.add(candidate.casefold())
        storage_columns[column] = candidate
    return storage_columns


def _sqlite_numeric_filter_storage_columns(
    source_columns: tuple[str, ...],
    table_columns: tuple[str, ...],
) -> dict[str, str]:
    used = {column.casefold() for column in table_columns}
    storage_columns: dict[str, str] = {}
    for column in source_columns:
        base = f"__numeric_filter_{_safe_column_name(column, fallback='column')}"
        candidate = base
        suffix = 1
        while candidate.casefold() in used:
            suffix += 1
            candidate = f"{base}_{suffix}"
        used.add(candidate.casefold())
        storage_columns[column] = candidate
    return storage_columns


def _sqlite_datetime_text(series: pd.Series) -> pd.Series:
    text = series.dt.strftime("%Y-%m-%d %H:%M:%S")
    return text.where(series.notna(), None)


def _create_sqlite_table(
    connection: sqlite3.Connection,
    table_name: str,
    columns: tuple[str, ...],
    *,
    numeric_columns: tuple[str, ...] = (),
) -> None:
    column_defs = []
    numeric_column_set = set(numeric_columns)
    for column in columns:
        if column == "source_row_number":
            column_defs.append(f"{_quote_identifier(column)} INTEGER")
        elif column in numeric_column_set:
            column_defs.append(f"{_quote_identifier(column)} REAL")
        else:
            column_defs.append(f"{_quote_identifier(column)} TEXT")
    connection.execute(
        f"CREATE TABLE {_quote_identifier(table_name)} ({', '.join(column_defs)})"
    )


def _create_sqlite_indexes(
    connection: sqlite3.Connection,
    table_name: str,
    columns: tuple[str, ...],
) -> None:
    seen: set[str] = set()
    created = False
    for column in columns:
        if column not in seen:
            seen.add(column)
        else:
            continue
        index_name = f"idx_{_safe_column_name(table_name, fallback='table')}_{_safe_column_name(column, fallback='column')}"
        connection.execute(
            f"CREATE INDEX IF NOT EXISTS {_quote_identifier(index_name)} "
            f"ON {_quote_identifier(table_name)} ({_quote_identifier(column)})"
        )
        created = True
    if created:
        connection.execute("PRAGMA optimize")


def _create_sqlite_grouping_indexes(
    connection: sqlite3.Connection,
    table_name: str,
    columns: tuple[str, ...],
) -> None:
    seen: set[str] = set()
    created = False
    for column in columns:
        if column in seen:
            continue
        seen.add(column)
        index_name = (
            f"idx_{_safe_column_name(table_name, fallback='table')}_"
            f"group_{_safe_column_name(column, fallback='column')}"
        )
        connection.execute(
            f"CREATE INDEX IF NOT EXISTS {_quote_identifier(index_name)} "
            f"ON {_quote_identifier(table_name)} ({_sqlite_normalized_value_expr(column)})"
        )
        created = True
    if created:
        try:
            connection.execute("PRAGMA optimize")
        except sqlite3.OperationalError as exc:
            # The index already exists. Another writer can defer SQLite's statistics refresh.
            code = getattr(exc, "sqlite_errorcode", 0) & 0xff
            if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise


def _update_metric_stats(
    metric_stats: dict[str, dict[str, Any]],
    dataframe: pd.DataFrame,
    *,
    source_columns: tuple[str, ...],
    reserved_columns: tuple[str, ...],
) -> None:
    reserved = {
        "source_row_number",
        "source_file",
        "source_sheet",
        "process_datetime",
        "reference",
        *reserved_columns,
    }
    for column in source_columns:
        if column in reserved or column not in dataframe.columns:
            continue
        values = dataframe[column].dropna()
        if values.empty:
            continue
        stats = metric_stats.setdefault(
            column,
            {"non_null_count": 0, "numeric_count": 0, "sample_values": [], "sample_value_set": set()},
        )
        if pd.api.types.is_numeric_dtype(values):
            non_null_count = int(len(values.index))
            stats["non_null_count"] += non_null_count
            stats["numeric_count"] += non_null_count
            _append_metric_sample_values(stats, values)
            continue

        text_values = values.astype(str).str.strip()
        non_blank_mask = text_values != ""
        if not bool(non_blank_mask.any()):
            continue
        values = values[non_blank_mask]
        numeric_values = pd.to_numeric(values, errors="coerce")
        stats["non_null_count"] += int(len(values.index))
        stats["numeric_count"] += int(numeric_values.notna().sum())
        _append_metric_sample_values(stats, values)


def _append_metric_sample_values(stats: dict[str, Any], values: pd.Series) -> None:
    sample_values = stats["sample_values"]
    if len(sample_values) >= 5:
        return
    sample_value_set = stats.setdefault("sample_value_set", set(sample_values))
    for value in values:
        text = str(value)
        if text not in sample_value_set:
            sample_values.append(text)
            sample_value_set.add(text)
        if len(sample_values) >= 5:
            return


def _metric_candidates_from_stats(
    metric_stats: dict[str, dict[str, Any]],
    *,
    numeric_threshold: float,
    min_numeric_count: int,
    column_types: Mapping[str, str] | None = None,
) -> tuple[ProductionMetricCandidate, ...]:
    candidates: list[ProductionMetricCandidate] = []
    for column, stats in metric_stats.items():
        kind = (column_types or {}).get(column)
        non_null_count = int(stats.get("non_null_count") or 0)
        numeric_count = int(stats.get("numeric_count") or 0)
        if non_null_count <= 0 or kind == "text":
            continue
        numeric_ratio = numeric_count / non_null_count
        if kind == "number" and numeric_count == 0:
            continue
        if kind != "number" and (numeric_count < int(min_numeric_count) or numeric_ratio < float(numeric_threshold)):
            continue
        warning_flags = ("contains_non_numeric_values",) if numeric_count < non_null_count else ()
        candidates.append(
            ProductionMetricCandidate(
                field_name=column,
                display_label=_display_label_from_column(column),
                source_kind="fixed",
                non_null_count=non_null_count,
                numeric_count=numeric_count,
                numeric_ratio=round(numeric_ratio, 4),
                sample_values=tuple(stats.get("sample_values") or ()),
                warning_flags=warning_flags,
            )
        )
    return tuple(sorted(candidates, key=lambda item: item.display_label.lower()))


def _invalid_numeric_counts(metric_stats, types_by_column, diagnostics):
    counts = {column: stats["non_null_count"] - stats["numeric_count"]
              for column, stats in metric_stats.items()}
    for column, kind in types_by_column.items():
        count = counts.get(column, 0)
        if kind == "number" and count:
            diagnostics.append(ProductionAnalyticsDiagnostic(
                severity="warning", code="tabular_number_override_invalid_values",
                message=f"{column}: {count} wartości bez poprawnej liczby.",
                context={"column": column, "invalid_count": count},
            ))
    return counts


def build_tabular_grouping_dataframe(
    dataframe: pd.DataFrame,
    *,
    selector_columns: tuple[str, ...] | list[str] | None = None,
) -> pd.DataFrame:
    """Build DataGrouping-compatible rows from a normalized CSV/Excel analytics frame."""

    columns = ["REPORT_ID", "REFERENCE", "DATE", "SAMPLE_NUMBER", "PART_NAME", "FILENAME"]
    if not isinstance(dataframe, pd.DataFrame) or dataframe.empty:
        return pd.DataFrame(columns=columns)

    frame = dataframe.copy().reset_index(drop=True)
    row_numbers = _source_row_numbers(frame)
    row_count = len(frame.index)
    references = _display_series(frame.get("reference"), fallback="", row_count=row_count)
    dates = _date_display_series(frame.get("process_datetime"), len(frame.index))
    filenames = _display_series(frame.get("source_file"), fallback="", row_count=row_count)
    sheet_names = _display_series(frame.get("source_sheet"), fallback="", row_count=row_count)
    source_labels = [
        " | ".join(part for part in (filename, f"Sheet: {sheet}" if sheet else "") if part)
        for filename, sheet in zip(filenames, sheet_names, strict=False)
    ]
    selectors = [
        column
        for column in (selector_columns or ())
        if column in frame.columns
    ]
    if selectors:
        selector_labels = _selector_display_labels(
            frame,
            selectors=tuple(selectors),
            row_numbers=row_numbers,
        )
    else:
        selector_labels = [
            reference if reference else f"Row {row_number}"
            for reference, row_number in zip(references, row_numbers, strict=False)
        ]
    return pd.DataFrame(
        {
            "REPORT_ID": row_numbers,
            "REFERENCE": selector_labels,
            "DATE": dates,
            "SAMPLE_NUMBER": [str(row_number) for row_number in row_numbers],
            "PART_NAME": selector_labels,
            "FILENAME": source_labels,
        },
        columns=columns,
    )


def tabular_source_display_names(source_files: tuple[str | Path, ...] | list[str | Path]) -> tuple[str, ...]:
    """Assign unique path-free labels while reserving every actual basename."""
    names = tuple(Path(source).name or str(source) for source in source_files)
    reserved = {name.casefold() for name in names}
    used = set()
    next_number = {}
    labels = []
    for name in names:
        key = name.casefold()
        label = name
        if key in used:
            path = Path(name)
            number = next_number.get(key, 2)
            while True:
                label = f"{path.stem} ({number}){path.suffix}"
                number += 1
                if label.casefold() not in reserved and label.casefold() not in used:
                    break
            next_number[key] = number
        labels.append(label)
        used.add(label.casefold())
    return tuple(labels)


def tabular_file_group_labels(
    source_files: tuple[str | Path, ...] | list[str | Path],
    *,
    default_group: str = TABULAR_DEFAULT_GROUP,
) -> tuple[tuple[str, str], ...]:
    """Return unique source labels and deterministic stem-based group names."""

    labels: list[tuple[str, str]] = []
    used: set[str] = set()
    sources = source_files or ()
    for source_file, source_name in zip(sources, tabular_source_display_names(sources), strict=True):
        path = Path(source_file)
        base_label = path.stem.strip() or source_name.strip() or "File"
        if base_label.casefold() == default_group.casefold():
            base_label = f"{default_group} file"
        candidate = base_label
        suffix = 2
        while candidate.casefold() in used:
            candidate = f"{base_label} {suffix}"
            suffix += 1
        used.add(candidate.casefold())
        labels.append((source_name, candidate))
    return tuple(labels)


def build_tabular_file_grouping_dataframe(
    dataframe: pd.DataFrame | None = None,
    *,
    source_files: tuple[str | Path, ...] | list[str | Path] | None = None,
    source_snapshots: tuple[TabularSourceSnapshot, ...] | list[TabularSourceSnapshot] | None = None,
    default_group: str = TABULAR_DEFAULT_GROUP,
) -> pd.DataFrame:
    """Build manual grouping rows that assign each CSV Summary row to its source file."""

    columns = ["REPORT_ID", "GROUP"]
    snapshots = tuple(source_snapshots or ())
    if snapshots:
        labels = tabular_file_group_labels(
            tuple(snapshot.path or snapshot.name for snapshot in snapshots),
            default_group=default_group,
        )
        report_ids: list[int] = []
        groups: list[str] = []
        next_report_id = 1
        for snapshot, (_source_name, group_label) in zip(snapshots, labels, strict=False):
            row_count = max(0, int(snapshot.row_count or 0))
            if row_count:
                report_ids.extend(range(next_report_id, next_report_id + row_count))
                groups.extend([group_label] * row_count)
            next_report_id += row_count
        return pd.DataFrame({"REPORT_ID": report_ids, "GROUP": groups}, columns=columns)

    if not isinstance(dataframe, pd.DataFrame) or dataframe.empty or "source_file" not in dataframe.columns:
        return pd.DataFrame(columns=columns)

    frame = dataframe.loc[:, ["source_file"]].copy().reset_index(drop=True)
    row_numbers = _source_row_numbers(dataframe.reset_index(drop=True))
    source_names = _display_series(frame.get("source_file"), fallback="File", row_count=len(frame.index))
    ordered_sources = tuple(dict.fromkeys(source_names))
    source_file_order = tuple(source_files or ordered_sources)
    labels_by_source = {
        source_name: group_label
        for source_name, group_label in tabular_file_group_labels(
            source_file_order,
            default_group=default_group,
        )
    }
    groups = [
        labels_by_source.get(source_name, labels_by_source.get(Path(source_name).name, "File"))
        for source_name in source_names
    ]
    return pd.DataFrame({"REPORT_ID": row_numbers, "GROUP": groups}, columns=columns)


def _selector_display_labels(
    frame: pd.DataFrame,
    *,
    selectors: tuple[str, ...],
    row_numbers: list[int],
) -> list[str]:
    if not selectors:
        return [f"Row {row_number}" for row_number in row_numbers]
    labels = pd.Series("", index=frame.index, dtype="string")
    for column in selectors:
        values = frame[column].where(~frame[column].isna(), "").astype(str).str.strip()
        values = values.mask(values == "", "")
        has_label = labels.str.len().fillna(0).gt(0)
        has_value = values.str.len().fillna(0).gt(0)
        labels = labels.mask(has_label & has_value, labels + " | " + values)
        labels = labels.mask(~has_label & has_value, values)
    fallback = pd.Series(
        [f"Row {row_number}" for row_number in row_numbers],
        index=frame.index,
        dtype="string",
    )
    selector_labels = labels.where(labels.str.len().fillna(0).gt(0), fallback).tolist()
    return [str(label) for label in selector_labels]


def apply_tabular_row_filter(
    dataframe: pd.DataFrame,
    *,
    filter_columns: tuple[str, ...] | list[str] | None = None,
    selected_filter_keys: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | None = None,
    column_filters: tuple[TabularColumnFilter, ...] | list[TabularColumnFilter] | None = None,
    row_filter_expression: str | None = None,
    row_filter_aliases: Mapping[str, str] | None = None,
    required_columns: tuple[str, ...] | list[str] | None = None,
) -> TabularFilterResult:
    """Filter normalized CSV/Excel analytics rows by selected column-value keys."""

    if not isinstance(dataframe, pd.DataFrame):
        return TabularFilterResult(dataframe=pd.DataFrame())

    input_count = int(len(dataframe.index))
    normalized_column_filters = _normalized_tabular_column_filters(dataframe, column_filters)
    raw_expression = str(row_filter_expression or "").strip()
    columns = tuple(column for column in (filter_columns or ()) if column in dataframe.columns)
    selected_keys = tuple(
        tuple(str(part) for part in key)
        for key in (selected_filter_keys or ())
        if isinstance(key, (list, tuple)) and len(key) == len(columns)
    )
    if normalized_column_filters or raw_expression:
        mask = pd.Series(True, index=dataframe.index)
        for column_filter in normalized_column_filters:
            column_mask = pd.Series(True, index=dataframe.index)
            if column_filter.selected_values:
                selected_values = set(column_filter.selected_values)
                column_values = _normalized_tabular_filter_series(dataframe[column_filter.column])
                column_mask &= column_values.isin(selected_values)
            if column_filter.has_date_filter:
                column_mask &= _tabular_date_filter_mask(dataframe[column_filter.column], column_filter)
            if column_filter.has_numeric_filter:
                column_mask &= _tabular_numeric_filter_mask(dataframe[column_filter.column], column_filter)
            mask &= column_mask.fillna(False)
        if raw_expression:
            if _parse_grouping_filter_expression is None:
                raise RuntimeError(
                    "CSV/Excel row filter expressions require "
                    "metroliza.shared.grouping_filter_core.parse_filter_expression."
                )
            parsed_expression = _parse_grouping_filter_expression(
                raw_expression,
                dataframe.columns,
                aliases=row_filter_aliases,
            )
            mask &= parsed_expression.mask(dataframe).fillna(False)
        if columns and selected_keys:
            grouped = _legacy_filter_csv_summary_by_group_keys(dataframe, columns, selected_keys)
            mask &= dataframe.index.isin(grouped.index)
        filtered = dataframe.loc[mask].copy()
        output_count = int(len(filtered.index))
        context: dict[str, Any] = {
            "input_row_count": input_count,
            "output_row_count": output_count,
        }
        if normalized_column_filters:
            context["column_filters"] = [
                {
                    "column": item.column,
                    "selected_value_count": len(item.selected_values),
                    "date_mode": item.date_mode,
                    "date_from": item.date_from,
                    "date_to": item.date_to,
                    "date_operator": item.date_operator,
                    "date_value": item.date_value,
                    "numeric_operator": item.numeric_operator,
                    "numeric_value": _parse_tabular_filter_number(item.numeric_value),
                }
                for item in normalized_column_filters
            ]
        if raw_expression:
            context["row_filter_expression"] = raw_expression
        if columns and selected_keys:
            context["filter_columns"] = list(columns)
            context["selected_filter_count"] = len(selected_keys)
        diagnostic = ProductionAnalyticsDiagnostic(
            severity="info",
            code="tabular_filters_applied",
            message=f"CSV/Excel row filter reduced rows from {input_count} to {output_count}.",
            context=context,
        )
        return TabularFilterResult(
            dataframe=_project_tabular_dataframe(filtered, required_columns).reset_index(drop=True),
            diagnostics=(diagnostic,),
            applied=True,
            input_row_count=input_count,
            output_row_count=output_count,
        )

    if not columns or not selected_keys:
        return TabularFilterResult(
            dataframe=_project_tabular_dataframe(dataframe, required_columns),
            applied=False,
            input_row_count=input_count,
            output_row_count=input_count,
        )

    filtered = _legacy_filter_csv_summary_by_group_keys(dataframe, columns, selected_keys)
    output_count = int(len(filtered.index))
    diagnostic = ProductionAnalyticsDiagnostic(
        severity="info",
        code="tabular_filters_applied",
        message=f"CSV/Excel row filter reduced rows from {input_count} to {output_count}.",
        context={
            "filter_columns": list(columns),
            "selected_filter_count": len(selected_keys),
            "input_row_count": input_count,
            "output_row_count": output_count,
        },
    )
    return TabularFilterResult(
        dataframe=_project_tabular_dataframe(filtered, required_columns).reset_index(drop=True),
        diagnostics=(diagnostic,),
        applied=True,
        input_row_count=input_count,
        output_row_count=output_count,
    )


def materialize_tabular_dataframe(
    loaded: TabularAnalyticsLoadResult,
    *,
    filter_columns: tuple[str, ...] | list[str] | None = None,
    selected_filter_keys: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | None = None,
    column_filters: tuple[TabularColumnFilter, ...] | list[TabularColumnFilter] | None = None,
    row_filter_expression: str | None = None,
    row_filter_aliases: Mapping[str, str] | None = None,
    required_columns: tuple[str, ...] | list[str] | None = None,
    typed_scope: TabularTypedFilterScope | None = None,
    progress_callback: TabularProgressCallback | None = None,
    cancel_check: TabularCancelCheck | None = None,
) -> TabularFilterResult:
    """Return rows for analytics, using SQLite pushdown when the load result has a store."""

    if typed_scope is not None:
        from metroliza.tabular.tabular_typed_filter import TYPED_FILTER_COMBINATION

        if any((filter_columns, selected_filter_keys, column_filters, row_filter_expression)):
            raise ValueError(TYPED_FILTER_COMBINATION)
        typed_scope.require_loaded(loaded)
        store = loaded.sqlite_store
        if store is None:
            dataframe = _project_tabular_dataframe(typed_scope.filter_memory_frame(), required_columns)
            input_count = len(loaded.dataframe.index)
        else:
            query = typed_scope.query(required_columns)
            with typed_scope.read_connection(loaded, cancel_check=cancel_check) as connection:
                rows = _read_analysis_rows(store, query, progress_callback, cancel_check, connection=connection)
                dataframe = pd.DataFrame(rows, columns=query.columns)
            dataframe = _restore_sqlite_dataframe(dataframe, metric_columns=store.metric_columns)
            input_count = store.row_count
        return TabularFilterResult(
            dataframe=dataframe,
            diagnostics=(ProductionAnalyticsDiagnostic(
                severity="info", code="tabular_typed_filter_applied",
                message="Applied the typed CSV/Excel row filter.",
                context={"input_row_count": input_count, "output_row_count": len(dataframe.index)},
            ),),
            applied=True, input_row_count=input_count, output_row_count=len(dataframe.index),
        )

    if loaded.sqlite_store is None:
        return apply_tabular_row_filter(
            loaded.dataframe,
            filter_columns=filter_columns,
            selected_filter_keys=selected_filter_keys,
            column_filters=column_filters,
            row_filter_expression=row_filter_expression,
            row_filter_aliases=row_filter_aliases or loaded.column_mapping,
            required_columns=required_columns,
        )

    normalized_filters = _normalized_tabular_column_filters_for_columns(loaded.sqlite_store.columns, column_filters)
    raw_expression = str(row_filter_expression or "").strip()
    legacy_columns = tuple(
        column for column in (filter_columns or ()) if column in loaded.sqlite_store.columns
    )
    legacy_keys = tuple(
        tuple(str(part) for part in key)
        for key in (selected_filter_keys or ())
        if isinstance(key, (list, tuple)) and len(key) == len(legacy_columns)
    )
    is_applied = bool(normalized_filters or raw_expression or (legacy_columns and legacy_keys))
    dataframe = loaded.sqlite_store.read_dataframe(
        filter_columns=legacy_columns, selected_filter_keys=legacy_keys,
        column_filters=normalized_filters,
        grouping_filter_expression=raw_expression,
        grouping_filter_aliases=row_filter_aliases or loaded.column_mapping,
        columns=required_columns, progress_callback=progress_callback, cancel_check=cancel_check,
    )
    input_count = int(loaded.sqlite_store.row_count)
    output_count = int(len(dataframe.index))
    diagnostics: tuple[ProductionAnalyticsDiagnostic, ...] = ()
    if is_applied:
        context: dict[str, Any] = {
            "input_row_count": input_count,
            "output_row_count": output_count,
        }
        if normalized_filters:
            context["column_filters"] = [
                {
                    "column": item.column,
                    "selected_value_count": len(item.selected_values),
                    "date_mode": item.date_mode,
                    "date_from": item.date_from,
                    "date_to": item.date_to,
                    "date_operator": item.date_operator,
                    "date_value": item.date_value,
                    "numeric_operator": item.numeric_operator,
                    "numeric_value": _parse_tabular_filter_number(item.numeric_value),
                }
                for item in normalized_filters
            ]
        if raw_expression:
            context["row_filter_expression"] = raw_expression
        if not normalized_filters and legacy_columns and legacy_keys:
            context["filter_columns"] = list(legacy_columns)
            context["selected_filter_count"] = len(legacy_keys)
        diagnostics = (
            ProductionAnalyticsDiagnostic(
                severity="info",
                code="tabular_filters_applied",
                message=f"CSV/Excel row filter reduced rows from {input_count} to {output_count}.",
                context=context,
            ),
        )
    return TabularFilterResult(
        dataframe=dataframe.reset_index(drop=True),
        diagnostics=diagnostics,
        applied=is_applied,
        input_row_count=input_count,
        output_row_count=output_count,
    )


def materialize_tabular_rows(
    loaded: TabularAnalyticsLoadResult,
    *,
    filter_columns: tuple[str, ...] | list[str] | None = None,
    selected_filter_keys: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | None = None,
    column_filters: tuple[TabularColumnFilter, ...] | list[TabularColumnFilter] | None = None,
    row_filter_expression: str | None = None,
    row_filter_aliases: Mapping[str, str] | None = None,
    required_columns: tuple[str, ...] | list[str] | None = None,
    progress_callback: TabularProgressCallback | None = None,
    cancel_check: TabularCancelCheck | None = None,
) -> TabularFilterResult:
    """Materialize filtered runtime rows without importing pandas.

    ``materialize_tabular_dataframe`` remains the explicit compatibility adapter for
    analytics implementations that still require a pandas DataFrame.
    """

    store = loaded.sqlite_store
    if store is None:
        if loaded.row_table is not None and not any(
            (
                filter_columns,
                selected_filter_keys,
                column_filters,
                str(row_filter_expression or "").strip(),
            )
        ):
            table = loaded.row_table
            if required_columns is not None:
                columns = _normalized_tabular_required_columns(table.columns, required_columns)
                table = table[columns]
            return TabularFilterResult(
                dataframe=table,
                input_row_count=len(table),
                output_row_count=len(table),
            )
        raise RuntimeError(
            "Pandas-free tabular materialization requires a TabularSqliteStore; "
            "use materialize_tabular_dataframe for a legacy in-memory DataFrame load."
        )

    normalized_filters = _normalized_tabular_column_filters_for_columns(
        store.columns,
        column_filters,
    )
    raw_expression = str(row_filter_expression or "").strip()
    legacy_columns = tuple(column for column in (filter_columns or ()) if column in store.columns)
    legacy_keys = tuple(
        tuple(str(part) for part in key)
        for key in (selected_filter_keys or ())
        if isinstance(key, (list, tuple)) and len(key) == len(legacy_columns)
    )
    is_applied = bool(normalized_filters or raw_expression or (legacy_columns and legacy_keys))
    scope = store.query_scope(
        filter_columns=legacy_columns, selected_filter_keys=legacy_keys,
        column_filters=normalized_filters,
        grouping_filter_expression=raw_expression, grouping_filter_aliases=row_filter_aliases or loaded.column_mapping,
        columns=required_columns,
    )
    rows = _read_analysis_rows(store, scope, progress_callback, cancel_check)
    table = _restore_sqlite_row_table(RowTable(rows=tuple(rows), columns=scope.columns), metric_columns=store.metric_columns)
    input_count = int(store.row_count)
    output_count = len(table)
    diagnostics: tuple[ProductionAnalyticsDiagnostic, ...] = ()
    if is_applied:
        diagnostics = (
            ProductionAnalyticsDiagnostic(
                severity="info",
                code="tabular_filters_applied",
                message=(
                    f"CSV/Excel row filter reduced rows from {input_count} to {output_count}."
                ),
                context={
                    "input_row_count": input_count,
                    "output_row_count": output_count,
                    **(
                        {"row_filter_expression": raw_expression}
                        if raw_expression
                        else {}
                    ),
                },
            ),
        )
    return TabularFilterResult(
        dataframe=table,
        diagnostics=diagnostics,
        applied=is_applied,
        input_row_count=input_count,
        output_row_count=output_count,
    )


def count_tabular_materialized_rows(
    loaded: TabularAnalyticsLoadResult,
    *,
    filter_columns: tuple[str, ...] | list[str] | None = None,
    selected_filter_keys: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | None = None,
    column_filters: tuple[TabularColumnFilter, ...] | list[TabularColumnFilter] | None = None,
    row_filter_expression: str | None = None,
    row_filter_aliases: Mapping[str, str] | None = None,
) -> int:
    """Count rows matching CSV Summary filters without loading every row when possible."""

    if loaded.sqlite_store is not None:
        return loaded.sqlite_store.count_rows(
            filter_columns=filter_columns,
            selected_filter_keys=selected_filter_keys,
            column_filters=column_filters,
            grouping_filter_expression=str(row_filter_expression or "").strip(),
            grouping_filter_aliases=row_filter_aliases or loaded.column_mapping,
        )
    return int(
        len(
            apply_tabular_row_filter(
                loaded.dataframe,
                filter_columns=filter_columns,
                selected_filter_keys=selected_filter_keys,
                column_filters=column_filters,
                row_filter_expression=row_filter_expression,
                row_filter_aliases=row_filter_aliases or loaded.column_mapping,
            ).dataframe.index
        )
    )


def cleanup_tabular_load_result(loaded: TabularAnalyticsLoadResult | None) -> None:
    """Remove temporary files owned by a tabular load result."""

    if loaded is not None and loaded.sqlite_store is not None:
        loaded.sqlite_store.cleanup()


def tabular_load_result_row_count(loaded: TabularAnalyticsLoadResult | None) -> int:
    if loaded is None:
        return 0
    if loaded.row_count is not None:
        return int(loaded.row_count)
    if loaded.sqlite_store is not None:
        return int(loaded.sqlite_store.row_count)
    return int(len(loaded.dataframe.index))


def _normalized_tabular_column_filters(
    dataframe: pd.DataFrame,
    column_filters: tuple[TabularColumnFilter, ...] | list[TabularColumnFilter] | None,
) -> tuple[TabularColumnFilter, ...]:
    return _normalized_tabular_column_filters_for_columns(dataframe.columns, column_filters)


def _normalized_tabular_column_filters_for_columns(
    columns,
    column_filters: tuple[TabularColumnFilter, ...] | list[TabularColumnFilter] | None,
) -> tuple[TabularColumnFilter, ...]:
    column_lookup = {str(column) for column in columns}
    normalized: list[TabularColumnFilter] = []
    seen: set[str] = set()
    for item in column_filters or ():
        if not isinstance(item, TabularColumnFilter):
            continue
        column = str(item.column or "").strip()
        if column not in column_lookup or column in seen:
            continue
        selected_values = tuple(
            dict.fromkeys(
                (str(value).strip() if value is not None else "") or "(blank)"
                for value in item.selected_values
            )
        )
        date_mode = item.date_mode if item.date_mode in {"from", "to", "between"} else "any"
        date_operator = str(item.date_operator or "").strip()
        date_operator = _SQLITE_DATE_OPERATOR_SQL.get(date_operator.casefold(), date_operator)
        if date_operator not in _TABULAR_DATE_OPERATORS:
            date_operator = None
        numeric_operator = str(item.numeric_operator or "").strip()
        numeric_operator = _SQLITE_NUMBER_OPERATOR_SQL.get(numeric_operator.casefold(), numeric_operator)
        if numeric_operator not in _TABULAR_NUMERIC_OPERATORS:
            numeric_operator = None
        numeric_value = _parse_tabular_filter_number(item.numeric_value)
        normalized_filter = TabularColumnFilter(
            column=column,
            selected_values=selected_values,
            date_mode=date_mode,
            date_from=str(item.date_from or "").strip() or None,
            date_to=str(item.date_to or "").strip() or None,
            date_operator=date_operator,
            date_value=str(item.date_value or "").strip() or None,
            numeric_operator=numeric_operator,
            numeric_value=numeric_value,
        )
        if normalized_filter.is_active:
            normalized.append(normalized_filter)
            seen.add(column)
    return tuple(normalized)


def _normalized_tabular_required_columns(
    available_columns,
    required_columns: tuple[str, ...] | list[str] | None,
) -> tuple[str, ...]:
    available = tuple(str(column) for column in available_columns)
    if required_columns is None:
        return available
    available_lookup = set(available)
    selected = tuple(
        dict.fromkeys(str(column) for column in required_columns if str(column) in available_lookup)
    )
    return selected or available


def _project_tabular_dataframe(
    dataframe: pd.DataFrame,
    required_columns: tuple[str, ...] | list[str] | None,
) -> pd.DataFrame:
    if required_columns is None:
        return dataframe.copy()
    columns = _normalized_tabular_required_columns(dataframe.columns, required_columns)
    return dataframe.loc[:, list(columns)].copy()


def _restore_sqlite_dataframe(
    dataframe: pd.DataFrame,
    *,
    metric_columns: tuple[str, ...] = (),
) -> pd.DataFrame:
    if hasattr(dataframe, "columns") and hasattr(dataframe, "rows") and not hasattr(dataframe, "index"):
        dataframe = pd.DataFrame(list(dataframe.rows), columns=list(dataframe.columns))
    if "process_datetime" in dataframe.columns:
        dataframe["process_datetime"] = pd.to_datetime(
            dataframe["process_datetime"],
            errors="coerce",
            utc=True,
        )
    if "source_row_number" in dataframe.columns:
        dataframe["source_row_number"] = pd.to_numeric(
            dataframe["source_row_number"],
            errors="coerce",
        ).astype("Int64")
    for column in metric_columns:
        if column in dataframe.columns:
            dataframe[column] = pd.to_numeric(dataframe[column], errors="coerce")
    return dataframe


def _restore_sqlite_row_table(
    table: RowTable,
    *,
    metric_columns: tuple[str, ...] = (),
) -> RowTable:
    """Restore SQLite storage types without crossing the pandas adapter boundary."""

    process_position = (
        table.columns.index("process_datetime") if "process_datetime" in table.columns else None
    )
    row_number_position = (
        table.columns.index("source_row_number") if "source_row_number" in table.columns else None
    )
    metric_positions = {
        table.columns.index(column)
        for column in metric_columns
        if column in table.columns
    }
    restored_rows: list[tuple[Any, ...]] = []
    for row in table.rows:
        restored = list(row)
        if process_position is not None:
            restored[process_position] = _parse_tabular_datetime(restored[process_position])
        if row_number_position is not None and restored[row_number_position] is not None:
            try:
                restored[row_number_position] = int(restored[row_number_position])
            except (TypeError, ValueError):
                restored[row_number_position] = None
        for position in metric_positions:
            restored[position] = _parse_tabular_number(restored[position])
        restored_rows.append(tuple(restored))
    return RowTable(rows=tuple(restored_rows), columns=tuple(table.columns))


def _legacy_preview_if_pandas_is_already_loaded(table: RowTable) -> Any:
    """Preserve the historical preview type only for explicit pandas consumers.

    Production startup does not import pandas. Development callers that already imported
    pandas keep the legacy ``.dataframe`` view while ``.row_table`` remains canonical.
    """

    if "pandas" not in sys.modules:
        return table
    dataframe = pd.DataFrame(list(table.rows), columns=list(table.columns))
    return _restore_sqlite_dataframe(dataframe)


def _count_sqlite_source_id_chunks(connection, table_name, row_column, row_ids, filter_clause, filter_params):
    """Retain the parameterized count path for custom stores."""
    total = 0
    for start in range(0, len(row_ids), 900):
        chunk = row_ids[start : start + 900]
        placeholders = ", ".join("?" for _ in chunk)
        row_clause = f"{row_column} IN ({placeholders})"
        where_parts = [part for part in (filter_clause, row_clause) if part]
        query = f"SELECT COUNT(*) FROM {_quote_identifier(table_name)} WHERE {' AND '.join(where_parts)}"
        total += int(connection.execute(query, [*filter_params, *chunk]).fetchone()[0] or 0)
    return total


# Bound the complete selection going into the in-memory analysis engines. The
# row ceiling leaves space for a header in a single worksheet. Width and text
# have separate budgets so a small row count cannot admit an arbitrarily wide table.
TABULAR_ANALYSIS_MAX_ROWS = 1_048_575
TABULAR_ANALYSIS_MAX_CELLS = 8_000_000
TABULAR_ANALYSIS_MAX_TEXT_BYTES = 256 * 1024 * 1024


@dataclass
class _AnalysisBudget:
    width: int
    rows: int = 0
    text_bytes: int = 0

    @property
    def row_limit(self) -> int:
        return min(TABULAR_ANALYSIS_MAX_ROWS, TABULAR_ANALYSIS_MAX_CELLS // max(1, self.width))

    def check_rows(self, count: int) -> None:
        if count > self.row_limit:
            raise ValueError(
                f"CSV/Excel analysis allows {self.row_limit:,} rows at {self.width:,} columns. "
                "Filter the rows or select fewer columns before running again."
            )

    def include(self, count: int, values: Iterable[Any]) -> None:
        self.rows += count
        self.check_rows(self.rows)
        self.text_bytes += sum(len(value.encode("utf-8")) for value in values if isinstance(value, str))
        if self.text_bytes > TABULAR_ANALYSIS_MAX_TEXT_BYTES:
            raise ValueError(
                f"CSV/Excel analysis exceeds {TABULAR_ANALYSIS_MAX_TEXT_BYTES:,} bytes of text. "
                "Filter the rows or omit large text columns before running again."
            )


def _read_analysis_rows(
    store: TabularSqliteStore,
    scope: QueryScope,
    progress_callback: TabularProgressCallback | None,
    cancel_check: TabularCancelCheck | None,
    *,
    connection: sqlite3.Connection | None = None,
) -> list[tuple[Any, ...]]:
    """Keep the original projection and one cursor, including typed filter bindings."""
    from contextlib import closing, nullcontext
    from itertools import chain

    budget = _AnalysisBudget(len(scope.columns))
    batch_size = min(TABULAR_SQLITE_CHUNK_ROWS, 4096, max(1, 65_536 // budget.width))
    rows: list[tuple[Any, ...]] = []
    _raise_if_tabular_load_cancelled(cancel_check)
    manager = sqlite_connection_scope(store.path) if connection is None else nullcontext(connection)
    with manager as reader:
        if connection is None and cancel_check is not None:
            reader.set_progress_handler(lambda: int(cancel_check()), 1000)
        if store.row_count > budget.row_limit:
            _emit_tabular_load_progress(progress_callback, stage="counting")
            budget.check_rows(count_query_scope_rows(store.path, scope, connection=reader))
        batches = iter_query_scope_batches(store.path, scope, batch_size=batch_size, connection=reader)
        with closing(batches):
            for batch in batches:
                budget.include(batch.row_count, chain.from_iterable(batch.rows))
                rows.extend(batch.rows)
                _emit_tabular_load_progress(progress_callback, stage="selected", rows_loaded=len(rows))
                _raise_if_tabular_load_cancelled(cancel_check)
    return rows


class _SampleMoments:
    """Exact sums in a common binary unit, with no retained measurements."""

    def __init__(self) -> None:
        self.n = 0
        self.denominator = 1
        self.total = 0
        self.squares = 0

    def step(self, value: float | None) -> None:
        if value is None:
            return
        numerator, denominator = value.as_integer_ratio()
        # Binary floats have power-of-two denominators. Rescale *before*
        # summing so subtracting the squared mean loses no low-order bits.
        if denominator > self.denominator:
            factor = denominator // self.denominator
            self.total *= factor
            self.squares *= factor ** 2
            self.denominator = denominator
        units = numerator * (self.denominator // denominator)
        self.n += 1
        self.total += units
        self.squares += units * units

    def finalize(self) -> str:
        # SQLite aggregate callbacks return one scalar per metric.
        return json.dumps(self.result(), allow_nan=False)

    def result(self) -> tuple[float | None, float | None]:
        from decimal import Context, Decimal, localcontext

        if not self.n:
            return None, None
        mean = self.total / (self.n * self.denominator)
        stddev = None
        if self.n > 1:
            numerator = self.n * self.squares - self.total ** 2
            denominator = self.n * (self.n - 1) * self.denominator ** 2
            # The variance can exceed float range even for a representable SD.
            with localcontext(Context(prec=40)):
                spread = float((Decimal(numerator) / denominator).sqrt())
            if math.isfinite(spread):
                stddev = spread
        return mean, stddev


def _sqlite_like_pattern(
    value: str,
    *,
    match_mode: str = "contains",
    casefold: bool = True,
) -> str:
    text = str(value or "")
    if casefold:
        text = text.casefold()
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    if match_mode == "starts_with":
        return f"{escaped}%"
    if match_mode == "ends_with":
        return f"%{escaped}"
    return f"%{escaped}%"


def _sqlite_group_key_predicate(
    columns: tuple[str, ...],
    selected_keys: tuple[tuple[str, ...], ...],
    params: list[Any],
) -> str:
    if len(columns) == 1:
        expression = _sqlite_normalized_value_expr(columns[0])
        values = [str(key[0]) for key in selected_keys]
        clauses: list[str] = []
        for start in range(0, len(values), 900):
            chunk = values[start : start + 900]
            placeholders = ", ".join("?" for _value in chunk)
            clauses.append(f"{expression} IN ({placeholders})")
            params.extend(chunk)
        return f"({' OR '.join(clauses)})"

    key_clauses: list[str] = []
    for key in selected_keys:
        parts = []
        for column, value in zip(columns, key, strict=False):
            parts.append(f"{_sqlite_normalized_value_expr(column)} = ?")
            params.append(str(value))
        key_clauses.append(f"({' AND '.join(parts)})")
    return f"({' OR '.join(key_clauses)})"


def _sqlite_normalized_value_expr(column: str) -> str:
    identifier = _quote_identifier(column)
    return f"COALESCE(NULLIF(TRIM(CAST({identifier} AS TEXT)), ''), '(blank)')"


def compile_tabular_sqlite_grouping_filter(
    available_columns: Iterable[str],
    grouping_filter: Any = None,
    *,
    grouping_filter_expression: str | None = None,
    grouping_filter_aliases: Mapping[str, str] | None = None,
    date_filter_columns: Mapping[str, str] | None = None,
    numeric_filter_columns: Mapping[str, str] | None = None,
    unicode_casefold: bool = False,
) -> TabularSqliteFilterExpression:
    """Compile shared grouping filters into a SQLite predicate fragment.

    The returned object contains a WHERE-clause fragment without the ``WHERE`` keyword.
    Column names are resolved against ``available_columns`` or explicit aliases, and
    user values are always emitted as bound parameters. By default, case-insensitive
    text predicates use SQLite's built-in ``LOWER``. Set ``unicode_casefold=True``
    for predicates executed on a managed SQLite connection from ``connect_sqlite``.
    """

    columns = tuple(str(column) for column in available_columns)
    aliases = _normalize_sqlite_filter_aliases(columns, grouping_filter_aliases)
    compiled_filters: list[TabularSqliteFilterExpression] = []

    if grouping_filter is not None:
        compiled_filters.extend(
            _compile_sqlite_grouping_filter_input(
                grouping_filter,
                columns=columns,
                aliases=aliases,
                date_filter_columns=date_filter_columns,
                numeric_filter_columns=numeric_filter_columns,
                unicode_casefold=unicode_casefold,
            )
        )

    raw_expression = str(grouping_filter_expression or "").strip()
    if raw_expression:
        if _parse_grouping_filter_expression is None:
            raise RuntimeError(
                "Raw SQLite grouping filter expressions require "
                "metroliza.shared.grouping_filter_core.parse_filter_expression."
            )
        parse_columns = tuple(dict.fromkeys((*columns, *aliases.keys())))
        parsed_filter = _parse_grouping_filter_expression(
            raw_expression,
            parse_columns,
            aliases=aliases,
        )
        compiled_filters.extend(
            _compile_sqlite_grouping_filter_input(
                parsed_filter,
                columns=columns,
                aliases=aliases,
                date_filter_columns=date_filter_columns,
                numeric_filter_columns=numeric_filter_columns,
                unicode_casefold=unicode_casefold,
            )
        )

    return _combine_sqlite_filter_expressions(compiled_filters, joiner="AND")


def _compile_sqlite_grouping_filter_input(
    grouping_filter: Any,
    *,
    columns: tuple[str, ...],
    aliases: Mapping[str, str],
    date_filter_columns: Mapping[str, str] | None,
    numeric_filter_columns: Mapping[str, str] | None,
    unicode_casefold: bool,
) -> tuple[TabularSqliteFilterExpression, ...]:
    if isinstance(grouping_filter, TabularSqliteFilterExpression):
        return (
            _validate_compiled_sqlite_filter(
                grouping_filter,
                columns=columns,
                aliases=aliases,
                date_filter_columns=date_filter_columns,
                numeric_filter_columns=numeric_filter_columns,
            ),
        )
    if isinstance(grouping_filter, str):
        return (
            compile_tabular_sqlite_grouping_filter(
                columns,
                grouping_filter_expression=grouping_filter,
                grouping_filter_aliases=aliases,
                date_filter_columns=date_filter_columns,
                numeric_filter_columns=numeric_filter_columns,
                unicode_casefold=unicode_casefold,
            ),
        )
    compiled_sql_filter = _compiled_sqlite_filter_from_object(
        grouping_filter,
        columns=columns,
        aliases=aliases,
        date_filter_columns=date_filter_columns,
        numeric_filter_columns=numeric_filter_columns,
    )
    if compiled_sql_filter is not None:
        return (compiled_sql_filter,)

    if hasattr(grouping_filter, "specs"):
        expression = getattr(grouping_filter, "expression", None)
        if expression is not None:
            return (
                _compile_sqlite_filter_spec(
                    expression,
                    columns=columns,
                    aliases=aliases,
                    date_filter_columns=date_filter_columns,
                    numeric_filter_columns=numeric_filter_columns,
                    unicode_casefold=unicode_casefold,
                ),
            )
        return (
            _compile_sqlite_filter_specs(
                getattr(grouping_filter, "specs"),
                match_mode=getattr(grouping_filter, "match_mode", "and"),
                columns=columns,
                aliases=aliases,
                date_filter_columns=date_filter_columns,
                numeric_filter_columns=numeric_filter_columns,
                unicode_casefold=unicode_casefold,
            ),
        )

    if _is_filter_spec_iterable(grouping_filter):
        return (
            _compile_sqlite_filter_specs(
                grouping_filter,
                match_mode=getattr(grouping_filter, "match_mode", "and"),
                columns=columns,
                aliases=aliases,
                date_filter_columns=date_filter_columns,
                numeric_filter_columns=numeric_filter_columns,
                unicode_casefold=unicode_casefold,
            ),
        )

    return (
        _compile_sqlite_filter_specs(
            (grouping_filter,),
            match_mode="and",
            columns=columns,
            aliases=aliases,
            date_filter_columns=date_filter_columns,
            numeric_filter_columns=numeric_filter_columns,
            unicode_casefold=unicode_casefold,
        ),
    )


def _compile_sqlite_filter_specs(
    specs: Iterable[Any],
    *,
    match_mode: str,
    columns: tuple[str, ...],
    aliases: Mapping[str, str],
    date_filter_columns: Mapping[str, str] | None,
    numeric_filter_columns: Mapping[str, str] | None,
    unicode_casefold: bool,
) -> TabularSqliteFilterExpression:
    compiled_terms: list[TabularSqliteFilterExpression] = []
    for spec in specs or ():
        compiled_terms.append(
            _compile_sqlite_filter_spec(
                spec,
                columns=columns,
                aliases=aliases,
                date_filter_columns=date_filter_columns,
                numeric_filter_columns=numeric_filter_columns,
                unicode_casefold=unicode_casefold,
            )
        )
    mode = "OR" if str(match_mode or "").strip().casefold() == "or" else "AND"
    return _combine_sqlite_filter_expressions(compiled_terms, joiner=mode)


def _compile_sqlite_filter_spec(
    spec: Any,
    *,
    columns: tuple[str, ...],
    aliases: Mapping[str, str],
    date_filter_columns: Mapping[str, str] | None,
    numeric_filter_columns: Mapping[str, str] | None,
    unicode_casefold: bool,
) -> TabularSqliteFilterExpression:
    children = getattr(spec, "children", None)
    operator = str(getattr(spec, "operator", "")).strip().casefold()
    if children is not None and operator in {"and", "or"}:
        compiled_children = [
            _compile_sqlite_filter_spec(
                child,
                columns=columns,
                aliases=aliases,
                date_filter_columns=date_filter_columns,
                numeric_filter_columns=numeric_filter_columns,
                unicode_casefold=unicode_casefold,
            )
            for child in children
        ]
        return _combine_sqlite_filter_expressions(
            compiled_children,
            joiner="OR" if operator == "or" else "AND",
        )
    column = _resolve_sqlite_filter_column(getattr(spec, "column", ""), columns, aliases)
    spec_type = _sqlite_filter_spec_type(spec, operator)
    if spec_type == "text":
        return _compile_sqlite_text_filter_spec(spec, column, operator, unicode_casefold=unicode_casefold)
    if spec_type == "membership":
        return _compile_sqlite_membership_filter_spec(
            spec,
            column,
            operator,
            date_filter_columns,
            numeric_filter_columns,
            unicode_casefold=unicode_casefold,
        )
    if spec_type == "number":
        return _compile_sqlite_number_filter_spec(
            spec,
            column,
            operator,
            numeric_filter_columns,
        )
    if spec_type == "date":
        return _compile_sqlite_date_filter_spec(spec, column, operator, date_filter_columns)
    raise TypeError(f"Unsupported SQLite grouping filter spec: {type(spec).__name__}")


def _sqlite_text_comparison_expr(text_expr: str, *, case_sensitive: bool, unicode_casefold: bool) -> str:
    if case_sensitive:
        return text_expr
    function = SQLITE_CASEFOLD_FUNCTION if unicode_casefold else "LOWER"
    return f"{function}({text_expr})"


def _compile_sqlite_text_filter_spec(
    spec: Any,
    column: str,
    operator: str,
    *,
    unicode_casefold: bool,
) -> TabularSqliteFilterExpression:
    if operator not in _SQLITE_TEXT_FILTER_OPERATORS:
        raise ValueError(f"Unsupported text filter operator: {operator}")
    identifier = _quote_identifier(column)
    text_expr = f"CAST({identifier} AS TEXT)"
    case_sensitive = bool(getattr(spec, "case_sensitive", False))
    compare_expr = _sqlite_text_comparison_expr(
        text_expr, case_sensitive=case_sensitive, unicode_casefold=unicode_casefold,
    )
    value = "" if getattr(spec, "value", None) is None else str(getattr(spec, "value"))
    compare_value = value if case_sensitive else value.casefold()

    if operator == "contains":
        return TabularSqliteFilterExpression(
            clause=f"({identifier} IS NOT NULL AND {compare_expr} LIKE ? ESCAPE '\\')",
            params=(
                _sqlite_like_pattern(compare_value, match_mode="contains", casefold=False),
            ),
            columns=(column,),
        )
    if operator == "not_contains":
        return TabularSqliteFilterExpression(
            clause=f"({identifier} IS NULL OR {compare_expr} NOT LIKE ? ESCAPE '\\')",
            params=(
                _sqlite_like_pattern(compare_value, match_mode="contains", casefold=False),
            ),
            columns=(column,),
        )
    if operator in {"equals", "eq"}:
        if bool(getattr(spec, "wildcards", False)) and "*" in compare_value:
            return TabularSqliteFilterExpression(
                clause=f"({identifier} IS NOT NULL AND {compare_expr} LIKE ? ESCAPE '\\')",
                params=(_sqlite_wildcard_like_pattern(compare_value),),
                columns=(column,),
            )
        return TabularSqliteFilterExpression(
            clause=f"({identifier} IS NOT NULL AND {compare_expr} = ?)",
            params=(compare_value,),
            columns=(column,),
        )
    if operator in {"not_equals", "ne"}:
        if bool(getattr(spec, "wildcards", False)) and "*" in compare_value:
            return TabularSqliteFilterExpression(
                clause=f"({identifier} IS NULL OR {compare_expr} NOT LIKE ? ESCAPE '\\')",
                params=(_sqlite_wildcard_like_pattern(compare_value),),
                columns=(column,),
            )
        return TabularSqliteFilterExpression(
            clause=f"({identifier} IS NULL OR {compare_expr} != ?)",
            params=(compare_value,),
            columns=(column,),
        )
    if operator == "starts_with":
        return TabularSqliteFilterExpression(
            clause=f"({identifier} IS NOT NULL AND {compare_expr} LIKE ? ESCAPE '\\')",
            params=(
                _sqlite_like_pattern(compare_value, match_mode="starts_with", casefold=False),
            ),
            columns=(column,),
        )
    if operator == "ends_with":
        return TabularSqliteFilterExpression(
            clause=f"({identifier} IS NOT NULL AND {compare_expr} LIKE ? ESCAPE '\\')",
            params=(
                _sqlite_like_pattern(compare_value, match_mode="ends_with", casefold=False),
            ),
            columns=(column,),
        )
    if operator == "is_blank":
        return TabularSqliteFilterExpression(
            clause=f"({identifier} IS NULL OR TRIM({text_expr}) = '')",
            columns=(column,),
        )
    return TabularSqliteFilterExpression(
        clause=f"({identifier} IS NOT NULL AND TRIM({text_expr}) != '')",
        columns=(column,),
    )


def _compile_sqlite_membership_filter_spec(
    spec: Any,
    column: str,
    operator: str,
    date_filter_columns: Mapping[str, str] | None,
    numeric_filter_columns: Mapping[str, str] | None,
    *,
    unicode_casefold: bool,
) -> TabularSqliteFilterExpression:
    values = _sqlite_membership_values(getattr(spec, "values", ()))
    if not values:
        raise ValueError("IN filters require at least one value")
    negate = bool(getattr(spec, "negate", False)) or operator == "not_in"
    value_kind = _sqlite_membership_value_kind(
        values,
        dayfirst=bool(getattr(spec, "dayfirst", False)),
    )
    if value_kind == "number":
        return _compile_sqlite_numeric_membership_filter_spec(
            spec,
            column,
            values,
            negate,
            numeric_filter_columns,
        )
    if value_kind == "date":
        return _compile_sqlite_date_membership_filter_spec(
            spec,
            column,
            values,
            negate,
            date_filter_columns,
        )
    return _compile_sqlite_text_membership_filter_spec(
        spec, column, values, negate, unicode_casefold=unicode_casefold,
    )


def _compile_sqlite_text_membership_filter_spec(
    spec: Any,
    column: str,
    values: tuple[Any, ...],
    negate: bool,
    *,
    unicode_casefold: bool,
) -> TabularSqliteFilterExpression:
    identifier = _quote_identifier(column)
    text_expr = f"CAST({identifier} AS TEXT)"
    case_sensitive = bool(getattr(spec, "case_sensitive", False))
    compare_expr = _sqlite_text_comparison_expr(
        text_expr, case_sensitive=case_sensitive, unicode_casefold=unicode_casefold,
    )
    normalized_values = tuple(str(value) for value in values)
    if not case_sensitive:
        normalized_values = tuple(value.casefold() for value in normalized_values)
    use_wildcards = bool(getattr(spec, "wildcards", True))
    exact_values = tuple(
        value for value in normalized_values if not (use_wildcards and "*" in value)
    )
    wildcard_values = tuple(value for value in normalized_values if use_wildcards and "*" in value)

    params: list[Any] = []
    terms: list[str] = []
    if exact_values:
        in_clause, in_params = _sqlite_membership_in_predicate(
            compare_expr,
            exact_values,
            negate=negate,
        )
        terms.append(in_clause)
        params.extend(in_params)
    like_operator = "NOT LIKE" if negate else "LIKE"
    for value in wildcard_values:
        terms.append(f"{compare_expr} {like_operator} ? ESCAPE '\\'")
        params.append(_sqlite_wildcard_like_pattern(value))

    if not terms:
        clause = f"{identifier} IS NULL" if negate else "0"
    elif negate:
        clause = f"({identifier} IS NULL OR ({' AND '.join(terms)}))"
    else:
        clause = f"({identifier} IS NOT NULL AND ({' OR '.join(terms)}))"
    return TabularSqliteFilterExpression(clause=clause, params=tuple(params), columns=(column,))


def _sqlite_numeric_filter_source(column: str, mapping: Mapping[str, str] | None) -> str:
    source = _quote_identifier(column)
    sidecar = (mapping or {}).get(column, column)
    if sidecar == column:
        return source
    return sqlite_prefer_integer_source(source, _quote_identifier(sidecar))


def _compile_sqlite_numeric_membership_filter_spec(
    spec: Any,
    column: str,
    values: tuple[Any, ...],
    negate: bool,
    numeric_filter_columns: Mapping[str, str] | None,
) -> TabularSqliteFilterExpression:
    del spec
    params: list[Any] = []
    clause = sqlite_numeric_membership(
        _sqlite_numeric_filter_source(column, numeric_filter_columns),
        values, negate=negate, params=params,
    )
    return TabularSqliteFilterExpression(clause=clause, params=tuple(params), columns=(column,))


def _compile_sqlite_date_membership_filter_spec(
    spec: Any,
    column: str,
    values: tuple[Any, ...],
    negate: bool,
    date_filter_columns: Mapping[str, str] | None,
) -> TabularSqliteFilterExpression:
    dayfirst = bool(getattr(spec, "dayfirst", False))
    parsed_values = tuple(
        _sqlite_filter_date_value(value, dayfirst=dayfirst, field_name="IN value").isoformat()
        for value in values
    )
    date_expr = _sqlite_date_filter_expr_for_column(column, date_filter_columns)
    predicate, params = _sqlite_membership_in_predicate(
        date_expr,
        parsed_values,
        negate=negate,
        placeholder_sql="date(?)",
    )
    if negate:
        clause = f"({date_expr} IS NULL OR {predicate})"
    else:
        clause = f"({predicate})"
    return TabularSqliteFilterExpression(clause=clause, params=tuple(params), columns=(column,))


def _compile_sqlite_number_filter_spec(
    spec: Any,
    column: str,
    operator: str,
    numeric_filter_columns: Mapping[str, str] | None,
) -> TabularSqliteFilterExpression:
    params: list[Any] = []
    clause = sqlite_numeric_filter(
        _sqlite_numeric_filter_source(column, numeric_filter_columns), operator,
        getattr(spec, "value", None), getattr(spec, "second_value", None), params=params,
    )
    return TabularSqliteFilterExpression(clause=clause, params=tuple(params), columns=(column,))


def _compile_sqlite_date_filter_spec(
    spec: Any,
    column: str,
    operator: str,
    date_filter_columns: Mapping[str, str] | None,
) -> TabularSqliteFilterExpression:
    date_expr = _sqlite_date_filter_expr_for_column(column, date_filter_columns)
    if operator == "is_blank":
        return TabularSqliteFilterExpression(clause=f"({date_expr} IS NULL)", columns=(column,))
    if operator == "is_not_blank":
        return TabularSqliteFilterExpression(clause=f"({date_expr} IS NOT NULL)", columns=(column,))

    dayfirst = bool(getattr(spec, "dayfirst", False))
    if operator == "between":
        value = _sqlite_filter_date_value(
            getattr(spec, "value", None),
            dayfirst=dayfirst,
            field_name="value",
        )
        second_value = _sqlite_filter_date_value(
            getattr(spec, "second_value", None),
            dayfirst=dayfirst,
            field_name="second_value",
        )
        lower, upper = sorted((value, second_value))
        return TabularSqliteFilterExpression(
            clause=f"({date_expr} BETWEEN date(?) AND date(?))",
            params=(lower.isoformat(), upper.isoformat()),
            columns=(column,),
        )

    sql_operator = _SQLITE_DATE_OPERATOR_SQL.get(operator)
    if sql_operator is None:
        raise ValueError(f"Unsupported date filter operator: {operator}")
    value = _sqlite_filter_date_value(
        getattr(spec, "value", None),
        dayfirst=dayfirst,
        field_name="value",
    )
    if sql_operator == "!=":
        clause = f"({date_expr} IS NULL OR {date_expr} != date(?))"
    else:
        clause = f"({date_expr} {sql_operator} date(?))"
    return TabularSqliteFilterExpression(
        clause=clause,
        params=(value.isoformat(),),
        columns=(column,),
    )


def _combine_sqlite_filter_expressions(
    filters: Iterable[TabularSqliteFilterExpression],
    *,
    joiner: str,
) -> TabularSqliteFilterExpression:
    active = tuple(filter_expr for filter_expr in filters if filter_expr.clause)
    if not active:
        return TabularSqliteFilterExpression()
    params: list[Any] = []
    columns: list[str] = []
    clauses: list[str] = []
    for filter_expr in active:
        clauses.append(filter_expr.clause)
        params.extend(filter_expr.params)
        columns.extend(filter_expr.columns)
    if len(clauses) == 1:
        clause = clauses[0]
    else:
        joiner_text = f" {joiner} "
        clause = f"({joiner_text.join(clauses)})"
    return TabularSqliteFilterExpression(
        clause=clause,
        params=tuple(params),
        columns=tuple(dict.fromkeys(columns)),
    )


def _compiled_sqlite_filter_from_object(
    grouping_filter: Any,
    *,
    columns: tuple[str, ...],
    aliases: Mapping[str, str],
    date_filter_columns: Mapping[str, str] | None,
    numeric_filter_columns: Mapping[str, str] | None,
) -> TabularSqliteFilterExpression | None:
    clause = None
    for attr in _COMPILED_SQLITE_FILTER_SQL_ATTRS:
        value = getattr(grouping_filter, attr, None)
        if value is not None:
            clause = str(value)
            break
    if clause is None:
        return None

    params = getattr(grouping_filter, "params", getattr(grouping_filter, "parameters", ()))
    referenced_columns: tuple[str, ...] = ()
    for attr in _COMPILED_SQLITE_FILTER_COLUMN_ATTRS:
        value = getattr(grouping_filter, attr, None)
        if value:
            referenced_columns = tuple(str(column) for column in value)
            break
    if not referenced_columns:
        raise ValueError("Compiled SQLite grouping filters must declare referenced columns.")
    return _validate_compiled_sqlite_filter(
        TabularSqliteFilterExpression(
            clause=clause,
            params=tuple(params or ()),
            columns=referenced_columns,
        ),
        columns=columns,
        aliases=aliases,
        date_filter_columns=date_filter_columns,
        numeric_filter_columns=numeric_filter_columns,
    )


def _validate_compiled_sqlite_filter(
    compiled_filter: TabularSqliteFilterExpression,
    *,
    columns: tuple[str, ...],
    aliases: Mapping[str, str],
    date_filter_columns: Mapping[str, str] | None,
    numeric_filter_columns: Mapping[str, str] | None,
) -> TabularSqliteFilterExpression:
    clause = str(compiled_filter.clause or "").strip()
    if clause.upper().startswith("WHERE "):
        clause = clause[6:].strip()
    if not clause:
        return TabularSqliteFilterExpression()
    if any(token in clause for token in (";", "--", "/*", "*/")):
        raise ValueError("Compiled SQLite grouping filter contains unsafe SQL.")
    if clause.count("?") != len(compiled_filter.params):
        raise ValueError("Compiled SQLite grouping filter must use bound parameters.")

    resolved_columns = tuple(
        dict.fromkeys(
            _resolve_sqlite_filter_column(column, columns, aliases)
            for column in compiled_filter.columns
        )
    )
    quoted_identifiers = {
        identifier.replace('""', '"')
        for identifier in re.findall(r'"((?:[^"]|"")*)"', clause)
    }
    allowed_sql_identifiers = {
        *columns,
        *(date_filter_columns or {}).values(),
        *(numeric_filter_columns or {}).values(),
    }
    unknown_identifiers = quoted_identifiers.difference(allowed_sql_identifiers)
    if unknown_identifiers:
        raise KeyError(f"SQLite grouping filter column not allowed: {sorted(unknown_identifiers)[0]}")
    return TabularSqliteFilterExpression(
        clause=f"({clause})",
        params=tuple(compiled_filter.params),
        columns=resolved_columns,
    )


def _sqlite_filter_spec_type(spec: Any, operator: str) -> str:
    spec_kind = str(
        getattr(spec, "kind", getattr(spec, "filter_type", getattr(spec, "value_type", "")))
    ).casefold()
    class_name = type(spec).__name__.casefold()
    if "membership" in spec_kind or "membership" in class_name or operator in {"in", "not_in"}:
        return "membership"
    if "text" in spec_kind or "text" in class_name or operator in {
        "contains",
        "not_contains",
        "starts_with",
        "ends_with",
    }:
        return "text"
    if "number" in spec_kind or "numeric" in spec_kind or "number" in class_name:
        return "number"
    if "date" in spec_kind or "date" in class_name:
        return "date"
    if operator in {"before", "after", "on", "not_on", "on_or_before", "on_or_after"}:
        return "date"
    if operator in {"greater_than", "gt", "greater_or_equal", "gte", "less_than", "lt"}:
        return "number"
    return ""


def _is_filter_spec_iterable(value: Any) -> bool:
    return not isinstance(value, (str, bytes, Mapping)) and isinstance(value, Iterable)


def _normalize_sqlite_filter_aliases(
    columns: tuple[str, ...],
    aliases: Mapping[str, str] | None,
) -> dict[str, str]:
    normalized: dict[str, str] = {}
    for alias, column in (aliases or {}).items():
        alias_text = str(alias or "").strip()
        if not alias_text:
            continue
        normalized[alias_text] = _resolve_sqlite_filter_column(str(column), columns, {})
    return normalized


def _resolve_sqlite_filter_column(
    column: str,
    columns: tuple[str, ...],
    aliases: Mapping[str, str],
) -> str:
    requested = str(column or "").strip()
    if requested in aliases:
        return aliases[requested]
    if requested in columns:
        return requested
    requested_key = requested.casefold()
    alias_lookup = {alias.casefold(): target for alias, target in aliases.items()}
    if requested_key in alias_lookup:
        return alias_lookup[requested_key]
    column_lookup = {candidate.casefold(): candidate for candidate in columns}
    if requested_key in column_lookup:
        return column_lookup[requested_key]
    safe = _safe_column_name(requested, fallback="column")
    if safe in column_lookup:
        return column_lookup[safe]
    raise KeyError(f"SQLite grouping filter column not allowed: {requested}")


def _sqlite_stored_numeric_expr_and_guard(
    column: str,
    numeric_filter_columns: Mapping[str, str] | None = None,
) -> tuple[str, str]:
    storage_column = (numeric_filter_columns or {}).get(column, column)
    identifier = _quote_identifier(storage_column)
    return f"CAST({identifier} AS REAL)", f"typeof({identifier}) IN ('integer', 'real')"


def _sqlite_date_filter_expr_for_column(
    column: str,
    date_filter_columns: Mapping[str, str] | None,
) -> str:
    storage_column = (date_filter_columns or {}).get(column, column)
    return f"date({_quote_identifier(storage_column)})"


def _sqlite_filter_number_value(value: Any, *, field_name: str) -> float:
    parsed = _parse_tabular_filter_number(value)
    if parsed is None:
        raise ValueError(f"{field_name} must be numeric")
    return float(parsed)


def _sqlite_filter_date_value(value: Any, *, dayfirst: bool, field_name: str) -> date:
    parsed = _parse_tabular_datetime(value, dayfirst=dayfirst)
    if parsed is None:
        raise ValueError(f"{field_name} must be date-like")
    return parsed.date()


def _sqlite_membership_values(values: Iterable[Any]) -> tuple[Any, ...]:
    normalized: list[Any] = []
    for value in values or ():
        text = str(value).strip()
        if text:
            normalized.append(value)
    return tuple(normalized)


def _sqlite_membership_value_kind(values: tuple[Any, ...], *, dayfirst: bool) -> str:
    if values and all(_sqlite_membership_value_looks_date_like(value) for value in values):
        if all(_parse_tabular_datetime(value, dayfirst=dayfirst) is not None for value in values):
            return "date"
    if values and all(_parse_tabular_filter_number(value) is not None for value in values):
        return "number"
    return "text"


def _sqlite_membership_value_looks_date_like(value: Any) -> bool:
    text = str(value or "").strip()
    return bool(re.search(r"\d{4}", text) or any(marker in text for marker in ("-", "/", ":")))


def _sqlite_membership_in_predicate(
    expression: str,
    values: tuple[Any, ...],
    *,
    negate: bool,
    placeholder_sql: str = "?",
) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    operator = "NOT IN" if negate else "IN"
    for start in range(0, len(values), 900):
        chunk = values[start : start + 900]
        placeholders = ", ".join(placeholder_sql for _value in chunk)
        clauses.append(f"{expression} {operator} ({placeholders})")
        params.extend(chunk)
    joiner = " AND " if negate else " OR "
    if len(clauses) == 1:
        return clauses[0], params
    return f"({joiner.join(clauses)})", params


def _sqlite_wildcard_like_pattern(value: str) -> str:
    parts = str(value or "").split("*")
    escaped_parts = [
        part.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        for part in parts
    ]
    return "%".join(escaped_parts)


def _normalized_tabular_filter_series(series: pd.Series) -> pd.Series:
    normalized = series.where(~series.isna(), "(blank)")
    normalized = normalized.map(lambda value: str(value).strip() or "(blank)")
    return normalized.astype("string")


def _parse_tabular_filter_date(value: str | None):
    if not value:
        return None
    parsed = _parse_tabular_datetime(value)
    return parsed.date() if parsed is not None else None


def _parse_tabular_filter_number(value: float | int | str | None) -> int | float | None:
    if value is None:
        return None
    # Normalize exactly the comma grouping already accepted by the fallback.
    exact = parse_numeric_literal(_display_cell_text(value).replace(",", ""))
    if isinstance(exact, int):
        return exact
    # Retain the existing comma/grouping and float-compatible literal language.
    return _parse_tabular_number(value)


def _tabular_date_filter_mask(series: pd.Series, column_filter: TabularColumnFilter) -> pd.Series:
    parsed = pd.to_datetime(series, errors="coerce")
    dates = parsed.dt.date
    valid_dates = dates.notna()
    mask = pd.Series(True, index=series.index)
    date_operator = str(column_filter.date_operator or "").strip()
    date_value = _parse_tabular_filter_date(column_filter.date_value)
    if date_operator in _TABULAR_DATE_OPERATORS and date_value is not None:
        if date_operator == "=":
            mask &= valid_dates & (dates == date_value)
        elif date_operator == "!=":
            mask &= valid_dates & (dates != date_value)
        elif date_operator == ">":
            mask &= valid_dates & (dates > date_value)
        elif date_operator == ">=":
            mask &= valid_dates & (dates >= date_value)
        elif date_operator == "<":
            mask &= valid_dates & (dates < date_value)
        else:
            mask &= valid_dates & (dates <= date_value)
        return mask.fillna(False)
    lower = _parse_tabular_filter_date(column_filter.date_from)
    upper = _parse_tabular_filter_date(column_filter.date_to)
    if column_filter.date_mode in {"from", "between"} and lower is not None:
        mask &= dates >= lower
    if column_filter.date_mode in {"to", "between"} and upper is not None:
        mask &= dates <= upper
    return mask.fillna(False)


def _tabular_numeric_filter_mask(series: pd.Series, column_filter: TabularColumnFilter) -> pd.Series:
    operator = str(column_filter.numeric_operator or "").strip()
    value = _parse_tabular_filter_number(column_filter.numeric_value)
    if operator not in _TABULAR_NUMERIC_OPERATORS or value is None:
        return pd.Series(True, index=series.index)
    numeric_series = pd.Series(
        [finite_numeric_source(item) for item in series], index=series.index, dtype=object,
    )
    valid_numeric = numeric_series.notna()
    if operator == "=":
        mask = valid_numeric & (numeric_series == value)
    elif operator == "!=":
        mask = valid_numeric & (numeric_series != value)
    elif operator == ">":
        mask = valid_numeric & (numeric_series > value)
    elif operator == ">=":
        mask = valid_numeric & (numeric_series >= value)
    elif operator == "<":
        mask = valid_numeric & (numeric_series < value)
    else:
        mask = valid_numeric & (numeric_series <= value)
    return mask.fillna(False)


def apply_tabular_grouping(
    dataframe: pd.DataFrame,
    grouping_df: Any | None,
    *,
    group_column: str = TABULAR_GROUP_COLUMN,
    default_group: str = TABULAR_DEFAULT_GROUP,
) -> TabularGroupingResult:
    """Apply manual DataGrouping assignments to a CSV/Excel analytics dataframe."""

    default_group = get_default_group_label(grouping_df, fallback=default_group)
    frame = dataframe.copy()
    diagnostics: list[ProductionAnalyticsDiagnostic] = []
    grouping_records = _tabular_grouping_records(grouping_df)
    if not grouping_records and default_group == TABULAR_DEFAULT_GROUP:
        return TabularGroupingResult(dataframe=frame)

    if "source_row_number" not in frame.columns:
        diagnostics.append(
            ProductionAnalyticsDiagnostic(
                severity="warning",
                code="tabular_grouping_missing_row_number",
                message="Manual grouping was skipped because source row numbers are unavailable.",
            )
        )
        return TabularGroupingResult(dataframe=frame, diagnostics=tuple(diagnostics))

    if grouping_records and not any(
        _first_present(row, ("REPORT_ID", "report_id", "SAMPLE_NUMBER", "sample_number")) is not None
        for row in grouping_records
    ):
        diagnostics.append(
            ProductionAnalyticsDiagnostic(
                severity="warning",
                code="tabular_grouping_missing_identity",
                message="Manual grouping was skipped because grouping rows have no source row identity.",
            )
        )
        return TabularGroupingResult(dataframe=frame, diagnostics=tuple(diagnostics))

    assignment, group_colors = _tabular_assignments_and_colors(grouping_records, default_group)
    if grouping_records and not assignment:
        diagnostics.append(
            ProductionAnalyticsDiagnostic(
                severity="warning",
                code="tabular_grouping_empty_identity",
                message="Manual grouping was skipped because grouping row identities are empty.",
            )
        )
        return TabularGroupingResult(dataframe=frame, diagnostics=tuple(diagnostics))

    row_numbers = pd.to_numeric(frame["source_row_number"], errors="coerce")
    frame[group_column] = row_numbers.map(assignment).fillna(default_group).astype(str)
    return summarize_tabular_grouping(
        frame, group_column=group_column, default_group=default_group, group_colors=group_colors,
    )


def _tabular_assignments_and_colors(records, default_group):
    assignments: dict[int, str] = {}
    colors: dict[str, str | None] = {}
    for row in records:
        source_row = _coerce_optional_int(
            _first_present(row, ("REPORT_ID", "report_id", "SAMPLE_NUMBER", "sample_number"))
        )
        if source_row is None:
            continue
        group = str(_first_present(row, ("GROUP", "group")) or default_group).strip() or default_group
        assignments[source_row] = group
        if group == default_group:
            continue
        raw_color = _first_present(row, ("GROUP_COLOR", "group_color"))
        color = raw_color.lower() if isinstance(raw_color, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", raw_color) else None
        # A conflicting or incomplete group keeps the automatic dashboard color.
        if colors.setdefault(group, color) != color:
            colors[group] = None
    return assignments, tuple((group, color) for group, color in colors.items() if color)


def summarize_tabular_grouping(
    dataframe: pd.DataFrame,
    *,
    group_column: str = TABULAR_GROUP_COLUMN,
    default_group: str = TABULAR_DEFAULT_GROUP,
    group_colors: tuple[tuple[str, str], ...] = (),
) -> TabularGroupingResult:
    """Describe the effective groups in an already assigned analysis frame."""
    counts = dataframe[group_column].value_counts(sort=False)
    group_count = len(counts)
    selected_row_count = len(dataframe.index)
    default_group_row_count = int(counts.get(default_group, 0))
    custom_group_row_count = selected_row_count - default_group_row_count
    has_default_group = default_group_row_count > 0
    custom_group_count = group_count - int(has_default_group)
    if custom_group_count and has_default_group:
        description = f"{custom_group_count} custom group(s) plus {default_group}."
    elif custom_group_count:
        description = f"{custom_group_count} custom group(s)."
    elif has_default_group:
        description = f"{default_group} only."
    else:
        description = "no selected rows."

    message = f"Manual grouping applied: {description}"
    if selected_row_count:
        message += (
            f" Selected rows include {custom_group_row_count:,} in custom groups and "
            f"{default_group_row_count:,} in {default_group} ({selected_row_count:,} total)."
        )
    diagnostic = ProductionAnalyticsDiagnostic(
        severity="info",
        code="tabular_grouping_applied",
        message=message,
        context={
            "group_count": group_count,
            "custom_group_count": custom_group_count,
            "default_group": default_group,
            "default_group_present": has_default_group,
            "selected_row_count": selected_row_count,
            "custom_group_row_count": custom_group_row_count,
            "default_group_row_count": default_group_row_count,
        },
    )
    return TabularGroupingResult(
        dataframe=dataframe,
        diagnostics=(diagnostic,),
        applied=True,
        group_count=group_count,
        custom_group_count=custom_group_count,
        group_colors=group_colors,
    )


def discover_tabular_metric_candidates(
    dataframe: pd.DataFrame,
    *,
    reserved_columns: tuple[str, ...] = (),
    numeric_threshold: float = 0.8,
    min_numeric_count: int = 2,
) -> tuple[ProductionMetricCandidate, ...]:
    """Discover numeric-looking table columns for CSV/Excel analytics."""

    reserved = {
        "source_row_number",
        "source_file",
        "source_sheet",
        "process_datetime",
        "reference",
    }
    reserved.update(str(column) for column in reserved_columns)
    candidates: list[ProductionMetricCandidate] = []
    for column in dataframe.columns:
        column_name = str(column)
        if column_name in reserved:
            continue
        values = dataframe[column].dropna()
        values = values[values.astype(str).str.strip() != ""]
        non_null_count = int(len(values.index))
        if non_null_count == 0:
            continue
        numeric_values = pd.to_numeric(values, errors="coerce")
        numeric_count = int(numeric_values.notna().sum())
        numeric_ratio = numeric_count / non_null_count if non_null_count else 0.0
        if numeric_count < int(min_numeric_count) or numeric_ratio < float(numeric_threshold):
            continue
        warning_flags = ()
        if numeric_count < non_null_count:
            warning_flags = ("contains_non_numeric_values",)
        candidates.append(
            ProductionMetricCandidate(
                field_name=column_name,
                display_label=_display_label_from_column(column_name),
                source_kind="fixed",
                non_null_count=non_null_count,
                numeric_count=numeric_count,
                numeric_ratio=round(numeric_ratio, 4),
                sample_values=tuple(dict.fromkeys(values.head(5).astype(str).tolist())),
                warning_flags=warning_flags,
            )
        )
    return tuple(sorted(candidates, key=lambda item: item.display_label.lower()))


def export_tabular_analytics_workbook(
    *,
    dataframe: pd.DataFrame,
    metric_candidates: tuple[ProductionMetricCandidate, ...],
    output_file: str | Path,
    aggregation_result: ProductionAggregationResult | None = None,
    groupstats_result: ProductionGroupstatsResult | None = None,
    diagnostics: tuple[ProductionAnalyticsDiagnostic, ...] = (),
    separate_parameter_sheets: bool = True,
    chart_selection: ProductionChartSelection | None = None,
    group_fields: tuple[str, ...] = (),
) -> TabularAnalyticsWorkbookResult:
    """Write workbook output for CSV/Excel analytics, optionally one sheet per metric."""

    from metroliza.tabular.tabular_xlsx_writer import (
        tabular_workbook_writer, validate_tabular_sheet_capacity, write_tabular_dataframe,
    )
    from metroliza.industrial.industrial_analytics_helpers import diagnostics_dataframe
    from metroliza.industrial.industrial_analytics_workbook import groupstats_result_dataframe
    from metroliza.industrial.industrial_analytics_workbook_charts import (
        add_analytics_workbook_charts,
    )

    validate_tabular_sheet_capacity(dataframe, "Table Data")
    if aggregation_result is not None:
        validate_tabular_sheet_capacity(aggregation_result.dataframe, "Aggregates")
    output_path = Path(output_file)
    if output_path.suffix.lower() != ".xlsx":
        output_path = output_path.with_suffix(".xlsx")
    output_path.parent.mkdir(parents=True, exist_ok=True)

    used_names: set[str] = set()
    sheet_names: list[str] = []
    safe_dataframe = _excel_safe_dataframe(dataframe)
    safe_aggregation_frame = (
        _excel_safe_dataframe(aggregation_result.dataframe)
        if aggregation_result is not None
        else None
    )
    with tabular_workbook_writer(output_path) as writer:
        table_sheet = unique_sheet_name("Table Data", used_names)
        write_tabular_dataframe(safe_dataframe, writer, table_sheet)
        sheet_names.append(table_sheet)

        if safe_aggregation_frame is not None and not safe_aggregation_frame.empty:
            aggregate_sheet = unique_sheet_name("Aggregates", used_names)
            write_tabular_dataframe(safe_aggregation_frame, writer, aggregate_sheet)
            sheet_names.append(aggregate_sheet)

        summary_sheet = unique_sheet_name("Metrics", used_names)
        write_tabular_dataframe(_metric_summary_dataframe(safe_dataframe, metric_candidates), writer, summary_sheet)
        sheet_names.append(summary_sheet)

        add_analytics_workbook_charts(
            writer=writer,
            dataframe=safe_dataframe,
            metric_selection=metric_candidates,
            chart_selection=chart_selection,
            data_sheet_name=table_sheet,
            used_names=used_names,
            sheet_names=sheet_names,
            group_fields=group_fields,
        )

        if groupstats_result is not None and groupstats_result.metrics:
            stats_sheet = unique_sheet_name("Groupstats", used_names)
            write_tabular_dataframe(groupstats_result_dataframe(groupstats_result), writer, stats_sheet)
            sheet_names.append(stats_sheet)

        diagnostics_sheet = unique_sheet_name("Diagnostics", used_names)
        write_tabular_dataframe(diagnostics_dataframe(diagnostics), writer, diagnostics_sheet)
        sheet_names.append(diagnostics_sheet)

        parameter_sheet_count = 0
        if separate_parameter_sheets:
            for candidate in metric_candidates:
                if candidate.field_name not in safe_dataframe.columns:
                    continue
                parameter_sheet = unique_sheet_name(candidate.display_label, used_names)
                write_tabular_dataframe(_parameter_dataframe(safe_dataframe, candidate.field_name), writer, parameter_sheet)
                sheet_names.append(parameter_sheet)
                parameter_sheet_count += 1

    return TabularAnalyticsWorkbookResult(
        output_file=str(output_path),
        sheet_names=tuple(sheet_names),
        parameter_sheet_count=parameter_sheet_count,
    )


def _normalize_columns(dataframe: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, str]]:
    mapping: dict[str, str] = {}
    used: set[str] = set()
    renamed: dict[Any, str] = {}
    for index, column in enumerate(dataframe.columns, start=1):
        original = str(column)
        candidate = _safe_column_name(original, fallback=f"column_{index}")
        base = candidate
        suffix = 1
        while candidate.casefold() in used:
            suffix += 1
            candidate = f"{base}_{suffix}"
        used.add(candidate.casefold())
        renamed[column] = candidate
        mapping[original] = candidate
    return dataframe.rename(columns=renamed).copy(), mapping


def _reserve_internal_columns(
    dataframe: pd.DataFrame,
    mapping: dict[str, str],
) -> tuple[pd.DataFrame, dict[str, str]]:
    """Move source columns away from internal analytics column names."""

    renamed: dict[str, str] = {}
    used = {str(column).casefold() for column in dataframe.columns}
    internal_names = {name.casefold() for name in _INTERNAL_COLUMNS}
    for column in dataframe.columns:
        column_name = str(column)
        if column_name.casefold() not in internal_names:
            continue
        base = f"input_{column_name}"
        candidate = base
        suffix = 1
        while candidate.casefold() in used:
            suffix += 1
            candidate = f"{base}_{suffix}"
        used.add(candidate.casefold())
        renamed[column_name] = candidate

    if not renamed:
        return dataframe, mapping

    updated_mapping = {
        original: renamed.get(normalized, normalized)
        for original, normalized in mapping.items()
    }
    return dataframe.rename(columns=renamed).copy(), updated_mapping


def _source_row_numbers(dataframe: pd.DataFrame) -> list[int]:
    if "source_row_number" not in dataframe.columns:
        return list(range(1, len(dataframe.index) + 1))
    values = pd.to_numeric(dataframe["source_row_number"], errors="coerce")
    fallback = pd.Series(range(1, len(dataframe.index) + 1), index=dataframe.index)
    return values.fillna(fallback).astype(int).tolist()


def _display_series(series: pd.Series | None, *, fallback: str, row_count: int) -> list[str]:
    if series is None:
        return [fallback] * row_count
    return [
        text if text else fallback
        for text in series.fillna("").astype(str).map(lambda value: value.strip()).tolist()
    ]


def _display_text(value, *, fallback: str) -> str:
    if pd.isna(value):
        return fallback
    text = str(value).strip()
    return text if text else fallback


def _date_display_series(series: pd.Series | None, row_count: int) -> list[str]:
    if series is None:
        return [""] * row_count
    parsed = pd.to_datetime(series, errors="coerce")
    return [
        "" if pd.isna(value) else value.strftime("%Y-%m-%d %H:%M:%S")
        for value in parsed.tolist()
    ]


def _normalize_group_labels(series: pd.Series, *, default_group: str) -> pd.Series:
    labels = series.fillna(default_group).astype(str).str.strip()
    return labels.mask(labels == "", default_group)


def _first_present(row: Mapping[str, Any], names: tuple[str, ...]) -> Any:
    for name in names:
        if name in row:
            return row[name]
    return None


def _coerce_optional_int(value: Any) -> int | None:
    try:
        if value is None or value != value:
            return None
    except (TypeError, ValueError):
        pass
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def _tabular_grouping_records(grouping_df: Any | None) -> list[Mapping[str, Any]]:
    if grouping_df is None:
        return []
    columns = getattr(grouping_df, "columns", ())
    empty = getattr(grouping_df, "empty", False)
    if len(columns) > 0 and "GROUP" not in columns:
        return []
    if bool(empty):
        return []
    iter_rows = getattr(grouping_df, "iter_rows", None)
    if callable(iter_rows):
        return [
            row
            for row in iter_rows(as_dict=True)
            if isinstance(row, Mapping)
        ]
    to_dict = getattr(grouping_df, "to_dict", None)
    if callable(to_dict):
        try:
            records = to_dict("records")
        except TypeError:
            records = to_dict()
        if isinstance(records, Mapping):
            records = [records]
        return [record for record in records if isinstance(record, Mapping)]
    if isinstance(grouping_df, Iterable) and not isinstance(grouping_df, (str, bytes)):
        records: list[Mapping[str, Any]] = []
        for row in grouping_df:
            if hasattr(row, "__dataclass_fields__"):
                records.append(
                    {
                        "GROUP": getattr(row, "group", None),
                        "GROUP_COLOR": getattr(row, "group_color", None),
                        "REPORT_ID": getattr(row, "report_id", None),
                        "SAMPLE_NUMBER": getattr(row, "sample_number", None),
                    }
                )
            elif isinstance(row, Mapping):
                records.append(row)
        return records
    return []


def _safe_column_name(value: str, *, fallback: str) -> str:
    name = _SAFE_COLUMN_RE.sub("_", str(value or "").strip()).strip("_").lower()
    if not name:
        name = fallback
    if name[0].isdigit():
        name = f"col_{name}"
    return name


def _resolve_requested_or_inferred_column(
    requested: str | None,
    mapping: dict[str, str],
    columns,
    *,
    hints: tuple[str, ...],
) -> str | None:
    requested_column = _resolve_requested_column(requested, mapping, columns)
    if requested_column is not None:
        return requested_column
    lowered = {str(column).casefold(): str(column) for column in columns}
    for hint in hints:
        for lowered_name, column in lowered.items():
            if _column_name_matches_hint(lowered_name, hint):
                return column
    return None


def _column_name_matches_hint(lowered_name: str, hint: str) -> bool:
    if hint in {"id", "ref"}:
        tokens = [token for token in re.split(r"[^a-z0-9]+", lowered_name) if token]
        return hint in tokens
    return hint in lowered_name


def _resolve_requested_column(
    requested: str | None,
    mapping: dict[str, str],
    columns,
) -> str | None:
    if requested:
        requested_text = str(requested).strip()
        if requested_text in columns:
            return requested_text
        if requested_text in mapping:
            return mapping[requested_text]
        safe = _safe_column_name(requested_text, fallback="column")
        if safe in columns:
            return safe
    return None


def _infer_timestamp_column(dataframe: pd.DataFrame, *, hints: tuple[str, ...]) -> str | None:
    lowered = {str(column).casefold(): str(column) for column in dataframe.columns}
    for hint in hints:
        for lowered_name, column in lowered.items():
            if hint in lowered_name and _looks_like_timestamp_column(dataframe[column]):
                return column
    return None


def _looks_like_timestamp_column(series: pd.Series) -> bool:
    if pd.api.types.is_datetime64_any_dtype(series):
        return True
    values = series.dropna()
    if values.empty or pd.api.types.is_numeric_dtype(values):
        return False
    parsed = pd.to_datetime(values, errors="coerce", utc=True)
    valid_count = int(parsed.notna().sum())
    required_count = min(2, len(values.index))
    return valid_count >= required_count and (valid_count / len(values.index)) >= 0.8


def _display_label_from_column(column_name: str) -> str:
    return str(column_name or "").replace("_", " ").strip().title()


def _metric_summary_dataframe(
    dataframe: pd.DataFrame,
    metric_candidates: tuple[ProductionMetricCandidate, ...],
) -> pd.DataFrame:
    rows = []
    for candidate in metric_candidates:
        if candidate.field_name not in dataframe.columns:
            continue
        values = pd.to_numeric(dataframe[candidate.field_name], errors="coerce").dropna()
        values = values[values.abs() < math.inf]
        moments = _SampleMoments()
        for value in values:
            moments.step(float(value))
        mean, stddev = moments.result()
        rows.append(
            {
                "metric": candidate.display_label,
                "field_name": candidate.field_name,
                "n": int(values.count()),
                "mean": mean,
                "median": float(values.median()) if not values.empty else None,
                "std": stddev,
                "min": float(values.min()) if not values.empty else None,
                "max": float(values.max()) if not values.empty else None,
            }
        )
    return pd.DataFrame(rows)


def _parameter_dataframe(dataframe: pd.DataFrame, metric_field: str) -> pd.DataFrame:
    context_columns = [
        column
        for column in (
            "source_row_number",
            "process_datetime",
            "reference",
            TABULAR_GROUP_COLUMN,
            "source_file",
            "source_sheet",
        )
        if column in dataframe.columns
    ]
    columns = list(dict.fromkeys(context_columns + [metric_field]))
    parameter_frame = dataframe.loc[:, columns].copy()
    parameter_frame[metric_field] = pd.to_numeric(parameter_frame[metric_field], errors="coerce")
    return parameter_frame


__all__ = [
    "TABULAR_DEFAULT_GROUP",
    "TABULAR_GROUP_COLUMN",
    "TabularAnalyticsLoadResult",
    "TabularSourceSnapshot",
    "TabularLoadCancelled",
    "TabularSqliteFilterExpression",
    "TabularSqliteStore",
    "TabularAnalyticsWorkbookResult",
    "TabularColumnFilter",
    "TabularFilterResult",
    "TabularGroupingResult",
    "apply_tabular_row_filter",
    "apply_tabular_grouping",
    "build_tabular_file_grouping_dataframe",
    "build_tabular_grouping_dataframe",
    "cleanup_tabular_load_result",
    "compile_tabular_sqlite_grouping_filter",
    "count_tabular_materialized_rows",
    "discover_tabular_metric_candidates",
    "export_tabular_analytics_workbook",
    "list_tabular_excel_sheets",
    "load_tabular_analytics_file",
    "load_tabular_analytics_files",
    "materialize_tabular_dataframe",
    "materialize_tabular_rows",
    "selectable_tabular_source_columns",
    "summarize_tabular_grouping",
    "tabular_file_group_labels",
    "tabular_load_result_row_count",
]
