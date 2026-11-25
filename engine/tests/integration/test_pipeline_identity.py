"""Reject producer envelopes from another requested input or case before parsing."""

from contextlib import closing, contextmanager
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import tempfile
from types import ModuleType, SimpleNamespace as DTO
import unittest
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

from cerberus_engine.parsing.errors import ParserError
from cerberus_engine.parsing.handoff import run_prepared_input
from cerberus_engine.parsing.pipeline import detect_and_parse_inputs
from cerberus_engine.plugin_runtime import PluginRegistry
from engine.tests.support.fixture_builder import prepare_fixture


ROOT = Path(__file__).resolve().parents[3]


@contextmanager
def detection_result(detection, prepared):
    package = ModuleType("cerberus_engine.detection")
    package.__path__ = []
    service = ModuleType("cerberus_engine.detection.service")
    service.detect_and_prepare_inputs = Mock(return_value=((detection, prepared),))
    with patch.dict("sys.modules", {package.__name__: package, service.__name__: service}):
        yield service.detect_and_prepare_inputs


class PipelineIdentityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        manifest = prepare_fixture(ROOT / "engine/tests/fixtures/package.info",
                                   Path(temporary.name), fixture_kind="synthetic")
        data = json.loads(manifest.read_text(encoding="utf-8"))
        self.database = manifest.parent / "evidence.sqlite"
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.row_factory = sqlite3.Row
            connection.execute("UPDATE target_file SET file_role='primary'")
            connection.execute("UPDATE file_entry SET access_state='READY',hash_status='COMPUTED'")
            row = connection.execute(
                "SELECT fe.*, src.case_id FROM file_entry AS fe JOIN input_source AS src USING(input_source_id)"
            ).fetchone()
            selected = connection.execute("SELECT * FROM parsing_target").fetchone()
        locator = json.loads(row["vfs_path_spec"])
        locator.pop("work_relative_path", None)
        member = DTO(file_entry_id=UUID(bytes=row["file_entry_id"]), file_role="primary", is_required=True,
                     work_path=manifest.parent / "source/package.info", content_hash_snapshot=row["sha256"],
                     original_path=row["logical_path"], original_locator=locator, size_bytes=row["size_bytes"],
                     access_state=row["access_state"], format_check=None)
        target = DTO(target_id=UUID(data["target_id"]), case_id=UUID(bytes=row["case_id"]),
                     input_source_id=UUID(bytes=row["input_source_id"]), profile_key=selected["profile_key"],
                     profile_version=selected["profile_version"], data_format=selected["data_format"],
                     format_version=selected["format_version"], files=(member,))
        self.prepared = DTO(case_id=target.case_id, input_source_id=target.input_source_id,
                            database_path=self.database, workspace_path=manifest.parent / "source", targets=(target,))
        self.case = DTO(case_id=target.case_id, require_open=Mock())
        self.registry = PluginRegistry()
        self.registry.load_path(ROOT / "engine/tests/fixtures/plugins/hover_x1_pro/plugin.py")

    def run_count(self):
        with closing(sqlite3.connect(self.database)) as connection:
            return connection.execute("SELECT count(*) FROM parse_run").fetchone()[0]

    def assert_rejected(self, requested, detection, prepared, *, case=None):
        consumer = Mock()
        with detection_result(detection, prepared), patch(
                "cerberus_engine.parsing.pipeline.run_prepared_input", wraps=run_prepared_input) as parser:
            with self.assertRaises(ParserError) as caught:
                detect_and_parse_inputs(case or self.case, (requested,), self.registry, consumer)
        self.assertEqual(caught.exception.diagnostic.code, "INPUT_TARGET_INVALID")
        parser.assert_not_called()
        consumer.assert_not_called()
        self.assertEqual(self.run_count(), 0)

    def test_another_prepared_input_is_rejected_before_parsing_real_rows(self):
        requested = uuid4()
        detection = DTO(input_source_id=requested, candidates=())
        self.assert_rejected(requested, detection, self.prepared)

    def test_another_prepared_case_is_rejected_before_parsing_real_rows(self):
        requested = self.prepared.input_source_id
        detection = DTO(input_source_id=requested, candidates=())
        unrelated_case = DTO(case_id=uuid4(), require_open=Mock())
        self.assert_rejected(requested, detection, self.prepared, case=unrelated_case)

    def test_another_detection_input_is_rejected_even_without_prepared_targets(self):
        self.assert_rejected(self.prepared.input_source_id, DTO(input_source_id=uuid4(), candidates=()), None)

    def test_producer_ids_must_be_uuid_objects(self):
        requested = self.prepared.input_source_id
        for field in ("case_id", "input_source_id"):
            with self.subTest(field=field):
                prepared = deepcopy(self.prepared)
                setattr(prepared, field, str(getattr(prepared, field)))
                self.assert_rejected(requested, DTO(input_source_id=requested, candidates=()), prepared)
        self.assert_rejected(requested, DTO(input_source_id=str(requested), candidates=()), None)

    def test_malformed_requested_ids_are_rejected_before_detection(self):
        for requested in (None, "not-a-uuid", 1, True):
            with self.subTest(requested=requested), detection_result(
                    DTO(input_source_id=self.prepared.input_source_id, candidates=()), None) as detect:
                with self.assertRaises(ParserError) as caught:
                    detect_and_parse_inputs(self.case, (requested,), self.registry, lambda _: None)
                self.assertEqual(caught.exception.diagnostic.code, "INPUT_TARGET_INVALID")
                detect.assert_not_called()
        self.assertEqual(self.run_count(), 0)

    def test_valid_detection_without_prepared_targets_returns_an_empty_outcome(self):
        requested = self.prepared.input_source_id
        consumer = Mock()
        with detection_result(DTO(input_source_id=requested, candidates=()), None):
            result, = detect_and_parse_inputs(self.case, (requested,), self.registry, consumer)
        self.assertEqual(result.input_source_id, requested)
        self.assertEqual((result.prepared_target_ids, result.targets, result.skipped_candidates), ((), (), ()))
        consumer.assert_not_called()
        self.assertEqual(self.run_count(), 0)

    def test_uuid_string_request_still_reaches_the_matching_real_target(self):
        requested = self.prepared.input_source_id
        records = []
        with detection_result(DTO(input_source_id=requested, candidates=()), self.prepared):
            result, = detect_and_parse_inputs(self.case, (str(requested),), self.registry, records.append)
        self.assertEqual(result.input_source_id, requested)
        self.assertEqual(result.targets[0].status, "parsed")
        self.assertEqual([record.input_source_id for record in records], [requested])
        self.assertEqual([record.target_id for record in records], [self.prepared.targets[0].target_id])
        self.assertEqual(self.run_count(), 1)


if __name__ == "__main__":
    unittest.main()
