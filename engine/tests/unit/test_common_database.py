"""Exercise Common DB schema opening through the checked-in migrations."""

import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier

from cerberus_engine.persistence.common_database import (
    COMMON_SCHEMA_VERSION,
    MIGRATIONS,
    open_common_database,
)


class CommonDatabaseTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.database = Path(folder.name) / "common.sqlite3"

    def seed_previous_database(self, version, state):
        with closing(sqlite3.connect(self.database)) as db:
            for migration in sorted(MIGRATIONS.glob("*.sql"))[:version]:
                db.executescript(migration.read_text(encoding="utf-8"))
            with db:
                db.execute(
                    """INSERT INTO common_run (
                           common_run_id, case_ref, plugin_id, parser_version, mapping_version,
                           normalization_version, schema_version, config_hash, run_status, started_at_utc,
                           source_manifest_json, source_input_ref, source_parse_run_id
                       ) VALUES ('run', ?, 'fimi', '1', '1', '1', '1', ?, 'SUCCEEDED',
                           '2026-01-01T00:00:00Z', '{"inputs":{},"files":{}}', ?, ?)""",
                    (bytes(16), "0" * 64, b"i" * 16, b"r" * 16),
                )
                db.execute(
                    """INSERT INTO source_record (
                           source_record_id, common_run_id, source_input_ref, source_file_ref,
                           platform, record_kind, record_locator, source_sequence, record_identity_key
                       ) VALUES ('record', 'run', ?, ?, 'aircraft', 'sample', '{"offset":0}', 0, 'key')""",
                    (b"i" * 16, b"f" * 16),
                )
                db.execute(
                    """INSERT INTO behavior (
                           common_run_id, source_record_id, occurrence, evidence_file_id,
                           source_location, quality_json, flight_state
                       ) VALUES ('run', 'record', 0, ?, '{"offset":0}', '{}', ?)""",
                    (b"f" * 16, state),
                )

    def test_concurrent_initialization_leaves_both_connections_ready(self):
        barrier = Barrier(2)

        def connect():
            barrier.wait(timeout=5)
            with closing(open_common_database(self.database)) as db:
                return (db.execute("PRAGMA user_version").fetchone()[0],
                        db.execute("PRAGMA foreign_keys").fetchone()[0])

        with ThreadPoolExecutor(2) as executor:
            results = list(executor.map(lambda _: connect(), range(2)))

        self.assertEqual(results, [(4, 1)] * 2)

    def test_record_clock_queries_use_both_keys_when_reopening_existing_database(self):
        self.seed_previous_database(4, "1")
        for _ in range(2):
            with closing(open_common_database(self.database, case_ref=bytes(16))) as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 4)
                self.assertEqual(db.execute("SELECT flight_state FROM behavior").fetchone()[0], "1")
                for predicate in (
                    "sample_time_utc_s IS NOT NULL",
                    "((boot_elapsed_s IS NOT NULL)+(flight_elapsed_s IS NOT NULL)+(log_elapsed_s IS NOT NULL))=1",
                ):
                    plan = db.execute(
                        "EXPLAIN QUERY PLAN SELECT DISTINCT time_basis_id FROM time_position "
                        "WHERE common_run_id=? AND source_record_id=? AND " + predicate,
                        ("run", "record"),
                    ).fetchall()
                    detail = " ".join(row[3] for row in plan)
                    self.assertIn("ix_time_position_source_record", detail)
                    self.assertIn("common_run_id=? AND source_record_id=?", detail)
                self.assertIsNone(db.execute("PRAGMA foreign_key_check").fetchone())

    def test_ready_v3_upgrades_and_preserves_existing_rows(self):
        self.seed_previous_database(3, "1")
        with closing(open_common_database(self.database, case_ref=bytes(16))) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 4)
            self.assertEqual(db.execute("SELECT flight_state FROM behavior").fetchone()[0], "1")
            self.assertIsNone(db.execute("PRAGMA foreign_key_check").fetchone())
            with self.assertRaisesRegex(sqlite3.IntegrityError, "stored as 1 or 0"):
                db.execute("UPDATE behavior SET flight_state = 'false'")

    def test_foreign_v3_case_is_rejected_before_migration(self):
        self.seed_previous_database(3, "1")
        original = self.database.read_bytes()
        with self.assertRaisesRegex(ValueError, "belongs to another case"):
            open_common_database(self.database, case_ref=b"x" * 16)
        self.assertEqual(self.database.read_bytes(), original)
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 3)

    def test_v5_preserves_referenced_bases_and_enforces_native_frame_units(self):
        self.seed_previous_database(4, "1")
        add_position = """
            INSERT INTO value_basis (basis_id, common_run_id, basis_kind, basis_key, unit,
                                     coordinate_frame, anchor_record_id, definition_json)
            VALUES (?, 'run', 'position', ?, ?, ?, 'record', '{}')
        """
        with closing(open_common_database(self.database, case_ref=bytes(16))) as db, db:
            db.execute("""
                INSERT INTO value_basis (basis_id, common_run_id, basis_kind, basis_key, unit, time_basis,
                                         anchor_record_id, definition_json)
                VALUES ('clock', 'run', 'time', 'clock', 's', 'relative', 'record', '{}')
            """)
            db.execute("UPDATE behavior SET time_basis_id = 'clock'")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(add_position, ("native", "native", "deg", "GNSS_NATIVE"))

        with closing(open_common_database(self.database, case_ref=bytes(16),
                                          schema_version=COMMON_SCHEMA_VERSION)) as db, db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 5)
            self.assertEqual(db.execute("PRAGMA legacy_alter_table").fetchone()[0], 0)
            self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(tuple(db.execute("""
                SELECT v.basis_id, v.anchor_record_id, v.time_basis
                FROM behavior b JOIN value_basis v ON v.basis_id = b.time_basis_id
            """).fetchone()), ("clock", "record", "relative"))
            db.execute(add_position, ("native", "native", "deg", "GNSS_NATIVE"))
            db.execute(add_position, ("local", "local", "m", "SOURCE_LOCAL"))
            for unit, frame in (("m", "GNSS_NATIVE"), ("deg", "SOURCE_LOCAL")):
                with self.subTest(unit=unit, frame=frame), self.assertRaises(sqlite3.IntegrityError):
                    db.execute(add_position, ("invalid", "invalid", unit, frame))
            with self.assertRaisesRegex(sqlite3.IntegrityError, "definitions are not overwritten"):
                db.execute("UPDATE value_basis SET reference_key = 'changed' WHERE basis_id = 'native'")
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

        with closing(open_common_database(self.database)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 5)

    def test_rejected_v4_change_rolls_back_entire_upgrade(self):
        self.seed_previous_database(2, "true")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "rows_out_of_form"):
            open_common_database(self.database)

        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT flight_state FROM behavior").fetchone()[0], "true")
            self.assertIsNone(db.execute(
                "SELECT 1 FROM sqlite_schema WHERE name = 'new_common_run'"
            ).fetchone())

    def test_nonempty_unversioned_and_newer_database_are_rejected(self):
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("CREATE TABLE unrelated(id INTEGER)")
        with self.assertRaisesRegex(ValueError, "nonempty, unversioned"):
            open_common_database(self.database)
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("PRAGMA user_version = 6")
        with self.assertRaisesRegex(ValueError, "schema version: 6"):
            open_common_database(self.database)
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 6)
            self.assertIsNotNone(db.execute(
                "SELECT 1 FROM sqlite_schema WHERE name = 'unrelated'"
            ).fetchone())
