"""SQLite schema helpers for characteristic alias lookups."""

from __future__ import annotations

import csv
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from itertools import islice

from metroliza.reports.db import (
    execute_with_retry,
    run_transaction_with_retry,
    sqlite_connection_scope,
    sqlite_file_identity,
    sqlite_readonly_connection_scope,
)
from metroliza.shared.diagnostic_events import CharacteristicAliasConflictError


CHARACTERISTIC_ALIAS_TABLE = 'CHARACTERISTIC_ALIASES'


CHARACTERISTIC_ALIAS_SCHEMA_STATEMENTS = (
    f'''CREATE TABLE IF NOT EXISTS {CHARACTERISTIC_ALIAS_TABLE} (
            id INTEGER PRIMARY KEY,
            alias_name TEXT NOT NULL,
            canonical_name TEXT NOT NULL,
            scope_type TEXT NOT NULL,
            scope_value TEXT NULL,
            created_at TEXT NULL,
            updated_at TEXT NULL
        )''',
    f'CREATE INDEX IF NOT EXISTS characteristic_alias_scope_lookup ON {CHARACTERISTIC_ALIAS_TABLE}(alias_name, scope_type, scope_value)',
)

CSV_ALIAS_HEADERS = ('alias_name', 'canonical_name', 'scope_type', 'scope_value')
_ALIAS_FILE_FORMAT = 'metroliza.characteristic_aliases'
_ALIAS_FILE_VERSION = 2
_ALIAS_PRECEDENCE = ('reference', 'global')
_MAX_ALIAS_FILE_BYTES = 1024 * 1024
_MAX_ALIAS_FILE_ROWS = 5_000


class CharacteristicAliasImportValidationError(ValueError):
    """Raised when CSV import validation fails for one or more rows."""

    def __init__(
        self,
        row_errors: list[str],
        *,
        summary: str | None = None,
        row_error_details: list[dict[str, str | int | None]] | None = None,
        total_rows_processed: int = 0,
    ):
        self.row_errors = [str(error or '').strip() for error in (row_errors or []) if str(error or '').strip()]
        self.row_error_details = list(row_error_details or [])
        self.total_rows_processed = int(total_rows_processed or 0)
        self.invalid_rows = len(self.row_error_details) or len(self.row_errors)
        self.valid_rows = max(0, self.total_rows_processed - self.invalid_rows)
        if summary is None:
            summary = 'CSV import contains invalid mapping rows.'
        self.summary = str(summary)
        message_lines = [str(summary)]
        if self.row_errors:
            message_lines.extend(self.row_errors)
        super().__init__('\n'.join(message_lines))


class CharacteristicAliasCsvSchemaError(ValueError):
    """Raised when CSV headers do not match the expected alias import schema."""

    def __init__(
        self,
        *,
        required_columns: tuple[str, ...],
        detected_columns: tuple[str, ...],
        expected_header_example: str,
    ):
        self.required_columns = tuple(required_columns)
        self.detected_columns = tuple(detected_columns)
        self.expected_header_example = str(expected_header_example)
        self.correction_guidance = (
            'Correct the CSV header row to exactly match this order: '
            f'{self.expected_header_example}'
        )
        super().__init__(
            'CSV header/schema mismatch. '
            f'Required columns: {", ".join(self.required_columns)}. '
            f'Detected columns: {", ".join(self.detected_columns) if self.detected_columns else "(none)"}. '
            f'{self.correction_guidance}'
        )


def _build_validation_issue(
    *,
    row_number: int,
    field: str,
    code: str,
    category: str,
    remediation_hint: str,
    message: str,
) -> dict[str, str | int]:
    return {
        'row_number': row_number,
        'field': field,
        'code': code,
        'category': category,
        'remediation_hint': remediation_hint,
        'message': message,
    }


def _validate_alias_mapping_payload(
    payload: dict[str, str | None],
    *,
    row_number: int,
) -> tuple[dict[str, str | None] | None, list[dict[str, str | int]]]:
    """Validate/normalize one payload and return structured issues."""
    alias_name = str(payload.get('alias_name') or '').strip()
    canonical_name = str(payload.get('canonical_name') or '').strip()
    scope_type = str(payload.get('scope_type') or '').strip().lower()
    scope_value = str(payload.get('scope_value') or '').strip() or None

    issues: list[dict[str, str | int]] = []
    if not alias_name:
        issues.append(
            _build_validation_issue(
                row_number=row_number,
                field='alias_name',
                code='missing_alias_name',
                category='missing_required_field',
                remediation_hint='Provide a non-empty alias_name value.',
                message=f'alias_name is required at row {row_number}',
            )
        )

    if not canonical_name:
        issues.append(
            _build_validation_issue(
                row_number=row_number,
                field='canonical_name',
                code='missing_canonical_name',
                category='missing_required_field',
                remediation_hint='Provide the canonical_name to map this alias to.',
                message=f'canonical_name is required at row {row_number}',
            )
        )

    if scope_type not in {'global', 'reference'}:
        issues.append(
            _build_validation_issue(
                row_number=row_number,
                field='scope_type',
                code='invalid_scope_type',
                category='invalid_value',
                remediation_hint="Use scope_type 'global' or 'reference'.",
                message=f'scope_type must be one of: global, reference at row {row_number}',
            )
        )
    elif scope_type == 'reference' and not scope_value:
        issues.append(
            _build_validation_issue(
                row_number=row_number,
                field='scope_value',
                code='reference_scope_requires_scope_value',
                category='scope_requirements',
                remediation_hint='Set scope_value for reference-scoped aliases.',
                message=f'scope_value is required for reference scope at row {row_number}',
            )
        )

    if issues:
        return None, issues

    normalized_scope_type, normalized_scope_value = normalize_alias_scope(scope_type, scope_value)
    return (
        {
            'alias_name': alias_name,
            'canonical_name': canonical_name,
            'scope_type': normalized_scope_type,
            'scope_value': normalized_scope_value,
        },
        [],
    )


