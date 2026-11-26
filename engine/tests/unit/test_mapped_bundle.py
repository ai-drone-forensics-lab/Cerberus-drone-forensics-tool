"""Verify mapping publication, attempt lineage, and incomplete bundle handling."""

from dataclasses import replace
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from cerberus_engine.mapping.bundle import MappedBundleWriter, _publish
from cerberus_engine.mapping.models import MappingResult, MappingSource
from cerberus_engine.mapping.records import RecordMapper
from cerberus_engine.mapping.validation import validate_jsonl
from cerberus_engine.parsing.errors import ParserError, fail
from cerberus_engine.parsing.handoff import TargetOutcome
from cerberus_engine.parsing.models import ParseExecution, ParsedField, ParsedRecord, RunResult
from cerberus_engine.parsing.outcomes import TargetMemberSnapshot, TargetSnapshot


class MappedBundleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.run, self.case, self.input = uuid4(), uuid4(), uuid4()
        self.target, self.file, self.attempt = uuid4(), uuid4(), uuid4()
        self.execution = ParseExecution("hover.x1_pro.ios.app_log", "1", "hover_x1_pro", "plugin-v1",
                                        "profile-specific-v1", "parsed-v1", manufacturer="HOVER", model="X1 Pro")
        self.source = MappingSource("Application/로그.log", "a" * 64)
        self.mapper = RecordMapper(lambda _: MappingResult(), run_id=self.run,
                                   parser_version="bundle-v1", mapping_version="mapping-v1")

    def writer(self, **overrides):
        options = dict(run_id=self.run, case_id=self.case, input_source_id=self.input,
                       manufacturer="HOVER", platform="ios", parser_version="bundle-v1", mapping_version="mapping-v1")
        options.update(overrides)
        writer = MappedBundleWriter(self.directory, **options)
        self.addCleanup(writer.close)
        return writer

    def record(self, **overrides):
        values = dict(parse_run_id=self.attempt, target_id=self.target, input_source_id=self.input,
                      file_ref=self.file, record_kind="ios_message", fields=(ParsedField("message", "안녕\n세계"),),
                      locator={"line": 1}, parser_ruleset_version=self.execution.parser_ruleset_version,
                      platform="ios", file_role="primary", execution=self.execution)
        values.update(overrides)
        return ParsedRecord(**values)

    def test_component_limits_match_the_actual_mapper_and_writer_execution(self):
        native = self.record(fields=(ParsedField("payload", {"bytes": b"\xff"}, data_type="object"),))
        for matching in (True, False):
            with self.subTest(matching=matching):
                run = uuid4()
                mapper = RecordMapper(lambda _: MappingResult(), run_id=run, parser_version="bundle-v1",
                    mapping_version="mapping-v1", codec_limits={"max_nodes": 3})
                row = mapper.map(native, self.source)
                writer = self.writer(run_id=run, codec_limits=mapper.codec_limits if matching else None)
                if matching:
                    writer.write(row, native)
                else:
                    with self.assertRaises(ParserError):
                        writer.write(row, native)

    def snapshot(self, **overrides):
        values = dict(target_id=self.target, case_id=self.case, input_source_id=self.input,
                      target_fingerprint="b" * 64, target_status="READY",
                      profile_id=self.execution.profile_id, profile_revision=self.execution.profile_revision,
                      members=(TargetMemberSnapshot(self.file, "primary", True,
                                                   self.source.source_sha256, self.source.source_file),))
        values.update(overrides)
        return TargetSnapshot(**values)

    def outcome(self, *, count=1, status="SUCCEEDED", persistence=True, diagnostics=(), **overrides):
        result = RunResult(self.attempt, status, (), diagnostics, count,
                           self.execution, persistence)
        values = dict(target_id=self.target, result=result, target=self.snapshot())
        values.update(overrides)
        return TargetOutcome(**values)

    def write_one(self, writer, record=None):
        record = record or self.record()
        row = self.mapper.map(record, self.source)
        writer.write(row, record)
        return row, record

    def test_publish_verifies_hash_counts_utf8_and_actual_lineage(self):
        writer = self.writer()
        row, record = self.write_one(writer)
        result = writer.finish((self.outcome(),))
        manifest = result["manifest"]
        data = result["mapped_path"].read_bytes()
        self.assertFalse(data.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(data.count(b"\n"), 1)
        self.assertIn("안녕".encode(), data)
        self.assertNotIn(b"\r\n", data)
        self.assertEqual(json.loads(data), row)
        self.assertEqual(manifest["status"], "completed")
        self.assertEqual(manifest["file"]["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(manifest["file"]["size_bytes"], len(data))
        self.assertEqual(manifest["file"]["record_count"], 1)
        self.assertEqual(manifest["mapping_status_counts"], {"unmapped": 1})
        self.assertEqual(manifest["parse_status_counts"], {"ok": 1})
        self.assertEqual(manifest["case_id"], self.case.hex)
        self.assertEqual(manifest["input_source_id"], self.input.hex)

        actual = json.loads(result["source_index_path"].read_bytes())
        for key, expected in (("record_id", row["record_ref"]["record_id"]),
                              ("target_id", self.target.hex), ("file_entry_id", self.file.hex),
                              ("parse_run_id", self.attempt.hex), ("parsed_record_id", record.parsed_record_id.hex)):
            self.assertEqual(actual[key], expected)
        self.assertEqual(actual["execution"]["parser_ruleset_version"], "profile-specific-v1")
        self.assertEqual(actual["execution"]["plugin_version"], "plugin-v1")
        index_bytes = result["source_index_path"].read_bytes()
        self.assertEqual(manifest["source_index"]["sha256"], hashlib.sha256(index_bytes).hexdigest())
        self.assertEqual(manifest["targets"][0]["parse_run_id"], self.attempt.hex)
        self.assertTrue(manifest["targets"][0]["persistence_confirmed"])
        self.assertEqual(json.loads(result["manifest_path"].read_bytes()), manifest)
        self.assertFalse(list(self.directory.glob("*.partial")))

    def test_native_source_check_blocks_tampered_snapshot_before_write(self):
        writer = self.writer()
        record = self.record()
        row = self.mapper.map(record, self.source)
        row["parsed_snapshot"]["fields"][0]["value"] = "changed after mapping"
        with self.assertRaises(ParserError):
            writer.write(row, record)
        self.assertEqual(writer._sequence, 0)

    def test_failed_target_preserves_provisional_rows_ranges_and_error(self):
        writer = self.writer()
        self.write_one(writer)
        error = fail("READER_FAILED", "Actual malformed record", "test.reader").diagnostic
        manifest = writer.finish((self.outcome(status="FAILED", diagnostics=(error,)),))["manifest"]
        target = manifest["targets"][0]
        self.assertEqual(manifest["status"], "incomplete")
        self.assertEqual(target["status"], "failed")
        self.assertEqual((target["records"], target["record_seq_first"], target["record_seq_last"]), (1, 0, 0))
        self.assertEqual(target["error"]["code"], "READER_FAILED")
        self.assertEqual(validate_jsonl(writer.mapped_path)["record_count"], 1)

    def test_unconfirmed_persistence_cannot_complete_bundle(self):
        for persistence in (False, None):
            with self.subTest(persistence=persistence):
                writer = self.writer(run_id=uuid4())
                writer_row_mapper = RecordMapper(lambda _: MappingResult(), run_id=writer.run_id,
                                                 parser_version="bundle-v1", mapping_version="mapping-v1")
                record = self.record()
                writer.write(writer_row_mapper.map(record, self.source), record)
                manifest = writer.finish((self.outcome(persistence=persistence),))["manifest"]
                self.assertEqual(manifest["status"], "incomplete")
                self.assertEqual(manifest["targets"][0]["status"], "parsed")
                self.assertIs(manifest["targets"][0]["persistence_confirmed"], persistence)

    def test_zero_record_attempt_retains_real_attempt_and_null_bounds(self):
        writer = self.writer()
        manifest = writer.finish((self.outcome(count=0),))["manifest"]
        target = manifest["targets"][0]
        self.assertEqual(manifest["status"], "completed")
        self.assertEqual(manifest["file"]["record_count"], 0)
        self.assertEqual(manifest["file"]["sha256"], hashlib.sha256(b"").hexdigest())
        self.assertEqual(target["parse_run_id"], self.attempt.hex)
        self.assertIsNone(target["record_seq_first"])
        self.assertIsNone(target["record_seq_last"])

    def test_skipped_target_does_not_invent_parse_attempt(self):
        writer = self.writer()
        outcome = TargetOutcome(self.target, target=self.snapshot(profile_id=None, profile_revision=None),
                                skip_reason="PROFILE_MISSING")
        manifest = writer.finish((outcome,))["manifest"]
        target = manifest["targets"][0]
        self.assertEqual(manifest["status"], "incomplete")
        self.assertEqual(target["status"], "skipped")
        self.assertEqual(target["reason"], "PROFILE_MISSING")
        self.assertIsNone(target["parse_run_id"])
        self.assertIsNone(target["persistence_confirmed"])

    def test_cancelled_batch_skip_is_incomplete(self):
        writer = self.writer()
        outcome = TargetOutcome(self.target, target=self.snapshot(), skip_reason="BATCH_CANCELLED")
        self.assertEqual(writer.finish((outcome,))["manifest"]["status"], "incomplete")

    def test_close_leaves_partial_and_never_publishes_manifest(self):
        writer = self.writer()
        self.write_one(writer)
        writer.close()
        self.assertEqual(len(list(self.directory.glob("*.partial"))), 2)
        self.assertFalse(writer.manifest_path.exists())
        with self.assertRaises(ParserError):
            writer.finish((self.outcome(),))

    def test_existing_final_or_partial_is_not_overwritten(self):
        for suffix in (".jsonl", ".sources.jsonl", ".manifest.json.partial"):
            with self.subTest(suffix=suffix):
                run = uuid4()
                sentinel = self.directory / (str(run) + ".mapped" + suffix)
                sentinel.write_bytes(b"existing")
                with self.assertRaises(FileExistsError):
                    self.writer(run_id=run)
                self.assertEqual(sentinel.read_bytes(), b"existing")

    def test_publication_race_preserves_other_file_and_no_manifest(self):
        writer = self.writer()
        self.write_one(writer)

        def race(partial, final):
            if final == writer.mapped_path:
                final.write_bytes(b"another writer")
            _publish(partial, final)

        with patch("cerberus_engine.mapping.bundle._publish", side_effect=race):
            with self.assertRaises(FileExistsError):
                writer.finish((self.outcome(),))
        self.assertEqual(writer.mapped_path.read_bytes(), b"another writer")
        self.assertFalse(writer.manifest_path.exists())
        self.assertTrue(Path(str(writer.mapped_path) + ".partial").exists())

    def test_invalid_v4_or_sequence_writes_no_rows(self):
        writer = self.writer()
        record = self.record()
        row = self.mapper.map(record, self.source)
        row["record_seq"] = 2
        with self.assertRaises(ParserError):
            writer.write(row, record)
        row["record_seq"] = 0
        del row["parsed_snapshot"]
        with self.assertRaises(ValueError):
            writer.write(row, record)
        writer.close()
        self.assertEqual(Path(str(writer.mapped_path) + ".partial").read_bytes(), b"")

    def test_rejects_mixed_input_platform_bundle_version_and_profile(self):
        variants = (lambda row, record: (row, replace(record, input_source_id=uuid4())),
                    lambda row, record: (row, replace(record, platform="android")),
                    lambda row, record: ({**row, "parser_version": "other"}, record),
                    lambda row, record: ({**row, "mapping_version": "other"}, record),
                    lambda row, record: ({**row, "profile_revision": "2"}, record))
        for mutate in variants:
            with self.subTest(mutate=mutate):
                writer = self.writer(run_id=uuid4())
                mapper = RecordMapper(lambda _: MappingResult(), run_id=writer.run_id,
                                      parser_version="bundle-v1", mapping_version="mapping-v1")
                record = self.record()
                row, record = mutate(mapper.map(record, self.source), record)
                with self.assertRaises(ParserError):
                    writer.write(row, record)

    def test_target_cannot_mix_attempts(self):
        writer = self.writer()
        self.write_one(writer)
        record = self.record(parse_run_id=uuid4(), locator={"line": 2})
        with self.assertRaises(ParserError):
            writer.write(self.mapper.map(record, self.source), record)

    def test_finish_rejects_missing_duplicate_and_mismatched_outcomes(self):
        variants = (lambda: (), lambda: (self.outcome(), self.outcome()),
                    lambda: (self.outcome(count=0),),
                    lambda: (self.outcome(result=replace(self.outcome().result, parse_run_id=uuid4())),),
                    lambda: (self.outcome(target=self.snapshot(input_source_id=uuid4())),),
                    lambda: (self.outcome(target=self.snapshot(profile_revision="2")),))
        for make_outcomes in variants:
            with self.subTest(make_outcomes=make_outcomes):
                writer = self.writer(run_id=uuid4())
                mapper = RecordMapper(lambda _: MappingResult(), run_id=writer.run_id,
                                      parser_version="bundle-v1", mapping_version="mapping-v1")
                record = self.record()
                writer.write(mapper.map(record, self.source), record)
                with self.assertRaises(ParserError):
                    writer.finish(make_outcomes())
                self.assertFalse(writer.manifest_path.exists())

    def test_finish_rejects_unverified_member_source_or_missing_snapshot(self):
        for snapshot in (None, self.snapshot(members=(TargetMemberSnapshot(self.file, "primary", True,
                                                        "c" * 64, self.source.source_file),))):
            with self.subTest(snapshot=snapshot):
                writer = self.writer(run_id=uuid4())
                mapper = RecordMapper(lambda _: MappingResult(), run_id=writer.run_id,
                                      parser_version="bundle-v1", mapping_version="mapping-v1")
                record = self.record()
                writer.write(mapper.map(record, self.source), record)
                with self.assertRaises(ParserError):
                    writer.finish((self.outcome(target=snapshot),))

    def test_tampered_valid_jsonl_cannot_publish(self):
        writer = self.writer()
        self.write_one(writer)

        def tamper(path):
            data = json.loads(path.read_bytes())
            data["parsed_snapshot"]["fields"][0]["value"] = "changed"
            path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
            return validate_jsonl(path)

        with patch("cerberus_engine.mapping.bundle.validate_jsonl", side_effect=tamper):
            with self.assertRaises(ParserError):
                writer.finish((self.outcome(),))
        self.assertFalse(writer.manifest_path.exists())

    def test_tampered_source_index_cannot_claim_different_file_or_execution(self):
        writer = self.writer()
        self.write_one(writer)

        def tamper(path):
            index_path = Path(str(writer.source_index_path) + ".partial")
            data = json.loads(index_path.read_bytes())
            data["file_entry_id"] = uuid4().hex
            data["execution"]["plugin_version"] = "invented"
            index_path.write_text(json.dumps(data, separators=(",", ":")) + "\n", encoding="utf-8")
            return validate_jsonl(path)

        with patch("cerberus_engine.mapping.bundle.validate_jsonl", side_effect=tamper):
            with self.assertRaises(ParserError):
                writer.finish((self.outcome(),))
        self.assertFalse(writer.manifest_path.exists())

    def test_distinct_profiles_keep_bundle_version_and_actual_rulesets(self):
        writer = self.writer()
        self.write_one(writer)
        target, file, attempt = uuid4(), uuid4(), uuid4()
        execution = replace(self.execution, profile_id="hover.x1_pro.ios.preferences",
                            parser_ruleset_version="different-raw-v2")
        source = MappingSource("Application/preferences.plist", "c" * 64)
        record = self.record(target_id=target, file_ref=file, parse_run_id=attempt, execution=execution,
                             parser_ruleset_version=execution.parser_ruleset_version, locator={"key": "version"})
        writer.write(self.mapper.map(record, source), record)
        snapshot = self.snapshot(target_id=target, profile_id=execution.profile_id,
                                 members=(TargetMemberSnapshot(file, "primary", True, source.source_sha256, source.source_file),))
        result = RunResult(attempt, "SUCCEEDED", (), (), 1, execution, True)
        manifest = writer.finish((self.outcome(), TargetOutcome(target, result=result, target=snapshot)))["manifest"]
        self.assertEqual(manifest["status"], "completed")
        self.assertEqual([(item["record_seq_first"], item["record_seq_last"]) for item in manifest["targets"]], [(0, 0), (1, 1)])
        self.assertEqual(manifest["parser_version"], "bundle-v1")

    def test_multiple_representative_files_are_not_guessed(self):
        writer = self.writer()
        members = (*self.snapshot().members, TargetMemberSnapshot(uuid4(), "primary", True, "c" * 64, "other.log"))
        with self.assertRaises(ParserError):
            writer.finish((self.outcome(count=0, target=self.snapshot(members=members)),))

    def test_failed_preparation_has_no_fabricated_attempt(self):
        writer = self.writer()
        error = fail("INPUT_TARGET_INVALID", "Actual preparation failure", "test.handoff").diagnostic
        outcome = TargetOutcome(self.target, error=error, target=self.snapshot())
        manifest = writer.finish((outcome,))["manifest"]
        self.assertEqual(manifest["status"], "incomplete")
        self.assertEqual(manifest["targets"][0]["error"]["code"], "INPUT_TARGET_INVALID")
        self.assertIsNone(manifest["targets"][0]["parse_run_id"])

    def test_uppercase_registered_hash_compares_digest_without_rewriting_manifest(self):
        writer = self.writer()
        self.write_one(writer)
        member = replace(self.snapshot().members[0], sha256=self.source.source_sha256.upper())
        manifest = writer.finish((self.outcome(target=self.snapshot(members=(member,))),))["manifest"]
        self.assertEqual(manifest["status"], "completed")
        self.assertEqual(manifest["targets"][0]["members"][0]["sha256"], self.source.source_sha256.upper())

    def test_one_actual_attempt_cannot_be_assigned_to_multiple_targets(self):
        writer = self.writer()
        second_id = uuid4()
        second = self.outcome(count=0, target_id=second_id, target=self.snapshot(target_id=second_id))
        with self.assertRaises(ParserError):
            writer.finish((self.outcome(count=0), second))


if __name__ == "__main__":
    unittest.main()
