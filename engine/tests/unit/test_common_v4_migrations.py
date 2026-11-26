"""Verify the canonical Common v4 lineage without changing existing evidence."""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from uuid import uuid4

from cerberus_engine.persistence.common import CommonStore


MIGRATIONS = Path(__file__).resolve().parents[3] / "database/common/migrations"


class CommonV4MigrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "common.sqlite3"
        self.store = CommonStore(self.path)

    def legacy_row(self, *, request_result=None):
        run, source, input_id, file_id = (uuid4() for _ in range(4))
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript((MIGRATIONS / "0001_init.sql").read_text(encoding="utf-8"))
            db.execute("""INSERT INTO common_run
                (common_run_id,case_ref,plugin_id,parser_version,mapping_version,normalization_version,
                 schema_version,config_hash,run_status,started_at_utc,source_manifest_json,
                 source_input_ref,source_parse_run_id)
                VALUES (?,?,'fixture','fixture','fixture','fixture','1',?,'SUCCEEDED',
                        '2026-11-26T00:00:00Z',?,?,?)""",
                       (str(run), uuid4().bytes, "a" * 64, json.dumps({"inputs": {}, "files": {}}), input_id.bytes, uuid4().bytes))
            db.execute("""INSERT INTO source_record
                (source_record_id,common_run_id,source_input_ref,source_file_ref,platform,record_kind,
                 record_locator,record_identity_key) VALUES (?,?,?,?,'ios','fixture','{"row":0}','original-record')""",
                       (str(source), str(run), input_id.bytes, file_id.bytes))
            db.execute("""INSERT INTO app_info
                (common_run_id,source_record_id,occurrence,evidence_file_id,source_location,quality_json,app_id)
                VALUES (?,?,0,?,'{"row":0}','{}','com.example.fixture')""", (str(run), str(source), file_id.bytes))
            if request_result is not None:
                db.execute("""INSERT INTO control
                    (common_run_id,source_record_id,occurrence,evidence_file_id,source_location,quality_json,event_role,request_result)
                    VALUES (?,?,0,?,'{"row":0}','{}','response',?)""", (str(run), str(source), file_id.bytes, request_result))
            db.commit()
        return str(run), str(source)

    def query(self, query):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(query).fetchall()

    def test_empty_database_applies_all_four_canonical_migrations(self):
        self.store.initialize(MIGRATIONS / "0001_init.sql")
        self.assertEqual(self.query("PRAGMA user_version"), [(4,)])
        triggers = {row[0] for row in self.query("SELECT name FROM sqlite_master WHERE type='trigger'")}
        self.assertTrue({"trg_value_basis_kind", "trg_control_text_form", "trg_control_event_role"} <= triggers)
        self.assertEqual(self.query("PRAGMA foreign_key_check"), [])
        self.assertEqual(self.query("PRAGMA integrity_check"), [("ok",)])

    def test_populated_v1_migrates_to_v4_without_changing_ids_or_rows(self):
        run, source = self.legacy_row(request_result="1")
        self.store.initialize(MIGRATIONS)
        self.assertEqual(self.query("PRAGMA user_version"), [(4,)])
        self.assertEqual(self.query("SELECT common_run_id,source_record_id,app_id FROM app_info"),
                         [(run, source, "com.example.fixture")])
        self.assertEqual(self.query("SELECT request_result FROM control"), [("1",)])
        self.assertEqual(self.query("PRAGMA foreign_key_check"), [])
        before = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.store.initialize(MIGRATIONS / "0001_init.sql")
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), before)

    def test_invalid_old_text_form_does_not_partially_migrate_the_original_db(self):
        self.legacy_row(request_result="true")
        before = self.path.read_bytes()
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.initialize(MIGRATIONS)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.query("PRAGMA user_version"), [(1,)])
        self.assertEqual(self.query("SELECT request_result FROM control"), [("true",)])
        self.assertEqual(list(self.root.glob(".common-migration-*")), [])

    def test_unpublished_native_v2_is_preserved_instead_of_misread_as_canonical_v2(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""CREATE TABLE value_basis (
                coordinate_frame TEXT CHECK(coordinate_frame IN ('GNSS_NATIVE')));
                INSERT INTO value_basis VALUES ('GNSS_NATIVE'); PRAGMA user_version=2;""")
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "legacy local coordinate DB"):
            self.store.initialize(MIGRATIONS)
        self.assertEqual(self.path.read_bytes(), before)

    def test_an_unrelated_database_and_missing_migration_chain_are_not_modified(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("CREATE TABLE preserve(value TEXT); INSERT INTO preserve VALUES('original');")
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            self.store.initialize(MIGRATIONS)
        self.assertEqual(self.path.read_bytes(), before)
        incomplete = self.root / "incomplete"
        incomplete.mkdir()
        (incomplete / "0001_init.sql").write_bytes((MIGRATIONS / "0001_init.sql").read_bytes())
        with self.assertRaisesRegex(ValueError, "0001 through 0004"):
            CommonStore(self.root / "missing.sqlite3").initialize(incomplete)
        self.assertFalse((self.root / "missing.sqlite3").exists())
