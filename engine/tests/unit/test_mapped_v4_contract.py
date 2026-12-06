"""Share mapped.v4 across plugins without weakening source-value preservation."""

from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from cerberus_engine.mapping.contracts import (component_envelope, decode_group, extensions,
    final_group_node, manifest_reader, require_common_reader)
from cerberus_engine.mapping.validation import validate_record
from cerberus_engine.mapping.value_codec import decode
from cerberus_engine.normalization.models import NormalizationRule
from cerberus_engine.normalization.routing import CommonRecordRouter
from cerberus_engine.normalization.response import compound_response, typed_parameters
from cerberus_engine.normalization.bundle import iter_common_inputs, normalize_bundle
import test_normalized_bundle as bundle_fixtures
from plugins.hover_x1_pro.normalization import rules_for


def source_field(path, value, value_type="int32", encoding="native"):
    return {"field_path": path, "value_type": value_type, "field_status": "ok", "presence": "present",
            "value_encoding": encoding, "value": value, "locator": {"line": 1}, "source_semantics": {}}


def base_row(fields, *, common_field="request_parameters", group=None):
    rid = hashlib.sha256(b"portable Atom2-style v4 source").hexdigest()
    kind, condition = "state_sample", "atom2.aircraft.srt.state_sample"
    first = fields[0]
    observation = {"observation_id": rid + ".o0", "common_field": common_field,
        "role": kind + "." + common_field, "mapping_condition_id": condition,
        "mapping_rule_id": condition + "." + common_field, "mapping_status": "mapped", "presence": "present",
        "raw_type": "object" if group is not None else first["value_type"],
        "raw_value_encoding": "component_object" if group is not None else first["value_encoding"],
        "raw_value": group if group is not None else first["value"], "source_fields": deepcopy(fields),
        "source_semantics": {}, "context_refs": []}
    return {"schema_version": "cerberus.mapped.v4", "run_id": str(uuid4()), "record_seq": 0,
        "manufacturer": "Potensic", "model": "Atom2", "platform": "aircraft",
        "profile_id": "potensic.atom2.aircraft.srt", "profile_revision": "1",
        "parser_version": "0.2.0", "mapping_version": "0.3.0",
        "record_ref": {"record_id": rid, "source_sequence": 0, "parent_record_id": None,
            "record_kind": kind, "structure": {}, "source": {"source_file": "DCIM/source.SRT",
                "source_sha256": "a" * 64, "container_path": None, "container_sha256": None,
                "member_path": None, "member_sha256": None}, "decoded": None, "decoder": None,
            "locator_space": "source", "locator": {"line": 1}, "session_id": None, "boot_id": None,
            "schema_hash": None, "snapshot_id": None, "snapshot": None},
        "parsed_snapshot": {"fields": deepcopy(fields), "captures": [], "auxiliary": [],
            "context_inputs": [], "parse_status": "ok", "errors": []},
        "observations": [observation], "analysis_observations": [], "mapping_status": "mapped",
        "issues": [], "normalization": None}


