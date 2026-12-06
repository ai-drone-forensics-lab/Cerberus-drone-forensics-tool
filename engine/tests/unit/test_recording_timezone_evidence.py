"""Restrict cross-file media timezone facts to explicitly verified recording evidence."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import unittest
from uuid import uuid4

from cerberus_engine.mapping.models import MappingResult, MappingSource, ObservationDraft
from cerberus_engine.mapping.records import RecordMapper
from cerberus_engine.normalization.context import NormalizationContext
from cerberus_engine.normalization.models import NormalizationRule
from cerberus_engine.normalization.runtime import Normalizer
from cerberus_engine.parsing.errors import Diagnostic
from cerberus_engine.parsing.models import ParseExecution, ParsedField, ParsedRecord


class RecordingTimezoneEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.input_id = uuid4()
        mapper = RecordMapper(lambda record: MappingResult(tuple(
            ObservationDraft("media_starttime", item) for item in record.fields if item.field_path == "StartSystime")),
            run_id=uuid4(), parser_version="fixture", mapping_version="fixture")
        self.rows, self.sources = [], []
        for profile, path, value in (
                ("video_sidecar", "StartSystime", "2026-09-14 10:11:12"),
                ("app_log", "__parsed.log.body", "timezone: +08:00"),
                ("app_log", "__parsed.log.body", "camera recording HOVER_X1PRO_0087.mp4")):
            field = ParsedField(path, value, data_type="string", locator={"line": 1})
            execution = ParseExecution("hover.x1_pro.aircraft." + profile, "1", "fixture", "1", "1", "1",
                                       manufacturer="Hover", model="X1 Pro")
            native = ParsedRecord(uuid4(), uuid4(), self.input_id, uuid4(), "fixture", (field,), {"line": 1}, "1",
                                  platform="aircraft", execution=execution)
            row = mapper.map(native, MappingSource("session145/" + profile + str(len(self.rows)),
                             hashlib.sha256(value.encode()).hexdigest()))
            self.rows.append(row)
            self.sources.append({"source_input_ref": self.input_id.hex, "source_file_ref": native.file_ref.hex,
                "run_id": row["run_id"], "record_id": row["record_ref"]["record_id"], "profile_id": row["profile_id"],
                "profile_revision": "1", "snapshot_id": None, "observation_id": None, "path": None})
        self.target, self.observation = self.rows[0], self.rows[0]["observations"][0]
        refs = [{**source, "path": "/parsed_snapshot/auxiliary/0/value"} for source in self.sources[1:]]
        self.override = {"profile_id": self.target["profile_id"], "profile_revision": "1",
            "source_input_ref": self.input_id.hex, "source_file_ref": self.sources[0]["source_file_ref"],
            "source_field": "StartSystime", "common_field": "media_starttime", "confirmed": True,
            "parameters": {"timezone": "+08:00"}, "evidence_refs": refs,
            "scope": {"segment_key": "confirmed-session145-recording0087", "record_seq_first": 0, "record_seq_last": 0},
            "evidence_scope": {"kind": "recording_timezone", "recording_key": "HOVER_X1PRO_0087.mp4",
                "target_source_sha256": self.target["record_ref"]["source"]["source_sha256"],
                "evidence_sources": [{"source_file_ref": source["source_file_ref"], "profile_id": row["profile_id"],
                    "profile_revision": "1", "source_sha256": row["record_ref"]["source"]["source_sha256"]}
                    for row, source in zip(self.rows[1:], self.sources[1:])]}}

    def context(self, override=None):
        return NormalizationContext({"overrides": [self.override if override is None else override]})

    def register(self, context, *, rows=None, sources=None, status="parsed"):
        for row, source in zip(rows or self.rows[1:], sources or self.sources[1:]):
            context.register_evidence(row, source, target_status=status)

    def test_one_confirmed_timezone_uses_different_exact_files_and_independent_evidence_bounds(self):
        normalizer = Normalizer(lambda row, observation: (
            NormalizationRule("media", "media_start_utc_s", "time", parameters={"source_unit": "calendar"}),),
            run_id=uuid4(), version="fixture", config={"overrides": [self.override]})
        self.register(normalizer)
        normalizer.seal_evidence()
        # Evidence rows 1 and 2 are outside target row 0; exact references define their scope.
        output = normalizer.normalize(self.target, source_ref=self.sources[0])
        self.assertEqual(output["normalization"]["status"], "completed")
        self.assertEqual(output["normalization"]["records"][0]["values"]["media_start_utc_s"],
            datetime(2026, 9, 14, 10, 11, 12, tzinfo=timezone(timedelta(hours=8))).timestamp())
        self.assertEqual(output["observations"], self.target["observations"])
        selected = normalizer.context.select(self.target, self.observation, self.sources[0])
        self.assertEqual(selected["evidence_scope"]["recording_key"], "HOVER_X1PRO_0087.mp4")

    def test_cross_file_mode_cannot_apply_other_parameters_or_omit_its_scope(self):
        for change in ("anchor", "origin", "epoch", "other_key", "no_field", "no_bounds", "no_segment", "no_proof", "extra_proof_key", "definition_bounds"):
            with self.subTest(change=change):
                override = deepcopy(self.override)
                if change in {"anchor", "origin", "epoch"}: override["parameters"][change] = {}
                elif change == "other_key": override["common_field"] = "raw_sample_time"
                elif change == "no_field": override.pop("source_field")
                elif change == "no_bounds": override["scope"].pop("record_seq_last")
                elif change == "no_segment": override["scope"].pop("segment_key")
                elif change == "no_proof": override.pop("evidence_scope")
                elif change == "definition_bounds": override["scope"].update(definition_evidence_seq_first=1, definition_evidence_seq_last=2)
                else: override["evidence_scope"]["extra"] = True
                with self.assertRaises(ValueError): self.context(override)

    def test_source_set_input_profile_and_actual_snapshot_must_agree(self):
        for change in ("input", "same_file", "profile", "extra_source", "duplicate_source", "metadata_pointer"):
            with self.subTest(change=change):
                override = deepcopy(self.override)
                if change == "input": override["evidence_refs"][0]["source_input_ref"] = uuid4().hex
                elif change == "same_file": override["evidence_refs"][0]["source_file_ref"] = self.sources[0]["source_file_ref"]
                elif change == "profile": override["evidence_refs"][0]["profile_id"] = "hover.x1_pro.aircraft.other"
                elif change == "extra_source": override["evidence_scope"]["evidence_sources"].pop()
                elif change == "duplicate_source": override["evidence_scope"]["evidence_sources"].append(deepcopy(override["evidence_scope"]["evidence_sources"][0]))
                else: override["evidence_refs"][0]["path"] = "/profile_id"
                with self.assertRaises(ValueError): self.context(override)
        for change in ("source_sha", "actual_profile", "source_index_profile", "actual_input", "snapshot", "pointer", "unfinished"):
            with self.subTest(change=change):
                override, rows, sources = deepcopy(self.override), deepcopy(self.rows[1:]), deepcopy(self.sources[1:])
                if change == "source_sha": rows[0]["record_ref"]["source"]["source_sha256"] = "f" * 64
                elif change == "actual_profile": rows[0]["profile_id"] = "hover.x1_pro.aircraft.other"
                elif change == "source_index_profile": sources[0]["profile_id"] = "hover.x1_pro.aircraft.other"
                elif change == "actual_input": sources[0]["source_input_ref"] = uuid4().hex
                elif change == "snapshot": override["evidence_refs"][0]["snapshot_id"] = "other"
                elif change == "pointer": override["evidence_refs"][0]["path"] = "/parsed_snapshot/auxiliary/99/value"
                context = self.context(override)
                self.register(context, rows=rows, sources=sources, status="failed" if change == "unfinished" else "parsed")
                with self.assertRaises((ValueError, IndexError)): context.seal_evidence()

    def test_target_hash_bounds_field_and_known_session_restrict_application(self):
        context = self.context()
        self.register(context)
        context.seal_evidence()
        changed = deepcopy(self.target)
        changed["record_ref"]["source"]["source_sha256"] = "f" * 64
        with self.assertRaises(ValueError): context.select(changed, self.observation, self.sources[0])
        changed = {**self.target, "record_seq": 99}
        self.assertIsNone(context.select(changed, self.observation, self.sources[0]))
        wrong_field = deepcopy(self.observation)
        wrong_field["source_fields"][0]["field_path"] = "OtherTime"
        self.assertIsNone(context.select(self.target, wrong_field, self.sources[0]))
        context = self.context()
        rows = deepcopy(self.rows[1:])
        rows[0]["record_ref"]["session_id"] = "different-session"
        self.register(context, rows=rows)
        context.seal_evidence()
        changed = deepcopy(self.target)
        changed["record_ref"]["session_id"] = "target-session"
        with self.assertRaises(ValueError): context.select(changed, self.observation, self.sources[0])

    def test_registered_evidence_is_copied_and_read_errors_never_confirm_timezone(self):
        context = self.context()
        rows = deepcopy(self.rows[1:])
        self.register(context, rows=rows)
        rows[0]["record_ref"]["source"]["source_sha256"] = "f" * 64
        context.seal_evidence()
        self.assertIsNotNone(context.select(self.target, self.observation, self.sources[0]))
        context = self.context()
        rows = deepcopy(self.rows[1:])
        error_id = str(uuid4())
        source = rows[0]["parsed_snapshot"]["auxiliary"][0]
        rows[0]["parsed_snapshot"]["errors"].append({"issue_id": error_id, "severity": "error"})
        rows[0]["parsed_snapshot"]["context_inputs"].append({"name": "field_diagnostic", "field_path": source["field_path"],
            "locator": source["locator"], "value": {"issue_id": error_id}})
        self.register(context, rows=rows)
        with self.assertRaises(ValueError): context.seal_evidence()


if __name__ == "__main__":
    unittest.main()
