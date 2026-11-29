"""Exercise the documented producer shape against real Evidence rows."""

from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace as DTO
import unittest
from uuid import UUID

from cerberus_engine.parsing.errors import ParserError, fail
from cerberus_engine.parsing.handoff import run_prepared_input, available_profiles
from cerberus_engine.plugin_runtime import PluginRegistry
from engine.tests.support.fixture_builder import prepare_fixture

ROOT = Path(__file__).resolve().parents[3]


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        manifest = prepare_fixture(ROOT / "engine/tests/fixtures/package.info",
                                   Path(self.temp.name), fixture_kind="synthetic")
        info = json.loads(manifest.read_text(encoding="utf-8"))
        self.folder = manifest.parent
        self.db = self.folder / "evidence.sqlite"
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE target_file SET file_role='primary'")
            db.execute("UPDATE file_entry SET access_state='READY',hash_status='COMPUTED'")
            row = db.execute("SELECT case_id,input_source_id,file_entry_id,logical_path,vfs_path_spec,sha256,size_bytes,access_state FROM file_entry JOIN input_source USING(input_source_id)").fetchone()
        locator = json.loads(row[4])
        locator.pop("work_relative_path", None)
        file = DTO(file_entry_id=UUID(bytes=row[2]), file_role="primary", is_required=True,
                   work_path=self.folder / "source/package.info", content_hash_snapshot=row[5],
                   original_path=row[3], original_locator=locator,
                   size_bytes=row[6], access_state=row[7], format_check=None)
        target = DTO(target_id=UUID(info["target_id"]), profile_key="hover.x1_pro.aircraft.package_info",
                     profile_version="1", data_format=None, format_version=None, files=(file,),
                     case_id=UUID(bytes=row[0]), input_source_id=UUID(bytes=row[1]))
        with closing(sqlite3.connect(self.db)) as db:
            target.data_format = db.execute("SELECT data_format FROM parsing_target").fetchone()[0]
        self.prepared = DTO(case_id=UUID(bytes=row[0]), input_source_id=UUID(bytes=row[1]),
                            database_path=self.db, workspace_path=self.folder / "source", targets=(target,))
        self.registry = PluginRegistry()
        self.registry.load_path(ROOT / "engine/tests/fixtures/plugins/hover_x1_pro/plugin.py")

    def runs(self):
        with closing(sqlite3.connect(self.db)) as db:
            return db.execute("SELECT parse_status,attempt_number FROM parse_run ORDER BY attempt_number").fetchall()

    def test_primary_profile_stream_and_retry_keep_ids_and_original_locator(self):
        records = []
        outcome, = run_prepared_input(self.prepared, self.registry, records.append)
        self.assertEqual(outcome.result.status, "SUCCEEDED")
        self.assertEqual(len(records), 1)
        self.assertEqual(dict(records[0].context["original_file_locator"]), self.prepared.targets[0].files[0].original_locator)
        run_prepared_input(self.prepared, self.registry, lambda _: None)
        self.assertEqual(self.runs(), [("SUCCEEDED", 1), ("SUCCEEDED", 2)])

    def test_stale_snapshot_does_not_allocate_attempt(self):
        self.prepared.targets[0].files[0].content_hash_snapshot = "0" * 64
        outcome, = run_prepared_input(self.prepared, self.registry, lambda _: None)
        self.assertEqual(outcome.error.code, "INPUT_TARGET_INVALID")
        self.assertEqual(self.runs(), [])

    def test_session_work_path_is_not_part_of_original_locator(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            raw, = db.execute("SELECT vfs_path_spec FROM file_entry").fetchone()
            locator = json.loads(raw)
            locator["work_relative_path"] = "old-session/package.info"
            db.execute("UPDATE file_entry SET vfs_path_spec=?", (json.dumps(locator),))
        records = []
        outcome, = run_prepared_input(self.prepared, self.registry, records.append)
        self.assertEqual(outcome.result.status, "SUCCEEDED")
        self.assertNotIn("work_relative_path", records[0].context["original_file_locator"])
        self.assertEqual(records[0].context["original_file_locator"], self.prepared.targets[0].files[0].original_locator)

    def test_received_target_identity_must_match_envelope(self):
        from uuid import uuid4
        for field in ("case_id", "input_source_id"):
            with self.subTest(field=field):
                received = deepcopy(self.prepared)
                setattr(received.targets[0], field, uuid4())
                outcome, = run_prepared_input(received, self.registry, lambda _: None)
                self.assertEqual(outcome.error.code, "INPUT_TARGET_INVALID")
        self.assertEqual(self.runs(), [])

    def test_received_size_and_access_state_must_match_database(self):
        for field, value in (("size_bytes", 1), ("access_state", "FAILED"), ("is_required", 1)):
            with self.subTest(field=field):
                received = deepcopy(self.prepared)
                setattr(received.targets[0].files[0], field, value)
                outcome, = run_prepared_input(received, self.registry, lambda _: None)
                self.assertEqual(outcome.error.code, "INPUT_TARGET_INVALID")
        self.assertEqual(self.runs(), [])

    def test_available_file_requires_readable_regular_registered_entry(self):
        for field, value in (("entry_type", "directory"), ("hash_status", "FAILED"), ("access_state", "FAILED")):
            with self.subTest(field=field):
                with closing(sqlite3.connect(self.db)) as db, db:
                    old, = db.execute("SELECT " + field + " FROM file_entry").fetchone()
                    db.execute("UPDATE file_entry SET " + field + "=?", (value,))
                received = deepcopy(self.prepared)
                if field == "access_state":
                    received.targets[0].files[0].access_state = value
                outcome, = run_prepared_input(received, self.registry, lambda _: None)
                self.assertEqual(outcome.error.code, "INPUT_TARGET_INVALID")
                with closing(sqlite3.connect(self.db)) as db, db:
                    db.execute("UPDATE file_entry SET " + field + "=?", (old,))
        self.assertEqual(self.runs(), [])

    def test_registered_size_is_checked_against_physical_bytes(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE file_entry SET size_bytes=size_bytes+1")
        self.prepared.targets[0].files[0].size_bytes += 1
        outcome, = run_prepared_input(self.prepared, self.registry, lambda _: None)
        self.assertEqual(outcome.error.code, "INPUT_SIZE_MISMATCH")
        self.assertEqual(self.runs(), [])

    def test_work_path_in_received_original_locator_is_rejected(self):
        self.prepared.targets[0].files[0].original_locator["work_relative_path"] = "source/package.info"
        outcome, = run_prepared_input(self.prepared, self.registry, lambda _: None)
        self.assertEqual(outcome.error.code, "INPUT_TARGET_INVALID")
        self.assertEqual(self.runs(), [])

    def test_locator_change_after_preflight_is_rejected_before_attempt(self):
        from cerberus_engine.parsing.runner import ParserRunner
        database = self.db
        class ChangingRunner(ParserRunner):
            def _preflight(self, target, check_cancel):
                result = super()._preflight(target, check_cancel)
                with closing(sqlite3.connect(database)) as db, db:
                    raw, = db.execute("SELECT vfs_path_spec FROM file_entry").fetchone()
                    locator = json.loads(raw)
                    locator["changed_source_claim"] = True
                    db.execute("UPDATE file_entry SET vfs_path_spec=?", (json.dumps(locator),))
                return result
        outcome, = run_prepared_input(self.prepared, self.registry, lambda _: None,
                                     runner=ChangingRunner(self.registry))
        self.assertEqual(outcome.error.code, "INPUT_TARGET_INVALID")
        self.assertEqual(self.runs(), [])

    def test_malformed_original_locator_is_rejected(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE file_entry SET vfs_path_spec='[]'")
        outcome, = run_prepared_input(self.prepared, self.registry, lambda _: None)
        self.assertEqual(outcome.error.code, "INPUT_TARGET_INVALID")
        self.assertEqual(self.runs(), [])

    def test_fingerprint_change_after_preflight_does_not_allocate_attempt(self):
        from cerberus_engine.parsing.runner import ParserRunner
        database = self.db
        class ChangingRunner(ParserRunner):
            def _preflight(self, target, check_cancel):
                result = super()._preflight(target, check_cancel)
                with closing(sqlite3.connect(database)) as db, db:
                    db.execute("UPDATE parsing_target SET target_fingerprint=?", ("f" * 64,))
                return result
        outcome, = run_prepared_input(self.prepared, self.registry, lambda _: None,
                                     runner=ChangingRunner(self.registry))
        self.assertEqual(outcome.error.code, "INPUT_TARGET_INVALID")
        self.assertEqual(self.runs(), [])

    def test_raw_original_path_can_differ_from_escaped_display_path(self):
        original_path = "raw-\udcff.info"
        with closing(sqlite3.connect(self.db)) as db, db:
            raw, = db.execute("SELECT vfs_path_spec FROM file_entry").fetchone()
            locator = json.loads(raw)
            locator["original_path"] = original_path
            db.execute("UPDATE file_entry SET logical_path=?,vfs_path_spec=?",
                       ("raw-\\udcff.info", json.dumps(locator)))
        member = self.prepared.targets[0].files[0]
        member.original_path = original_path
        member.original_locator = locator
        records = []
        outcome, = run_prepared_input(self.prepared, self.registry, records.append)
        self.assertEqual(outcome.result.status, "SUCCEEDED")
        self.assertEqual(records[0].context["original_file_locator"]["original_path"], original_path)

    def test_null_original_path_uses_registered_display_path(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            raw, = db.execute("SELECT vfs_path_spec FROM file_entry").fetchone()
            locator = json.loads(raw)
            locator["original_path"] = None
            db.execute("UPDATE file_entry SET vfs_path_spec=?", (json.dumps(locator),))
        self.prepared.targets[0].files[0].original_locator = locator
        outcome, = run_prepared_input(self.prepared, self.registry, lambda _: None)
        self.assertEqual(outcome.result.status, "SUCCEEDED")

    def test_optional_none_skips_without_path_guessing(self):
        file = deepcopy(self.prepared.targets[0].files[0])
        from uuid import uuid4
        file.file_entry_id = uuid4()
        file.file_role = "optional"
        file.is_required = False
        file.work_path = None
        with closing(sqlite3.connect(self.db)) as db, db:
            original = self.prepared.targets[0].files[0].file_entry_id.bytes
            db.execute("INSERT INTO file_entry SELECT ?,input_source_id,parent_file_id,entry_type,logical_path,vfs_path_spec,size_bytes,sha256,hash_status,access_state,discovered_at FROM file_entry WHERE file_entry_id=?", (file.file_entry_id.bytes, original))
            db.execute("INSERT INTO target_file(target_file_id,target_id,file_entry_id,file_role,is_required,content_hash_snapshot) VALUES(?,?,?,'optional',0,?)", (uuid4().bytes,self.prepared.targets[0].target_id.bytes,file.file_entry_id.bytes,file.content_hash_snapshot))
        self.prepared.targets[0].files += (file,)
        outcome, = run_prepared_input(self.prepared, self.registry, lambda _: None)
        self.assertEqual(outcome.result.status, "SUCCEEDED")
        self.assertEqual(outcome.result.diagnostics[0].code, "INPUT_NOT_FOUND")

    def test_failed_target_does_not_hide_next_prepared_target(self):
        bad = deepcopy(self.prepared.targets[0])
        from uuid import uuid4
        bad.target_id = uuid4()
        self.prepared.targets = (bad, self.prepared.targets[0])
        outcomes = run_prepared_input(self.prepared, self.registry, lambda _: None)
        self.assertEqual(outcomes[0].error.code, "INPUT_TARGET_NOT_FOUND")
        self.assertEqual(outcomes[1].result.status, "SUCCEEDED")

    def test_consumer_parser_error_is_propagated_and_stream_closed(self):
        def consume(_):
            raise fail("MAPPING_FAILED", "Synthetic consumer failure")
        with self.assertRaises(ParserError):
            run_prepared_input(self.prepared, self.registry, consume)
        self.assertEqual(self.runs(), [("CANCELLED", 1)])

    def test_none_and_available_profiles(self):
        self.assertEqual(run_prepared_input(None, self.registry, None), ())
        self.assertIn(("hover.x1_pro.aircraft.package_info", "1"), available_profiles(self.registry))

    def test_changed_locator_or_outside_path_is_rejected(self):
        file = self.prepared.targets[0].files[0]
        file.original_locator = {"forged": True}
        outcome, = run_prepared_input(self.prepared, self.registry, lambda _: None)
        self.assertEqual(outcome.error.code, "INPUT_TARGET_INVALID")
        self.assertEqual(self.runs(), [])

    def test_outside_workspace_is_rejected_before_start(self):
        self.prepared.targets[0].files[0].work_path = self.folder / "outside.info"
        outcome, = run_prepared_input(self.prepared, self.registry, lambda _: None)
        self.assertEqual(outcome.error.code, "INPUT_TARGET_INVALID")
        self.assertEqual(self.runs(), [])

    def test_partial_parse_records_coverage_without_inventing_missing_counts(self):
        from dataclasses import replace
        original = self.registry.resolve("hover.x1_pro.aircraft.package_info", "1")
        def decode(record):
            yield record
            raise fail("PARSE_TRUNCATED_RECORD", "Synthetic truncated input")
        registry = PluginRegistry()
        registry.register(replace(original, extractions=tuple(replace(item, decoder=decode)
                                                             for item in original.extractions)))
        records = []
        outcome, = run_prepared_input(self.prepared, registry, records.append)
        self.assertEqual(outcome.result.status, "FAILED")
        self.assertEqual(len(records), 1)
        coverage = outcome.result.diagnostics[-1].details["coverage"]
        self.assertEqual(coverage["produced_record_count"], 1)
        self.assertIsNone(coverage["unread_record_count"])
        self.assertEqual(coverage["last_emitted"]["file_ref"], str(records[0].file_ref))
