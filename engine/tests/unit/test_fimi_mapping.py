"""FIMI mapping contract tests with in-memory parser records."""

from base64 import b64encode
from dataclasses import replace
import json
import struct
import unittest
from uuid import UUID, uuid4

from cerberus_engine.parsing.errors import Diagnostic
from cerberus_engine.parsing.models import ParsedField, ParsedRecord, ParseExecution
from plugins.fimi_x8_se.mapping import map_record


def field(name, value, kind, **context):
    return ParsedField(name, value, data_type=kind, context=context,
                       locator={"byte_offset": 40, "byte_length": 4})


def parsed(profile, row, fields, *, context=None, provenance=None, kind=None):
    platform = profile.partition(".")[0]
    if kind is None:
        if row == "playback / 0B:02 / RC":
            kind = "control_sample"
        elif row.startswith(("setting /", "playback / 0E:05")):
            kind = "raw_record"
        else:
            kind = "state_sample"
    return ParsedRecord(
        uuid4(), uuid4(), uuid4(), uuid4(), kind, tuple(fields),
        {"byte_offset": 32, "byte_length": 431}, "fimi-parsing-test",
        source_sequence=2, platform=platform,
        context={"structure": {"record_structure": row}, **(context or {})},
        provenance=provenance or {"registered_file": {"path": "evidence/example", "sha256": "a" * 64}},
        execution=ParseExecution(
            f"fimi.x8_se_2022_v2.{profile}", "1", "fimi.x8_se_2022_v2",
            "0.1.0", "fimi-parsing-test", "cerberus-parsed-record-draft-v1", "FIMI",
        ),
    )


def map_test(record, run_id="mapping-run"):
    return map_record(record, run_id=run_id, record_seq=0)


