import csv
from contextlib import closing
import json
import tempfile
import unittest
from pathlib import Path
from sqlite3 import IntegrityError, connect

import pytest

from metroliza.reports.characteristic_alias_service import (
    CharacteristicAliasConflictError,
    CharacteristicAliasCsvSchemaError,
    CharacteristicAliasImportValidationError,
    delete_characteristic_alias,
    ensure_characteristic_alias_schema,
    export_characteristic_aliases_csv,
    fetch_all_characteristic_aliases,
    fetch_characteristic_aliases,
    import_characteristic_aliases_csv,
    normalize_alias_scope,
    repair_characteristic_alias_conflict,
    resolve_characteristic_alias,
    resolve_characteristic_aliases_bulk,
    save_manual_characteristic_alias,
    upsert_characteristic_alias,
    upsert_characteristic_aliases_bulk,
)
from metroliza.reports.db import sqlite_file_identity
from metroliza.reports.characteristic_alias_service import (
    apply_characteristic_alias_import,
    build_characteristic_aliases_json,
    preview_characteristic_aliases_json,
)


def test_portable_alias_file_publishes_only_effective_name_and_scope_fields(tmp_path):
    source = str(tmp_path / 'source.db')
    target = str(tmp_path / 'target.db')
    ensure_characteristic_alias_schema(source)
    ensure_characteristic_alias_schema(target)
    upsert_characteristic_alias(source, '=1+1', 'Średnica', 'global')
    upsert_characteristic_alias(source, '=1+1', 'Lokalna', 'reference', 'R1')
    with closing(connect(source)) as connection, connection:
        connection.execute(
            'INSERT INTO CHARACTERISTIC_ALIASES(alias_name, canonical_name, scope_type, scope_value) '
            "VALUES ('=1+1', 'Średnica', 'global', 'legacy ignored scope')"
        )
    data, count = build_characteristic_aliases_json(source)
    assert count == 2
    assert json.loads(data) == {
        'format': 'metroliza.characteristic_aliases',
        'version': 2,
        'precedence': ['reference', 'global'],
        'mappings': [
            {'alias_name': '=1+1', 'canonical_name': 'Średnica', 'scope_type': 'global', 'scope_value': None},
            {'alias_name': '=1+1', 'canonical_name': 'Lokalna', 'scope_type': 'reference', 'scope_value': 'R1'},
        ],
    }
    exported = tmp_path / 'matches.json'
    exported.write_bytes(data)
    before = Path(target).read_bytes()
    plan = preview_characteristic_aliases_json(target, str(exported))
    assert Path(target).read_bytes() == before
    assert (plan.added, plan.replaced, plan.unchanged) == (2, 0, 0)
    assert apply_characteristic_alias_import(target, plan) == 2
    assert resolve_characteristic_alias('=1+1', reference='R1', db_path=target) == 'Lokalna'
    assert resolve_characteristic_alias('=1+1', reference='R2', db_path=target) == 'Średnica'

    original = Path(source).read_bytes()
    with pytest.raises(ValueError, match='separate from the source database'):
        export_characteristic_aliases_csv(source, source)
    assert Path(source).read_bytes() == original

    with closing(connect(source)) as connection, connection:
        connection.execute(
            'INSERT INTO CHARACTERISTIC_ALIASES(alias_name, canonical_name, scope_type) '
            "VALUES ('=1+1', 'Other name', 'global')"
        )
    with pytest.raises(ValueError, match='effective alias scope'):
        build_characteristic_aliases_json(source)


@pytest.mark.parametrize(
    ('contents', 'message'),
    [
        (b'{"format":"metroliza.characteristic_aliases","version":123,"mappings":[]}', 'does not support'),
        (b'{"format":"metroliza.characteristic_aliases","version":1,"version":1,"mappings":[]}', 'duplicate'),
        (b'{"format":"metroliza.characteristic_aliases","version":1,"mappings":[],"source":"private"}', 'unsupported fields'),
        (b' ' * (1024 * 1024 + 1), 'larger than 1 MiB'),
    ],
)
def test_portable_alias_preview_rejects_unsupported_files_without_writing(tmp_path, contents, message):
    database = str(tmp_path / 'target.db')
    ensure_characteristic_alias_schema(database)
    source = tmp_path / 'matches.json'
    source.write_bytes(contents)
    before = Path(database).read_bytes()
    with pytest.raises(ValueError, match=message):
        preview_characteristic_aliases_json(database, str(source))
    assert Path(database).read_bytes() == before