def ensure_characteristic_alias_table(cursor) -> None:
    """Create characteristic alias table/indexes in a migration-safe way."""
    for statement in CHARACTERISTIC_ALIAS_SCHEMA_STATEMENTS:
        cursor.execute(statement)




def ensure_characteristic_alias_schema(
    db_path: str,
    *,
    connection=None,
    retries: int = 2,
    retry_delay_s: float = 0.05,
) -> None:
    """Ensure characteristic alias schema exists for an existing or new database."""

    def operation(cursor) -> None:
        ensure_characteristic_alias_table(cursor)

    run_transaction_with_retry(
        db_path,
        operation,
        connection=connection,
        retries=retries,
        retry_delay_s=retry_delay_s,
    )


def normalize_alias_scope(scope_type: str, scope_value: str | None) -> tuple[str, str | None]:
    """Validate and normalize alias scope fields.

    Returns:
        ``(scope_type, scope_value)`` with canonical lowercase scope type.
        For ``global`` scope, ``scope_value`` is always ``None``.
    """
    normalized_scope_type = str(scope_type or '').strip().lower()
    if normalized_scope_type not in {'global', 'reference'}:
        raise ValueError('scope_type must be one of: global, reference')

    normalized_scope_value = str(scope_value or '').strip() or None
    if normalized_scope_type == 'reference' and not normalized_scope_value:
        raise ValueError('scope_value is required for reference scope')

    if normalized_scope_type == 'global':
        return normalized_scope_type, None

    return normalized_scope_type, normalized_scope_value


def normalize_scope_type(scope_type: str, scope_value: str | None) -> tuple[str, str | None]:
    """Compatibility helper for alias scope normalization."""
    return normalize_alias_scope(scope_type, scope_value)


def fetch_characteristic_aliases(
    db_path: str,
    alias_name: str,
    *,
    reference: str | None = None,
    connection: sqlite3.Connection | None = None,
) -> list[dict[str, str | None]]:
    """Fetch aliases for one alias key with reference-first ordering."""
    normalized_alias_name = str(alias_name or '').strip()
    if not normalized_alias_name:
        raise ValueError('alias_name is required')

    query = '''
        SELECT alias_name, canonical_name, scope_type, scope_value
        FROM CHARACTERISTIC_ALIASES
        WHERE alias_name = ?
          AND (
            (scope_type = 'reference' AND scope_value = ?)
            OR scope_type = 'global'
          )
        ORDER BY
            CASE
                WHEN scope_type = 'reference' AND scope_value = ? THEN 0
                WHEN scope_type = 'global' THEN 1
                ELSE 2
            END,
            id ASC
    '''
    rows = execute_with_retry(
        db_path,
        query,
        params=(normalized_alias_name, reference, reference),
        connection=connection,
    )
    return [
        {
            'alias_name': row[0],
            'canonical_name': row[1],
            'scope_type': row[2],
            'scope_value': row[3],
        }
        for row in rows
    ]


def fetch_all_characteristic_aliases(
    db_path: str,
    *,
    connection: sqlite3.Connection | None = None,
    include_identity: bool = False,
    limit: int = -1,
) -> list[dict[str, str | int | None]]:
    """Fetch alias mappings in display order, optionally including storage IDs for review."""
    query = '''
        SELECT alias_name, canonical_name, scope_type, scope_value, id
        FROM CHARACTERISTIC_ALIASES
        ORDER BY alias_name COLLATE NOCASE ASC,
                 scope_type ASC,
                 scope_value COLLATE NOCASE ASC,
                 id ASC
        LIMIT ?
    '''
    rows = execute_with_retry(
        db_path,
        query,
        params=(limit,),
        connection=connection,
    )
    fields = (*CSV_ALIAS_HEADERS, 'id') if include_identity else CSV_ALIAS_HEADERS
    return [dict(zip(fields, row)) for row in rows]


def resolve_characteristic_alias(
    metric_name: str,
    reference: str | None,
    db_path: str,
    *,
    connection: sqlite3.Connection | None = None,
) -> str:
    """Resolve metric name using reference->global alias priority.

    Priority:
      1) exact reference-scoped alias for current reference
      2) global alias
      3) original ``metric_name`` (fallback)
    """
    key = _normalize_resolution_input(metric_name, reference)
    if not key[0]:
        return str(metric_name or '')
    return _resolve_normalized_aliases([key], db_path, connection=connection)[key]


