"""Preserve HOVER field provenance while avoiding redundant immutable copies."""

from dataclasses import replace
import unittest
from uuid import uuid4

from cerberus_engine.parsing.models import ParsedField, ReadRecord
from cerberus_engine.plugin_runtime.decoder import DecoderContext
from plugins.hover_x1_pro.parsing.aircraft import ULOG_FIELDS, _aux, _ulog_bundle


class HoverAircraftAllocationReuseTests(unittest.TestCase):
    def context(self):
        return DecoderContext(*(uuid4() for _ in range(4)), "primary", "flight.ulg",
                              "hover.x1_pro.aircraft.ffc_log", "1", "source_file")

    def record(self, dataset="sensor_gps"):
        locator = {"kind": "ulog", "dataset": dataset, "multi_id": 2, "row_index": 3}
        fields = tuple(ParsedField(name, 2**53+1 if kind == "uint64" else -0.0 if kind.startswith("float") else 0,
                                  data_type=kind, locator={**locator, "field": name})
                       for name, kind in ULOG_FIELDS[dataset].items())
        return ReadRecord((*fields, ParsedField("extra", b"raw", data_type="bytes", locator=locator)),
                          locator, 17, context={"original": {"ordered": [1, 2]}},
                          record_key="original", parent_key="parent", parent_locator={"byte_offset": 9})

    def test_auxiliary_metadata_and_nested_values_stay_immutable(self):
        value = {"items": [False, 0, -0.0]}
        locator = {"byte_offset": 5}
        result = _aux("__parsed.test", value, locator)
        value["items"].append(99)
        locator["byte_offset"] = 99
        self.assertEqual(result.occurrence, 0)
        self.assertEqual(result.value["items"], (False, 0, -0.0))
        self.assertEqual(result.locator["byte_offset"], 5)
        self.assertEqual(result.origin, "syntactic_auxiliary")
        self.assertEqual(result.context["section"], "auxiliary")
        self.assertEqual(result.context["field_group"], "auxiliary")
        with self.assertRaises(TypeError):
            result.context["changed"] = True

    def test_auxiliary_occurrence_keeps_strict_integer_validation(self):
        self.assertEqual(_aux("__parsed.test", "a", {}, occurrence=3).occurrence, 3)
        for invalid in (False, True, 0.0, -1, "0", None):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    _aux("__parsed.test", "a", {}, occurrence=invalid)

    def test_verified_ulog_keeps_field_identity_order_and_source_metadata(self):
        original = self.record()
        result = _ulog_bundle(original, self.context())
        selected = list(ULOG_FIELDS["sensor_gps"])
        self.assertEqual([field.field_path for field in result.fields], [*selected, "__parsed.record_role"])
        for new, old in zip(result.fields, original.fields):
            if old.field_path in selected:
                self.assertIs(new, old)
        self.assertEqual(result.record_kind, "ulog_sample")
        self.assertEqual(result.context, original.context)
        for name in ("locator", "source_sequence", "record_key", "parent_key", "parent_locator"):
            self.assertEqual(getattr(result, name), getattr(original, name))

    def test_unknown_schema_retains_all_raw_fields_and_diagnostic(self):
        original = self.record()
        fields = tuple(replace(field, data_type="float32") if field.field_path == "lat" else field
                       for field in original.fields)
        original = replace(original, fields=fields)
        result = _ulog_bundle(original, self.context())
        self.assertEqual(result.record_kind, "ulog_schema_unverified")
        self.assertEqual(result.fields[:-1], original.fields)
        self.assertEqual(result.context["record_role"], "raw_only")
        self.assertEqual(result.context["original"], original.context["original"])
        diagnostic = result.fields[-1].diagnostic
        self.assertEqual((diagnostic.code, diagnostic.scope, diagnostic.severity),
                         ("UNSUPPORTED_FORMAT", "field", "warning"))
        self.assertEqual(diagnostic.locator, next(f.locator for f in fields if f.field_path == "lat"))

    def test_missing_field_and_bbox_uncertainty_are_preserved(self):
        original = self.record()
        original = replace(original, fields=tuple(f for f in original.fields if f.field_path != "lat"))
        result = _ulog_bundle(original, self.context())
        self.assertEqual(result.fields[:-1], original.fields)
        self.assertEqual(result.fields[-1].diagnostic.code, "PARSE_MISSING_FIELD")
        bbox = _ulog_bundle(self.record("TrackerFusionInfo"), self.context())
        self.assertEqual(bbox.context["issues"], ("BBOX_LAYOUT_UNCONFIRMED",))

    def test_invalid_context_keeps_original_rejection(self):
        with self.assertRaises(TypeError):
            _ulog_bundle(self.record(), object())


if __name__ == "__main__":
    unittest.main()
