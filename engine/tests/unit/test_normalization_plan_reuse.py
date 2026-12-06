"""Keep normalization plan reuse local to one owned source tree."""

from copy import deepcopy
from dataclasses import replace
from collections.abc import Mapping
import math
from types import MappingProxyType
import unittest
from unittest.mock import patch
from uuid import uuid4

from cerberus_engine.mapping import MappingResult, MappingSource, ObservationDraft, RecordMapper
from cerberus_engine.normalization import context, validation
from cerberus_engine.normalization.columns import COMMON_COLUMNS
from cerberus_engine.normalization.context import native
from cerberus_engine.normalization.models import NormalizationRule
from cerberus_engine.normalization.routing import CommonRecordRouter
from cerberus_engine.normalization.runtime import Normalizer
from cerberus_engine.parsing.models import ParseExecution, ParsedField, ParsedRecord


class NormalizationPlanReuseTests(unittest.TestCase):
    def setUp(self):
        self.input_id, self.file_id = uuid4(), uuid4()
        execution = ParseExecution("fixture.common.aircraft.reuse", "1", "fixture", "1",
            "fixture-parser-v1", "parsed-v1", manufacturer="Fixture", model="Fixture")
        raw = ParsedRecord(uuid4(), uuid4(), self.input_id, self.file_id, "state_sample", (),
            {"row_index": 0}, execution.parser_ruleset_version, platform="aircraft", execution=execution)
        fields = tuple(ParsedField(name, value, data_type=type(value).__name__,
            locator={"row_index": 0, "column": name})
            for name, value in {"aircraft_sn": "SN", "app_id": "app", "roll": 0.5}.items())
        mapper = RecordMapper(lambda record: MappingResult(tuple(ObservationDraft(field.field_path, field)
            for field in record.fields)), run_id=uuid4(), parser_version="fixture-parser-v1", mapping_version="fixture-mapping-v1")
        self.row = mapper.map(replace(raw, fields=fields), MappingSource("fixtures/reuse", "a" * 64))
        self.source = {"source_input_ref": self.input_id.hex, "source_file_ref": self.file_id.hex,
            "run_id": self.row["run_id"], "record_id": self.row["record_ref"]["record_id"],
            "profile_id": self.row["profile_id"], "profile_revision": "1", "snapshot_id": None,
            "observation_id": None, "path": None}
        self.run_id = uuid4()

    @staticmethod
    def provider(_, observation):
        key = observation["common_field"]
        table, column = COMMON_COLUMNS[key]
        operation = "angle" if key == "roll" else "text"
        parameters = {"source_unit": "rad", "axis_definition": "body_roll"} if key == "roll" else {}
        return (NormalizationRule(table, column, operation, parameters=parameters),)

    def router(self, provider=None):
        router = CommonRecordRouter(provider or self.provider, run_id=self.run_id, version="fixture-v1")
        router.register_evidence(self.row, self.source)
        router.seal_evidence()
        return router

    def test_router_checks_the_snapshot_once_per_owned_route(self):
        original = deepcopy(self.row)
        with patch.object(validation, "validate_record", wraps=validation.validate_record) as checked:
            routed = self.router().route(self.row, source_ref=self.source)
        self.assertEqual(checked.call_count, 1)
        self.assertEqual(routed.row["normalization"]["status"], "completed")
        self.assertEqual(self.row, original)

    def test_legacy_normalizer_reuses_only_its_owned_snapshot(self):
        normalizer = Normalizer(self.provider, run_id=self.run_id, version="fixture-v1")
        normalizer.register_evidence(self.row, self.source)
        normalizer.seal_evidence()
        with patch.object(validation, "validate_record", wraps=validation.validate_record) as checked:
            output = normalizer.normalize(self.row, source_ref=self.source)
        self.assertEqual(checked.call_count, 3)
        self.assertEqual(output["normalization"]["status"], "completed")

    def test_provider_cannot_change_the_owned_input_through_the_caller(self):
        original = deepcopy(self.row)

        def provider(record, observation):
            self.row["parsed_snapshot"]["fields"][0]["value"] = "changed"
            self.row["observations"][0]["raw_value"] = "changed"
            return self.provider(record, observation)

        output = self.router(provider).route(self.row, source_ref=self.source).row
        self.assertEqual(output["parsed_snapshot"], original["parsed_snapshot"])
        self.assertEqual(output["observations"], original["observations"])

    def test_provider_still_receives_an_immutable_input(self):
        def provider(record, observation):
            record["parsed_snapshot"]["fields"][0]["value"] = "changed"

        output = self.router(provider).route(self.row, source_ref=self.source).row
        self.assertEqual(output["normalization"]["status"], "failed")
        self.assertTrue(all(issue["code"] == "INTERNAL_UNEXPECTED" for issue in output["normalization"]["issues"]))

    def test_deepcopy_cannot_replace_the_verified_snapshot_with_invalid_data(self):
        class ChangedCopy(dict):
            def __deepcopy__(self, memo):
                result = deepcopy(dict(self), memo)
                result["parsed_snapshot"]["fields"][0]["field_status"] = "invented"
                return result

        for kind in (CommonRecordRouter, Normalizer):
            processor = kind(self.provider, run_id=self.run_id, version="fixture-v1")
            with self.subTest(kind=kind.__name__), self.assertRaises(ValueError):
                if kind is CommonRecordRouter:
                    processor.route(ChangedCopy(self.row), source_ref=self.source)
                else:
                    processor.normalize(ChangedCopy(self.row), source_ref=self.source)

    def test_custom_deepcopy_cannot_scrub_an_invalid_native_snapshot_value(self):
        class CopyFloat(float):
            def __deepcopy__(self, memo):
                return float(self)

        row = deepcopy(self.row)
        row["parsed_snapshot"]["fields"][2]["value"] = CopyFloat(0.5)
        for kind in (CommonRecordRouter, Normalizer):
            processor = kind(self.provider, run_id=self.run_id, version="fixture-v1")
            with self.subTest(kind=kind.__name__), self.assertRaisesRegex(ValueError, "Invalid native JSON value"):
                if kind is CommonRecordRouter:
                    processor.route(row, source_ref=self.source)
                else:
                    processor.normalize(row, source_ref=self.source)

    def test_custom_deepcopy_cannot_scrub_an_unknown_observation_object(self):
        class Scrubbed:
            def __deepcopy__(self, memo):
                return "scrubbed"

        row = deepcopy(self.row)
        row["observations"][0]["extra"] = Scrubbed()
        for kind in (CommonRecordRouter, Normalizer):
            processor = kind(self.provider, run_id=self.run_id, version="fixture-v1")
            with self.subTest(kind=kind.__name__), self.assertRaisesRegex(TypeError, "Unsupported raw value type"):
                if kind is CommonRecordRouter:
                    processor.route(row, source_ref=self.source)
                else:
                    processor.normalize(row, source_ref=self.source)

    def test_later_mutated_observation_is_not_reused(self):
        router = self.router()
        self.assertEqual(router.route(self.row, source_ref=self.source).row["normalization"]["status"], "completed")
        self.row["observations"][0]["raw_value"] = "forged"
        changed = router.route(self.row, source_ref=self.source).row
        self.assertEqual(changed["normalization"]["status"], "partial")
        self.assertEqual(changed["normalization"]["issues"][0]["code"], "NORMALIZATION_INPUT_MISMATCH")

    def test_unknown_observation_values_are_still_checked(self):
        for value in (float("nan"), float("inf"), object(), {"nested": object()}):
            with self.subTest(value=type(value).__name__):
                row = deepcopy(self.row)
                row["observations"][0]["unregistered_metadata"] = value
                with self.assertRaises((ValueError, TypeError)):
                    self.router().route(row, source_ref=self.source)

    def test_unknown_json_metadata_is_preserved_without_aliasing(self):
        self.row["observations"][0]["extra"] = {"mutable": [1, -0.0, {"flag": True}]}
        routed = self.router().route(self.row, source_ref=self.source)
        self.row["observations"][0]["extra"]["mutable"][2]["flag"] = False
        self.assertIs(routed.row["observations"][0]["extra"]["mutable"][2]["flag"], True)

    def test_external_validation_rechecks_later_source_mutation(self):
        normalizer = Normalizer(self.provider, run_id=self.run_id, version="fixture-v1")
        normalizer.register_evidence(self.row, self.source)
        normalizer.seal_evidence()
        output = normalizer.normalize(self.row, source_ref=self.source)
        validation.validate_normalized_record(output)
        output["parsed_snapshot"]["fields"][0]["value"] = "forged"
        with self.assertRaises(ValueError):
            validation.validate_normalized_record(output)

    def test_normalized_subset_cannot_change_quality_after_complete_projection(self):
        routed = self.router().route(self.row, source_ref=self.source)
        output = routed.row
        output["normalization"]["records"][0]["quality"]["roll_deg"]["unit"] = "invented"
        with self.assertRaises(ValueError):
            validation._validate_routed_record(output, expected_row=output,
                common_records=routed.common_records, common_bases=routed.common_bases)

    def test_native_keeps_mapping_subclass_precedence_and_scalar_identity(self):
        class MappingList(list, Mapping):
            def keys(self):
                return ("key",)

            def __iter__(self):
                return iter(self.keys())

            def __getitem__(self, key):
                return "value" if key == "key" else super().__getitem__(key)

            def items(self):
                return ((key, self[key]) for key in self.keys())

        self.assertEqual(native(MappingList([99])), {"key": "value"})
        self.assertEqual(native(MappingProxyType({"x": (1, {"y": [True, None]})})),
                         {"x": [1, {"y": [True, None]}]})
        for value in (None, True, 42, 1.25, "text", b"bytes", object()):
            self.assertIs(native(value), value)
        self.assertEqual(math.copysign(1, native(-0.0)), -1)

    def test_native_does_not_treat_a_custom_metaclass_as_a_builtin_scalar(self):
        class ScalarLike(type):
            def __hash__(cls):
                return hash(int)

            def __eq__(cls, other):
                return other is int

        class CustomMapping(dict, metaclass=ScalarLike):
            pass

        class MappingCheck(type):
            def __instancecheck__(cls, value):
                return isinstance(value, dict)

        class MappingFacade(metaclass=MappingCheck):
            pass

        value = CustomMapping({"nested": (1, 2)})
        # Keep the scalar impersonation test independent of ABC weak-set caches,
        # whose class keys also invoke this adversarial equality operation.
        with patch.object(context, "Mapping", MappingFacade):
            result = native(value)
        self.assertIs(type(result), dict)
        self.assertEqual(result, {"nested": [1, 2]})


if __name__ == "__main__":
    unittest.main()