def _normalize_resolution_input(metric_name, reference):
    metric_name = str(metric_name or '').strip()
    if not metric_name:
        return '', None
    reference = None if reference is None or reference != reference else str(reference).strip() or None
    return metric_name, reference


def effective_alias_scope(alias_name, scope_type, scope_value):
    """Return the storage key used at each priority, ignoring legacy global scope values."""
    return alias_name, scope_type, None if scope_type == 'global' else scope_value


def _canonical_targets(alias_name, names):
    return {str(name or '').strip() or alias_name for name in names}


def conflicting_alias_targets(alias_name, names) -> bool:
    """Whether rows for one effective scope produce different output names."""
    return len(_canonical_targets(alias_name, names)) > 1


def _stored_scope_rows(cursor, key):
    return tuple(cursor.execute(
        """
        SELECT id, alias_name, canonical_name, scope_type, scope_value
        FROM CHARACTERISTIC_ALIASES
        WHERE alias_name = ? AND scope_type = ? AND (scope_type = 'global' OR scope_value IS ?)
        ORDER BY id
        """,
        key,
    ).fetchall())


def _save_existing_alias_scope(cursor, key, canonical, previous_rows):
    if not previous_rows:
        cursor.execute(
            "INSERT INTO CHARACTERISTIC_ALIASES (alias_name, scope_type, scope_value, canonical_name) VALUES (?, ?, ?, ?)",
            (*key, canonical),
        )
        return
    if key == effective_alias_scope(previous_rows[0][1], previous_rows[0][3], previous_rows[0][4]):
        cursor.executemany(
            "UPDATE CHARACTERISTIC_ALIASES SET canonical_name = ? WHERE id = ?",
            ((canonical, row[0]) for row in previous_rows if row[2] != canonical),
        )
        return
    cursor.executemany(
        "UPDATE CHARACTERISTIC_ALIASES SET alias_name = ?, scope_type = ?, scope_value = ?, canonical_name = ? WHERE id = ?",
        ((*key, canonical, row[0]) for row in previous_rows),
    )


def _upsert_alias_scope(cursor, key, canonical):
    previous = _stored_scope_rows(cursor, key)
    if conflicting_alias_targets(key[0], (row[2] for row in previous)):
        raise CharacteristicAliasConflictError()
    _save_existing_alias_scope(cursor, key, canonical, previous)


def resolve_characteristic_aliases_bulk(
    keys: list[tuple[str, str | None]],
    alias_db_path: str,
    *,
    connection: sqlite3.Connection | None = None,
) -> dict[tuple[str, str | None], str]:
    """Resolve normalized keys and reject distinct targets at the effective priority."""
    unique_keys = list(dict.fromkeys(
        key for metric_name, reference in keys
        if (key := _normalize_resolution_input(metric_name, reference))[0]
    ))
    if not unique_keys:
        return {}
    return _resolve_normalized_aliases(unique_keys, alias_db_path, connection=connection)


def _resolve_normalized_aliases(unique_keys, alias_db_path, *, connection):
    alias_names = sorted({metric_name for metric_name, _ in unique_keys})
    references = sorted({reference for _, reference in unique_keys if reference})

    alias_name_placeholders = ', '.join('?' for _ in alias_names)
    params: list[str] = list(alias_names)
    if references:
        reference_placeholders = ', '.join('?' for _ in references)
        scope_where = f"(scope_type = 'global' OR (scope_type = 'reference' AND scope_value IN ({reference_placeholders})))"
        params.extend(references)
    else:
        scope_where = "scope_type = 'global'"

    query = f'''
        SELECT alias_name, canonical_name, scope_type, scope_value
        FROM CHARACTERISTIC_ALIASES
        WHERE alias_name IN ({alias_name_placeholders})
          AND {scope_where}
    '''

    try:
        rows = execute_with_retry(
            alias_db_path,
            query,
            params=tuple(params),
            connection=connection,
        )
    except sqlite3.OperationalError as exc:
        if 'no such table: CHARACTERISTIC_ALIASES' in str(exc):
            return {key: key[0] for key in unique_keys}
        raise

    names_by_scope = {}
    for alias_name, canonical_name, scope_type, scope_value in rows:
        scope = effective_alias_scope(alias_name, scope_type, scope_value)
        names_by_scope.setdefault(scope, []).append(canonical_name)
    targets_by_scope = {scope: _canonical_targets(scope[0], names) for scope, names in names_by_scope.items()}

    resolved: dict[tuple[str, str | None], str] = {}
    for metric_name, reference in unique_keys:
        targets = (targets_by_scope.get((metric_name, 'reference', reference))
                   or targets_by_scope.get((metric_name, 'global', None)))
        if targets is not None and len(targets) > 1:
            raise CharacteristicAliasConflictError()
        resolved[(metric_name, reference)] = next(iter(targets)) if targets else metric_name

    return resolved