class FimiMappingTests(unittest.TestCase):
    def test_box_preserves_groups_sources_bits_and_zeros(self):
        record = parsed("aircraft.blackbox", "BOX / 0x0A / 431B", (
            field("ts", 0, "uint32 LE", raw_bytes=b"\x00" * 4),
            field("lat", 4.25, "float64 LE"),
            field("tgt_x", 1.25, "float32"),
            field("tgt_y", -2.25, "float32"),
            field("ctrl_type", 0, "uint8"),
            field("auto_takeoff_cap", -1, "int8"),
            *(field(f"motor{number}_rpm", number, "uint16") for number in range(1, 5)),
            *(field(f"FCS-{letter}", number, "uint32") for number, letter in enumerate("ABCD")),
        ))
        output = map_test(record)
        self.assertEqual(output["schema_version"], "cerberus.mapped.v4")
        self.assertIsNone(output["normalization"])
        self.assertEqual(output["mapping_status"], "mapped")
        observations = {item["common_field"]: item for item in output["observations"]}
        self.assertEqual(observations["raw_boot_elapsed"]["raw_value"], 0)
        self.assertEqual(observations["raw_position_status"]["raw_value"], 0)
        self.assertEqual(observations["target_bbox"]["raw_value"], [1.25, -2.25])
        self.assertEqual(observations["motor_rpm"]["raw_value"], [1, 2, 3, 4])
        self.assertEqual(observations["warning_event"]["raw_value"], [0, 1, 2, 3])
        self.assertNotIn("flight_action", observations)
        self.assertEqual(output["issues"][0]["field_path"], "auto_takeoff_cap")
        original = output["parsed_snapshot"]["fields"][0]
        self.assertEqual(original, observations["raw_boot_elapsed"]["source_fields"][0])
        self.assertIsNot(original, observations["raw_boot_elapsed"]["source_fields"][0])
        self.assertEqual(original["source_semantics"]["raw_bytes_base64"], "AAAAAA==")
        self.assertEqual(original["locator"]["offset"], 40)
        self.assertEqual(output["record_ref"]["locator"]["source_input_ref"], str(record.input_source_id))
        self.assertEqual(output["record_ref"]["source"]["source_file"], "evidence/example")
        self.assertEqual(output["record_ref"]["record_id"], map_test(record, "new-run")["record_ref"]["record_id"])
        json.dumps(output, allow_nan=False)

    def test_composite_never_joins_fields_from_different_array_elements(self):
        record = parsed("aircraft.blackbox", "BOX / 0x0A / 431B", (
            field("lat", 0.0, "float64"),
            field("tgt_x", 1.25, "float32", parent_ref="/targets", array_index=0),
            field("tgt_y", 2.0, "float32", parent_ref="/targets", array_index=1),
        ))
        output = map_test(record)
        self.assertEqual(output["mapping_status"], "partial")
        self.assertEqual([item["common_field"] for item in output["observations"]], ["raw_latitude"])
        self.assertEqual([item["code"] for item in output["issues"]], ["COMPONENT_MISSING"] * 2)
        self.assertEqual([(item["parent_ref"], item["array_index"]) for item in output["issues"]],
                         [("/targets", 0), ("/targets", 1)])

    def test_box_home_position_has_its_own_roles_and_the_same_source_record(self):
        record = parsed("aircraft.blackbox", "BOX / 0x0A / 431B", (
            field("ts", 1500, "uint32 LE"),
            field("lat", 37.25, "float64 LE"), field("lon", 126.5, "float64 LE"),
            field("home_lat", 37.5, "float64 LE"), field("home_lon", 126.75, "float64 LE"),
        ))
        output = map_test(record)
        snapshot = {item["field_path"]: item for item in output["parsed_snapshot"]["fields"]}
        observed = {item["role"]: item for item in output["observations"]}
        for prefix, home in (("state_sample", ""), ("home_point", "home_")):
            for field_name, common in (("lat", "raw_latitude"), ("lon", "raw_longitude")):
                source = snapshot[home + field_name]
                self.assertEqual(observed[f"{prefix}.{common}"]["source_fields"], [source])
        self.assertNotIn("home_point.raw_boot_elapsed", observed)
        self.assertEqual(observed["state_sample.raw_boot_elapsed"]["source_fields"], [snapshot["ts"]])

    def test_layout_label_cannot_select_a_rule_for_another_record_kind(self):
        record = parsed("ios.playback", "playback / 0C:01 / FcHeart", (
            field("startupTime", 25, "uint16"),
        ), kind="raw_record")
        output = map_test(record)
        self.assertFalse(output["observations"])
        self.assertEqual(output["mapping_status"], "unmapped")
        self.assertEqual(output["issues"][0]["code"], "RECORD_KIND_MISMATCH")

    def test_layout_labels_do_not_override_conflicting_parser_evidence(self):
        candidates = (
            ("aircraft.blackbox", "BOX / 0x0A / 431B", "state_sample", {"frame_length": 533},
             (field("ts", 100, "uint32"),)),
            ("ios.playback", "playback / 0C:01 / FcHeart", "state_sample", {},
             (field("group", 0x0C, "uint8"), field("message", 2, "uint8"), field("startupTime", 100, "uint16"))),
            ("android.additional_log_encrypted", "fc / 0A:30 / 77B", "raw_record",
             {"body_locator": {"relative_byte_length": 64}}, (field("fc_flight_time", 100, "uint16"),)),
        )
        for profile, row, kind, facts, fields in candidates:
            with self.subTest(profile=profile):
                record = parsed(profile, row, fields, kind=kind, context={
                    "structure": {"record_structure": row, **facts},
                })
                output = map_test(record)
                self.assertFalse(output["observations"])
                self.assertEqual(output["issues"][0]["code"], "RECORD_LAYOUT_MISMATCH")
                self.assertEqual(len(output["parsed_snapshot"]["fields"]), len(fields))

    def test_ios_and_android_rc_require_axis_evidence_and_keep_own_signedness(self):
        row = "playback / 0B:02 / RC"
        for platform, channel_type, raw_channel in (("android", "int16", -7), ("ios", "uint16", 65527)):
            with self.subTest(platform=platform):
                record = parsed(f"{platform}.playback", row, (
                    field("경과시간", -20, "int32 LE"), field("rc0", raw_channel, channel_type),
                ))
                blocked = map_test(record)
                self.assertEqual([item["common_field"] for item in blocked["observations"]], ["raw_log_elapsed"])
                self.assertEqual(blocked["issues"][0]["code"], "RC_MODE_UNCONFIRMED")
                source = {
                    "file_entry_id": str(record.file_ref), "path": "playback", "offset": 20,
                    "length": 1, "field": "mode",
                }
                context = {"structure": {
                    "record_structure": row,
                    "rc_axis_profile": f"{platform}-mode1",
                    "rc_mode_sources": [source],
                }, "context_inputs": [{
                    "context_id": "test-mode-profile", "kind": "rc_axis_profile",
                    "scope": {"file_entry_id": str(record.file_ref)}, "parameters": {"profile": f"{platform}-mode1"},
                    "evidence_refs": [source],
                }]}
                output = map_test(replace(record, context=context))
                self.assertEqual(output["observations"][1]["raw_value"], raw_channel)
                self.assertEqual(output["observations"][1]["raw_type"], channel_type)
                self.assertEqual(output["observations"][1]["context_refs"], ["test-mode-profile"])
                self.assertEqual(output["observations"][0]["context_refs"], [])
                self.assertEqual(output["parsed_snapshot"]["context_inputs"][0]["evidence_refs"], [source])
                context["structure"]["rc_mode_sources"][0]["length"] = 0
                output = map_test(replace(record, context=context))
                self.assertEqual(output["issues"][0]["code"], "RC_MODE_UNCONFIRMED")
                context["structure"]["rc_mode_sources"][0]["length"] = 1
                context["structure"]["rc_mode_sources"][0]["file_entry_id"] = str(uuid4())
                output = map_test(replace(record, context=context))
                self.assertEqual(output["issues"][0]["code"], "RC_MODE_UNCONFIRMED")

    def test_ios_heartbeat_same_raw_clock_retains_two_distinct_roles(self):
        output = map_test(parsed("ios.playback", "playback / 0C:01 / FcHeart", (
            field("경과시간", 120, "int32"), field("startupTime", 65000, "uint16"),
            field("flightTime", 123, "int16"), field("autoCapability", 1, "uint8"),
        )))
        observations = {item["common_field"]: item for item in output["observations"]}
        self.assertEqual(observations["raw_boot_elapsed"]["raw_value"], 65000)
        self.assertEqual(observations["raw_sample_time"]["source_fields"],
                         observations["raw_boot_elapsed"]["source_fields"])
        self.assertNotEqual(observations["raw_sample_time"]["role"], observations["raw_boot_elapsed"]["role"])
        self.assertNotIn("raw_flight_elapsed", observations)
        self.assertNotIn("flight_action", observations)
        self.assertIn("SOURCE_TYPE_MISMATCH", {item["code"] for item in output["issues"]})

    def test_exif_coordinate_components_keep_raw_dms_ref_and_media_values(self):
        values = [{"numerator": value, "denominator": 1} for value in (30, 20, 10)]
        output = map_test(parsed("aircraft.sd_media", "촬영물 / 파일", (
            field("형식", "JPEG", "string"),
            field("확장자", ".THM", "string"),
            field("GPS.GPSLatitude", values, "uint32 rational[3]"),
            field("GPS.GPSLatitudeRef", "S", "string"),
            field("GPS.GPSLongitude", values, "uint32 rational[3]"),
        ), kind="media_file"))
        observations = {item["common_field"]: item for item in output["observations"]}
        self.assertEqual(observations["media_type"]["raw_value"], ".THM")
        self.assertEqual(observations["raw_latitude"]["raw_value"], [values, "S"])
        self.assertEqual(observations["raw_latitude"]["role"], "capture_location.raw_latitude")
        self.assertNotIn("raw_longitude", observations)
        self.assertEqual(output["mapping_status"], "partial")
        self.assertEqual(output["issues"][0]["field_path"], "GPS.GPSLongitudeRef")

    def test_unsupported_lossless_auxiliary_and_nonfinite_fields_are_preserved(self):
        bits = bytes.fromhex("0120c07f")
        value = struct.unpack("<f", bits)[0]
        output = map_test(parsed("aircraft.blackbox", "BOX / 0x0A / 533B", (
            field("payload", b"\x00\xff", "bytes", snapshot_section="auxiliary"),
            field("float", value, "float32", raw_bytes=bits, byte_order="little"),
            field("large", 2**64 - 1, "uint64"),
            field("unreadable", float("nan"), "float32"),
        ), context={"parse_status": "unsupported", "structure": {"record_structure": "BOX / 0x0A / 533B"}}))
        self.assertEqual(output["mapping_status"], "upstream_error")
        snapshot = output["parsed_snapshot"]
        self.assertEqual(snapshot["auxiliary"][0]["value"], "AP8=")
        self.assertEqual(snapshot["fields"][0]["value_encoding"], "ieee754_bits")
        self.assertEqual(snapshot["fields"][0]["value"]["hex"], bits.hex())
        self.assertEqual(snapshot["fields"][1]["value"], str(2**64 - 1))
        self.assertEqual(snapshot["fields"][1]["value_encoding"], "int_decimal")
        self.assertEqual(snapshot["fields"][2]["field_status"], "error")
        self.assertEqual(snapshot["fields"][2]["error_refs"], [snapshot["errors"][0]["issue_id"]])
        self.assertFalse(output["observations"])
        self.assertEqual(output["issues"][0]["cause_issue_ids"], snapshot["fields"][2]["error_refs"])
        json.dumps(output, allow_nan=False)

    def test_missing_unreadable_and_original_null_are_different(self):
        fields = (
            ParsedField("ts", None, data_type="uint32", value_state="null"),
            ParsedField("lat", data_type="float64", value_state="absent"),
            ParsedField("lon", data_type="float64", value_state="unreadable",
                        diagnostic=Diagnostic("short", "Read ended early.", "fimi", scope="field")),
        )
        output = map_test(parsed("aircraft.blackbox", "BOX / 0x0A / 431B", fields))
        snapshot = output["parsed_snapshot"]
        self.assertEqual(snapshot["fields"][0]["value_encoding"], "native")
        self.assertIsNone(snapshot["fields"][0]["value"])
        self.assertNotIn("value", snapshot["fields"][1])
        self.assertNotIn("value", snapshot["fields"][2])
        self.assertEqual(snapshot["fields"][0]["presence"], "explicit_null")
        self.assertFalse(output["observations"])
        self.assertEqual(output["issues"][0]["code"], "SOURCE_NULL_UNMAPPED")
        unreadable, = (issue for issue in output["issues"] if issue["code"] == "SOURCE_FIELD_UNREADABLE")
        self.assertEqual(unreadable["cause_issue_ids"], [snapshot["errors"][0]["issue_id"]])

    def test_nonfinite_selected_field_preserves_bits_without_a_physical_observation(self):
        bits = bytes.fromhex("000000000000f07f")
        record = parsed("aircraft.blackbox", "BOX / 0x0A / 431B", (
            field("lat", float("inf"), "float64 LE", raw_bytes=bits),
            field("lon", 12.5, "float64 LE"),
        ))
        output = map_test(record)
        nonfinite, finite = output["parsed_snapshot"]["fields"]
        self.assertEqual(nonfinite["value_encoding"], "ieee754_bits")
        self.assertEqual(nonfinite["value"], {"hex": bits.hex(), "byte_order": "little"})
        self.assertEqual(output["issues"][0]["code"], "SOURCE_NONFINITE")
        self.assertEqual(output["mapping_status"], "partial")
        self.assertEqual([item["source_fields"] for item in output["observations"]], [[finite]])
        json.dumps(output, allow_nan=False)

    def test_decoded_offset_stays_with_decoded_file(self):
        record = parsed("ios.playback", "playback / 0E:05 / Relay", (
            field("경과시간", -2, "int32"),
            field("relay_body", b"\x00\x11", "bytes"),
        ), provenance={
            "registered_file": {"path": "decoded.playback", "sha256": "a" * 64},
            "source": {"source_file": "original.playback", "source_sha256": "b" * 64},
            "decoder": {"name": "verified_external", "version": "1.0"},
        })
        output = map_test(replace(record, locator_space="decoded_output"))
        ref = output["record_ref"]
        self.assertEqual(ref["locator_space"], "decoded")
        self.assertEqual(ref["source"]["source_file"], "original.playback")
        self.assertEqual(ref["decoded"]["output_file"], "decoded.playback")
        self.assertEqual(ref["decoded"]["locator"]["offset"], 32)
        self.assertEqual(ref["structure"]["source_sequence_space"], "decoded")
        self.assertIsNone(ref["source_sequence"])
        self.assertEqual(ref["structure"]["decoded_source_sequence"], record.source_sequence)
        self.assertEqual(output["mapping_status"], "partial")
        self.assertEqual(output["issues"][-1]["code"], "SOURCE_SEQUENCE_UNCONFIRMED")
        self.assertEqual(output["parsed_snapshot"]["fields"][1]["value_encoding"], "binary_base64")



    def test_duplicate_setting_key_does_not_become_observations(self):
        output = map_test(parsed("android.setting", "setting / JSON 객체", (
            field("startupTime", "1", "string", duplicate_key=True),
            field("startupTime", "2", "string", duplicate_key=True),
            field("raw_json", b'{"startupTime":"1","startupTime":"2"}', "bytes",
                  snapshot_section="auxiliary"),
        )))
        self.assertEqual(output["mapping_status"], "unmapped")
        self.assertFalse(output["observations"])
        self.assertEqual([error["code"] for error in output["parsed_snapshot"]["errors"]], ["duplicate_key"] * 2)
        self.assertEqual([item["field_status"] for item in output["parsed_snapshot"]["fields"]], ["error"] * 2)
        self.assertEqual(output["parsed_snapshot"]["auxiliary"][0]["value_encoding"], "binary_base64")

    def test_duplicate_with_explicit_diagnostic_preserves_original_bytes_and_locator(self):
        raw_json = b'{"startupTime":"1","startupTime":"2"}'
        locator = {"offset": 0, "length": len(raw_json)}
        output = map_test(parsed("android.setting", "setting / JSON 객체", (
            ParsedField("startupTime", "1", diagnostic=Diagnostic("duplicate_key", "Repeated key.", "fimi")),
            ParsedField("raw_json", raw_json, data_type="bytes", locator=locator,
                        context={"snapshot_section": "auxiliary"}),
        )))
        snapshot = output["parsed_snapshot"]
        self.assertFalse(output["observations"])
        self.assertEqual(snapshot["fields"][0]["error_refs"], [snapshot["errors"][0]["issue_id"]])
        auxiliary = snapshot["auxiliary"][0]
        self.assertEqual(auxiliary["value_encoding"], "binary_base64")
        self.assertEqual(auxiliary["value"], b64encode(raw_json).decode("ascii"))
        self.assertEqual(auxiliary["locator"], locator)

    def test_original_record_location_requires_one_exact_verified_match(self):
        original_ref = str(uuid4())
        original_input_ref = str(uuid4())
        original_location = {
            "file_entry_id": original_ref, "path": "original.playback", "offset": 50, "length": 440,
            "source_sequence": 4,
        }
        provenance = {
            "registered_file": {"path": "decoded.playback", "sha256": "a" * 64},
            "source": {"source_file": "original.playback", "source_sha256": "b" * 64,
                       "file_entry_id": original_ref, "input_source_id": original_input_ref},
            "record_locations": ({"offset": 32, "length": 431, "original": original_location},),
        }
        record = replace(
            parsed("android.playback", "playback / 0E:05 / Relay", (
                field("경과시간", -2, "int32"),
            ), provenance=provenance),
            locator_space="decoded_output",
        )
        output = map_test(record)
        reference = output["record_ref"]
        self.assertEqual(reference["locator_space"], "source")
        self.assertEqual(output["parsed_snapshot"]["fields"][0]["locator"]["locator_space"], "decoded")
        self.assertEqual(output["observations"][0]["source_fields"][0]["locator"]["offset"], 40)
        self.assertEqual(reference["source_sequence"], 4)
        self.assertEqual(reference["structure"]["decoded_source_sequence"], 2)
        self.assertEqual(reference["locator"]["offset"], 50)
        self.assertEqual(reference["locator"]["source_input_ref"], original_input_ref)
        self.assertEqual(reference["decoded"]["locator"]["offset"], 32)
        original = replace(
            record, file_ref=UUID(original_ref), input_source_id=UUID(original_input_ref),
            locator={"byte_offset": 50, "byte_length": 440, "payload_offset": 58},
            source_sequence=4, locator_space="source_file",
            provenance={"registered_file": {"path": "original.playback", "sha256": "b" * 64}},
        )
        self.assertEqual(map_test(original)["record_ref"]["record_id"], reference["record_id"])
        another_acquisition = replace(original, input_source_id=uuid4(), file_ref=uuid4())
        self.assertNotEqual(map_test(another_acquisition)["record_ref"]["record_id"], reference["record_id"])
        provenance["record_locations"] *= 2
        reference = map_test(replace(record, provenance=provenance))["record_ref"]
        self.assertEqual(reference["locator_space"], "decoded")
        context = {**record.context, "original_locator": {**original_location, "path": "different.playback"}}
        reference = map_test(replace(record, context=context, provenance=provenance))["record_ref"]
        self.assertEqual(reference["locator_space"], "decoded")



    def test_bare_setting_profiles_reuse_rules_without_merging_profile_ids(self):
        for platform in ("android", "ios"):
            with self.subTest(platform=platform):
                record = parsed(f"{platform}.setting_json", "setting / JSON 객체", (
                    field("startupTime", "123", "string"),
                ))
                mapped = map_test(record)
                self.assertTrue(mapped["profile_id"].endswith(f"{platform}.setting_json"))
                observation, = mapped["observations"]
                self.assertEqual(observation["common_field"], "raw_boot_elapsed")
                self.assertEqual(observation["source_fields"], mapped["parsed_snapshot"]["fields"])
                self.assertEqual(observation["raw_value"], "123")


    def test_inner_only_playback_keeps_platform_fields_without_an_app_clock(self):
        row = "playback / 0C:01 / FcHeart"
        for platform, clock, kind in (("android", "startUpTime", "int16"), ("ios", "startupTime", "uint16")):
            with self.subTest(platform=platform):
                record = parsed(f"{platform}.playback_mapped", row, (
                    field(clock, 20, kind),
                    ParsedField("경과시간", data_type="int32 LE", value_state="absent"),
                ))
                output = map_test(record)
                snapshot = output["parsed_snapshot"]["fields"]
                self.assertEqual(snapshot[1]["presence"], "missing")
                self.assertNotIn("value", snapshot[1])
                self.assertEqual({item["common_field"] for item in output["observations"]},
                                 {"raw_boot_elapsed", "raw_sample_time"})


    def test_setting_null_is_preserved_but_fails_the_string_selection_rule(self):
        field = ParsedField("startupTime", None, data_type="null", value_state="null",
                            context={"type_mismatch": True})
        output = map_test(parsed("android.setting_json", "setting / JSON 객체", (field,)))
        original, = output["parsed_snapshot"]["fields"]
        self.assertEqual(original["presence"], "explicit_null")
        self.assertEqual(original["value_encoding"], "native")
        self.assertIsNone(original["value"])
        self.assertFalse(output["observations"])
        self.assertEqual(output["issues"][0]["code"], "SOURCE_NULL_UNMAPPED")
