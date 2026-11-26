"""Keep mapper execution identity authoritative across target outcomes."""

from contextlib import closing
from dataclasses import FrozenInstanceError, replace
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from cerberus_engine.parsing.errors import fail
from cerberus_engine.parsing.models import ParsingTarget, TargetFile
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.persistence.evidence import EvidenceStore
from cerberus_engine.plugin_runtime import PluginRegistry
from cerberus_engine.plugin_runtime.contracts import ExtractionDefinition, PluginSpec
from engine.tests.support.fixture_builder import prepare_fixture


PROFILE = "test.vendor.aircraft.metadata"
CONTRACT = "cerberus-parsed-record-draft-v1"
ROOT = Path(__file__).resolve().parents[3]


class ExecutionMetadataTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.source = Path(temporary.name) / "sample.csv"

    def run_target(self, payload=b"value\noriginal\n", *, decoder=None, context=None):
        self.source.write_bytes(payload)
        digest = hashlib.sha256(payload).hexdigest()
        file = TargetFile(
            uuid4(), uuid4(), "/sample.csv", "primary", True,
            self.source, digest, digest, source_platform="aircraft", size_bytes=len(payload),
        )
        target = ParsingTarget(
            uuid4(), uuid4(), PROFILE, "3", "READY", (file,),
            manufacturer="Test vendor", device_model="Test model",
        )
        registry = PluginRegistry()
        registry.register(PluginSpec(
            "test.metadata", "2", PROFILE, "3", "test-metadata-v1", CONTRACT,
            (ExtractionDefinition("primary", "csv-v1", "metadata_row",
                                  decoder=decoder, context=context or {}),),
        ))
        runner = ParserRunner(registry)
        return runner.run(target), target, runner

    def assert_execution(self, execution, runner):
        self.assertEqual(execution.profile_id, PROFILE)
        self.assertEqual(execution.profile_revision, "3")
        self.assertEqual(execution.plugin_id, "test.metadata")
        self.assertEqual(execution.plugin_version, "2")
        self.assertEqual(execution.parser_ruleset_version, "test-metadata-v1")
        self.assertEqual(execution.output_contract_version, CONTRACT)
        self.assertEqual(execution.manufacturer, "Test vendor")
        self.assertEqual(execution.model, "Test model")
        self.assertEqual(dict(execution.reader_versions), {
            "csv-v1": runner.readers["csv-v1"].reader_version,
        })

    def test_success_preserves_raw_fields_and_exposes_reader_and_run_identity(self):
        result, target, runner = self.run_target()
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual(result.produced_record_count, 1)
        record, = result.records
        self.assertEqual(record.fields[0].value, "original")
        self.assertEqual(record.target_id, target.target_id)
        self.assertEqual(record.file_ref, target.files[0].file_entry_id)
        self.assertEqual(record.platform, "aircraft")
        self.assert_execution(record.execution, runner)
        self.assert_execution(result.execution, runner)
        self.assertEqual(record.execution.reader_id, "csv-v1")
        self.assertEqual(record.execution.reader_version, record.reader_version)
        self.assertIsNone(result.execution.reader_id)
        self.assertEqual(record.to_dict()["execution"], record.execution.to_dict())
        self.assertEqual(result.to_dict()["execution"], result.execution.to_dict())
        self.assertIsNone(result.persistence_confirmed)

    def test_zero_record_success_still_has_execution_identity(self):
        result, _, runner = self.run_target(b"value\n")
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual(result.produced_record_count, 0)
        self.assertEqual(result.records, ())
        self.assert_execution(result.execution, runner)

    def test_decoder_failure_retains_execution_identity_and_actual_count(self):
        def fail_after_read(record):
            raise fail("TEST_DECODER_FAILURE", "Synthetic decoder failure.")

        result, _, runner = self.run_target(decoder=fail_after_read)
        self.assertEqual(result.status, "FAILED")
        self.assertEqual(result.records, ())
        self.assertEqual(result.produced_record_count, 0)
        self.assertEqual(result.diagnostics[-1].code, "TEST_DECODER_FAILURE")
        self.assert_execution(result.execution, runner)

    def test_failure_after_a_record_keeps_provisional_identity_and_count(self):
        observed = []

        def fail_after_record(record):
            yield record
            raise fail("TEST_DECODER_FAILURE", "Synthetic decoder failure.")

        result, target, runner = self.run_target(decoder=fail_after_record)
        self.assertEqual(result.status, "FAILED")
        self.assertEqual(result.produced_record_count, 1)
        self.assertEqual(result.records, ())
        self.assert_execution(result.execution, runner)
        with runner.stream(target) as stream:
            observed.extend(stream)
        self.assertEqual(stream.result.status, "FAILED")
        self.assertEqual(len(observed), 1)
        self.assert_execution(observed[0].execution, runner)
        self.assertEqual(observed[0].execution.profile_id, stream.result.execution.profile_id)

    def test_consumer_close_retains_cancelled_execution_identity(self):
        _, target, runner = self.run_target()
        with runner.stream(target) as stream:
            record = next(stream)
        self.assertEqual(stream.result.status, "CANCELLED")
        self.assertEqual(stream.result.produced_record_count, 1)
        self.assert_execution(record.execution, runner)
        self.assert_execution(stream.result.execution, runner)

    def test_plugin_context_cannot_replace_execution_identity(self):
        def spoof_context(record):
            return replace(record, context={
                "execution": {"profile_id": "spoofed", "plugin_version": "999"},
                "profile_id": "spoofed", "profile_revision": "999",
            })

        result, _, runner = self.run_target(
            decoder=spoof_context, context={"execution": {"profile_id": "also_spoofed"}},
        )
        record, = result.records
        self.assert_execution(record.execution, runner)
        self.assertEqual(record.context["profile_id"], "spoofed")
        self.assertEqual(record.to_dict()["execution"]["profile_id"], PROFILE)
        with self.assertRaises(FrozenInstanceError):
            record.execution.profile_id = "changed"
        with self.assertRaises(TypeError):
            record.execution.reader_versions["csv-v1"] = "changed"

    def test_invalid_decoder_record_kind_fails_before_delivery(self):
        for invalid in ("MessageName", "flight-log", "flight.log", "", 1):
            with self.subTest(record_kind=invalid):
                def decode(record):
                    return replace(record, record_kind=invalid)

                result, _, runner = self.run_target(decoder=decode)
                self.assertEqual(result.status, "FAILED")
                self.assertEqual(result.produced_record_count, 0)
                self.assertEqual(result.records, ())
                self.assertEqual(result.diagnostics[-1].code, "PLUGIN_INVALID_OUTPUT")
                self.assert_execution(result.execution, runner)

    def test_valid_decoder_record_kind_is_retained(self):
        result, _, _ = self.run_target(decoder=lambda record: replace(record, record_kind="app_log_message"))
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual(result.records[0].record_kind, "app_log_message")