def _normalize_alias_mapping_payload(payload: dict[str, str | None], *, row_number: int | None = None) -> dict[str, str | None]:
    """Validate and normalize one mapping payload for batch workflows."""
    alias_name = str(payload.get('alias_name') or '').strip()
    canonical_name = str(payload.get('canonical_name') or '').strip()
    scope_type = str(payload.get('scope_type') or '').strip().lower()
    scope_value = str(payload.get('scope_value') or '').strip() or None

    if not alias_name:
        suffix = f' at row {row_number}' if row_number is not None else ''
        raise ValueError(f'alias_name is required{suffix}')

    if not canonical_name:
        suffix = f' at row {row_number}' if row_number is not None else ''
        raise ValueError(f'canonical_name is required{suffix}')

    try:
        normalized_scope_type, normalized_scope_value = normalize_alias_scope(scope_type, scope_value)
    except ValueError as exc:
        suffix = f' at row {row_number}' if row_number is not None else ''
        raise ValueError(f'{exc}{suffix}') from exc

    return {
        'alias_name': alias_name,
        'canonical_name': canonical_name,
        'scope_type': normalized_scope_type,
        'scope_value': normalized_scope_value,
    }


def upsert_characteristic_aliases_bulk(
    db_path: str,
    mappings: list[dict[str, str | None]],
    *,
    connection: sqlite3.Connection | None = None,
    retries: int = 2,
    retry_delay_s: float = 0.05,
    join_transaction: bool = False,
) -> int:
    """Validate and upsert many alias mappings in one transaction."""
    normalized_rows = [
        _normalize_alias_mapping_payload(mapping, row_number=index + 1)
        for index, mapping in enumerate(mappings)
    ]
    if not normalized_rows:
        return 0

    def operation(cursor) -> int:
        if not cursor.connection.in_transaction:
            cursor.execute("BEGIN IMMEDIATE")
        ensure_characteristic_alias_table(cursor)
        for row in normalized_rows:
            key = row['alias_name'], row['scope_type'], row['scope_value']
            _upsert_alias_scope(cursor, key, row['canonical_name'])
        return len(normalized_rows)

    return run_transaction_with_retry(
        db_path,
        operation,
        connection=connection,
        retries=retries,
        retry_delay_s=retry_delay_s,
        join_transaction=join_transaction,
    )


def export_characteristic_aliases_csv(
    db_path: str,
    destination_path: str,
    *,
    connection: sqlite3.Connection | None = None,
) -> int:
    """Export all alias mappings to a CSV file."""
    protect_alias_export_destination(db_path, destination_path)
    rows = fetch_all_characteristic_aliases(db_path, connection=connection)
    with open(destination_path, 'w', newline='', encoding='utf-8') as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=list(CSV_ALIAS_HEADERS))
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    'alias_name': row.get('alias_name') or '',
                    'canonical_name': row.get('canonical_name') or '',
                    'scope_type': row.get('scope_type') or '',
                    'scope_value': row.get('scope_value') or '',
                }
            )
    return len(rows)


def _normalized_csv_headers(fieldnames: list[str] | None) -> list[str]:
    """Return normalized CSV headers suitable for dictionary lookups."""
    return [str(name or '').strip() for name in (fieldnames or [])]


def _read_alias_csv(source_path: str) -> list[dict]:
    """Read and validate without writing; the reviewed rows are the saved rows."""
    with open(source_path, newline='', encoding='utf-8-sig') as csv_file:
        reader = csv.DictReader(csv_file)
        reader.fieldnames = _normalized_csv_headers(reader.fieldnames)

        detected_headers = tuple(reader.fieldnames or [])
        if detected_headers != CSV_ALIAS_HEADERS:
            raise CharacteristicAliasCsvSchemaError(
                required_columns=CSV_ALIAS_HEADERS,
                detected_columns=detected_headers,
                expected_header_example=','.join(CSV_ALIAS_HEADERS),
            )

        rows = []
        row_error_details: list[dict[str, str | int | None]] = []
        seen_keys: dict[tuple[str, str, str | None], int] = {}
        for index, row in enumerate(reader, start=2):
            normalized_row = {str(key or '').strip(): value for key, value in row.items()}
            payload = {
                'alias_name': normalized_row.get('alias_name'),
                'canonical_name': normalized_row.get('canonical_name'),
                'scope_type': normalized_row.get('scope_type'),
                'scope_value': normalized_row.get('scope_value'),
            }
            normalized_payload, issues = _validate_alias_mapping_payload(payload, row_number=index)
            if issues:
                row_error_details.extend(issues)
                continue

            key = (
                str(normalized_payload.get('alias_name') or ''),
                str(normalized_payload.get('scope_type') or ''),
                normalized_payload.get('scope_value'),
            )
            existing_row_number = seen_keys.get(key)
            if existing_row_number is not None:
                alias_name, scope_type, scope_value = key
                scope_suffix = f'/{scope_value}' if scope_value else ''
                row_error_details.append(
                    _build_validation_issue(
                        row_number=index,
                        field='alias_name',
                        code='duplicate_key_collision',
                        category='duplicate_collision',
                        remediation_hint='Remove or merge duplicate alias rows with the same alias_name + scope.',
                        message=(
                            f'duplicate alias/scope key for "{alias_name}" ({scope_type}{scope_suffix}) '
                            f'at row {index}; first seen at row {existing_row_number}'
                        ),
                    )
                )
                continue

            seen_keys[key] = index
            rows.append(normalized_payload)

    if row_error_details:
        row_errors = [str(detail.get('message') or '').strip() for detail in row_error_details if detail.get('message')]
        raise CharacteristicAliasImportValidationError(
            row_errors,
            summary='CSV import failed validation. Fix the row issues below and retry.',
            row_error_details=row_error_details,
            total_rows_processed=(len(rows) + len({int(detail['row_number']) for detail in row_error_details})),
        )

    return rows


