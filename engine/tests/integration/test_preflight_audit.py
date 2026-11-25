"""Persist rejected targets without inventing parsing attempts."""

from contextlib import closing
import json
import sqlite3
import unittest
from unittest.mock import patch
from uuid import uuid4

from cerberus_engine.parsing.errors import Diagnostic, ParserError
from cerberus_engine.parsing.handoff import run_prepared_input
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.parsing.service import ParserService
from cerberus_engine.persistence.evidence import EvidenceStore


class PreflightAuditTests(unittest.TestCase):
    def setUp(self):
        from test_prepared_handoff import HandoffTests
        self.fixture = HandoffTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.store = EvidenceStore(self.fixture.db)
        self.prepared = self.fixture.prepared
        self.target_id = self.prepared.targets[0].target_id

    def rows(self):
        with closing(sqlite3.connect(self.fixture.db)) as db:
            return db.execute(
                "SELECT event_type,parse_run_id,reason_code,event_detail FROM audit_event "
                "WHERE event_type LIKE 'parse_%' ORDER BY occurred_at,audit_event_id"
            ).fetchall()

    def test_adapter_rejection_is_audited_without_a_run(self):
        self.prepared.targets[0].files[0].content_hash_snapshot = "0" * 64
        outcome, = run_prepared_input(self.prepared, self.fixture.registry, lambda _: None)
        self.assertEqual(outcome.error.code, "INPUT_TARGET_INVALID")
        self.assertEqual(self.fixture.runs(), [])
        row, = self.rows()
        self.assertEqual(row[:3], ("parse_preflight_failed", None, "INPUT_TARGET_INVALID"))
        self.assertEqual(json.loads(row[3])["stage"], "preflight")

    def test_runner_hash_rejection_is_audited_once_without_a_run(self):
        source = self.prepared.targets[0].files[0].work_path
        original = source.read_bytes()
        source.write_bytes(b"!" * len(original))
        target = self.store.load_target(self.target_id, {
            self.prepared.targets[0].files[0].file_entry_id: source,
        })
        with self.assertRaises(ParserError) as caught:
            ParserRunner(self.fixture.registry).run(target, store=self.store)
        self.assertIn("HASH", caught.exception.diagnostic.code)
        self.assertEqual(self.fixture.runs(), [])
        row, = self.rows()
        self.assertEqual(row[:2], ("parse_preflight_failed", None))
        self.assertEqual(row[2], caught.exception.diagnostic.code)

    def test_prepared_runner_size_rejection_does_not_duplicate_audit(self):
        runner = ParserRunner(self.fixture.registry, max_file_bytes=1)
        outcome, = run_prepared_input(self.prepared, self.fixture.registry, lambda _: None, runner=runner)
        self.assertEqual(outcome.error.code, "INPUT_SIZE_LIMIT")
        self.assertEqual(self.fixture.runs(), [])
        row, = self.rows()
        self.assertEqual(row[:3], ("parse_preflight_failed", None, "INPUT_SIZE_LIMIT"))

    def test_service_path_rejection_is_audited_without_a_run(self):
        file_id = self.prepared.targets[0].files[0].file_entry_id
        service = ParserService(self.fixture.db, self.fixture.registry)
        with self.assertRaises(ParserError) as caught:
            service.prepare_target(self.prepared.workspace_path, self.target_id,
                                   file_map={file_id: "../outside"})
        self.assertEqual(self.fixture.runs(), [])
        row, = self.rows()
        self.assertEqual(row[:3], ("parse_preflight_failed", None, caught.exception.diagnostic.code))

    def test_unrelated_references_cannot_be_attached_to_rejection(self):
        for changes in ({"case_id": uuid4()}, {"input_source_id": uuid4()}):
            with self.subTest(changes=changes), self.assertRaises(ParserError):
                self.store.record_preflight_failure(
                    self.target_id, Diagnostic("INPUT_READ_FAILED", "Unreadable", "test"), **changes)
        with self.assertRaises(ParserError):
            self.store.record_preflight_failure(
                self.target_id, Diagnostic("INPUT_READ_FAILED", "Unreadable", "test", file_ref=uuid4()))
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.fixture.runs(), [])

    def test_audit_failure_is_reported_as_storage_failure(self):
        self.prepared.targets[0].files[0].content_hash_snapshot = "0" * 64
        error = ParserError(Diagnostic("STORE_WRITE_FAILED", "Write failed", "test"))
        with patch.object(EvidenceStore, "record_preflight_failure", side_effect=error):
            outcome, = run_prepared_input(self.prepared, self.fixture.registry, lambda _: None)
        self.assertEqual(outcome.error.code, "STORE_WRITE_FAILED")
        self.assertEqual(self.fixture.runs(), [])

    def test_consumer_error_is_not_reclassified_as_preflight(self):
        def fail_consumer(record):
            raise RuntimeError("Consumer failed")
        with self.assertRaisesRegex(RuntimeError, "Consumer failed"):
            run_prepared_input(self.prepared, self.fixture.registry, fail_consumer)
        events = [row[0] for row in self.rows()]
        self.assertIn("parse_started", events)
        self.assertIn("parse_finished", events)
        self.assertNotIn("parse_preflight_failed", events)


if __name__ == "__main__":
    unittest.main()