class MappedV4ContractTests(unittest.TestCase):
    def test_another_plugins_scalar_uses_opaque_logical_ids(self):
        row = base_row([source_field("gps_lat", 37.1, "float64")], common_field="raw_latitude")
        validate_record(row)
        self.assertEqual(len(row["record_ref"]["record_id"]), 64)
        self.assertTrue(row["observations"][0]["observation_id"].endswith(".o0"))
        broken = deepcopy(row)
        broken["run_id"] = "not-a-physical-run-uuid"
        with self.assertRaises(ValueError):
            validate_record(broken)

    def test_named_groups_preserve_all_members_and_original_encodings(self):
        fields = [source_field("wire.payload", "AAE=", "bytes", "binary_base64"),
                  source_field("wire.label", "AAE=", "string")]
        row = base_row(fields, group={"payload": "AAE=", "label": "AAE="})
        validate_record(row)
        observation = row["observations"][0]
        self.assertEqual(decode_group(observation), {"payload": b"\x00\x01", "label": "AAE="})
        represented, marker = typed_parameters(observation)
        nodes = {member["name"]: member["node"] for member in represented["payload"]["members"]}
        self.assertEqual(nodes["payload"]["node_kind"], "bytes")
        self.assertEqual(nodes["payload"]["value"], "AAE=")
        self.assertEqual(nodes["label"]["node_kind"], "string")
        self.assertEqual(marker["value_basis"], "parsed_snapshot")
        represented = final_group_node(observation)
        nodes = {member["name"]: member["node"] for member in represented["members"]}
        self.assertEqual(nodes["payload"]["node_kind"], "bytes")
        self.assertEqual(nodes["payload"]["value"], "AAE=")
        self.assertEqual(nodes["label"]["node_kind"], "string")
        self.assertEqual(marker["value_basis"], "parsed_snapshot")
        broken = deepcopy(row)
        broken["observations"][0]["raw_value"]["payload"] = "changed"
        with self.assertRaisesRegex(ValueError, "original source"):
            validate_record(broken)

    def test_ambiguous_mixed_types_are_rejected_instead_of_guessed(self):
        row = base_row([source_field("x", "AAE=", "bytes", "binary_base64"),
                        source_field("y", "AAE=", "string")], group={"first": "AAE=", "second": "AAE="})
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            validate_record(row)

    def test_legacy_ieee_words_keep_their_exact_payload(self):
        word = "7ff8000000000001"
        row = base_row([source_field("nonfinite", word, "float32", "ieee754_bits")], common_field="roll")
        validate_record(row)
        self.assertTrue(math.isnan(decode("ieee754_bits", word, value_type="float32")))
        grouped = base_row([source_field("nonfinite", word, "float32", "ieee754_bits"),
                            source_field("mode", 2)], group={"nonfinite": word, "mode": 2})
        validate_record(grouped)
        final = final_group_node(grouped["observations"][0])
        value = next(item["node"] for item in final["members"] if item["name"] == "nonfinite")
        self.assertEqual((value["value_type"], value["value"]), ("float32", word))
        for invalid in ("f", "F" * 16, "z" * 16):
            with self.assertRaises(ValueError):
                decode("ieee754_bits", invalid, value_type="float64")

    def test_named_groups_route_through_common_normalization_without_reparsing(self):
        row = base_row([source_field("packet.bytes", "AAE=", "bytes", "binary_base64"),
                        source_field("packet.size", "9007199254740993", "uint64", "int_decimal")],
                       group={"bytes": "AAE=", "size": "9007199254740993"})
        before = deepcopy(row)
        source = {"source_input_ref": uuid4().hex, "source_file_ref": uuid4().hex,
            "run_id": row["run_id"], "record_id": row["record_ref"]["record_id"],
            "profile_id": row["profile_id"], "profile_revision": "1", "snapshot_id": None,
            "observation_id": None, "path": None}
        rules = lambda *_: (NormalizationRule("control", "request_parameters_json", "json",
                                              context={"event_role": "request"}),)
        router = CommonRecordRouter(rules, run_id=uuid4(), version="test")
        router.register_evidence(row, source)
        router.seal_evidence()
        result = router.route(row, source_ref=source)
        self.assertEqual(row, before)
        self.assertEqual(result.row["normalization"]["status"], "completed")
        control, = result.common_records
        represented = control["values"]["request_parameters_json"]
        nodes = {item["name"]: item["node"] for item in represented["payload"]["members"]}
        self.assertEqual(nodes["bytes"]["value"], "AAE=")
        self.assertEqual(nodes["size"]["value"], "9007199254740993")

    def test_grouped_response_is_a_typed_json_object_text(self):
        row = base_row([source_field("result.code", 0), source_field("result.success", False, "bool")],
                       common_field="request_result", group={"code": 0, "success": False})
        encoded, marker = compound_response(row["observations"][0])
        self.assertEqual(json.loads(encoded)["payload"]["node_kind"], "object")
        self.assertEqual(marker["semantic_role"], "response_payload")


    def test_base_manifest_dispatch_does_not_misidentify_the_shared_schema(self):
        base = {"manifest_version": "cerberus.mapped_manifest.v1", "schema_version": "cerberus.mapped.v4"}
        self.assertEqual(manifest_reader(base), "plugin_base_v4")
        self.assertEqual(manifest_reader({**base, "contract_extensions": {"vendor.example": "v1"}}), "plugin_base_v4")
        with self.assertRaisesRegex(ValueError, "plugin reader or provide a registered-source adapter"):
            require_common_reader(base)
        self.assertEqual(manifest_reader({**base, "source_index": {}}), "legacy_common_source_index")
        declared = {**base, "contract_extensions": extensions(), "source_index": {}}
        self.assertEqual(manifest_reader(declared), "common_source_index")
        with self.assertRaisesRegex(ValueError, "missing its file metadata"):
            manifest_reader({**base, "contract_extensions": extensions()})

    def test_group_names_are_not_mistaken_for_the_recursive_extension(self):
        row = base_row([source_field("format_version", "application-v1", "string"),
                        source_field("source_field_ref", "source", "string"), source_field("root", 4)],
                       group={"format_version": "application-v1", "source_field_ref": "source", "root": 4})
        self.assertFalse(component_envelope(row["observations"][0]["raw_value"]))
        validate_record(row)

    def test_grouped_typed_values_share_component_resource_limits(self):
        observation = base_row([source_field("x", 1), source_field("y", 2)], group={"x": 1, "y": 2})["observations"][0]
        with self.assertRaisesRegex(ValueError, "complexity"):
            final_group_node(observation, limits={"max_nodes": 2})

    def bundle(self):
        fixture = bundle_fixtures.NormalizedBundleTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        return fixture, fixture.mapped_bundle(count=1, observation=True)

    def test_bundle_extensions_are_explicit_and_preserved_through_normalization(self):
        fixture, mapped = self.bundle()
        self.assertEqual(mapped["manifest"]["contract_extensions"], extensions())
        normalized = normalize_bundle(mapped["manifest_path"], fixture.output, rules_for, version="contract-test")
        self.assertEqual(normalized["manifest"]["contract_extensions"], mapped["manifest"]["contract_extensions"])
        self.assertEqual(len(list(iter_common_inputs(mapped["manifest_path"], normalized["manifest_path"], rules_for))), 1)

    def test_older_indexed_bundles_still_use_the_legacy_extension_reader(self):
        fixture, mapped = self.bundle()
        manifest = deepcopy(mapped["manifest"])
        manifest.pop("contract_extensions")
        Path(mapped["manifest_path"]).write_text(json.dumps(manifest), encoding="utf-8")
        normalized = normalize_bundle(mapped["manifest_path"], fixture.output, rules_for, version="legacy-contract-test")
        self.assertNotIn("contract_extensions", normalized["manifest"])
        self.assertEqual(len(list(iter_common_inputs(mapped["manifest_path"], normalized["manifest_path"], rules_for))), 1)

    def test_changed_extension_versions_do_not_reinterpret_a_finalized_bundle(self):
        fixture, mapped = self.bundle()
        manifest = deepcopy(mapped["manifest"])
        manifest["contract_extensions"]["source_index"] = "vendor.unsupported-index.v99"
        Path(mapped["manifest_path"]).write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Unsupported mapped contract extension"):
            normalize_bundle(mapped["manifest_path"], fixture.output, rules_for, version="contract-test")