class PersistedExecutionTests(unittest.TestCase):
    def fixture(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        manifest = prepare_fixture(ROOT / "engine/tests/fixtures/package.info",
                                   Path(temporary.name), fixture_kind="synthetic")
        info = json.loads(manifest.read_text(encoding="utf-8"))
        store = EvidenceStore(manifest.parent / "evidence.sqlite")
        registry = PluginRegistry()
        registry.load_path(ROOT / "engine/tests/fixtures/plugins/hover_x1_pro/plugin.py")
        paths = {UUID(key): manifest.parent / value for key, value in info["work_paths"].items()}
        target = store.load_target(UUID(info["target_id"]), paths)
        return store, registry, target

    @staticmethod
    def rows(store):
        with closing(sqlite3.connect(store.path)) as connection:
            return connection.execute("SELECT parse_run_id,parse_status,parsed_record_count FROM parse_run").fetchall()

    def test_successful_terminal_write_is_confirmed(self):
        store, registry, target = self.fixture()
        result = ParserRunner(registry).run(target, store=store)
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertIs(result.persistence_confirmed, True)
        row, = self.rows(store)
        self.assertEqual(row, (result.parse_run_id.bytes, "SUCCEEDED", 1))

    def test_failed_terminal_write_preserves_attempt_and_provisional_count(self):
        for error in (fail("STORE_WRITE_FAILED", "Synthetic write failure."),
                      fail("STORE_INVALID_STATE", "Synthetic state failure."), OSError("Synthetic write failure.")):
            with self.subTest(error=type(error).__name__):
                store, registry, target = self.fixture()
                records = []
                with patch.object(store, "finish_run", side_effect=error) as finish:
                    with ParserRunner(registry).stream(target, store=store) as stream:
                        records.extend(stream)
                result = stream.result
                self.assertEqual(result.status, "FAILED")
                self.assertIs(result.persistence_confirmed, False)
                self.assertEqual(result.produced_record_count, len(records))
                self.assertEqual(len(records), 1)
                self.assertEqual(result.execution.profile_id, target.profile_key)
                self.assertEqual(records[0].parse_run_id, result.parse_run_id)
                self.assertEqual(records[0].execution.profile_id, result.execution.profile_id)
                diagnostic = result.diagnostics[-1]
                self.assertEqual(diagnostic.code, getattr(getattr(error, "diagnostic", None), "code", "STORE_WRITE_FAILED"))
                self.assertEqual(diagnostic.scope, "system")
                self.assertEqual(diagnostic.details["parse_run_id"], str(result.parse_run_id))
                self.assertEqual(diagnostic.details["coverage"]["produced_record_count"], 1)
                self.assertEqual(result.to_dict()["parsed_record_count"], 1)
                self.assertIs(result.to_dict()["persistence_confirmed"], False)
                row, = self.rows(store)
                self.assertEqual(row, (result.parse_run_id.bytes, "RUNNING", 0))
                finish.assert_called_once()

    def test_terminal_write_failure_keeps_cancelled_status(self):
        store, registry, target = self.fixture()
        with patch.object(store, "finish_run", side_effect=fail("STORE_WRITE_FAILED", "Synthetic write failure.")):
            with ParserRunner(registry).stream(target, store=store) as stream:
                record = next(stream)
        self.assertEqual(stream.result.status, "CANCELLED")
        self.assertIs(stream.result.persistence_confirmed, False)
        self.assertEqual(stream.result.produced_record_count, 1)
        self.assertEqual(stream.result.parse_run_id, record.parse_run_id)
        self.assertEqual(stream.result.diagnostics[-1].details["attempted_parse_status"], "CANCELLED")

    def test_terminal_write_failure_keeps_interrupted_status(self):
        store, original, target = self.fixture()
        specification = original.resolve(target.profile_key, target.profile_version)

        def interrupt(record):
            raise KeyboardInterrupt

        registry = PluginRegistry()
        registry.register(replace(specification, extractions=(
            ExtractionDefinition("package_info", "text-key-value-v1", "package_record",
                                 {"delimiter": ":"}, decoder=interrupt),
        )))
        with patch.object(store, "finish_run", side_effect=fail("STORE_WRITE_FAILED", "Synthetic write failure.")):
            result = ParserRunner(registry).run(target, store=store)
        self.assertEqual(result.status, "INTERRUPTED")
        self.assertIs(result.persistence_confirmed, False)
        self.assertEqual(result.produced_record_count, 0)
        self.assertEqual(result.diagnostics[-1].details["attempted_parse_status"], "INTERRUPTED")

    def test_record_limit_counts_only_delivered_records_in_result_and_database(self):
        store, original, target = self.fixture()
        specification = original.resolve(target.profile_key, target.profile_version)
        registry = PluginRegistry()
        registry.register(replace(specification, extractions=(
            ExtractionDefinition("package_info", "text-key-value-v1", "package_record",
                                 {"delimiter": ":"}, decoder=lambda record: (record, record)),
        )))
        records = []
        with ParserRunner(registry, max_records=1).stream(target, store=store) as stream:
            records.extend(stream)
        self.assertEqual(len(records), 1)
        result = stream.result
        self.assertEqual(result.status, "FAILED")
        self.assertEqual(result.produced_record_count, 1)
        self.assertIs(result.persistence_confirmed, True)
        self.assertEqual(result.diagnostics[-1].code, "PARSE_RECORD_LIMIT")
        self.assertEqual(result.diagnostics[-1].details["coverage"]["produced_record_count"], 1)
        row, = self.rows(store)
        self.assertEqual(row, (result.parse_run_id.bytes, "FAILED", 1))


if __name__ == "__main__":
    unittest.main()