def import_characteristic_aliases_csv(
    db_path: str, source_path: str, *, connection: sqlite3.Connection | None = None,
    retries: int = 2, retry_delay_s: float = 0.05,
) -> int:
    """Compatibility batch API; interactive callers use a reviewed import plan."""
    return upsert_characteristic_aliases_bulk(
        db_path,
        _read_alias_csv(source_path),
        connection=connection,
        retries=retries,
        retry_delay_s=retry_delay_s,
    )


@dataclass(frozen=True)
class AliasImportPlan:
    rows: tuple[tuple[str, str, str, str | None], ...]
    snapshot: tuple[tuple[tuple[int, str], ...], ...]
    added: int
    replaced: int
    unchanged: int
    database_path: Path | None = None
    database_identity: tuple[int, int] | None = None

    def replacement_lines(self, limit=20):
        limit = max(0, int(limit))
        replacements = (f'{row[0]} [{row[2]}/{row[3] or ""}]: {old[0][1]} → {row[1]}'
                        for row, old in zip(self.rows, self.snapshot) if old and old[0][1] != row[1])
        lines = list(islice(replacements, limit))
        return lines + ([f'… {self.replaced - limit} more replacement(s)'] if self.replaced > limit else [])


def _alias_key_snapshot(cursor, rows):
    cursor.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='CHARACTERISTIC_ALIASES' COLLATE NOCASE")
    if cursor.fetchone() is None:
        return tuple(() for _ in rows)
    return tuple(
        tuple((row[0], row[2]) for row in _stored_scope_rows(cursor, (alias, scope, value)))
        for alias, _canonical, scope, value in rows
    )


def preview_characteristic_aliases_csv(db_path: str, source_path: str) -> AliasImportPlan:
    return _preview_alias_rows(db_path, _read_alias_csv(source_path))


def _preview_alias_rows(db_path, mappings) -> AliasImportPlan:
    rows = tuple(tuple(row[field] for field in CSV_ALIAS_HEADERS) for row in mappings)
    snapshot = tuple(() for _ in rows)
    path = Path(db_path).expanduser().resolve()
    identity = sqlite_file_identity(path)
    if identity is not None:
        with sqlite_readonly_connection_scope(path) as connection:
            cursor = connection.cursor()
            try:
                cursor.execute("BEGIN")
                _check_alias_database_owner(db_path, path, identity, cursor)
                snapshot = _alias_key_snapshot(cursor, rows)
            finally:
                cursor.close()
    if any(conflicting_alias_targets(row[0], (item[1] for item in old)) for row, old in zip(rows, snapshot)):
        raise CharacteristicAliasConflictError()
    added = sum(not old for old in snapshot)
    replaced = sum(bool(old) and old[0][1] != row[1] for row, old in zip(rows, snapshot))
    return AliasImportPlan(rows, snapshot, added, replaced, len(rows) - added - replaced, path, identity)


def apply_characteristic_alias_import(db_path: str, plan: AliasImportPlan, *, replace: bool = False) -> int:
    """Recheck all affected keys under the write lock before the first mutation."""
    if plan.database_path is not None:
        if (Path(db_path).expanduser().resolve() != plan.database_path
                or sqlite_file_identity(plan.database_path) != plan.database_identity):
            raise ValueError("The selected database changed after preview. Preview the mapping file again.")

    def operation(cursor):
        cursor.execute("BEGIN IMMEDIATE")
        if plan.database_identity is not None:
            _check_alias_database_owner(db_path, plan.database_path, plan.database_identity, cursor)
        if _alias_key_snapshot(cursor, plan.rows) != plan.snapshot:
            raise ValueError("Mappings changed after preview. Nothing was imported; preview the mapping file again.")
        rows = [dict(zip(CSV_ALIAS_HEADERS, row)) for row, old in zip(plan.rows, plan.snapshot)
                if not old or (replace and old[0][1] != row[1])]
        return upsert_characteristic_aliases_bulk(
            db_path, rows, connection=cursor.connection, join_transaction=True,
        )
    return run_transaction_with_retry(db_path, operation)


def protect_alias_export_destination(db_path, destination_path) -> None:
    source = Path(db_path)
    destination = Path(destination_path)
    for database_name in {source, source.resolve()}:
        candidates = (database_name, *(Path(f'{database_name}{suffix}') for suffix in ('-wal', '-shm', '-journal')))
        if any(_same_alias_file(candidate, destination) for candidate in candidates):
            raise ValueError("Choose an export file separate from the source database and its companion files.")


