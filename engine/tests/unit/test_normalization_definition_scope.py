"""Keep static source definitions independent from target and dynamic clock bounds."""

from copy import deepcopy
from uuid import uuid4
import unittest

from cerberus_engine.mapping.models import MappingResult, MappingSource, ObservationDraft
from cerberus_engine.mapping.records import RecordMapper
from cerberus_engine.normalization.context import NormalizationContext
from cerberus_engine.parsing.models import ParseExecution, ParsedField, ParsedRecord


class NormalizationDefinitionScopeTests(unittest.TestCase):
    def setUp(self):
        input_id, file_id = uuid4(), uuid4()
        execution = ParseExecution("hover.x1_pro.ios.analytics", "1", "fixture", "1", "1", "1",
                                   manufacturer="Hover", model="X1 Pro")
        mapper = RecordMapper(lambda record: MappingResult((ObservationDraft(
            "app_version" if record.fields[0].field_path == "properties.app_version" else "raw_latitude", record.fields[0]),)),
            run_id=uuid4(), parser_version="fixture", mapping_version="fixture")
        self.rows, self.sources = [], []
        for sequence, path, value, data_type in ((288, "properties.app_version", "2.1.0", "string"),
                                               (300, "params.extra.latitude", 37.5, "float")):
            record = ParsedRecord(uuid4(), uuid4(), input_id, file_id, "analytics_row",
                (ParsedField(path, value, data_type=data_type, locator={"row": sequence}),), {"row": sequence}, "1",
                source_sequence=sequence, platform="ios", execution=execution)
            row = mapper.map(record, MappingSource("Library/analytics.sqlite", "a" * 64))
            row["record_seq"] = sequence
            source = {"source_input_ref": input_id.hex, "source_file_ref": file_id.hex,
                "run_id": row["run_id"], "record_id": row["record_ref"]["record_id"],
                "profile_id": row["profile_id"], "profile_revision": "1", "snapshot_id": None,
                "observation_id": None, "path": None}
            self.rows.append(row)
            self.sources.append(source)
        self.evidence, self.target = self.rows
        self.observation = self.target["observations"][0]
        self.override = {"source_input_ref": input_id.hex, "source_file_ref": file_id.hex,
            "profile_id": execution.profile_id, "profile_revision": "1", "source_sha256": "a" * 64,
            "common_field": "raw_latitude", "source_field": "params.extra.latitude", "confirmed": True,
            "parameters": {"source_unit": "deg", "crs": "EPSG:4326"},
            "scope": {"record_seq_first": 300, "record_seq_last": 300, "segment_key": "version-confirmed-static-definition",
                      "definition_evidence_seq_first": 288, "definition_evidence_seq_last": 288},
            "evidence_refs": [{**self.sources[0], "path": "/parsed_snapshot/fields/0/value"}]}

    def context(self, override=None, evidence=None):
        context = NormalizationContext({"overrides": [self.override if override is None else override]})
        context.register_evidence(evidence or self.evidence, self.sources[0])
        context.seal_evidence()
        return context

    def test_same_file_version_record_can_confirm_only_the_separate_target_range(self):
        context = self.context()
        selected = context.select(self.target, self.observation, self.sources[1])
        self.assertEqual(selected["parameters"], {"source_unit": "deg", "crs": "EPSG:4326"})
        outside = {**self.target, "record_seq": 301}
        self.assertIsNone(context.select(outside, self.observation, self.sources[1]))
        self.assertEqual(self.target["parsed_snapshot"]["fields"][0]["value"], 37.5)

    def test_target_hash_is_required_to_match_when_explicitly_configured(self):
        context = self.context()
        changed = deepcopy(self.target)
        changed["record_ref"]["source"]["source_sha256"] = "b" * 64
        with self.assertRaises(ValueError):
            context.select(changed, self.observation, self.sources[1])
        for invalid in (None, "", "a" * 63, "z" * 64):
            with self.subTest(invalid=invalid):
                override = {**self.override, "source_sha256": invalid}
                with self.assertRaises(ValueError):
                    NormalizationContext({"overrides": [override]})

    def test_definition_evidence_bounds_are_complete_ordered_and_actually_applied(self):
        for change in ("missing_first", "missing_last", "negative", "bool", "reversed"):
            with self.subTest(change=change):
                override = deepcopy(self.override)
                scope = override["scope"]
                if change == "missing_first": scope.pop("definition_evidence_seq_first")
                elif change == "missing_last": scope.pop("definition_evidence_seq_last")
                elif change == "negative": scope["definition_evidence_seq_first"] = -1
                elif change == "bool": scope["definition_evidence_seq_first"] = True
                else: scope["definition_evidence_seq_first"] = 289
                with self.assertRaises(ValueError):
                    NormalizationContext({"overrides": [override]})
        evidence = {**self.evidence, "record_seq": 287}
        context = self.context(evidence=evidence)
        with self.assertRaises(ValueError):
            context.select(self.target, self.observation, self.sources[1])

    def test_dynamic_origins_and_clock_anchors_keep_the_existing_segment_protection(self):
        for parameter, value in (("anchor", {"counter": 0, "utc_s": 1, "rate": 1}),
                                 ("takeoff_height", 0), ("origin", {"x": 0, "y": 0, "z": 0})):
            with self.subTest(parameter=parameter):
                override = deepcopy(self.override)
                override["parameters"][parameter] = value
                with self.assertRaises(ValueError):
                    NormalizationContext({"overrides": [override]})
        override = deepcopy(self.override)
        override["scope"].pop("definition_evidence_seq_first")
        override["scope"].pop("definition_evidence_seq_last")
        context = self.context(override)
        with self.assertRaises(ValueError):
            context.select(self.target, self.observation, self.sources[1])

    def test_static_definition_still_cannot_borrow_another_file_or_profile(self):
        for key, value in (("source_file_ref", uuid4().hex), ("profile_id", "hover.x1_pro.ios.other")):
            with self.subTest(key=key):
                override = deepcopy(self.override)
                override["evidence_refs"][0][key] = value
                with self.assertRaises(ValueError):
                    NormalizationContext({"overrides": [override]})
        declared = deepcopy(self.observation)
        declared["source_semantics"] = {"source_unit": "deg", "crs": "EPSG:4326", "confirmed": True}
        self.assertIsNone(NormalizationContext().select(self.target, declared, self.sources[1]))


if __name__ == "__main__":
    unittest.main()
