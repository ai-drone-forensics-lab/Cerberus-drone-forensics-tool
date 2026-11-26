"""Behavioral checks for the common runtime and reader contract."""

from dataclasses import FrozenInstanceError, replace
import hashlib
import json
from pathlib import Path
import tempfile
import threading
import unittest
from uuid import uuid4

from cerberus_engine.parsing.errors import Diagnostic, ParserError
from cerberus_engine.parsing.models import ParsedField, ParsingTarget, TargetFile
from cerberus_engine.parsing.readers import default_readers
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.plugin_runtime import PluginRegistry


REPOSITORY = Path(__file__).resolve().parents[3]
PLUGIN_PATH = REPOSITORY / "engine/tests/fixtures/plugins/hover_x1_pro/plugin.py"
SAMPLE = b"IMAGE_VERSION:synthetic-v1\nPACKAGE_NAME:fixture.zip\nPACKAGE_MD5:synthetic\n"


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "package.info"
        self.path.write_bytes(SAMPLE)
        self.registry = PluginRegistry()
        self.registry.load_path(PLUGIN_PATH)
        digest = hashlib.sha256(SAMPLE).hexdigest()
        self.file = TargetFile(uuid4(), uuid4(), "/package.info", "package_info", True,
                               self.path, digest, digest, "aircraft")
        self.target = ParsingTarget(uuid4(), uuid4(), "hover.x1_pro.aircraft.package_info", "1",
                                    "READY", (self.file,))

    def run_target(self, **kwargs):
        return ParserRunner(self.registry, **kwargs).run(self.target)

    def assert_failure(self, result, code):
        self.assertEqual(result.status, "FAILED")
        self.assertEqual(result.records, ())
        self.assertEqual(result.diagnostics[-1].code, code)

    def assert_preflight_error(self, code, call=None):
        with self.assertRaises(ParserError) as caught:
            (call or self.run_target)()
        self.assertEqual(caught.exception.diagnostic.code, code)
        return caught.exception.diagnostic

    def test_actual_bytes_and_locators_are_preserved(self):
        result = self.run_target()
        self.assertEqual(result.status, "SUCCEEDED")
        record, = result.records
        self.assertEqual(record.file_ref, self.file.file_entry_id)
        self.assertEqual(record.input_source_id, self.file.input_source_id)
        self.assertEqual(record.parse_run_id, result.parse_run_id)
        self.assertEqual(record.file_role, "package_info")
        for item in record.fields:
            start, length = item.locator["byte_offset"], item.locator["byte_length"]
            self.assertEqual(SAMPLE[start:start + length].decode(), item.value)
        self.assertEqual(record.fields[0].value, "synthetic-v1")
        with self.assertRaises(TypeError):
            record.fields[0].locator["byte_offset"] = 0
        with self.assertRaises(FrozenInstanceError):
            record.record_kind = "changed"

    def test_missing_required_file_has_source_reference(self):
        self.path.unlink()
        diagnostic = self.assert_preflight_error("INPUT_NOT_FOUND")
        self.assertEqual(diagnostic.file_ref, self.file.file_entry_id)
        self.assertNotIn(str(self.path), json.dumps(diagnostic.to_dict()))

    def test_hash_mismatch_has_no_success_output(self):
        self.path.write_bytes(SAMPLE + b"changed")
        self.assert_preflight_error("INPUT_HASH_MISMATCH")

    def test_unhashed_input_is_not_claimed_as_verified(self):
        self.target = replace(self.target, files=(replace(self.file, sha256=None, content_hash_snapshot=None),))
        self.assert_preflight_error("INPUT_HASH_REQUIRED")

    def test_required_snapshot_does_not_fall_back_to_the_inventory_hash(self):
        self.target = replace(self.target, files=(replace(self.file, content_hash_snapshot=None),))
        self.assert_preflight_error("INPUT_HASH_REQUIRED")

    def test_missing_unhashed_optional_file_is_skipped_with_a_source_warning(self):
        optional = replace(self.file, file_entry_id=uuid4(), file_role="optional",
                           logical_path="/optional.info", path=self.path.parent / "optional.info",
                           is_required=False, sha256=None, content_hash_snapshot=None)
        self.target = replace(self.target, files=(self.file, optional))
        result = self.run_target()
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.records[0].file_ref, self.file.file_entry_id)
        diagnostic, = result.diagnostics
        self.assertEqual((diagnostic.code, diagnostic.severity, diagnostic.file_ref),
                         ("INPUT_NOT_FOUND", "warning", optional.file_entry_id))

    def test_present_optional_file_cannot_be_read_without_a_registered_hash(self):
        optional_path = self.path.parent / "optional.info"
        optional_path.write_bytes(b"optional data")
        optional = replace(self.file, file_entry_id=uuid4(), file_role="optional",
                           logical_path="/optional.info", path=optional_path,
                           is_required=False, sha256=None, content_hash_snapshot=None)
        self.target = replace(self.target, files=(self.file, optional))
        diagnostic = self.assert_preflight_error("INPUT_HASH_REQUIRED")
        self.assertEqual(diagnostic.file_ref, optional.file_entry_id)

    def test_truncated_header_is_not_accepted(self):
        data = b"IMAGE_VERSION:valid\nPACKAGE_NAME"
        self.path.write_bytes(data)
        self.target = replace(self.target, files=(replace(self.file, sha256=hashlib.sha256(data).hexdigest(),
                                                         content_hash_snapshot=hashlib.sha256(data).hexdigest()),))
        result = self.run_target()
        self.assert_failure(result, "PARSE_INVALID_HEADER")
        self.assertEqual(result.diagnostics[-1].locator["line_number"], 2)

    def test_unreadable_value_preserves_other_fields_and_source_bytes(self):
        data = b"IMAGE_VERSION:good\nPACKAGE_NAME:\xff\nPACKAGE_MD5:retained\n"
        self.path.write_bytes(data)
        self.target = replace(self.target, files=(replace(self.file, sha256=hashlib.sha256(data).hexdigest(),
                                                         content_hash_snapshot=hashlib.sha256(data).hexdigest()),))
        result = self.run_target()
        self.assertEqual(result.status, "SUCCEEDED")
        fields = result.records[0].fields
        self.assertEqual(fields[0].value, "good")
        self.assertEqual(fields[1].value_state, "unreadable")
        self.assertEqual(fields[1].context["raw_value_hex"], "ff")
        self.assertNotIn("value", fields[1].to_dict())
        self.assertEqual(fields[2].value, "retained")
        self.assertEqual(result.diagnostics[0].file_ref, self.file.file_entry_id)

    def test_absent_is_distinct_from_an_empty_value(self):
        data = b"IMAGE_VERSION:\n"
        self.path.write_bytes(data)
        self.target = replace(self.target, files=(replace(self.file, sha256=hashlib.sha256(data).hexdigest(),
                                                         content_hash_snapshot=hashlib.sha256(data).hexdigest()),))
        result = self.run_target()
        self.assertEqual(result.status, "SUCCEEDED")
        fields = {item.field_path: item for item in result.records[0].fields}
        self.assertEqual(fields["IMAGE_VERSION"].value_state, "present")
        self.assertEqual(fields["IMAGE_VERSION"].value, "")
        self.assertEqual(fields["PACKAGE_NAME"].value_state, "absent")
        self.assertNotIn("value", fields["PACKAGE_NAME"].to_dict())

    def test_duplicates_have_occurrence_and_separate_locations(self):
        data = b"IMAGE_VERSION:first\nIMAGE_VERSION:second\n"
        self.path.write_bytes(data)
        self.target = replace(self.target, files=(replace(self.file, sha256=hashlib.sha256(data).hexdigest(),
                                                         content_hash_snapshot=hashlib.sha256(data).hexdigest()),))
        result = self.run_target()
        fields = result.records[0].fields[:2]
        self.assertEqual([item.occurrence for item in fields], [0, 1])
        self.assertNotEqual(fields[0].locator, fields[1].locator)

    def test_cancellation_before_parsing_is_a_preflight_error(self):
        cancel = threading.Event()
        cancel.set()
        self.assert_preflight_error("PARSE_CANCELLED", lambda: ParserRunner(self.registry).run(self.target, cancel=cancel))

    def test_change_during_decode_is_detected_before_success(self):
        plugin = self.registry.resolve(self.target.profile_key, self.target.profile_version)
        def change_source(record):
            self.path.write_bytes(b"replaced")
            return record
        registry = PluginRegistry()
        registry.register(replace(plugin, extractions=(replace(plugin.extractions[0], decoder=change_source),)))
        self.assert_failure(ParserRunner(registry).run(self.target), "INPUT_HASH_MISMATCH")

    def test_invalid_decoder_locator_is_rejected(self):
        plugin = self.registry.resolve(self.target.profile_key, self.target.profile_version)
        def bad_locator(record):
            return replace(record, fields=(replace(record.fields[0], locator={"byte_offset": 10000, "byte_length": 1}),))
        registry = PluginRegistry()
        registry.register(replace(plugin, extractions=(replace(plugin.extractions[0], decoder=bad_locator),)))
        self.assert_failure(ParserRunner(registry).run(self.target), "PLUGIN_INVALID_OUTPUT")

    def test_limits_are_explicit(self):
        self.assert_preflight_error("INPUT_SIZE_LIMIT", lambda: self.run_target(max_file_bytes=10))

    def test_field_locator_must_be_inside_its_record(self):
        plugin = self.registry.resolve(self.target.profile_key, self.target.profile_version)
        def bad_record(record):
            return replace(record, locator={"byte_offset": 20, "byte_length": 1})
        registry = PluginRegistry()
        registry.register(replace(plugin, extractions=(replace(plugin.extractions[0], decoder=bad_record),)))
        self.assert_failure(ParserRunner(registry).run(self.target), "PLUGIN_INVALID_OUTPUT")

    def test_valid_empty_selection_is_not_a_parser_failure(self):
        class EmptyForSecondFile:
            reader_version = "test-empty-v1"
            def __init__(self):
                self.calls = 0
            def read(self, data, options, check_cancel):
                self.calls += 1
                if self.calls == 2:
                    return ()
                return default_readers()["text-key-value-v1"].read(data, options, check_cancel)
        self.target = replace(self.target, files=(self.file, replace(self.file, file_entry_id=uuid4())))
        result = self.run_target(readers={"text-key-value-v1": EmptyForSecondFile()})
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual(len(result.records), 1)

    def test_reader_version_is_part_of_output_provenance(self):
        result = self.run_target()
        self.assertEqual(result.records[0].reader_version, "text-key-value-v1")

    def test_unexpected_decoder_failure_keeps_file_reference(self):
        plugin = self.registry.resolve(self.target.profile_key, self.target.profile_version)
        def broken_decoder(record):
            raise RuntimeError("Private exception text")
        registry = PluginRegistry()
        registry.register(replace(plugin, extractions=(replace(plugin.extractions[0], decoder=broken_decoder),)))
        result = ParserRunner(registry).run(self.target)
        self.assert_failure(result, "INTERNAL_UNEXPECTED")
        self.assertEqual(result.diagnostics[-1].file_ref, self.file.file_entry_id)
        self.assertNotIn("Private exception text", json.dumps(result.to_dict()))

    def test_invalid_decoder_contract_is_rejected_at_registration(self):
        plugin = self.registry.resolve(self.target.profile_key, self.target.profile_version)
        with self.assertRaises(ParserError) as caught:
            PluginRegistry().register(replace(plugin, extractions=(replace(plugin.extractions[0], decoder=123),)))
        self.assertEqual(caught.exception.diagnostic.code, "PLUGIN_INVALID_CONTRACT")

    def test_profile_conflicts_are_not_silently_selected(self):
        plugin = self.registry.resolve(self.target.profile_key, self.target.profile_version)
        with self.assertRaises(ParserError) as caught:
            self.registry.register(plugin)
        self.assertEqual(caught.exception.diagnostic.code, "PLUGIN_CONFLICT")
        with self.assertRaises(ParserError):
            self.registry.resolve("unsupported", "1")

    def test_separate_invocations_get_new_run_ids(self):
        self.assertNotEqual(self.run_target().parse_run_id, self.run_target().parse_run_id)