def _same_alias_file(source, destination):
    if source.resolve() == destination.resolve():
        return True
    try:
        return destination.samefile(source)
    except FileNotFoundError:
        return False


def _portable_alias_rows(mappings, *, collapse_equal=False):
    if not isinstance(mappings, list) or len(mappings) > _MAX_ALIAS_FILE_ROWS:
        raise ValueError(f"The mapping file supports up to {_MAX_ALIAS_FILE_ROWS:,} entries.")
    rows = {}
    for number, mapping in enumerate(mappings, start=1):
        if not isinstance(mapping, dict) or mapping.keys() != set(CSV_ALIAS_HEADERS):
            raise ValueError(f"Mapping {number} must contain only names and scope fields.")
        if any(not isinstance(mapping[key], str) for key in CSV_ALIAS_HEADERS[:-1]):
            raise ValueError(f"Mapping {number} names and scope type must be text.")
        if mapping['scope_value'] is not None and not isinstance(mapping['scope_value'], str):
            raise ValueError(f"Mapping {number} scope value must be text or null.")
        normalized = _normalize_alias_mapping_payload(mapping, row_number=number)
        key = effective_alias_scope(
            normalized['alias_name'], normalized['scope_type'], normalized['scope_value'],
        )
        if key in rows and (not collapse_equal or normalized != rows[key]):
            raise ValueError(f"Mapping {number} repeats an effective alias scope. Resolve the duplicate first.")
        rows[key] = normalized
    return list(rows.values())


def _unique_alias_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("The mapping file contains a duplicate JSON field.")
    return fields


def _validate_alias_file_schema(document):
    if not isinstance(document, dict) or document.get('format') != _ALIAS_FILE_FORMAT:
        raise ValueError("Choose a Metroliza name-matches JSON file.")
    version = document.get('version')
    if type(version) is not int or version not in (1, _ALIAS_FILE_VERSION):
        raise ValueError("This Metroliza version does not support the mapping file version.")
    fields = {'format', 'version', 'mappings'}
    # Version 1 always resolved by reference before falling back to the global name.
    if version == _ALIAS_FILE_VERSION:
        fields.add('precedence')
        if document.get('precedence') != list(_ALIAS_PRECEDENCE):
            raise ValueError("The mapping file contains unsupported alias precedence.")
    if document.keys() != fields:
        raise ValueError("The mapping file contains unsupported fields.")


def preview_characteristic_aliases_json(db_path: str, source_path: str) -> AliasImportPlan:
    """Validate a portable mapping file before calling the shared read-only preview."""
    with open(source_path, 'rb') as source:
        raw = source.read(_MAX_ALIAS_FILE_BYTES + 1)
    if len(raw) > _MAX_ALIAS_FILE_BYTES:
        raise ValueError("The mapping file is larger than 1 MiB.")
    try:
        document = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique_alias_fields)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("The mapping file is not valid UTF-8 JSON.") from exc
    _validate_alias_file_schema(document)
    return _preview_alias_rows(db_path, _portable_alias_rows(document['mappings']))


def build_characteristic_aliases_json(db_path: str) -> tuple[bytes, int]:
    """Export versioned name/scope fields, independent of database identities and rows."""
    with sqlite_readonly_connection_scope(db_path) as connection:
        connection.execute('BEGIN')
        table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='CHARACTERISTIC_ALIASES' COLLATE NOCASE"
        ).fetchone()
        rows = fetch_all_characteristic_aliases(
            db_path, connection=connection, limit=_MAX_ALIAS_FILE_ROWS + 1,
        ) if table else []
    mappings = _portable_alias_rows(rows, collapse_equal=True)
    # Display order breaks case-insensitive ties by database row ID. Portable keys are exact.
    mappings.sort(key=lambda row: (row['alias_name'], row['scope_type'], row['scope_value'] or ''))
    payload = json.dumps(
        {'format': _ALIAS_FILE_FORMAT, 'version': _ALIAS_FILE_VERSION,
         'precedence': _ALIAS_PRECEDENCE, 'mappings': mappings},
        ensure_ascii=False, indent=2,
    ).encode('utf-8') + b'\n'
    if len(payload) > _MAX_ALIAS_FILE_BYTES:
        raise ValueError("The mapping configuration exceeds the 1 MiB file limit.")
    return payload, len(mappings)


def save_manual_characteristic_alias(db_path, payload, previous=None) -> None:
    """Commit the checked alias and keep collision detection in the same transaction."""
    def key(values):
        scope_type, scope_value = normalize_alias_scope(values["scope_type"], values["scope_value"])
        return str(values["alias_name"]).strip(), scope_type, scope_value

    target = key(payload)
    canonical = str(payload["canonical_name"]).strip()
    if not target[0] or not canonical:
        raise ValueError("Enter both names before saving.")
    original = key(previous) if previous is not None else None

    def operation(cursor):
        cursor.execute("BEGIN IMMEDIATE")
        ensure_characteristic_alias_table(cursor)
        source = _stored_scope_rows(cursor, original) if original is not None else ()
        if original is not None:
            targets = _canonical_targets(original[0], (row[2] for row in source))
            if len(targets) > 1:
                raise CharacteristicAliasConflictError()
            if targets != _canonical_targets(original[0], [previous["canonical_name"]]):
                raise ValueError("The original match changed. Reopen it before saving.")
        if target != original and _stored_scope_rows(cursor, target):
            raise ValueError("This name match already exists for the selected scope.")
        _save_existing_alias_scope(cursor, target, canonical, source)
    run_transaction_with_retry(db_path, operation)