def test_alias_import_refuses_a_replaced_database_even_when_rows_match(tmp_path):
    target = tmp_path / 'target.db'
    replacement = tmp_path / 'replacement.db'
    for database in (target, replacement):
        ensure_characteristic_alias_schema(str(database))
    source = tmp_path / 'matches.json'
    source.write_text(json.dumps({
        'format': 'metroliza.characteristic_aliases', 'version': 1, 'mappings': [{
            'alias_name': 'Width', 'canonical_name': 'Width mm', 'scope_type': 'global', 'scope_value': None,
        }],
    }))
    plan = preview_characteristic_aliases_json(str(target), str(source))
    replacement.replace(target)
    before = target.read_bytes()
    with pytest.raises(ValueError, match='database changed after preview'):
        apply_characteristic_alias_import(str(target), plan, replace=True)
    assert target.read_bytes() == before


@pytest.mark.parametrize('suffix', ['-wal', '-shm', '-journal'])
def test_alias_csv_export_protects_the_database_companion_files(tmp_path, suffix):
    database = str(tmp_path / 'db.sqlite')
    ensure_characteristic_alias_schema(database)
    companion = Path(database + suffix)
    companion.write_bytes(b'simulated SQLite companion file')
    with pytest.raises(ValueError, match='source database and its companion files'):
        export_characteristic_aliases_csv(database, str(companion))
    assert companion.read_bytes() == b'simulated SQLite companion file'


