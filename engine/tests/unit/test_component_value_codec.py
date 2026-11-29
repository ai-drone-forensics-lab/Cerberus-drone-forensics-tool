"""Verify typed compound transport, source integrity, and value-only projection."""

from copy import deepcopy
from dataclasses import replace
import hashlib
import json
import math
import struct
import unittest
from uuid import uuid4

from cerberus_engine.mapping.models import MappingResult, MappingSource, ObservationDraft
from cerberus_engine.mapping.records import RecordMapper
from cerberus_engine.mapping.source_check import verify_parsed_snapshot
from cerberus_engine.mapping.validation import validate_record
from cerberus_engine.mapping.value_codec import (FORMAT_VERSION, OrderedObject, component_to_final,
    decode, encode, final_value_node, validate_component)
from cerberus_engine.parsing.errors import Diagnostic
from cerberus_engine.parsing.models import ParsedField, ParsedRecord, ParseExecution
from plugins.hover_x1_pro.parsing.common import component_node, node_locator, parse_proto


class ComponentValueCodecTests(unittest.TestCase):
    def ast(self, text):
        node = parse_proto(text)
        locator = {"kind": "text", "byte_offset": 100, "byte_length": len(text.encode("utf-8"))}
        root = component_node(node, lambda child: node_locator(text, child, locator))
        encoding, payload = encode(node.to_value(), value_type=node.kind,
            source_field_ref="/parsed_snapshot/fields/0", locator=locator, component=root)
        self.assertEqual(encoding, "component_object")
        return node.to_value(), payload, locator

    def map_field(self, value, *, kind="object", component=None, extra=(), limits=None):
        execution = ParseExecution("fixture.common.aircraft.compound", "1", "fixture", "1", "1", "1",
                                   manufacturer="Fixture", model="Codec")
        context = {"component": component} if component is not None else {}
        source = ParsedField("rpc.payload", value, data_type=kind,
            locator=component["locator"] if component is not None else {"row": 0}, context=context)
        native = ParsedRecord(uuid4(), uuid4(), uuid4(), uuid4(), "rpc", (source, *extra),
                              {"row": 0}, "1", platform="aircraft", execution=execution)
        mapper = RecordMapper(lambda record: MappingResult((ObservationDraft("request_result", record.fields[0]),)),
            run_id=uuid4(), parser_version="fixture", mapping_version="codec-v1", codec_limits=limits)
        row = mapper.map(native, MappingSource("fixture/compound.txt", "a" * 64))
        validate_record(row)
        verify_parsed_snapshot(row, native, codec_limits=limits)
        return row, native

    def test_actual_c_escaped_nested_18_and_168_byte_values_round_trip(self):
        first, second = b"\xff" + bytes(17), b"\xfe" + bytes(167)
        text = '{ubx:{ubx_sec_uniqid:"' + ''.join('\\%03o' % byte for byte in first)
        text += '" ubx_mon_ver:"' + ''.join('\\%03o' % byte for byte in second) + '"}}'
        original, payload, _ = self.ast(text)
        restored = decode("component_object", payload)
        ubx = restored.members[0][1]
        self.assertEqual(ubx.members, (("ubx_sec_uniqid", first), ("ubx_mon_ver", second)))
        self.assertEqual(original["ubx"]["ubx_sec_uniqid"], first)
        self.assertEqual(original["ubx"]["ubx_mon_ver"], second)
        projected = component_to_final(payload)
        self.assertEqual(projected["members"][0]["node"]["members"][1]["node"]["value_encoding"], "binary_base64")
        self.assertNotIn("source_field_ref", json.dumps(projected))
        self.assertNotIn("locator", json.dumps(projected))

    def test_duplicate_object_and_real_pair_shaped_array_remain_different(self):
        _, object_payload, _ = self.ast('{result:1 result:2}')
        _, array_payload, _ = self.ast('[["result",1],["result",2]]')
        obj, array = component_to_final(object_payload), component_to_final(array_payload)
        self.assertEqual(obj["node_kind"], "object")
        self.assertEqual([(member["name"], member["occurrence"]) for member in obj["members"]], [("result", 0), ("result", 1)])
        self.assertEqual(array["node_kind"], "array")
        self.assertEqual([item["node_kind"] for item in array["items"]], ["array", "array"])
        self.assertEqual(decode("component_object", object_payload).members, (("result", 1), ("result", 2)))

    def test_legacy_map_is_canonical_and_typed_object_pairs_are_not_inferred_arrays(self):
        value = final_value_node("native", {"z": 1, "a": False}, value_type="object")
        self.assertEqual(value["member_order"], "canonical")
        self.assertEqual([item["name"] for item in value["members"]], ["a", "z"])
        pairs = [["result", 1], ["result", 2]]
        obj = final_value_node("native", pairs, value_type="object")
        array = final_value_node("native", pairs, value_type="array")
        self.assertEqual(obj["node_kind"], "object")
        self.assertEqual(obj["members"][1]["occurrence"], 1)
        self.assertEqual(array["node_kind"], "array")
        encoding, payload = encode({"nested": b"\x00"}, value_type="object",
            source_field_ref="/parsed_snapshot/fields/0", locator={"byte_offset": 10, "byte_length": 20})
        self.assertEqual(payload["root"]["type_basis"], "parsed_snapshot")
        self.assertIsNone(payload["root"]["members"][0]["node"]["locator"])
        self.assertIsNone(payload["root"]["members"][0]["name_locator"])

    def test_large_integer_boolean_signed_zero_enum_and_null_preserve_types(self):
        _, payload, _ = self.ast('{huge:1208925819614629174706176 zero:-0.0 flag:false code:VALUE_A empty:null}')
        members = {item["name"]: item["node"] for item in payload["root"]["members"]}
        self.assertEqual(members["huge"]["value_encoding"], "int_decimal")
        self.assertEqual(members["flag"]["node_kind"], "boolean")
        self.assertIs(members["flag"]["value"], False)
        self.assertEqual(members["code"]["node_kind"], "enum")
        self.assertEqual(members["empty"]["presence"], "explicit_null")
        members["empty"]["value_type"] = "string"
        validate_component(payload)
        self.assertEqual(struct.pack(">d", members["zero"]["value"]), struct.pack(">d", -0.0))
        self.assertEqual(decode("component_object", payload).members[0], ("huge", 2**80))
        self.assertEqual(decode("int_decimal", "0", value_type="int"), 0)

    def test_typed_leaf_range_and_kind_contradictions_are_rejected(self):
        _, payload, _ = self.ast('{value:1}')
        for change in ("boolean_as_integer", "uint8_range", "integer_as_float", "wrong_encoding", "extra_metadata"):
            with self.subTest(change=change):
                bad = deepcopy(payload)
                leaf = bad["root"]["members"][0]["node"]
                if change == "boolean_as_integer":
                    leaf["value"] = True
                elif change == "uint8_range":
                    leaf.update(value_type="uint8", value=256)
                elif change == "integer_as_float":
                    leaf["value_type"] = "float32"
                elif change == "wrong_encoding":
                    leaf.update(value_encoding="int_decimal", value="-0")
                else:
                    leaf["invented"] = True
                with self.assertRaises(ValueError):
                    validate_component(bad)

    def test_original_ieee_bits_are_allowed_but_textual_nan_does_not_invent_bits(self):
        _, payload, _ = self.ast('{value:1.0}')
        leaf = payload["root"]["members"][0]["node"]
        leaf.update(value_type="float64", value_encoding="ieee754_bits",
                    value={"format": "binary64", "bits": "7ff8000000000001"})
        native = {"value": struct.unpack(">d", bytes.fromhex("7ff8000000000001"))[0]}
        _, checked = encode(native, value_type="object", source_field_ref=payload["source_field_ref"], component=payload["root"])
        self.assertTrue(math.isnan(decode("component_object", checked).members[0][1]))
        self.assertEqual(component_to_final(checked)["members"][0]["node"]["value"], leaf["value"])
        with self.assertRaises(ValueError):
            encode({"value": float("nan")}, value_type="object", source_field_ref=payload["source_field_ref"])

    def test_float32_native_round_trip_and_signed_zero_are_checked(self):
        _, payload, _ = self.ast('{value:1.0}')
        leaf = payload["root"]["members"][0]["node"]
        leaf["value_type"] = "float32"
        leaf["value"] = struct.unpack(">f", struct.pack(">f", 0.1))[0]
        validate_component(payload)
        leaf["value"] = 0.1
        with self.assertRaises(ValueError):
            validate_component(payload)

    def test_missing_and_real_error_components_are_not_promoted_to_values(self):
        original, payload, _ = self.ast('{good:0 broken:1}')
        error = Diagnostic("READ_FAILED", "The actual child was unreadable.", "fixture")
        broken = payload["root"]["members"][1]["node"]
        for key in ("presence", "value", "value_encoding"):
            broken.pop(key)
        broken.update(field_status="error", node_kind="unknown", value_type="unknown", error_refs=[str(error.error_id)])
        validate_component(payload, errors=(str(error.error_id),))
        with self.assertRaises(ValueError):
            component_to_final(payload)
        with self.assertRaises(ValueError):
            validate_component(payload, errors=(str(uuid4()),))
        original["broken"] = None
        diagnostic_field = ParsedField("broken", value_state="unreadable", diagnostic=error)
        row, _ = self.map_field(original, component=payload["root"], extra=(diagnostic_field,))
        self.assertEqual(row["parsed_snapshot"]["parse_status"], "partial")
        self.assertEqual(row["observations"][0]["raw_value_encoding"], "component_object")
        _, clean, _ = self.ast('{good:0}')
        missing = {"node_kind": "string", "value_type": "string", "type_basis": "source_ast", "field_status": "ok",
                   "locator": None, "component_path": "/missing_members/0/node", "parent_path": "", "presence": "missing"}
        clean["root"]["missing_members"] = [{"name": "optional", "occurrence": 0, "name_locator": None, "node": missing}]
        validate_component(clean)
        with self.assertRaises(ValueError):
            component_to_final(clean)
        self.assertEqual(len(component_to_final(clean, optional_missing_paths=("/missing_members/0/node",))["members"]), 1)
        with self.assertRaises(ValueError):
            component_to_final(clean, optional_missing_paths=("/missing_members/99/node",))

    def test_paths_occurrence_parent_reference_and_borrowed_locations_are_rejected(self):
        _, payload, _ = self.ast('{result:1 result:2}')
        for change in ("format", "source_ref", "path", "parent", "occurrence", "borrowed_locator", "escape"):
            with self.subTest(change=change):
                bad = deepcopy(payload)
                member = bad["root"]["members"][1]
                if change == "format": bad["format_version"] = "cerberus.component_object.v99"
                elif change == "source_ref": bad["source_field_ref"] = "/observations/0"
                elif change == "path": member["node"]["component_path"] = "/members/0/node"
                elif change == "parent": member["node"]["parent_path"] = None
                elif change == "occurrence": member["occurrence"] = 0
                elif change == "borrowed_locator": member["node"]["locator"] = deepcopy(bad["root"]["locator"])
                else: member["node"]["locator"]["byte_offset"] = 99999
                with self.assertRaises(ValueError): validate_component(bad)

    def test_snapshot_observation_and_native_source_use_one_codec_and_actual_parent(self):
        value, payload, _ = self.ast('{data:"\\377\\000" result:1 result:2}')
        row, native = self.map_field(value, component=payload["root"])
        source = row["parsed_snapshot"]["fields"][0]
        self.assertEqual(row["observations"][0]["raw_value"], source["value"])
        self.assertEqual(source["value"]["source_field_ref"], "/parsed_snapshot/fields/0")
        for change in ("bytes", "source_ref", "order"):
            with self.subTest(change=change):
                changed = deepcopy(row)
                component = changed["parsed_snapshot"]["fields"][0]["value"]
                if change == "bytes": component["root"]["members"][0]["node"]["value"] = "AAA="
                elif change == "source_ref": component["source_field_ref"] = "/parsed_snapshot/auxiliary/0"
                else:
                    component["root"]["members"][0]["node"]["type_basis"] = "parsed_snapshot"
                changed["observations"][0]["raw_value"] = component
                changed["observations"][0]["source_fields"][0]["value"] = component
                if change == "source_ref":
                    with self.assertRaises(ValueError): validate_record(changed)
                with self.assertRaises(ValueError): verify_parsed_snapshot(changed, native)

    def test_limits_apply_to_producer_validator_and_failed_attempt_metadata(self):
        value, payload, _ = self.ast('{outer:{data:"\\377"}}')
        for limits in ({"max_depth": 1}, {"max_nodes": 2}, {"max_bytes": 1}):
            with self.subTest(limits=limits):
                with self.assertRaises(ValueError): validate_component(payload, limits=limits)
                with self.assertRaises(ValueError):
                    encode(value, value_type="object", source_field_ref=payload["source_field_ref"], limits=limits)
                row, _ = self.map_field(value, component=payload["root"], limits=limits)
                self.assertEqual(row["mapping_status"], "upstream_error")
                marker, = (item for item in row["parsed_snapshot"]["context_inputs"] if item.get("name") == "value_codec_limits")
                self.assertEqual(marker["value"][next(iter(limits))], next(iter(limits.values())))


if __name__ == "__main__":
    unittest.main()