def upsert_characteristic_alias(
    db_path: str,
    alias_name: str,
    canonical_name: str,
    scope_type: str,
    scope_value: str | None = None,
    *,
    connection: sqlite3.Connection | None = None,
    retries: int = 2,
    retry_delay_s: float = 0.05,
) -> None:
    """Create or update one alias row keyed by alias + normalized scope."""
    normalized_alias_name = str(alias_name or '').strip()
    if not normalized_alias_name:
        raise ValueError('alias_name is required')

    normalized_canonical_name = str(canonical_name or '').strip()
    if not normalized_canonical_name:
        raise ValueError('canonical_name is required')

    normalized_scope_type, normalized_scope_value = normalize_alias_scope(scope_type, scope_value)

    def operation(cursor) -> None:
        if not cursor.connection.in_transaction:
            cursor.execute("BEGIN IMMEDIATE")
        key = normalized_alias_name, normalized_scope_type, normalized_scope_value
        _upsert_alias_scope(cursor, key, normalized_canonical_name)

    run_transaction_with_retry(
        db_path,
        operation,
        connection=connection,
        retries=retries,
        retry_delay_s=retry_delay_s,
    )


_STALE_ALIAS_DELETE = 'This name match changed after it was loaded. Reload the list and review it again.'
_STALE_DATABASE_BINDING = 'The selected database changed after the list was loaded. Reload the list and try again.'


def _normalize_expected_alias_delete(expected_mapping, expected_database_path, expected_database_identity):
    expected = None
    if expected_mapping is not None:
        scope_type, scope_value = normalize_alias_scope(
            str(expected_mapping.get('scope_type') or ''), expected_mapping.get('scope_value'),
        )
        expected = {
            'alias_name': str(expected_mapping.get('alias_name') or '').strip(),
            'canonical_name': str(expected_mapping.get('canonical_name') or '').strip(),
            'scope_type': scope_type,
            'scope_value': scope_value,
        }
    if expected_database_path is None:
        if expected_database_identity is not None:
            raise ValueError(_STALE_DATABASE_BINDING)
        return expected, None
    if expected is None:
        raise ValueError('A database identity check requires the selected mapping values.')
    try:
        path = Path(expected_database_path).expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError(_STALE_DATABASE_BINDING) from exc
    if expected_database_identity is None or sqlite_file_identity(path) != expected_database_identity:
        raise ValueError(_STALE_DATABASE_BINDING)
    return expected, path


def _check_alias_database_owner(db_path, expected_path, expected_identity, cursor=None):
    if expected_path is None:
        return
    try:
        current_path = Path(db_path).expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError(_STALE_DATABASE_BINDING) from exc
    if current_path != expected_path or sqlite_file_identity(expected_path) != expected_identity:
        raise ValueError(_STALE_DATABASE_BINDING)
    if cursor is not None:
        opened_path = cursor.execute('PRAGMA database_list').fetchone()[2]
        try:
            if Path(opened_path).resolve(strict=True) != expected_path:
                raise ValueError
        except (OSError, RuntimeError, ValueError) as exc:
            raise ValueError(_STALE_DATABASE_BINDING) from exc


def repair_characteristic_alias_conflict(
    db_path, key, expected_rows, keep_id, *, expected_database_path, expected_database_identity,
):
    """Align one reviewed effective scope without deleting any row."""
    expected_path = Path(expected_database_path).expanduser().resolve()
    if expected_database_identity is None:
        raise ValueError(_STALE_DATABASE_BINDING)
    _check_alias_database_owner(db_path, expected_path, expected_database_identity)

    def operation(cursor):
        cursor.execute('BEGIN IMMEDIATE')
        _check_alias_database_owner(db_path, expected_path, expected_database_identity, cursor)
        actual = _stored_scope_rows(cursor, key)
        if actual != expected_rows or not conflicting_alias_targets(key[0], (row[2] for row in actual)):
            raise ValueError('The conflicting name matches changed. Reload the list and review them again.')
        winner = next((row for row in actual if row[0] == keep_id), None)
        if winner is None or not str(winner[2] or '').strip():
            raise ValueError('Select a conflicting row with the common name you want to keep.')
        _save_existing_alias_scope(cursor, key, winner[2], actual)
        _check_alias_database_owner(db_path, expected_path, expected_database_identity, cursor)

    with sqlite_connection_scope(
        str(expected_path), initialize_wal=False, existing_identity=expected_database_identity,
    ) as connection:
        run_transaction_with_retry(db_path, operation, connection=connection)


