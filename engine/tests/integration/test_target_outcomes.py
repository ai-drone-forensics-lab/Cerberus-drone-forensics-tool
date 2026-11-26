"""Verify target summaries against real Evidence rows without vendor decoders."""

from contextlib import closing, contextmanager
from copy import deepcopy
from dataclasses import FrozenInstanceError
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
from threading import Event
from types import ModuleType, SimpleNamespace as DTO
import unittest
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

from cerberus_engine.parsing.errors import ParserError, fail
from cerberus_engine.parsing.handoff import run_prepared_input
from cerberus_engine.parsing.pipeline import detect_and_parse_inputs
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.persistence.evidence import EvidenceStore
from cerberus_engine.plugin_runtime import PluginRegistry
from cerberus_engine.plugin_runtime.contracts import ExtractionDefinition, PluginSpec
from engine.tests.support.fixture_builder import prepare_fixture


ROOT = Path(__file__).resolve().parents[3]


@contextmanager
def detection_stub(result):
    package = ModuleType("cerberus_engine.detection")
    package.__path__ = []
    service = ModuleType("cerberus_engine.detection.service")
    service.detect_and_prepare_inputs = Mock(return_value=(result,))
    with patch.dict("sys.modules", {package.__name__: package, service.__name__: service}):
        yield service.detect_and_prepare_inputs


class TargetOutcomeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        manifest = prepare_fixture(
            ROOT / "engine/tests/fixtures/package.info",
            Path(temporary.name), fixture_kind="synthetic",
        )
        info = json.loads(manifest.read_text(encoding="utf-8"))
        self.folder = manifest.parent
        self.database = self.folder / "evidence.sqlite"
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.row_factory = sqlite3.Row
            connection.execute("UPDATE target_file SET file_role='primary'")
            connection.execute("UPDATE file_entry SET access_state='READY',hash_status='COMPUTED'")
            row = connection.execute(
                "SELECT fe.*, src.case_id FROM file_entry AS fe JOIN input_source AS src USING(input_source_id)"
            ).fetchone()
            target_row = connection.execute("SELECT * FROM parsing_target").fetchone()
        locator = json.loads(row["vfs_path_spec"])
        locator.pop("work_relative_path", None)
        member = DTO(
            file_entry_id=UUID(bytes=row["file_entry_id"]), file_role="primary", is_required=True,
            work_path=self.folder / "source/package.info", content_hash_snapshot=row["sha256"],
            original_path=row["logical_path"], original_locator=locator,
            size_bytes=row["size_bytes"], access_state=row["access_state"], format_check=None,
        )
        target = DTO(
            target_id=UUID(info["target_id"]), case_id=UUID(bytes=row["case_id"]),
            input_source_id=UUID(bytes=row["input_source_id"]), profile_key=target_row["profile_key"],
            profile_version=target_row["profile_version"], data_format=target_row["data_format"],
            format_version=target_row["format_version"], files=(member,),
        )
        self.prepared = DTO(
            case_id=target.case_id, input_source_id=target.input_source_id,
            database_path=self.database, workspace_path=self.folder / "source", targets=(target,),
        )
        self.registry = PluginRegistry()
        self.registry.load_path(ROOT / "engine/tests/fixtures/plugins/hover_x1_pro/plugin.py")

    def run_rows(self):
        with closing(sqlite3.connect(self.database)) as connection:
            return connection.execute(
                "SELECT target_id,parse_status,parsed_record_count FROM parse_run ORDER BY started_at,attempt_number"
            ).fetchall()

    def change_target(self, target, **changes):
        with closing(sqlite3.connect(self.database)) as connection, connection:
            for name, value in changes.items():
                connection.execute(f"UPDATE parsing_target SET {name}=? WHERE target_id=?",
                                   (value, target.target_id.bytes))
                if hasattr(target, name):
                    setattr(target, name, value)

    def copy_target(self, **changes):
        original = self.prepared.targets[0]
        target = deepcopy(original)
        target.target_id = uuid4()
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.row_factory = sqlite3.Row
            values = dict(connection.execute("SELECT * FROM parsing_target WHERE target_id=?",
                                             (original.target_id.bytes,)).fetchone())
            values["target_id"] = target.target_id.bytes
            values["target_fingerprint"] = hashlib.sha256(target.target_id.bytes).hexdigest()
            values.update(changes)
            connection.execute(
                f"INSERT INTO parsing_target ({','.join(values)}) VALUES ({','.join('?' for _ in values)})",
                tuple(values.values()),
            )
            for row in connection.execute("SELECT * FROM target_file WHERE target_id=?", (original.target_id.bytes,)):
                member = dict(row)
                member["target_file_id"], member["target_id"] = uuid4().bytes, target.target_id.bytes
                connection.execute(
                    f"INSERT INTO target_file ({','.join(member)}) VALUES ({','.join('?' for _ in member)})",
                    tuple(member.values()),
                )
        for name, value in changes.items():
            if hasattr(target, name):
                setattr(target, name, value)
        return target

    def test_blocked_missing_and_uninstalled_profiles_skip_without_attempts(self):
        blocked = self.copy_target(target_status="BLOCKED")
        missing = self.copy_target(profile_key=None, profile_version=None)
        unavailable = self.copy_target(profile_key="test.outcome.aircraft.uninstalled", profile_version="1")
        self.prepared.targets = (blocked, missing, unavailable)
        consumer = Mock()
        outcomes = run_prepared_input(self.prepared, self.registry, consumer)
        self.assertEqual([item.status for item in outcomes], ["skipped"] * 3)
        self.assertEqual([item.skip_reason for item in outcomes],
                         ["TARGET_BLOCKED", "PROFILE_MISSING", "PROFILE_UNAVAILABLE"])
        self.assertEqual([item.requires_redetection for item in outcomes], [False, True, False])
        self.assertTrue(all(item.target is not None and item.records == 0 for item in outcomes))
        consumer.assert_not_called()
        self.assertEqual(self.run_rows(), [])

    def test_missing_reader_is_a_skip_before_any_attempt(self):
        profile = "test.outcome.aircraft.missing_reader"
        self.registry.register(PluginSpec(
            "test.outcome", "1", profile, "1", "test-rules-v1", "cerberus-parsed-record-draft-v1",
            (ExtractionDefinition("primary", "uninstalled-reader-v1", "test_sample"),),
        ))
        self.change_target(self.prepared.targets[0], profile_key=profile)
        outcome, = run_prepared_input(self.prepared, self.registry, lambda _: None)
        self.assertEqual((outcome.status, outcome.skip_reason), ("skipped", "READER_UNAVAILABLE"))
        self.assertEqual(self.run_rows(), [])

    def test_snapshot_keeps_registered_members_and_is_immutable(self):
        target = self.prepared.targets[0]
        snapshot = EvidenceStore(self.database).describe_target(
            target.target_id, case_id=target.case_id, input_source_id=target.input_source_id,
        )
        with closing(sqlite3.connect(self.database)) as connection:
            fingerprint, = connection.execute("SELECT target_fingerprint FROM parsing_target").fetchone()
        payload = snapshot.to_dict()
        self.assertEqual(payload["target_fingerprint"], fingerprint)
        self.assertEqual(payload["profile_id"], target.profile_key)
        self.assertEqual(payload["profile_revision"], "1")
        self.assertEqual(payload["members"], [{
            "file_entry_id": str(target.files[0].file_entry_id), "role": "primary", "required": True,
            "sha256": target.files[0].content_hash_snapshot, "source_file": "/package.info",
        }])
        with self.assertRaises(FrozenInstanceError):
            snapshot.profile_revision = "2"
        with self.assertRaises(FrozenInstanceError):
            snapshot.members[0].sha256 = "0" * 64

    def test_snapshot_case_and_input_scope_cannot_be_forged(self):
        for field in ("case_id", "input_source_id"):
            with self.subTest(field=field):
                submitted = deepcopy(self.prepared)
                setattr(submitted, field, uuid4())
                setattr(submitted.targets[0], field, getattr(submitted, field))
                outcome, = run_prepared_input(submitted, self.registry, lambda _: None)
                self.assertEqual(outcome.status, "failed")
                self.assertEqual(outcome.error.code, "INPUT_TARGET_INVALID")
                self.assertIsNone(outcome.target)
        self.assertEqual(self.run_rows(), [])

    def test_zero_record_success_is_distinct_from_decoder_failure(self):
        def reject(_):
            raise fail("PARSE_SYNTHETIC_INVALID", "Synthetic decoder failure.")
        for name, decoder in (("empty_rows", lambda _: None), ("reject_rows", reject)):
            profile = "test.outcome.aircraft." + name
            self.registry.register(PluginSpec(
                "test.outcome", "1", profile, "1", "test-rules-v1", "cerberus-parsed-record-draft-v1",
                (ExtractionDefinition("primary", "text-key-value-v1", "test_sample",
                                      {"delimiter": ":"}, decoder),),
            ))
        consumer = Mock()
        self.change_target(self.prepared.targets[0], profile_key="test.outcome.aircraft.empty_rows")
        empty, = run_prepared_input(self.prepared, self.registry, consumer)
        self.change_target(self.prepared.targets[0], profile_key="test.outcome.aircraft.reject_rows")
        failed, = run_prepared_input(self.prepared, self.registry, consumer)
        self.assertEqual((empty.status, empty.records), ("parsed", 0))
        self.assertEqual((failed.status, failed.records), ("failed", 0))
        self.assertIsNone(empty.skip_reason)
        self.assertEqual(failed.result.diagnostics[-1].code, "PARSE_SYNTHETIC_INVALID")
        self.assertEqual([row[1:] for row in self.run_rows()], [("SUCCEEDED", 0), ("FAILED", 0)])
        self.assertEqual(empty.to_dict()["execution"]["profile_id"], "test.outcome.aircraft.empty_rows")
        self.assertEqual(failed.to_dict()["execution"]["profile_id"], "test.outcome.aircraft.reject_rows")
        consumer.assert_not_called()

    def test_cancellation_keeps_remaining_target_summaries_without_running_them(self):
        second, third = self.copy_target(), self.copy_target()
        self.prepared.targets += (second, third)
        cancel = Event()
        runner = ParserRunner(self.registry)
        def stop_after_record(_):
            cancel.set()
        with patch.object(runner, "stream", wraps=runner.stream) as stream:
            outcomes = run_prepared_input(self.prepared, self.registry, stop_after_record,
                                          runner=runner, cancel=cancel)
        self.assertEqual([item.target_id for item in outcomes], [item.target_id for item in self.prepared.targets])
        self.assertEqual(outcomes[0].result.status, "CANCELLED")
        self.assertEqual([item.skip_reason for item in outcomes[1:]], ["BATCH_CANCELLED"] * 2)
        self.assertTrue(all(item.target is not None for item in outcomes[1:]))
        self.assertEqual(stream.call_count, 1)
        self.assertEqual(len(self.run_rows()), 1)

    def test_storage_failure_keeps_remaining_targets_without_attempts(self):
        self.prepared.targets += (self.copy_target(),)
        with patch.object(EvidenceStore, "start_run", side_effect=fail(
                "STORE_WRITE_FAILED", "Synthetic unavailable store.", "test.store")) as start:
            outcomes = run_prepared_input(self.prepared, self.registry, lambda _: None)
        self.assertEqual(outcomes[0].error.code, "STORE_WRITE_FAILED")
        self.assertEqual(outcomes[1].skip_reason, "BATCH_STORAGE_FAILED")
        self.assertIsNotNone(outcomes[1].target)
        start.assert_called_once()
        self.assertEqual(self.run_rows(), [])

    def test_preexisting_cancellation_preserves_snapshots_without_opening_a_reader(self):
        self.prepared.targets += (self.copy_target(),)
        cancel = Event()
        cancel.set()
        runner = ParserRunner(self.registry)
        with patch.object(runner, "stream", side_effect=AssertionError("No parser may start")) as stream:
            outcomes = run_prepared_input(self.prepared, self.registry, lambda _: None,
                                          runner=runner, cancel=cancel)
        self.assertEqual([item.skip_reason for item in outcomes], ["BATCH_CANCELLED"] * 2)
        self.assertTrue(all(item.target is not None and item.target.members for item in outcomes))
        stream.assert_not_called()
        self.assertEqual(self.run_rows(), [])

    def test_pipeline_retains_unprepared_targets_and_separate_candidates_only(self):
        original = self.prepared.targets[0]
        missing = self.copy_target(profile_key=None, profile_version=None)
        blocked = self.copy_target(target_status="BLOCKED")
        unrelated = self.copy_target()
        def candidate(target, status="UNCONFIRMED", reason="NO_PROFILE"):
            return DTO(target_id=target.target_id if target else None,
                       file_entry_id=original.files[0].file_entry_id, original_path="/package.info",
                       reason=reason, status=status, artifact_key="test.metadata")
        detection = DTO(input_source_id=self.prepared.input_source_id, candidates=(
            candidate(original, "READY", "MATCH"), candidate(missing), candidate(blocked, "BLOCKED"),
            candidate(original, "READY", "DUPLICATE_PATH_OBSERVATION"), candidate(None),
        ))
        case = DTO(case_id=self.prepared.case_id, require_open=Mock())
        database_for_input = Mock(return_value=self.database)
        consumer = Mock()
        with detection_stub((detection, None)) as detector:
            outcome, = detect_and_parse_inputs(
                case, (detection.input_source_id,), self.registry, consumer,
                database_for_input=database_for_input,
            )
        self.assertEqual(outcome.prepared_target_ids, ())
        self.assertEqual([item.target_id for item in outcome.targets],
                         [original.target_id, missing.target_id, blocked.target_id])
        self.assertNotIn(unrelated.target_id, [item.target_id for item in outcome.targets])
        self.assertEqual([item.skip_reason for item in outcome.targets],
                         ["WORKSPACE_NOT_PREPARED", "PROFILE_MISSING", "TARGET_BLOCKED"])
        self.assertTrue(all(item.target and item.target.members for item in outcome.targets))
        skipped, = outcome.skipped_candidates
        self.assertEqual(skipped.file_entry_id, original.files[0].file_entry_id)
        self.assertEqual(skipped.reason, "NO_PROFILE")
        self.assertNotIn("target_id", skipped.to_dict())
        self.assertEqual(len(outcome.to_dict()["skipped_candidates"]), 1)
        database_for_input.assert_called_once_with(detection.input_source_id)
        detector.assert_called_once()
        consumer.assert_not_called()
        self.assertEqual(self.run_rows(), [])

    def test_pipeline_runs_only_prepared_targets_and_summarizes_omitted_members(self):
        original = self.prepared.targets[0]
        omitted = self.copy_target(target_status="EXCLUDED")
        unrelated = self.copy_target()
        detection = DTO(input_source_id=self.prepared.input_source_id, candidates=tuple(
            DTO(target_id=target.target_id, file_entry_id=original.files[0].file_entry_id,
                original_path="/package.info", reason="MATCH", status="READY", artifact_key="test.metadata")
            for target in (original, omitted)
        ))
        case = DTO(case_id=self.prepared.case_id, require_open=Mock())
        records = []
        with detection_stub((detection, self.prepared)):
            outcome, = detect_and_parse_inputs(case, (detection.input_source_id,), self.registry, records.append)
        self.assertEqual(outcome.prepared_target_ids, (original.target_id,))
        self.assertEqual([item.status for item in outcome.targets], ["parsed", "skipped"])
        self.assertEqual(outcome.targets[1].skip_reason, "TARGET_EXCLUDED")
        self.assertEqual(len(records), 1)
        self.assertEqual([UUID(bytes=row[0]) for row in self.run_rows()], [original.target_id])
        self.assertNotIn(unrelated.target_id, [item.target_id for item in outcome.targets])


if __name__ == "__main__":
    unittest.main()