class TestCharacteristicAliasService(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = f"{self.temp_dir.name}/aliases.sqlite"
        ensure_characteristic_alias_schema(self.db_path)

    def test_normalize_alias_scope_validates_and_normalizes(self):
        self.assertEqual(normalize_alias_scope('global', 'ignored'), ('global', None))
        self.assertEqual(normalize_alias_scope('reference', 'REF-1'), ('reference', 'REF-1'))

        with self.assertRaisesRegex(ValueError, 'scope_type must be one of'):
            normalize_alias_scope('local', 'x')

        with self.assertRaisesRegex(ValueError, 'scope_value is required'):
            normalize_alias_scope('reference', None)

    def _seed_conflicts(self):
        with closing(connect(self.db_path)) as connection, connection:
            connection.executemany(
                "INSERT INTO CHARACTERISTIC_ALIASES(alias_name,canonical_name,scope_type,scope_value) VALUES (?,?,?,?)",
                [
                    ("Raw alias", "Target A", "global", None),
                    ("Raw alias", "Target B", "global", "legacy value"),
                    ("Raw alias", "Reference target", "reference", "REF-1"),
                    ("Raw alias", " Reference target ", "reference", "REF-1"),
                    ("Raw alias", "REF2-A", "reference", "REF-2"),
                    ("Raw alias", "REF2-B", "reference", "REF-2"),
                    ("Other alias", "Reference target", "global", None),
                ],
            )

    def test_aliases_share_effective_scope_and_distinct_targets_fail_without_values(self):
        self._seed_conflicts()
        resolve = resolve_characteristic_alias
        bulk = resolve_characteristic_aliases_bulk
        self.assertEqual(resolve(" Raw alias ", " REF-1 ", self.db_path), "Reference target")
        self.assertEqual(bulk([("Raw alias", "REF-1"), ("Other alias", "REF-1"), ("Unmapped", None)], self.db_path), {
            ("Raw alias", "REF-1"): "Reference target", ("Other alias", "REF-1"): "Reference target",
            ("Unmapped", None): "Unmapped",
        })
        for ref in (None, "REF-2", "ANOTHER"):
            with self.assertRaises(CharacteristicAliasConflictError) as error:
                resolve("Raw alias", ref, self.db_path)
            self.assertNotIn("Raw alias", str(error.exception))
            self.assertNotIn("Target A", str(error.exception))
            self.assertNotIn("REF-2", str(error.exception))
            with self.assertRaises(CharacteristicAliasConflictError):
                bulk([("Other alias", ref), ("Raw alias", ref)], self.db_path)

    def test_repair_is_exact_and_subsequent_edits_keep_agreeing_rows_consistent(self):
        self._seed_conflicts()
        key = ("Raw alias", "global", None)
        args = dict(expected_database_path=self.db_path, expected_database_identity=sqlite_file_identity(self.db_path))
        with closing(connect(self.db_path)) as connection, connection:
            sql = "SELECT id, alias_name, canonical_name, scope_type, scope_value FROM CHARACTERISTIC_ALIASES ORDER BY id"
            before = connection.execute(sql).fetchall()
            snapshot, selected = tuple(before[:2]), before[1][0]
            connection.execute("UPDATE CHARACTERISTIC_ALIASES SET canonical_name = 'New third choice' WHERE id = ?", (selected,))
        with self.assertRaisesRegex(ValueError, "changed"):
            repair_characteristic_alias_conflict(self.db_path, key, snapshot, selected, **args)
        with self.assertRaises(CharacteristicAliasConflictError):
            upsert_characteristic_alias(self.db_path, "Raw alias", "No unreviewed overwrite", "global")
        current = tuple((row[0], row[1], "New third choice", row[3], row[4]) if row[0] == selected else row
                        for row in snapshot)
        repair_characteristic_alias_conflict(self.db_path, key, current, selected, **args)
        self.assertEqual(resolve_characteristic_alias("Raw alias", None, self.db_path), "New third choice")
        old = dict(zip(('alias_name', 'canonical_name', 'scope_type', 'scope_value'),
                       ("Raw alias", "New third choice", "global", None)))
        save_manual_characteristic_alias(self.db_path, {**old, "canonical_name": "Final name"}, previous=old)
        with closing(connect(self.db_path)) as connection:
            after = connection.execute(sql).fetchall()
        self.assertEqual(after[:2], [(row[0], row[1], "Final name", row[3], row[4]) for row in before[:2]])
        self.assertEqual(after[2:], before[2:])

    def test_scope_repair_rolls_back_when_update_fails_and_rejects_database_replacement(self):
        self._seed_conflicts()
        key = ("Raw alias", "global", None)
        args = dict(expected_database_path=self.db_path, expected_database_identity=sqlite_file_identity(self.db_path))
        with closing(connect(self.db_path)) as connection, connection:
            connection.execute(
                "INSERT INTO CHARACTERISTIC_ALIASES VALUES (99,'Raw alias','Third','global',NULL,NULL,NULL)"
            )
            sql = "SELECT id, alias_name, canonical_name, scope_type, scope_value FROM CHARACTERISTIC_ALIASES ORDER BY id"
            before = connection.execute(sql).fetchall()
            snapshot = tuple(row for row in before if row[1] == "Raw alias" and row[3] == "global")
            connection.execute(
                "CREATE TRIGGER stop_alias_repair BEFORE UPDATE OF canonical_name ON CHARACTERISTIC_ALIASES "
                "WHEN old.id=99 BEGIN SELECT RAISE(ABORT, 'synthetic alias update interruption'); END"
            )
        with self.assertRaisesRegex(IntegrityError, "synthetic alias update interruption"):
            repair_characteristic_alias_conflict(self.db_path, key, snapshot, 2, **args)
        replacement = Path(self.db_path).with_name("replacement.db")
        with closing(connect(self.db_path)) as connection, closing(connect(replacement)) as copy:
            self.assertEqual(connection.execute(sql).fetchall(), before)
            connection.backup(copy)
        replacement.replace(self.db_path)
        with self.assertRaisesRegex(ValueError, "database changed"):
            repair_characteristic_alias_conflict(self.db_path, key, snapshot, 2, **args)
        with closing(connect(self.db_path)) as connection:
            self.assertEqual(connection.execute(sql).fetchall(), before)

    def test_ensure_schema_is_idempotent_and_preserves_existing_rows(self):
        ensure_characteristic_alias_schema(self.db_path)
        ensure_characteristic_alias_schema(self.db_path)

        upsert_characteristic_alias(
            self.db_path,
            alias_name='AX-1',
            canonical_name='CANON-1',
            scope_type='global',
        )

        ensure_characteristic_alias_schema(self.db_path)
        fetched = fetch_all_characteristic_aliases(self.db_path)
        self.assertEqual(len(fetched), 1)
        self.assertEqual(fetched[0]['alias_name'], 'AX-1')

        with closing(connect(self.db_path)) as connection, connection:
            index_rows = connection.execute("PRAGMA index_list('CHARACTERISTIC_ALIASES')").fetchall()
        self.assertTrue(any('characteristic_alias_scope_lookup' in row[1] for row in index_rows))

    def test_ensure_schema_is_migration_safe_on_existing_database(self):
        legacy_db_path = f"{self.temp_dir.name}/legacy.sqlite"
        with closing(connect(legacy_db_path)) as connection, connection:
            connection.execute('CREATE TABLE IF NOT EXISTS LEGACY_TABLE(id INTEGER PRIMARY KEY, value TEXT)')
            connection.execute("INSERT INTO LEGACY_TABLE(value) VALUES ('legacy-row')")
            connection.commit()

        ensure_characteristic_alias_schema(legacy_db_path)

        with closing(connect(legacy_db_path)) as connection, connection:
            legacy_rows = connection.execute('SELECT value FROM LEGACY_TABLE').fetchall()
            alias_table_row = connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='CHARACTERISTIC_ALIASES'"
            ).fetchone()

        self.assertEqual(legacy_rows, [('legacy-row',)])
        self.assertEqual(alias_table_row, ('CHARACTERISTIC_ALIASES',))

    def test_upsert_validates_required_fields(self):
        with self.assertRaisesRegex(ValueError, 'alias_name is required'):
            upsert_characteristic_alias(
                self.db_path,
                alias_name='  ',
                canonical_name='CANON',
                scope_type='global',
            )

        with self.assertRaisesRegex(ValueError, 'canonical_name is required'):
            upsert_characteristic_alias(
                self.db_path,
                alias_name='AX-1',
                canonical_name=' ',
                scope_type='global',
            )

    def test_validation_reference_scope_requires_scope_value_global_does_not(self):
        with self.assertRaisesRegex(ValueError, 'scope_value is required for reference scope'):
            upsert_characteristic_alias(
                self.db_path,
                alias_name='AX-2',
                canonical_name='CANON-AX-2',
                scope_type='reference',
                scope_value='  ',
            )

        upsert_characteristic_alias(
            self.db_path,
            alias_name='AX-3',
            canonical_name='CANON-AX-3',
            scope_type='global',
            scope_value=None,
        )
        fetched = fetch_characteristic_aliases(self.db_path, 'AX-3', reference='REF-999')
        self.assertEqual(len(fetched), 1)
        self.assertEqual(fetched[0]['scope_type'], 'global')
        self.assertIsNone(fetched[0]['scope_value'])

    def test_fetch_and_resolve_priority_reference_then_global_then_fallback(self):
        upsert_characteristic_alias(
            self.db_path,
            alias_name='M1 - X',
            canonical_name='GLOBAL-CANON',
            scope_type='global',
            scope_value='SHOULD-BE-CLEARED',
        )
        upsert_characteristic_alias(
            self.db_path,
            alias_name='M1 - X',
            canonical_name='REF-CANON',
            scope_type='reference',
            scope_value='REF-001',
        )

        fetched = fetch_characteristic_aliases(self.db_path, 'M1 - X', reference='REF-001')
        self.assertEqual([row['canonical_name'] for row in fetched], ['REF-CANON', 'GLOBAL-CANON'])
        self.assertEqual(fetched[1]['scope_value'], None)

        self.assertEqual(resolve_characteristic_alias('M1 - X', 'REF-001', self.db_path), 'REF-CANON')
        self.assertEqual(resolve_characteristic_alias('M1 - X', 'REF-002', self.db_path), 'GLOBAL-CANON')
        self.assertEqual(resolve_characteristic_alias('UNKNOWN-METRIC', 'REF-001', self.db_path), 'UNKNOWN-METRIC')

    def test_resolver_uses_global_when_reference_scoped_entry_is_missing(self):
        upsert_characteristic_alias(
            self.db_path,
            alias_name='M2 - X',
            canonical_name='GLOBAL-M2',
            scope_type='global',
        )

        self.assertEqual(resolve_characteristic_alias('M2 - X', 'REF-NOT-MAPPED', self.db_path), 'GLOBAL-M2')

    def test_resolver_falls_back_to_original_metric_when_no_mapping_exists(self):
        self.assertEqual(resolve_characteristic_alias('NO-MAPPING', 'REF-100', self.db_path), 'NO-MAPPING')

    def test_bulk_resolver_applies_reference_then_global_then_fallback(self):
        upsert_characteristic_alias(
            self.db_path,
            alias_name='M1 - X',
            canonical_name='GLOBAL-CANON',
            scope_type='global',
        )
        upsert_characteristic_alias(
            self.db_path,
            alias_name='M1 - X',
            canonical_name='REF-CANON',
            scope_type='reference',
            scope_value='REF-001',
        )

        resolved = resolve_characteristic_aliases_bulk(
            [
                ('M1 - X', 'REF-001'),
                ('M1 - X', 'REF-002'),
                ('UNKNOWN-METRIC', 'REF-001'),
                ('   ', 'REF-001'),
            ],
            self.db_path,
        )

        self.assertEqual(resolved[('M1 - X', 'REF-001')], 'REF-CANON')
        self.assertEqual(resolved[('M1 - X', 'REF-002')], 'GLOBAL-CANON')
        self.assertEqual(resolved[('UNKNOWN-METRIC', 'REF-001')], 'UNKNOWN-METRIC')
        self.assertNotIn(('   ', 'REF-001'), resolved)

    def test_resolve_returns_original_when_alias_table_is_missing(self):
        db_path = f"{self.temp_dir.name}/no_alias_schema.sqlite"
        self.assertEqual(resolve_characteristic_alias('M1 - X', 'REF-001', db_path), 'M1 - X')

    def test_upsert_updates_existing_scope_row_and_delete_removes_it(self):
        upsert_characteristic_alias(
            self.db_path,
            alias_name='DIA - X',
            canonical_name='DIA-CANON-1',
            scope_type='reference',
            scope_value='REF-101',
        )
        upsert_characteristic_alias(
            self.db_path,
            alias_name='DIA - X',
            canonical_name='DIA-CANON-2',
            scope_type='reference',
            scope_value='REF-101',
        )

        fetched = fetch_characteristic_aliases(self.db_path, 'DIA - X', reference='REF-101')
        self.assertEqual([row['canonical_name'] for row in fetched], ['DIA-CANON-2'])

        deleted_count = delete_characteristic_alias(
            self.db_path,
            alias_name='DIA - X',
            scope_type='reference',
            scope_value='REF-101',
        )
        self.assertEqual(deleted_count, 1)
        self.assertEqual(resolve_characteristic_alias('DIA - X', 'REF-101', self.db_path), 'DIA - X')

    def test_confirmed_delete_keeps_bounded_local_recovery_rule(self):
        mapping = {
            'alias_name': 'DIA - X', 'canonical_name': 'Diameter',
            'scope_type': 'reference', 'scope_value': 'REF-101',
        }
        upsert_characteristic_alias(self.db_path, **mapping)

        self.assertEqual(delete_characteristic_alias(
            self.db_path, mapping['alias_name'], mapping['scope_type'], mapping['scope_value'],
            expected_mapping=mapping,
        ), 1)

        with closing(connect(self.db_path)) as connection:
            deleted = connection.execute(
                'SELECT schema_version, mapping_json FROM metroliza_characteristic_alias_deletions'
            ).fetchone()
        self.assertEqual(deleted[0], 1)
        self.assertEqual(json.loads(deleted[1])['canonical_name'], 'Diameter')
        self.assertEqual(json.loads(deleted[1])['scope_value'], 'REF-101')

        with closing(connect(self.db_path)) as connection:
            recoverable = connection.execute(
                'SELECT mapping_json FROM metroliza_characteristic_alias_deletions'
            ).fetchone()[0]
        restored = json.loads(recoverable)
        upsert_characteristic_alias(
            self.db_path, restored['alias_name'], restored['canonical_name'],
            restored['scope_type'], restored['scope_value'],
        )
        self.assertEqual(resolve_characteristic_alias('DIA - X', 'REF-101', self.db_path), 'Diameter')

    def test_confirmed_delete_rejects_changed_rule_and_preserves_current_value(self):
        mapping = {
            'alias_name': 'DIA - X', 'canonical_name': 'Diameter',
            'scope_type': 'global', 'scope_value': None,
        }
        upsert_characteristic_alias(self.db_path, **mapping)
        upsert_characteristic_alias(self.db_path, 'DIA - X', 'Width', 'global')

        with self.assertRaisesRegex(ValueError, 'changed after it was loaded'):
            delete_characteristic_alias(
                self.db_path, 'DIA - X', 'global', expected_mapping=mapping,
            )

        self.assertEqual(resolve_characteristic_alias('DIA - X', None, self.db_path), 'Width')

    def test_confirmed_delete_rejects_same_path_database_replacement(self):
        mapping = {
            'alias_name': 'DIA - X', 'canonical_name': 'Diameter',
            'scope_type': 'global', 'scope_value': None,
        }
        upsert_characteristic_alias(self.db_path, **mapping)
        expected_identity = sqlite_file_identity(Path(self.db_path))
        replacement = f'{self.db_path}.replacement'
        ensure_characteristic_alias_schema(replacement)
        upsert_characteristic_alias(replacement, **mapping)
        Path(self.db_path).rename(f'{self.db_path}.original')
        Path(replacement).rename(self.db_path)

        with self.assertRaisesRegex(ValueError, 'selected database changed'):
            delete_characteristic_alias(
                self.db_path, 'DIA - X', 'global', expected_mapping=mapping,
                expected_database_path=self.db_path, expected_database_identity=expected_identity,
            )

        self.assertEqual(resolve_characteristic_alias('DIA - X', None, self.db_path), 'Diameter')
        with closing(connect(self.db_path)) as connection:
            self.assertEqual(connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name='metroliza_characteristic_alias_deletions'"
            ).fetchone(), None)

    def test_confirmed_delete_does_not_recreate_missing_loaded_database(self):
        mapping = {
            'alias_name': 'DIA - X', 'canonical_name': 'Diameter',
            'scope_type': 'global', 'scope_value': None,
        }
        upsert_characteristic_alias(self.db_path, **mapping)
        expected_identity = sqlite_file_identity(Path(self.db_path))
        Path(self.db_path).unlink()

        with self.assertRaisesRegex(ValueError, 'selected database changed'):
            delete_characteristic_alias(
                self.db_path, 'DIA - X', 'global', expected_mapping=mapping,
                expected_database_path=self.db_path, expected_database_identity=expected_identity,
            )
        self.assertFalse(Path(self.db_path).exists())

    def test_confirmed_delete_rolls_back_local_recovery_record_if_delete_fails(self):
        mapping = {
            'alias_name': 'DIA - X', 'canonical_name': 'Diameter',
            'scope_type': 'global', 'scope_value': None,
        }
        upsert_characteristic_alias(self.db_path, **mapping)
        with closing(connect(self.db_path)) as connection, connection:
            connection.execute(
                "CREATE TRIGGER refuse_alias_delete BEFORE DELETE ON CHARACTERISTIC_ALIASES "
                "BEGIN SELECT RAISE(ABORT, 'protected alias'); END"
            )

        with self.assertRaisesRegex(Exception, 'protected alias'):
            delete_characteristic_alias(
                self.db_path, 'DIA - X', 'global', expected_mapping=mapping,
            )

        self.assertEqual(resolve_characteristic_alias('DIA - X', None, self.db_path), 'Diameter')
        with closing(connect(self.db_path)) as connection:
            self.assertIsNone(connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name='metroliza_characteristic_alias_deletions'"
            ).fetchone())

    def test_fetch_all_characteristic_aliases_returns_deterministic_rows(self):
        upsert_characteristic_alias(
            self.db_path,
            alias_name='B-ALIAS',
            canonical_name='CANON-B',
            scope_type='global',
        )
        upsert_characteristic_alias(
            self.db_path,
            alias_name='A-ALIAS',
            canonical_name='CANON-A1',
            scope_type='reference',
            scope_value='REF-2',
        )
        upsert_characteristic_alias(
            self.db_path,
            alias_name='A-ALIAS',
            canonical_name='CANON-A0',
            scope_type='global',
        )

        fetched = fetch_all_characteristic_aliases(self.db_path)
        self.assertEqual(
            [(row['alias_name'], row['canonical_name'], row['scope_type'], row['scope_value']) for row in fetched],
            [
                ('A-ALIAS', 'CANON-A0', 'global', None),
                ('A-ALIAS', 'CANON-A1', 'reference', 'REF-2'),
                ('B-ALIAS', 'CANON-B', 'global', None),
            ],
        )

    def test_bulk_upsert_is_atomic_when_validation_fails(self):
        upsert_characteristic_alias(
            self.db_path,
            alias_name='EXISTING',
            canonical_name='CANON-EXISTING',
            scope_type='global',
        )

        with self.assertRaisesRegex(ValueError, 'alias_name is required at row 2'):
            upsert_characteristic_aliases_bulk(
                self.db_path,
                [
                    {'alias_name': 'A1', 'canonical_name': 'C1', 'scope_type': 'global', 'scope_value': None},
                    {'alias_name': ' ', 'canonical_name': 'C2', 'scope_type': 'global', 'scope_value': None},
                ],
            )

        fetched = fetch_all_characteristic_aliases(self.db_path)
        self.assertEqual(len(fetched), 1)
        self.assertEqual(fetched[0]['alias_name'], 'EXISTING')

    def test_export_and_import_csv_round_trip(self):
        upsert_characteristic_alias(
            self.db_path,
            alias_name='DIA - X',
            canonical_name='DIAMETER - X',
            scope_type='global',
        )
        upsert_characteristic_alias(
            self.db_path,
            alias_name='DIA - X',
            canonical_name='DIAMETER - X REF',
            scope_type='reference',
            scope_value='REF-1',
        )

        csv_path = f"{self.temp_dir.name}/aliases.csv"
        exported_count = export_characteristic_aliases_csv(self.db_path, csv_path)
        self.assertEqual(exported_count, 2)

        with open(csv_path, newline='', encoding='utf-8') as csv_file:
            rows = list(csv.DictReader(csv_file))
        self.assertEqual(len(rows), 2)
        self.assertEqual(set(rows[0].keys()), {'alias_name', 'canonical_name', 'scope_type', 'scope_value'})

        imported_db_path = f"{self.temp_dir.name}/aliases_imported.sqlite"
        ensure_characteristic_alias_schema(imported_db_path)
        imported_count = import_characteristic_aliases_csv(imported_db_path, csv_path)
        self.assertEqual(imported_count, 2)

        imported_rows = fetch_all_characteristic_aliases(imported_db_path)
        self.assertEqual(
            [(row['alias_name'], row['canonical_name'], row['scope_type'], row['scope_value']) for row in imported_rows],
            [
                ('DIA - X', 'DIAMETER - X', 'global', None),
                ('DIA - X', 'DIAMETER - X REF', 'reference', 'REF-1'),
            ],
        )

    def test_import_csv_handles_utf8_bom_header(self):
        csv_path = f"{self.temp_dir.name}/bom_aliases.csv"
        with open(csv_path, 'w', newline='', encoding='utf-8-sig') as csv_file:
            writer = csv.DictWriter(csv_file, fieldnames=['alias_name', 'canonical_name', 'scope_type', 'scope_value'])
            writer.writeheader()
            writer.writerow(
                {
                    'alias_name': 'AX-BOM',
                    'canonical_name': 'CANON-BOM',
                    'scope_type': 'global',
                    'scope_value': '',
                }
            )

        imported_count = import_characteristic_aliases_csv(self.db_path, csv_path)
        self.assertEqual(imported_count, 1)
        self.assertEqual(resolve_characteristic_alias('AX-BOM', 'REF', self.db_path), 'CANON-BOM')


    def test_import_csv_reports_structured_row_validation_errors(self):
        csv_path = f"{self.temp_dir.name}/invalid_aliases.csv"
        with open(csv_path, 'w', newline='', encoding='utf-8') as csv_file:
            writer = csv.DictWriter(csv_file, fieldnames=['alias_name', 'canonical_name', 'scope_type', 'scope_value'])
            writer.writeheader()
            writer.writerow({'alias_name': '', 'canonical_name': 'CAN-1', 'scope_type': 'global', 'scope_value': ''})
            writer.writerow({'alias_name': 'AX-2', 'canonical_name': '', 'scope_type': 'global', 'scope_value': ''})
            writer.writerow({'alias_name': 'AX-3', 'canonical_name': 'CAN-3', 'scope_type': 'local', 'scope_value': ''})
            writer.writerow({'alias_name': 'AX-3', 'canonical_name': 'CAN-3', 'scope_type': 'reference', 'scope_value': ''})
            writer.writerow({'alias_name': 'AX-4', 'canonical_name': 'CAN-4A', 'scope_type': 'global', 'scope_value': ''})
            writer.writerow({'alias_name': 'AX-4', 'canonical_name': 'CAN-4B', 'scope_type': 'global', 'scope_value': ''})

        with self.assertRaises(CharacteristicAliasImportValidationError) as ctx:
            import_characteristic_aliases_csv(self.db_path, csv_path)

        error = ctx.exception
        self.assertEqual(error.total_rows_processed, 6)
        self.assertEqual(len(error.row_errors), 5)
        self.assertIn('alias_name is required at row 2', error.row_errors[0])
        self.assertIn('canonical_name is required at row 3', error.row_errors[1])
        self.assertIn('scope_type must be one of: global, reference at row 4', error.row_errors[2])
        self.assertIn('scope_value is required for reference scope at row 5', error.row_errors[3])
        self.assertIn('duplicate alias/scope key for "AX-4" (global) at row 7; first seen at row 6', error.row_errors[4])

        self.assertEqual(len(error.row_error_details), 5)
        self.assertEqual(error.row_error_details[0]['code'], 'missing_alias_name')
        self.assertEqual(error.row_error_details[0]['category'], 'missing_required_field')
        self.assertEqual(error.row_error_details[1]['code'], 'missing_canonical_name')
        self.assertEqual(error.row_error_details[2]['code'], 'invalid_scope_type')
        self.assertEqual(error.row_error_details[3]['code'], 'reference_scope_requires_scope_value')
        self.assertEqual(error.row_error_details[4]['code'], 'duplicate_key_collision')
        self.assertEqual(error.row_error_details[4]['field'], 'alias_name')
        self.assertEqual(error.row_error_details[4]['category'], 'duplicate_collision')
        self.assertEqual(error.row_error_details[4]['row_number'], 7)
        self.assertIn('Remove or merge duplicate alias rows', error.row_error_details[4]['remediation_hint'])

    def test_import_csv_requires_expected_headers(self):
        csv_path = f"{self.temp_dir.name}/bad_aliases.csv"
        with open(csv_path, 'w', newline='', encoding='utf-8') as csv_file:
            writer = csv.DictWriter(csv_file, fieldnames=['alias_name', 'canonical_name'])
            writer.writeheader()
            writer.writerow({'alias_name': 'A1', 'canonical_name': 'C1'})

        with self.assertRaises(CharacteristicAliasCsvSchemaError) as ctx:
            import_characteristic_aliases_csv(self.db_path, csv_path)

        error = ctx.exception
        self.assertEqual(error.required_columns, ('alias_name', 'canonical_name', 'scope_type', 'scope_value'))
        self.assertEqual(error.detected_columns, ('alias_name', 'canonical_name'))
        self.assertEqual(error.expected_header_example, 'alias_name,canonical_name,scope_type,scope_value')
        self.assertIn('exactly match this order', error.correction_guidance)


if __name__ == '__main__':
    unittest.main()
