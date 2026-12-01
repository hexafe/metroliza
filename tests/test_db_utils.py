import ast
from contextlib import closing
import gc
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, unquote, urlsplit

from metroliza.reports.db import (
    QueryResult,
    QueryScope,
    RowBatch,
    backup_sqlite_database,
    chunked_values,
    count_query_scope_rows,
    execute_many_with_retry,
    execute_select_with_columns,
    execute_with_retry,
    iter_query_scope_batches,
    iter_sql_query_batches,
    quote_identifier,
    read_query_scope_result,
    read_sql_dataframe,
    read_sql_query_result,
    run_transaction_with_retry,
    sqlite_query_only_connection_scope,
    sqlite_readonly_connection_scope,
)
from metroliza.reports.characteristic_alias_service import ensure_characteristic_alias_schema


def test_sqlite_connection_contexts_close_explicitly():
    repo_root = Path(__file__).resolve().parents[1]
    offenders: list[str] = []

    for source_root in (repo_root / "scripts", repo_root / "tests"):
        for path in source_root.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            sqlite_connect_names = {
                alias.asname or alias.name
                for node in tree.body
                if isinstance(node, ast.ImportFrom) and node.module == "sqlite3"
                for alias in node.names
                if alias.name == "connect"
            }
            for node in ast.walk(tree):
                if not isinstance(node, ast.With):
                    continue
                for item in node.items:
                    expression = item.context_expr
                    if not isinstance(expression, ast.Call):
                        continue
                    function = expression.func
                    direct_sqlite_connect = (
                        isinstance(function, ast.Attribute)
                        and function.attr == "connect"
                        and isinstance(function.value, ast.Name)
                        and function.value.id == "sqlite3"
                    )
                    direct_readonly_connect = (
                        isinstance(function, ast.Name) and function.id == "_connect_readonly"
                    )
                    imported_sqlite_connect = (
                        isinstance(function, ast.Name)
                        and function.id in sqlite_connect_names
                    )
                    if direct_sqlite_connect or direct_readonly_connect or imported_sqlite_connect:
                        relative_path = path.relative_to(repo_root)
                        offenders.append(f"{relative_path}:{node.lineno}")

    assert offenders == [], (
        "SQLite connection context managers do not close connections; wrap them in "
        f"contextlib.closing: {offenders}"
    )


