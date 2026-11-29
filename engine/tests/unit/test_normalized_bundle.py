"""Verify normalized bundle publication and actual mapped input provenance."""

from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import tempfile
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from cerberus_engine.mapping.bundle import MappedBundleWriter
from cerberus_engine.mapping.models import MappingResult, MappingSource, ObservationDraft
from cerberus_engine.mapping.records import RecordMapper, canonical
from cerberus_engine.normalization.bundle import iter_common_inputs, normalize_bundle, _publish
from cerberus_engine.parsing.errors import ParserError, fail
from cerberus_engine.parsing.handoff import TargetOutcome
from cerberus_engine.parsing.models import ParseExecution, ParsedField, ParsedRecord, RunResult
from cerberus_engine.parsing.outcomes import TargetMemberSnapshot, TargetSnapshot


class NormalizedBundleTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.output = self.directory / "normalized"
        self.case, self.input, self.target, self.file = uuid4(), uuid4(), uuid4(), uuid4()
        self.mapping_run, self.attempt, self.normalization_run = uuid4(), uuid4(), uuid4()
        self.execution = ParseExecution("hover.x1_pro.ios.container_metadata", "1", "hover_x1_pro", "0.2.0",
                                        "hover-raw-v1", "parsed-v1", manufacturer="Hover", model="Hover X1 Pro")
        self.source = MappingSource("Library/설정.plist", "a" * 64)
        self.normalized_calls, self.evidence_calls = [], []
        self.hook = None
        owner = self

        class FakeNormalizer:
            def __init__(self, provider, *, run_id, version, config):
                self.run_id, self.version = run_id, version
                self.config_hash = hashlib.sha256(canonical(config).encode("ascii")).hexdigest()
                self.sealed = False

            def register_evidence(self, row, source_ref, *, target_status="parsed"):
                owner.evidence_calls.append((row["record_ref"]["record_id"], deepcopy(source_ref), target_status))

            def seal_evidence(self):
                self.sealed = True

            def normalize(self, row, *, source_ref, target_status="parsed"):
                owner.assertTrue(self.sealed)
                owner.normalized_calls.append((deepcopy(source_ref), target_status))
                result = deepcopy(row)
                issues = []
                if target_status != "parsed":
                    issues.append({"issue_id": str(uuid4()), "stage": "normalization_input",
                        "code": "NORMALIZATION_INPUT_INCOMPLETE", "severity": "error",
                        "message": "The actual parsing target did not finish.",
                        "record_id": row["record_ref"]["record_id"], "field_path": None,
                        "locator": row["record_ref"]["locator"], "rule_id": None, "cause_issue_ids": []})
                result["normalization"] = {"run_id": str(self.run_id), "version": self.version,
                    "config_hash": self.config_hash, "status": "completed" if target_status == "parsed" else "failed",
                    "bases": [], "records": [], "analysis_results": [], "issues": issues}
                if owner.hook is not None:
                    return owner.hook(result, row, source_ref, target_status)
                return result

            def route(self, row, *, source_ref, target_status="parsed"):
                from cerberus_engine.normalization.runtime import observation_counts
                result = self.normalize(row, source_ref=source_ref, target_status=target_status)
                return SimpleNamespace(row=result, counts=observation_counts(result))

            def validate(self, row, *, source_ref, target_status="parsed"):
                from cerberus_engine.normalization.runtime import observation_counts
                from cerberus_engine.normalization.validation import validate_normalized_record
                validate_normalized_record(row)
                return SimpleNamespace(row=row, counts=observation_counts(row))

        self.normalizer = FakeNormalizer

    def mapped_bundle(self, *, count=1, failed=False, skipped=False, persistence=True, observation=False):
        writer = MappedBundleWriter(self.directory / "mapped", run_id=self.mapping_run, case_id=self.case,
            input_source_id=self.input, manufacturer="Hover", platform="ios",
            parser_version="parser-bundle-v1", mapping_version="mapping-v1")
        self.addCleanup(writer.close)
        mapper = RecordMapper(lambda record: MappingResult((ObservationDraft("app_id", record.fields[0]),))
                              if observation else MappingResult(), run_id=self.mapping_run,
                              parser_version="parser-bundle-v1", mapping_version="mapping-v1")
        for sequence in range(count):
            record = ParsedRecord(self.attempt, self.target, self.input, self.file, "plist_property",
                (ParsedField("MCMMetadataIdentifier", "com.zerozerorobotics.hover", locator={"key": "/MCMMetadataIdentifier"}),),
                {"line": sequence + 1}, self.execution.parser_ruleset_version,
                source_sequence=sequence, platform="ios", file_role="primary", execution=self.execution)
            writer.write(mapper.map(record, self.source), record)
        snapshot = TargetSnapshot(self.target, self.case, self.input, "b" * 64, "BLOCKED" if skipped else "READY",
            self.execution.profile_id, "1", (TargetMemberSnapshot(self.file, "primary", True,
                self.source.source_sha256, self.source.source_file),))
        diagnostic = fail("READER_FAILED", "Actual truncated source", "test.reader").diagnostic
        result = RunResult(self.attempt, "FAILED" if failed else "SUCCEEDED", (),
                           (diagnostic,) if failed else (), count, self.execution, persistence)
        outcome = (TargetOutcome(self.target, target=snapshot, skip_reason="TARGET_BLOCKED") if skipped else
                   TargetOutcome(self.target, result=result, target=snapshot))
        self.bundle = writer.finish((outcome,))
        return self.bundle

    def normalize(self, **options):
        arguments = dict(version="normalization-v1", config={"fixture": True}, run_id=self.normalization_run)
        arguments.update(options)
        with patch("cerberus_engine.normalization.routing.CommonRecordRouter", self.normalizer):
            return normalize_bundle(self.bundle["manifest_path"], self.output, None, **arguments)

    def rewrite_manifest(self, manifest=None):
        if manifest is None:
            manifest = json.loads(self.bundle["manifest_path"].read_bytes())
        self.bundle["manifest_path"].write_text(json.dumps(manifest, ensure_ascii=True) + "\n", encoding="utf-8")

    def rewrite_file(self, key, content):
        manifest = json.loads(self.bundle["manifest_path"].read_bytes())
        path = self.bundle["manifest_path"].parent / manifest[key]["name"]
        path.write_bytes(content)
        manifest[key]["sha256"] = hashlib.sha256(content).hexdigest()
        manifest[key]["size_bytes"] = len(content)
        self.rewrite_manifest(manifest)

    def test_verified_bundle_preserves_original_rows_and_actual_source_references(self):
        self.mapped_bundle(count=2)
        before = {path: path.read_bytes() for path in (self.bundle["mapped_path"], self.bundle["manifest_path"], self.bundle["source_index_path"])}
        original = [json.loads(line) for line in before[self.bundle["mapped_path"]].splitlines()]
        result = self.normalize()
        final = [json.loads(line) for line in result["normalized_path"].read_bytes().splitlines()]
        self.assertEqual(len(self.evidence_calls), 2)
        self.assertEqual(len(self.normalized_calls), 2)
        for previous, current in zip(original, final):
            self.assertEqual({**current, "normalization": None}, previous)
            self.assertEqual(current["run_id"], str(self.mapping_run))
            self.assertEqual(current["normalization"]["run_id"], str(self.normalization_run))
        source, status = self.normalized_calls[0]
        self.assertEqual(status, "parsed")
        self.assertEqual(set(source), {"source_input_ref", "source_file_ref", "run_id", "record_id", "profile_id",
                                       "profile_revision", "snapshot_id", "observation_id", "path"})
        self.assertEqual(source["source_input_ref"], self.input.hex)
        self.assertEqual(source["source_file_ref"], self.file.hex)
        manifest = result["manifest"]
        data = result["normalized_path"].read_bytes()
        self.assertEqual(manifest["manifest_version"], "cerberus.normalized_manifest.v1")
        self.assertEqual(manifest["run_id"], str(self.mapping_run))
        self.assertEqual(manifest["normalization"]["run_id"], str(self.normalization_run))
        self.assertEqual(manifest["normalization_status_counts"], {"completed": 2})
        self.assertEqual(manifest["observation_counts"], {"direct": 0, "normalized": 0, "excluded": 0})
        self.assertEqual(manifest["input"]["status"], "completed")
        self.assertEqual(manifest["file"]["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(manifest["file"]["size_bytes"], len(data))
        self.assertEqual(manifest["file"]["record_count"], 2)
        self.assertEqual(json.loads(result["manifest_path"].read_bytes()), manifest)
        self.assertFalse(list(self.output.glob("*.partial")))
        self.assertTrue(all(path.read_bytes() == content for path, content in before.items()))

    def test_failed_target_rows_remain_with_failed_normalization(self):
        self.mapped_bundle(count=2, failed=True)
        result = self.normalize()
        rows = [json.loads(line) for line in result["normalized_path"].read_bytes().splitlines()]
        self.assertEqual(result["manifest"]["input"]["status"], "incomplete")
        self.assertEqual(result["manifest"]["normalization_status_counts"], {"failed": 2})
        self.assertTrue(all(row["normalization"]["status"] == "failed" and row["normalization"]["records"] == [] for row in rows))
        self.assertEqual(result["manifest"]["issue_counts"], {"NORMALIZATION_INPUT_INCOMPLETE": 2})
        self.assertTrue(all(call[2] == "failed" for call in self.evidence_calls))

    def test_unconfirmed_evidence_persistence_is_not_processed_as_success(self):
        self.mapped_bundle(persistence=None)
        result = self.normalize()
        self.assertEqual(self.normalized_calls[0][1], "failed")
        self.assertEqual(self.evidence_calls[0][2], "failed")
        self.assertEqual(result["manifest"]["normalization_status_counts"], {"failed": 1})

    def test_zero_attempt_skip_has_no_fabricated_results(self):
        self.mapped_bundle(count=0, skipped=True)
        result = self.normalize()
        self.assertEqual(result["normalized_path"].read_bytes(), b"")
        self.assertEqual(self.normalized_calls, [])
        self.assertEqual(result["manifest"]["input"]["status"], "incomplete")
        self.assertEqual(result["manifest"]["normalization_status_counts"], {})

    def test_entire_input_is_verified_before_any_normalization_or_output(self):
        self.mapped_bundle(count=2)
        data = self.bundle["mapped_path"].read_bytes().replace(b'"line":2', b'"line":9')
        self.bundle["mapped_path"].write_bytes(data)
        with self.assertRaises(ValueError):
            self.normalize()
        self.assertEqual(self.normalized_calls, [])
        self.assertFalse(self.output.exists())

    def test_source_scope_tampering_fails_even_with_updated_sidecar_hash(self):
        mutations = (("case_id", uuid4().hex), ("input_source_id", uuid4().hex),
                     ("target_id", uuid4().hex), ("file_entry_id", uuid4().hex),
                     ("parse_run_id", uuid4().hex))
        self.mapped_bundle()
        original_data = self.bundle["source_index_path"].read_bytes()
        original_manifest = self.bundle["manifest_path"].read_bytes()
        for field, value in mutations:
            with self.subTest(field=field):
                self.bundle["manifest_path"].write_bytes(original_manifest)
                row = json.loads(original_data)
                row[field] = value
                self.rewrite_file("source_index", (json.dumps(row) + "\n").encode())
                with self.assertRaises(ValueError):
                    self.normalize()
                self.assertFalse(self.output.exists())
        self.assertEqual(self.normalized_calls, [])

    def test_source_profile_and_hash_tampering_cannot_be_hidden_by_new_file_hash(self):
        self.mapped_bundle()
        manifest = json.loads(self.bundle["manifest_path"].read_bytes())
        manifest["targets"][0]["members"][0]["sha256"] = "c" * 64
        self.rewrite_manifest(manifest)
        with self.assertRaises(ValueError):
            self.normalize()
        self.assertFalse(self.output.exists())

    def test_missing_source_index_cannot_fabricate_execution_references(self):
        self.mapped_bundle()
        manifest = json.loads(self.bundle["manifest_path"].read_bytes())
        del manifest["source_index"]
        self.rewrite_manifest(manifest)
        with self.assertRaises(ValueError):
            self.normalize()
        self.assertFalse(self.output.exists())

    def test_duplicate_keys_bom_invalid_utf8_and_missing_lf_are_rejected(self):
        self.mapped_bundle()
        original = self.bundle["mapped_path"].read_bytes()
        original_manifest = self.bundle["manifest_path"].read_bytes()
        variants = (original[:-1], b"\xef\xbb\xbf" + original,
                    original.replace(b'"record_seq":0', b'"record_seq":0,"record_seq":0', 1),
                    original.replace(b'"plist_property"', b'"\xff"', 1), b"\n" + original)
        for data in variants:
            with self.subTest(data=data[:20]):
                self.bundle["manifest_path"].write_bytes(original_manifest)
                self.rewrite_file("file", data)
                with self.assertRaises((ValueError, UnicodeDecodeError)):
                    self.normalize()
                self.assertFalse(self.output.exists())

    def test_parent_must_precede_child_in_actual_file_attempt(self):
        self.mapped_bundle()
        row = json.loads(self.bundle["mapped_path"].read_bytes())
        row["record_ref"]["parent_record_id"] = str(uuid4())
        self.rewrite_file("file", (json.dumps(row) + "\n").encode())
        with self.assertRaises(ValueError):
            self.normalize()
        self.assertFalse(self.output.exists())

    def test_sibling_names_cannot_escape_input_directory(self):
        self.mapped_bundle()
        original = self.bundle["manifest_path"].read_bytes()
        for name in ("../mapped.jsonl", "subdir/file.jsonl", "C:\\outside.jsonl", "alternate:stream", "file.jsonl.", "NUL"):
            with self.subTest(name=name):
                manifest = json.loads(original)
                manifest["file"]["name"] = name
                self.rewrite_manifest(manifest)
                with self.assertRaises(ValueError):
                    self.normalize()
        self.assertFalse(self.output.exists())

    def test_symlinked_mapped_input_is_not_followed(self):
        self.mapped_bundle()
        outside = self.directory / "outside.jsonl"
        outside.write_bytes(self.bundle["mapped_path"].read_bytes())
        linked = self.bundle["manifest_path"].parent / "linked.jsonl"
        try:
            linked.symlink_to(outside)
        except OSError as error:
            self.skipTest("File symlinks are unavailable: " + str(error))
        manifest = json.loads(self.bundle["manifest_path"].read_bytes())
        manifest["file"]["name"] = linked.name
        self.rewrite_manifest(manifest)
        with self.assertRaises(ValueError):
            self.normalize()
        self.assertFalse(self.output.exists())

    def test_cancellation_retains_partial_but_no_final_manifest(self):
        self.mapped_bundle(count=2)
        cancel = Event()

        def stop(result, *_):
            cancel.set()
            return result

        self.hook = stop
        with self.assertRaises(ParserError):
            self.normalize(cancel=cancel)
        self.assertFalse(list(self.output.glob("*.manifest.json")))
        partial, = self.output.glob("*.jsonl.partial")
        self.assertEqual(len(partial.read_bytes().splitlines()), 1)

    def test_existing_final_and_partial_outputs_are_never_overwritten(self):
        self.mapped_bundle()
        self.output.mkdir()
        for suffix in (".normalized.jsonl", ".normalized.manifest.json", ".normalized.jsonl.partial"):
            with self.subTest(suffix=suffix):
                run = uuid4()
                path = self.output / (str(run) + suffix)
                path.write_bytes(b"existing")
                with self.assertRaises(FileExistsError):
                    self.normalize(run_id=run)
                self.assertEqual(path.read_bytes(), b"existing")

    def test_publication_race_preserves_other_output_without_final_manifest(self):
        self.mapped_bundle()

        def race(partial, final):
            if final.suffix == ".jsonl":
                final.write_bytes(b"other publisher")
            _publish(partial, final)

        with patch("cerberus_engine.normalization.bundle._publish", side_effect=race):
            with self.assertRaises(FileExistsError):
                self.normalize()
        self.assertEqual((self.output / (str(self.normalization_run) + ".normalized.jsonl")).read_bytes(), b"other publisher")
        self.assertFalse(list(self.output.glob("*.manifest.json")))

    def test_normalizer_cannot_change_original_snapshot(self):
        self.mapped_bundle()

        def change(result, *_):
            result["parsed_snapshot"]["fields"][0]["value"] = "changed"
            return result

        self.hook = change
        with self.assertRaises(ValueError):
            self.normalize()
        self.assertFalse(list(self.output.glob("*.manifest.json")))

    def test_input_mutation_during_processing_prevents_publication(self):
        self.mapped_bundle(count=2)

        def change(result, *_):
            path = self.bundle["mapped_path"]
            path.write_bytes(path.read_bytes().replace(b'"line":2', b'"line":8'))
            return result

        self.hook = change
        with self.assertRaises(ValueError):
            self.normalize()
        self.assertFalse(list(self.output.glob("*.manifest.json")))

    def test_mapping_and_normalization_execution_ids_must_differ(self):
        self.mapped_bundle()
        with self.assertRaises(ValueError):
            self.normalize(run_id=self.mapping_run)
        self.assertFalse(self.output.exists())

    def test_mutable_caller_config_cannot_change_hash_or_published_snapshot(self):
        self.mapped_bundle()
        config = {"nested": {"selected": "original"}}

        def change(result, *_):
            config["nested"]["selected"] = "changed"
            return result

        self.hook = change
        result = self.normalize(config=config)
        expected = {"nested": {"selected": "original"}}
        self.assertEqual(result["manifest"]["normalization"]["config"], expected)
        self.assertEqual(result["manifest"]["normalization"]["config_hash"], hashlib.sha256(canonical(expected).encode("ascii")).hexdigest())

    def test_manifest_counts_are_derived_from_verified_final_column_quality(self):
        self.mapped_bundle(count=2, observation=True)

        def direct(result, row, source_ref, _):
            observation, = row["observations"]
            ref = {**source_ref, "observation_id": observation["observation_id"]}
            quality = {"status": "valid", "unit": None, "time_basis": None, "coordinate_frame": None,
                "basis_refs": [], "rule_id": observation["mapping_rule_id"] + ".app_id", "source_refs": [ref],
                "context": {"handling": "direct"}, "reason_code": None}
            result["normalization"]["records"] = [{"result_id": row["record_ref"]["record_id"] + ".app_info.0",
                "table": "app_info", "occurrence": 0, "observation_role": row["record_ref"]["record_kind"],
                "values": {"app_id": observation["raw_value"]}, "quality": {"app_id": quality},
                "links": {"device_result_ref": None}, "source_location": row["record_ref"]["locator"]}]
            return result

        self.hook = direct
        result = self.normalize()
        self.assertEqual(result["manifest"]["column_status_counts"], {"app_info.app_id": {"valid": 2}})
        self.assertEqual(result["manifest"]["observation_counts"], {"direct": 2, "normalized": 0, "excluded": 0})

    def test_real_hover_normalizer_produces_verified_final_app_observation(self):
        from plugins.hover_x1_pro.normalization import NORMALIZATION_VERSION, rules_for
        self.mapped_bundle(observation=True)
        result = normalize_bundle(self.bundle["manifest_path"], self.output, rules_for,
            version=NORMALIZATION_VERSION, config={}, run_id=self.normalization_run)
        row = json.loads(result["normalized_path"].read_bytes())
        self.assertEqual(row["normalization"]["records"], [])
        handoff, = iter_common_inputs(self.bundle["manifest_path"], result["manifest_path"], rules_for)
        record, = handoff.record.common_records
        self.assertEqual(record["table"], "app_info")
        self.assertEqual(record["values"], {"app_id": "com.zerozerorobotics.hover"})
        self.assertEqual(record["quality"]["app_id"]["status"], "preserved")
        self.assertEqual(result["manifest"]["observation_counts"], {"direct": 1, "normalized": 0, "excluded": 0})
        self.assertEqual(result["manifest"]["column_status_counts"], {})
        self.assertEqual(handoff.source["parse_run_id"], self.attempt.hex)
        with self.assertRaises(TypeError):
            handoff.source["parse_run_id"] = uuid4().hex

    def test_real_normalizer_excludes_one_mismatched_observation_and_keeps_independent_value(self):
        from plugins.hover_x1_pro.normalization import NORMALIZATION_VERSION, rules_for
        self.mapped_bundle(observation=True)
        row = json.loads(self.bundle["mapped_path"].read_bytes())
        invalid = deepcopy(row["observations"][0])
        invalid["observation_id"] = str(uuid4())
        invalid["raw_value"] = "mismatched-value"
        row["observations"].append(invalid)
        self.rewrite_file("file", (json.dumps(row, ensure_ascii=True) + "\n").encode())
        result = normalize_bundle(self.bundle["manifest_path"], self.output, rules_for,
            version=NORMALIZATION_VERSION, config={}, run_id=self.normalization_run)
        final = json.loads(result["normalized_path"].read_bytes())
        self.assertEqual(final["observations"], row["observations"])
        self.assertEqual(final["normalization"]["status"], "partial")
        self.assertEqual(final["normalization"]["records"], [])
        handoff, = iter_common_inputs(self.bundle["manifest_path"], result["manifest_path"], rules_for)
        self.assertEqual(handoff.record.common_records[0]["values"], {"app_id": "com.zerozerorobotics.hover"})
        self.assertEqual(result["manifest"]["observation_counts"], {"direct": 1, "normalized": 0, "excluded": 1})
        self.assertEqual(result["manifest"]["issue_counts"], {"NORMALIZATION_INPUT_MISMATCH": 1})

    def test_configured_later_evidence_from_failed_target_is_rejected_before_output(self):
        from plugins.hover_x1_pro.normalization import NORMALIZATION_VERSION, rules_for
        self.mapped_bundle(count=2, failed=True, observation=True)
        row = json.loads(self.bundle["mapped_path"].read_bytes().splitlines()[1])
        observation, = row["observations"]
        evidence = {"source_input_ref": self.input.hex, "source_file_ref": self.file.hex,
            "run_id": row["run_id"], "record_id": row["record_ref"]["record_id"],
            "profile_id": row["profile_id"], "profile_revision": row["profile_revision"],
            "snapshot_id": row["record_ref"]["snapshot_id"], "observation_id": observation["observation_id"], "path": None}
        config = {"overrides": [{"profile_id": row["profile_id"], "profile_revision": row["profile_revision"],
            "source_input_ref": self.input.hex, "source_file_ref": self.file.hex, "common_field": "app_id",
            "confirmed": True, "parameters": {}, "evidence_refs": [evidence]}]}
        with self.assertRaisesRegex(ValueError, "evidence.*not found|not.*evidence|failed|incomplete"):
            normalize_bundle(self.bundle["manifest_path"], self.output, rules_for,
                version=NORMALIZATION_VERSION, config=config, run_id=self.normalization_run)
        self.assertFalse(self.output.exists())

    def test_direct_bundle_and_common_handoff_do_not_call_normalizer(self):
        from cerberus_engine.normalization.runtime import Normalizer
        from plugins.hover_x1_pro.normalization import NORMALIZATION_VERSION, rules_for
        self.mapped_bundle(observation=True)
        with patch.object(Normalizer, "normalize", side_effect=AssertionError("A direct value reached normalization")), \
             patch.object(Normalizer, "_convert", side_effect=AssertionError("A direct value reached conversion")):
            result = normalize_bundle(self.bundle["manifest_path"], self.output, rules_for,
                version=NORMALIZATION_VERSION, config={}, run_id=self.normalization_run)
            handoffs = list(iter_common_inputs(self.bundle["manifest_path"], result["manifest_path"], rules_for))
        self.assertEqual(len(handoffs), 1)
        self.assertEqual(handoffs[0].record.counts, {"direct": 1, "normalized": 0, "excluded": 0})
        self.assertEqual(handoffs[0].record.row["normalization"]["records"], [])

    def test_common_handoff_rejects_tampered_bundle_before_yielding(self):
        from plugins.hover_x1_pro.normalization import NORMALIZATION_VERSION, rules_for
        self.mapped_bundle(observation=True)
        result = normalize_bundle(self.bundle["manifest_path"], self.output, rules_for,
            version=NORMALIZATION_VERSION, config={}, run_id=self.normalization_run)
        row = json.loads(result["normalized_path"].read_bytes())
        row["observations"][0]["raw_value"] = "changed"
        result["normalized_path"].write_text(json.dumps(row) + "\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            next(iter_common_inputs(self.bundle["manifest_path"], result["manifest_path"], rules_for))


if __name__ == "__main__":
    unittest.main()