def _record_deleted_alias(cursor, row, mapping):
    cursor.execute(
        '''
        CREATE TABLE IF NOT EXISTS main.metroliza_characteristic_alias_deletions (
            deletion_id INTEGER PRIMARY KEY,
            schema_version INTEGER NOT NULL,
            deleted_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
            mapping_json TEXT NOT NULL
        )
        '''
    )
    columns = cursor.execute('PRAGMA main.table_info(metroliza_characteristic_alias_deletions)')
    expected_columns = (
        ('deletion_id', 'INTEGER', 0, 1),
        ('schema_version', 'INTEGER', 1, 0),
        ('deleted_at_utc', 'TEXT', 1, 0),
        ('mapping_json', 'TEXT', 1, 0),
    )
    if tuple((name, kind, required, key) for _, name, kind, required, _, key in columns) != expected_columns:
        raise sqlite3.DatabaseError('The local Metroliza name match history table has an incompatible layout.')
    receipt = {'id': row[0], **mapping, 'created_at': row[3], 'updated_at': row[4]}
    cursor.execute(
        'INSERT INTO main.metroliza_characteristic_alias_deletions (schema_version, mapping_json) VALUES (1, ?)',
        (json.dumps(receipt, ensure_ascii=False, allow_nan=False),),
    )
    cursor.execute(
        '''DELETE FROM main.metroliza_characteristic_alias_deletions WHERE deletion_id < (
            SELECT deletion_id FROM main.metroliza_characteristic_alias_deletions
            ORDER BY deletion_id DESC LIMIT 1 OFFSET 99)'''
    )


def _delete_unchecked_alias(cursor, alias_name, scope_type, scope_value):
    cursor.execute(
        '''
        DELETE FROM CHARACTERISTIC_ALIASES
        WHERE alias_name = ? AND scope_type = ?
          AND ((scope_value IS NULL AND ? IS NULL) OR scope_value = ?)
        ''',
        (alias_name, scope_type, scope_value, scope_value),
    )
    return int(cursor.rowcount or 0)


def _delete_confirmed_alias(cursor, db_path, alias_name, scope_type, scope_value,
                            expected, expected_path, expected_identity):
    if not cursor.connection.in_transaction:
        cursor.execute('BEGIN IMMEDIATE')
    _check_alias_database_owner(db_path, expected_path, expected_identity, cursor)
    cursor.execute(
        '''
        SELECT id, canonical_name, scope_value, created_at, updated_at
        FROM CHARACTERISTIC_ALIASES
        WHERE alias_name = ? AND scope_type = ?
          AND ((scope_value IS NULL AND ? IS NULL) OR scope_value = ?)
        ''',
        (alias_name, scope_type, scope_value, scope_value),
    )
    rows = cursor.fetchall()
    if len(rows) != 1:
        raise ValueError(_STALE_ALIAS_DELETE)
    actual = {
        'alias_name': alias_name,
        'canonical_name': str(rows[0][1]),
        'scope_type': scope_type,
        'scope_value': rows[0][2],
    }
    if actual != expected:
        raise ValueError(_STALE_ALIAS_DELETE)
    _record_deleted_alias(cursor, rows[0], actual)
    cursor.execute(
        '''
        DELETE FROM CHARACTERISTIC_ALIASES
        WHERE id = ? AND alias_name = ? AND canonical_name = ? AND scope_type = ?
          AND ((scope_value IS NULL AND ? IS NULL) OR scope_value = ?)
        ''',
        (rows[0][0], alias_name, expected['canonical_name'], scope_type, scope_value, scope_value),
    )
    if cursor.rowcount != 1:
        raise ValueError(_STALE_ALIAS_DELETE)
    _check_alias_database_owner(db_path, expected_path, expected_identity, cursor)
    return 1


def delete_characteristic_alias(
    db_path: str,
    alias_name: str,
    scope_type: str,
    scope_value: str | None = None,
    *,
    expected_mapping: dict[str, str | None] | None = None,
    expected_database_path: str | Path | None = None,
    expected_database_identity: tuple[int, int] | None = None,
    connection: sqlite3.Connection | None = None,
    retries: int = 2,
    retry_delay_s: float = 0.05,
) -> int:
    """Delete one alias row, preserving its rule locally when an expectation is supplied."""
    normalized_alias_name = str(alias_name or '').strip()
    if not normalized_alias_name:
        raise ValueError('alias_name is required')

    scope_type, scope_value = normalize_alias_scope(scope_type, scope_value)
    expected, expected_path = _normalize_expected_alias_delete(
        expected_mapping, expected_database_path, expected_database_identity,
    )
    _check_alias_database_owner(db_path, expected_path, expected_database_identity)
    operation_path = str(expected_path) if expected_path is not None else db_path

    def operation(cursor) -> int:
        if expected is None:
            return _delete_unchecked_alias(cursor, normalized_alias_name, scope_type, scope_value)
        return _delete_confirmed_alias(
            cursor, db_path, normalized_alias_name, scope_type, scope_value,
            expected, expected_path, expected_database_identity,
        )

    return run_transaction_with_retry(
        operation_path,
        operation,
        connection=connection,
        retries=retries,
        retry_delay_s=retry_delay_s,
    )