class TestDbUtils(unittest.TestCase):
    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix='.db')
        os.close(fd)
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute('CREATE TABLE sample (id INTEGER PRIMARY KEY, name TEXT)')
            conn.execute("INSERT INTO sample (name) VALUES ('alpha')")
            conn.execute("INSERT INTO sample (name) VALUES ('beta')")
            conn.commit()

    def tearDown(self):
        if not os.path.exists(self.db_path):
            return

        # SQLite file handles can be released asynchronously on Windows runners.
        # Retry cleanup briefly to avoid flaky WinError 32 teardown failures.
        last_error = None
        for _ in range(20):
            try:
                os.remove(self.db_path)
                return
            except PermissionError as exc:
                last_error = exc
                gc.collect()
                time.sleep(0.05)

        raise last_error

    def test_execute_with_retry_returns_rows(self):
        rows = execute_with_retry(self.db_path, 'SELECT name FROM sample ORDER BY id')
        self.assertEqual(rows, [('alpha',), ('beta',)])

    def test_backup_sqlite_database_writes_integrity_checked_snapshot(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            destination = str(Path(temp_dir) / "snapshot.db")

            backup_sqlite_database(self.db_path, destination)

            with closing(sqlite3.connect(destination)) as connection:
                rows = connection.execute("SELECT name FROM sample ORDER BY id").fetchall()
            self.assertEqual(rows, [("alpha",), ("beta",)])

    def test_sqlite_readonly_connection_scope_reads_without_writes(self):
        from metroliza.reports import db

        before = Path(self.db_path).read_bytes()
        with mock.patch.object(db.sqlite3, "connect", wraps=sqlite3.connect) as connect:
            with sqlite_readonly_connection_scope(self.db_path) as connection:
                self.assertEqual(connect.call_args.kwargs, {"uri": True, "timeout": 5.0})
                self.assertEqual(connection.execute("PRAGMA busy_timeout").fetchone(), (5000,))
                rows = connection.execute("SELECT name FROM sample ORDER BY id").fetchall()
                with self.assertRaises(sqlite3.OperationalError):
                    connection.execute("INSERT INTO sample (name) VALUES ('blocked')")

        self.assertEqual(rows, [("alpha",), ("beta",)])
        self.assertEqual(Path(self.db_path).read_bytes(), before)
        with self.assertRaises(sqlite3.ProgrammingError):
            connection.execute("SELECT 1")

    def test_sqlite_readonly_scope_preserves_uri_timeout_and_persistence_options(self):
        from metroliza.reports import db

        before = Path(self.db_path).read_bytes()
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "scope # próba %25.db"
            source.write_bytes(before)
            statements = []
            real_connect = sqlite3.connect

            def connect(*args, **kwargs):
                connection = real_connect(*args, **kwargs)
                connection.set_trace_callback(statements.append)
                return connection

            with mock.patch.object(db, "persist_sqlite_options", return_value={"cached_statements": 0}):
                with mock.patch.object(db.sqlite3, "connect", side_effect=connect) as observed:
                    with sqlite_readonly_connection_scope(str(source), timeout_s=0.1) as connection:
                        uri = urlsplit(observed.call_args.args[0])
                        self.assertEqual(Path(unquote(uri.path)), source.resolve())
                        self.assertEqual(parse_qs(uri.query), {"mode": ["ro"]})
                        self.assertEqual(observed.call_args.kwargs,
                                         {"uri": True, "timeout": 0.1, "cached_statements": 0})
                        self.assertEqual(statements, [])  # The helper adds no setup SQL or PRAGMAs.
                        self.assertEqual(connection.execute("PRAGMA busy_timeout").fetchone(), (100,))
                        with closing(connection.execute("SELECT name FROM sample ORDER BY id")) as cursor:
                            self.assertEqual(cursor.fetchall(), [("alpha",), ("beta",)])
                        with self.assertRaises(sqlite3.OperationalError):
                            connection.execute("DELETE FROM sample")
            self.assertEqual(source.read_bytes(), before)
            with self.assertRaises(sqlite3.ProgrammingError):
                connection.execute("SELECT 1")

    def test_sqlite_readonly_scope_closes_after_read_error(self):
        with self.assertRaises(sqlite3.OperationalError):
            with sqlite_readonly_connection_scope(self.db_path, timeout_s=0.1) as connection:
                connection.execute("SELECT * FROM missing_table")
        with self.assertRaises(sqlite3.ProgrammingError):
            connection.execute("SELECT 1")

    def test_immutable_snapshot_scope_preserves_bytes_closes_and_creates_no_sidecars(self):
        before = Path(self.db_path).read_bytes()
        with sqlite_readonly_connection_scope(self.db_path, immutable=True) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM sample").fetchone(), (2,))
            with self.assertRaises(sqlite3.OperationalError):
                connection.execute("DELETE FROM sample")
        with self.assertRaises(sqlite3.ProgrammingError):
            connection.execute("SELECT 1")
        self.assertEqual(Path(self.db_path).read_bytes(), before)
        for suffix in ("-wal", "-shm", "-journal"):
            self.assertFalse(Path(self.db_path + suffix).exists())

    def test_sqlite_query_only_connection_scope_blocks_writes_and_closes(self):
        original = Path(self.db_path).read_bytes()
        with sqlite_query_only_connection_scope(self.db_path) as connection:
            with closing(connection.cursor()) as cursor:
                for statement in (
                    "INSERT INTO sample (name) VALUES ('blocked')",
                    "UPDATE sample SET name = 'blocked'",
                    "DELETE FROM sample",
                    "CREATE TABLE blocked (value TEXT)",
                    "DROP TABLE sample",
                ):
                    with self.subTest(statement=statement):
                        with self.assertRaises(sqlite3.OperationalError) as raised:
                            cursor.execute(statement)
                        self.assertEqual(raised.exception.sqlite_errorcode, sqlite3.SQLITE_READONLY)
                rows = cursor.execute("SELECT name FROM sample ORDER BY id").fetchall()

        self.assertEqual(rows, [("alpha",), ("beta",)])
        self.assertEqual(Path(self.db_path).read_bytes(), original)
        with self.assertRaises(sqlite3.ProgrammingError):
            connection.execute("SELECT 1")

    def test_sqlite_query_only_connection_scope_does_not_create_missing_database(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "missing.sqlite"
            with self.assertRaises(sqlite3.OperationalError):
                with sqlite_query_only_connection_scope(str(source)):
                    self.fail("Missing database unexpectedly opened")
            self.assertFalse(source.exists())

    def test_sqlite_query_only_plain_path_has_short_timeout_and_blocks_writes(self):
        from metroliza.reports import db

        real_connect = sqlite3.connect
        connections = []

        def record_connection(*args, **kwargs):
            connection = real_connect(*args, **kwargs)
            connections.append(connection)
            return connection

        with mock.patch.object(db.sqlite3, "connect", side_effect=record_connection) as connect:
            with sqlite_query_only_connection_scope(
                self.db_path, plain_path=True, timeout_s=0.1
            ) as connection:
                self.assertEqual(connect.call_args.args, (self.db_path,))
                self.assertFalse(connect.call_args.kwargs.get("uri", False))
                self.assertEqual(connection.execute("PRAGMA busy_timeout").fetchone(), (100,))
                self.assertEqual(connection.execute("PRAGMA query_only").fetchone(), (1,))
                with self.assertRaises(sqlite3.OperationalError):
                    connection.execute("DELETE FROM sample")
        with self.assertRaises(sqlite3.ProgrammingError):
            connections[0].execute("SELECT 1")

    def test_sqlite_query_only_plain_path_does_not_create_missing_database(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "missing.sqlite"
            with self.assertRaises(sqlite3.OperationalError):
                with sqlite_query_only_connection_scope(str(source), plain_path=True):
                    self.fail("Missing database unexpectedly opened")
            self.assertFalse(source.exists())

    def test_sqlite_query_only_plain_path_closes_when_pragma_fails(self):
        from metroliza.reports import db

        connection = mock.MagicMock()
        connection.cursor.return_value.execute.side_effect = sqlite3.DatabaseError("invalid database")
        with mock.patch.object(db.sqlite3, "connect", return_value=connection):
            with self.assertRaises(sqlite3.DatabaseError):
                with sqlite_query_only_connection_scope(self.db_path, plain_path=True):
                    self.fail("Invalid database unexpectedly opened")
        connection.close.assert_called_once_with()

    def test_execute_with_retry_raises_for_non_transient_error(self):
        with self.assertRaises(sqlite3.OperationalError):
            execute_with_retry(self.db_path, 'SELECT * FROM missing_table')

    def test_execute_with_retry_rolls_back_on_non_operational_error_with_connection(self):
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute('BEGIN')
            conn.execute("INSERT INTO sample (name) VALUES ('gamma')")

            with self.assertRaises(ValueError):
                execute_with_retry(
                    self.db_path,
                    'SELECT name FROM sample WHERE id = ?',
                    params=42,
                    connection=conn,
                )

            conn.execute("INSERT INTO sample (name) VALUES ('delta')")
            conn.commit()

        rows = execute_with_retry(self.db_path, 'SELECT name FROM sample ORDER BY id')
        self.assertEqual(rows, [('alpha',), ('beta',), ('delta',)])


    def test_read_sql_query_result_returns_rows_and_columns(self):
        result = read_sql_query_result(self.db_path, 'SELECT id, name FROM sample ORDER BY id')
        self.assertIsInstance(result, QueryResult)
        self.assertEqual(result.columns, ('id', 'name'))
        self.assertEqual(result.rows, ((1, 'alpha'), (2, 'beta')))
        self.assertEqual(result.column('name'), ('alpha', 'beta'))
        self.assertEqual(result.as_dicts(), [{'id': 1, 'name': 'alpha'}, {'id': 2, 'name': 'beta'}])

    def test_read_sql_query_result_accepts_query_params(self):
        result = read_sql_query_result(
            self.db_path,
            'SELECT id, name FROM sample WHERE name = ?',
            params=('beta',),
        )

        self.assertEqual(result.column('name'), ('beta',))

    def test_query_scope_can_be_counted_materialized_and_streamed(self):
        scope = QueryScope(
            sql='SELECT id, name FROM sample WHERE id >= ? ORDER BY id',
            params=[1],
            columns=('id', 'name'),
            row_count_sql='SELECT COUNT(*) FROM sample WHERE id >= ?',
        )

        result = read_query_scope_result(self.db_path, scope)
        batches = list(iter_query_scope_batches(self.db_path, scope, batch_size=1))

        self.assertEqual(count_query_scope_rows(self.db_path, scope), 2)
        self.assertEqual(result.rows, ((1, 'alpha'), (2, 'beta')))
        self.assertEqual([batch.rows for batch in batches], [((1, 'alpha'),), ((2, 'beta'),)])
        self.assertTrue(all(isinstance(batch, RowBatch) for batch in batches))
        self.assertEqual([batch.offset for batch in batches], [0, 1])
        self.assertEqual(batches[0].as_dicts(), [{'id': 1, 'name': 'alpha'}])

    def test_iter_sql_query_batches_uses_stable_columns_and_offsets(self):
        batches = list(
            iter_sql_query_batches(
                self.db_path,
                'SELECT id, name FROM sample ORDER BY id',
                batch_size=2,
            )
        )

        self.assertEqual(len(batches), 1)
        self.assertEqual(batches[0].columns, ('id', 'name'))
        self.assertEqual(batches[0].row_count, 2)
        self.assertEqual(batches[0].offset, 0)

    def test_cancellable_batches_equal_normal_batches(self):
        query = 'SELECT id, name FROM sample ORDER BY id'
        expected = list(iter_sql_query_batches(self.db_path, query, batch_size=1))
        actual = list(iter_sql_query_batches(self.db_path, query, batch_size=1, should_cancel=lambda: False))

        self.assertEqual(actual, expected)
        self.assertEqual([batch.offset for batch in actual], [0, 1])

    def test_cancellable_batches_preserve_sql_errors(self):
        with self.assertRaises(sqlite3.OperationalError):
            list(iter_sql_query_batches(self.db_path, 'SELECT missing FROM sample', should_cancel=lambda: False))

    def test_cancellable_batches_do_not_replace_caller_connection_handlers(self):
        with closing(sqlite3.connect(self.db_path)) as connection, self.assertRaises(ValueError):
            list(iter_sql_query_batches(self.db_path, 'SELECT 1', connection=connection, should_cancel=lambda: False))

    def test_closing_partial_batches_closes_the_cursor_before_its_connection(self):
        events = []
        connect = sqlite3.connect

        class TrackedCursor(sqlite3.Cursor):
            def close(self):
                events.append('cursor')
                super().close()

        class TrackedConnection(sqlite3.Connection):
            def cursor(self):
                return super().cursor(factory=TrackedCursor)

            def close(self):
                events.append('connection')
                super().close()

        def tracked_connect(*args, **kwargs):
            return connect(*args, **kwargs, factory=TrackedConnection)

        with mock.patch('metroliza.reports.db.sqlite3.connect', tracked_connect):
            batches = iter_sql_query_batches(self.db_path, 'SELECT * FROM sample', batch_size=1, should_cancel=lambda: False)
            try:
                next(batches)
                events.clear()
            finally:
                batches.close()
            self.assertEqual(events, ['cursor', 'connection'])

    def test_cancellable_batches_resume_after_an_exclusive_lock_is_released(self):
        locked, release = threading.Event(), threading.Event()

        def hold_lock():
            with closing(sqlite3.connect(self.db_path)) as connection:
                connection.execute('BEGIN EXCLUSIVE')
                locked.set()
                release.wait(5)
                connection.rollback()

        writer = threading.Thread(target=hold_lock)
        writer.start()
        unlock = threading.Timer(0.2, release.set)
        try:
            self.assertTrue(locked.wait(5))
            unlock.start()
            batches = list(iter_sql_query_batches(
                self.db_path, 'SELECT id, name FROM sample ORDER BY id', batch_size=1, should_cancel=lambda: False
            ))
            self.assertEqual([batch.rows for batch in batches], [((1, 'alpha'),), ((2, 'beta'),)])
            self.assertEqual([batch.offset for batch in batches], [0, 1])
        finally:
            release.set()
            unlock.cancel()
            writer.join()

    def test_read_sql_dataframe_compatibility_wrapper_returns_dataframe(self):
        result = read_sql_dataframe(self.db_path, 'SELECT id, name FROM sample ORDER BY id')

        self.assertEqual(result['name'].tolist(), ['alpha', 'beta'])

    def test_quote_identifier_escapes_embedded_quotes(self):
        self.assertEqual(quote_identifier('source"name'), '"source""name"')

    def test_chunked_values_streams_iterables_without_prefetching(self):
        consumed = []

        def values():
            for value in range(5):
                consumed.append(value)
                yield value

        chunks = chunked_values(values(), chunk_size=2)

        self.assertEqual(next(chunks), (0, 1))
        self.assertEqual(consumed, [0, 1])
        self.assertEqual(next(chunks), (2, 3))
        self.assertEqual(consumed, [0, 1, 2, 3])
        self.assertEqual(next(chunks), (4,))
        self.assertEqual(consumed, [0, 1, 2, 3, 4])
        with self.assertRaises(StopIteration):
            next(chunks)

    def test_read_sql_dataframe_retries_on_transient_lock(self):
        from metroliza.reports import db as db_module

        original_connect = db_module.connect_sqlite
        attempts = {'count': 0}

        def flaky_connect(path, timeout_s=5.0):
            attempts['count'] += 1
            if attempts['count'] == 1:
                raise sqlite3.OperationalError('database is locked')
            return original_connect(path, timeout_s)

        with mock.patch('metroliza.reports.db.connect_sqlite', side_effect=flaky_connect), mock.patch('metroliza.reports.db.time.sleep') as sleep_mock:
            result = read_sql_query_result(
                self.db_path,
                'SELECT id, name FROM sample ORDER BY id',
                retries=2,
                retry_delay_s=0.001,
            )

        self.assertEqual(attempts['count'], 2)
        sleep_mock.assert_called_once_with(0.001)
        self.assertEqual(result.column('name'), ('alpha', 'beta'))

    def test_execute_select_with_columns_returns_rows_and_columns(self):
        rows, column_names = execute_select_with_columns(
            self.db_path,
            'SELECT id, name FROM sample ORDER BY id',
        )
        self.assertEqual(rows, [(1, 'alpha'), (2, 'beta')])
        self.assertEqual(column_names, ['id', 'name'])


    def test_execute_many_with_retry_applies_all_statements_in_single_transaction(self):
        execute_many_with_retry(
            self.db_path,
            [
                ("INSERT INTO sample (name) VALUES (?)", ("gamma",)),
                ("UPDATE sample SET name = ? WHERE name = ?", ("alpha-updated", "alpha")),
            ],
        )
        rows = execute_with_retry(self.db_path, 'SELECT name FROM sample ORDER BY id')
        self.assertEqual(rows, [('alpha-updated',), ('beta',), ('gamma',)])

    def test_run_transaction_with_retry_executes_callback_and_commits(self):
        def operation(cursor):
            cursor.execute("INSERT INTO sample (name) VALUES (?)", ("gamma",))
            cursor.execute("SELECT COUNT(*) FROM sample")
            return cursor.fetchone()[0]

        count = run_transaction_with_retry(self.db_path, operation)
        self.assertEqual(count, 3)

        rows = execute_with_retry(self.db_path, 'SELECT name FROM sample ORDER BY id')
        self.assertEqual(rows, [('alpha',), ('beta',), ('gamma',)])

    def test_run_transaction_with_retry_rolls_back_on_mid_transaction_failure(self):
        def failing_operation(cursor):
            cursor.execute("INSERT INTO sample (name) VALUES (?)", ("gamma",))
            raise RuntimeError("boom")

        with self.assertRaises(RuntimeError):
            run_transaction_with_retry(self.db_path, failing_operation)

        rows = execute_with_retry(self.db_path, 'SELECT name FROM sample ORDER BY id')
        self.assertEqual(rows, [('alpha',), ('beta',)])

    def test_run_transaction_with_retry_avoids_partial_or_duplicate_rows_after_retry(self):
        execute_with_retry(self.db_path, 'CREATE TABLE retried_writes (name TEXT)')
        attempts = {'count': 0}

        def flaky_operation(cursor):
            attempts['count'] += 1
            cursor.execute('INSERT INTO retried_writes (name) VALUES (?)', ('alpha',))
            cursor.execute('INSERT INTO retried_writes (name) VALUES (?)', ('beta',))
            if attempts['count'] == 1:
                raise sqlite3.OperationalError('database is locked')

        run_transaction_with_retry(
            self.db_path,
            flaky_operation,
            retries=1,
            retry_delay_s=0.001,
        )

        rows = execute_with_retry(self.db_path, 'SELECT name FROM retried_writes ORDER BY name')
        self.assertEqual(rows, [('alpha',), ('beta',)])
        self.assertEqual(attempts['count'], 2)

    def test_execute_many_with_retry_retries_on_transient_lock(self):
        from metroliza.reports import db as db_module

        original_connect = db_module.connect_sqlite
        attempts = {'count': 0}

        def flaky_connect(path, timeout_s=5.0):
            attempts['count'] += 1
            if attempts['count'] == 1:
                raise sqlite3.OperationalError('database is locked')
            return original_connect(path, timeout_s)

        with mock.patch('metroliza.reports.db.connect_sqlite', side_effect=flaky_connect), mock.patch('metroliza.reports.db.time.sleep') as sleep_mock:
            execute_many_with_retry(
                self.db_path,
                [("INSERT INTO sample (name) VALUES (?)", ("gamma",))],
                retries=2,
                retry_delay_s=0.001,
            )

        self.assertEqual(attempts['count'], 2)
        sleep_mock.assert_called_once_with(0.001)

        rows = execute_with_retry(self.db_path, 'SELECT name FROM sample ORDER BY id')
        self.assertEqual(rows, [('alpha',), ('beta',), ('gamma',)])

    def test_run_transaction_with_retry_retries_on_transient_lock(self):
        from metroliza.reports import db as db_module

        original_connect = db_module.connect_sqlite
        attempts = {'count': 0}

        def flaky_connect(path, timeout_s=5.0):
            attempts['count'] += 1
            if attempts['count'] == 1:
                raise sqlite3.OperationalError('database is locked')
            return original_connect(path, timeout_s)

        with mock.patch('metroliza.reports.db.connect_sqlite', side_effect=flaky_connect), mock.patch('metroliza.reports.db.time.sleep') as sleep_mock:
            def operation(cursor):
                cursor.execute("SELECT COUNT(*) FROM sample")
                return cursor.fetchone()[0]

            result = run_transaction_with_retry(
                self.db_path,
                operation,
                retries=2,
                retry_delay_s=0.001,
            )

        self.assertEqual(result, 2)
        self.assertEqual(attempts['count'], 2)
        sleep_mock.assert_called_once_with(0.001)

    def test_execute_many_with_retry_supports_duplicate_safe_writes(self):
        execute_many_with_retry(
            self.db_path,
            [('CREATE TABLE IF NOT EXISTS dedupe (name TEXT UNIQUE)', ())],
        )

        execute_many_with_retry(
            self.db_path,
            [
                ('INSERT OR IGNORE INTO dedupe (name) VALUES (?)', ('alpha',)),
                ('INSERT OR IGNORE INTO dedupe (name) VALUES (?)', ('alpha',)),
                ('INSERT OR IGNORE INTO dedupe (name) VALUES (?)', ('beta',)),
            ],
        )

        rows = execute_with_retry(self.db_path, 'SELECT name FROM dedupe ORDER BY name')
        self.assertEqual(rows, [('alpha',), ('beta',)])

    def test_run_transaction_with_retry_recovers_after_real_db_lock_overlap(self):
        """Covers parse/export-style overlap where one writer temporarily locks the DB."""
        errors: list[Exception] = []

        lock_conn = sqlite3.connect(self.db_path, timeout=5.0)
        try:
            lock_conn.execute('BEGIN EXCLUSIVE')

            def export_like_writer():
                try:
                    def operation(cursor):
                        cursor.execute("INSERT INTO sample (name) VALUES (?)", ("overlap-write",))

                    run_transaction_with_retry(
                        self.db_path,
                        operation,
                        retries=10,
                        retry_delay_s=0.02,
                    )
                except Exception as exc:  # pragma: no cover - assertion handled below
                    errors.append(exc)

            with mock.patch(
                'metroliza.reports.db.connect_sqlite',
                side_effect=lambda path, timeout_s=5.0: sqlite3.connect(path, timeout=0.01),
            ):
                writer_thread = threading.Thread(target=export_like_writer)
                writer_thread.start()
                time.sleep(0.08)
                lock_conn.commit()
                writer_thread.join(timeout=3)

            self.assertFalse(writer_thread.is_alive(), 'Writer thread should complete after lock release')
            self.assertEqual(errors, [])

            rows = execute_with_retry(self.db_path, 'SELECT name FROM sample ORDER BY id')
            self.assertEqual(rows, [('alpha',), ('beta',), ('overlap-write',)])
        finally:
            lock_conn.close()

    def test_ensure_characteristic_alias_schema_is_idempotent(self):
        ensure_characteristic_alias_schema(self.db_path)
        ensure_characteristic_alias_schema(self.db_path)

        columns = execute_with_retry(
            self.db_path,
            'PRAGMA table_info(CHARACTERISTIC_ALIASES)',
        )
        column_names = [row[1] for row in columns]
        self.assertEqual(
            column_names,
            [
                'id',
                'alias_name',
                'canonical_name',
                'scope_type',
                'scope_value',
                'created_at',
                'updated_at',
            ],
        )

        indexes = execute_with_retry(
            self.db_path,
            "PRAGMA index_list('CHARACTERISTIC_ALIASES')",
        )
        index_names = {row[1] for row in indexes}
        self.assertIn('characteristic_alias_scope_lookup', index_names)


if __name__ == '__main__':
    unittest.main()