class ModelTests(unittest.TestCase):
    def test_nested_values_are_copied_and_frozen(self):
        original = {"array": [0, False, "", {"nested": "raw"}]}
        field = ParsedField("sample", original, data_type="object")
        original["array"][3]["nested"] = "changed"
        self.assertEqual(field.value["array"][3]["nested"], "raw")
        with self.assertRaises(TypeError):
            field.value["array"][3]["nested"] = "changed"

    def test_value_states_are_not_collapsed(self):
        for value in (0, False, "", [], {}):
            self.assertEqual(ParsedField("sample", value).value_state, "present")
        self.assertIsNone(ParsedField("sample", None, value_state="null").to_dict()["value"])
        with self.assertRaises(ValueError):
            ParsedField("sample", value_state="unreadable")
        with self.assertRaises(ValueError):
            ParsedField("sample", None, value_state="present")

    def test_lossless_debug_encoding(self):
        self.assertEqual(ParsedField("large", 2**63).to_dict()["value"]["data"], str(2**63))
        self.assertEqual(ParsedField("bytes", b"\xff").to_dict()["value"]["encoding"], "base64")
        encoded = ParsedField("float", -0.0).to_dict()["value"]
        self.assertEqual(encoded, {"encoding": "float64-bits", "data": "8000000000000000"})

    def test_diagnostics_have_the_five_required_fields(self):
        payload = Diagnostic("TEST", "Test diagnostic.", "test").to_dict()
        self.assertTrue({"code", "message", "module", "occurred_at", "details"}.issubset(payload))
        self.assertEqual(payload["details"], {})
        self.assertTrue(payload["occurred_at"].endswith("Z"))


if __name__ == "__main__":
    unittest.main()
