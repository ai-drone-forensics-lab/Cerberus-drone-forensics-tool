"""Exercise final values, unknown bases, identity, and scoped evidence."""

from copy import deepcopy
from dataclasses import replace
import math
import struct
import unittest
from uuid import uuid4

from cerberus_engine.mapping import MappingResult, MappingSource, ObservationDraft, RecordMapper
from cerberus_engine.normalization.columns import COMMON_COLUMNS
from cerberus_engine.normalization.models import NormalizationRule
from cerberus_engine.normalization.runtime import Normalizer, observation_counts
from cerberus_engine.normalization.validation import validate_normalized_record
from cerberus_engine.parsing.errors import Diagnostic
from cerberus_engine.parsing.models import ParseExecution, ParsedField, ParsedRecord


class NormalizationRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.input_id, self.file_id = uuid4(), uuid4()
        self.execution = ParseExecution("hover.x1_pro.aircraft.test", "1", "hover_x1_pro", "0.2.0",
            "hover-raw-v1", "parsed-v1", manufacturer="Hover", model="Hover X1 Pro")
        self.raw = ParsedRecord(uuid4(), uuid4(), self.input_id, self.file_id, "state_sample", (),
            {"row_index": 1}, "hover-raw-v1", platform="aircraft", execution=self.execution)
        self.mapper = RecordMapper(lambda record: MappingResult(tuple(ObservationDraft(item.field_path, item)
            for item in record.fields if item.field_path in COMMON_COLUMNS)), run_id=uuid4(),
            parser_version="parser-bundle", mapping_version="mapping-v1")

    def row(self, values):
        fields = tuple(ParsedField(key, value, data_type=type(value).__name__, value_state="null" if value is None else "present",
                                   locator={"row_index": 1, "column": key}) for key, value in values.items())
        return self.mapper.map(replace(self.raw, fields=fields, parsed_record_id=uuid4()), MappingSource("test/source", "a" * 64))

    def source(self, row, *, observation=None, path=None):
        return {"source_input_ref": self.input_id.hex, "source_file_ref": self.file_id.hex, "run_id": row["run_id"],
            "record_id": row["record_ref"]["record_id"], "profile_id": row["profile_id"], "profile_revision": "1",
            "snapshot_id": None, "observation_id": observation, "path": path}

    def provider(self, specs):
        def rules(row, observation):
            key = observation["common_field"]
            table, column = COMMON_COLUMNS[key]
            spec = specs[key]
            if isinstance(spec, str):
                spec = {"operation": spec}
            return (NormalizationRule(table, column, spec["operation"], parameters=spec.get("parameters", {}),
                context=spec.get("context", {}), group=spec.get("group", "default")),)
        return rules

    def normalize(self, row, specs, config=None):
        normalizer = Normalizer(self.provider(specs), run_id=uuid4(), version="test-v1", config=config)
        normalizer.register_evidence(row, self.source(row))
        normalizer.seal_evidence()
        return normalizer.normalize(row, source_ref=self.source(row))

    def override(self, row, key, parameters, *, path="/profile_id", scope=None):
        return {"profile_id": row["profile_id"], "profile_revision": "1", "source_input_ref": self.input_id.hex,
            "source_file_ref": self.file_id.hex, "common_field": key, "confirmed": True, "parameters": parameters,
            "evidence_refs": [self.source(row, path=path)], **({"scope": scope} if scope is not None else {})}

    def test_direct_identity_null_false_zero_empty_and_native_json(self):
        row = self.row({"aircraft_sn": "", "app_version": None, "raw_satellite_count": 0,
            "request_parameters": {}, "manual_control_enabled": False})
        specs = {"aircraft_sn": "text", "app_version": "text", "raw_satellite_count": "integer",
            "request_parameters": {"operation": "json", "context": {"event_role": "request"}, "group": "request"},
            "manual_control_enabled": {"operation": "boolean", "context": {"event_role": "control_input"}, "group": "input"}}
        output = self.normalize(row, specs)
        self.assertEqual(output["normalization"]["status"], "completed")
        values = {key: value for item in output["normalization"]["records"] for key, value in item["values"].items()}
        self.assertEqual(values["serial_number"], "")
        self.assertEqual(values["satellite_count"], 0)
        self.assertEqual(values["manual_control_enabled"], 0)
        self.assertEqual(values["request_parameters_json"], {})
        self.assertIsNone(values["app_version"])
        self.assertEqual({key: value for key, value in output.items() if key != "normalization"}, {key: value for key, value in row.items() if key != "normalization"})

    def test_unknown_physical_bases_are_partial_with_explicit_null_quality(self):
        row = self.row({"raw_latitude": 37.5, "raw_longitude": 127.0})
        output = self.normalize(row, {"raw_latitude": "coordinate", "raw_longitude": "coordinate"})
        self.assertEqual(output["normalization"]["status"], "partial")
        self.assertEqual(output["normalization"]["records"][0]["values"], {"latitude_deg": None, "longitude_deg": None})
        self.assertTrue(all(item["status"] == "unavailable" for item in output["normalization"]["records"][0]["quality"].values()))
        self.assertEqual(observation_counts(output), {"direct": 0, "normalized": 2, "excluded": 0})

    def test_confirmed_epoch_and_elapsed_are_kept_in_separate_basis_rows(self):
        row = self.row({"raw_sample_time": 1735689600123, "raw_flight_elapsed": 1.25})
        output = self.normalize(row, {"raw_sample_time": {"operation": "time", "parameters": {"epoch": "unix", "source_unit": "ms"}},
            "raw_flight_elapsed": {"operation": "elapsed", "parameters": {"source_unit": "s", "origin": "flight"}}})
        norm = output["normalization"]
        self.assertEqual(norm["status"], "completed")
        self.assertEqual(len(norm["records"]), 2)
        self.assertEqual([item["occurrence"] for item in norm["records"]], [0, 1])
        self.assertEqual(norm["records"][0]["values"]["sample_time_utc_s"], 1735689600.123)
        self.assertEqual(norm["records"][1]["values"]["flight_elapsed_s"], 1.25)
        self.assertEqual({item["time_basis"] for item in norm["bases"]}, {"UTC", "relative"})

    def test_zero_coordinate_is_valid_unless_a_sentinel_policy_is_explicit(self):
        row = self.row({"raw_latitude": 0, "raw_longitude": 0})
        specs = {key: {"operation": "coordinate", "parameters": {"source_unit": "deg", "crs": "EPSG:4326"}}
                 for key in ("raw_latitude", "raw_longitude")}
        output = self.normalize(row, specs)
        self.assertEqual(output["normalization"]["records"][0]["values"], {"latitude_deg": 0.0, "longitude_deg": 0.0})
        self.assertTrue(all(q["status"] == "valid" for q in output["normalization"]["records"][0]["quality"].values()))

    def test_configured_units_and_takeoff_are_scoped_to_actual_evidence(self):
        row = self.row({"raw_position_x": 10.0, "raw_position_z": 4.0})
        specs = {key: "local" for key in ("raw_position_x", "raw_position_z")}
        params = {"source_unit": "m", "frame": "NED", "origin": {"x": 2.0, "y": 0.0, "z": 1.0}}
        scope = {"segment_key": "verified-flight", "record_seq_first": 0, "record_seq_last": 0}
        config = {"overrides": [self.override(row, key, params, scope=scope) for key in specs]}
        output = self.normalize(row, specs, config)
        values = output["normalization"]["records"][0]["values"]
        self.assertEqual((values["position_x_m"], values["position_z_m"]), (8.0, -3.0))
        self.assertNotIn("position_y_m", values)
        self.assertEqual(output["normalization"]["bases"][0]["definition"]["origin_kind"], "takeoff")

    def test_unknown_origins_never_use_the_first_point(self):
        row = self.row({"raw_position_z": 4.0, "raw_altitude": 100.0})
        output = self.normalize(row, {"raw_position_z": {"operation": "local", "parameters": {"source_unit": "m", "frame": "NED"}},
            "raw_altitude": {"operation": "height", "parameters": {"source_unit": "m", "direction": "up", "datum": "MSL"}}})
        self.assertEqual(output["normalization"]["status"], "partial")
        self.assertEqual(output["normalization"]["bases"], [])
        self.assertTrue(all(value is None for result in output["normalization"]["records"] for value in result["values"].values()))

    def test_tampered_observation_is_excluded_without_dropping_independent_value(self):
        row = self.row({"aircraft_sn": "SN", "app_id": "app"})
        row["observations"][0]["raw_value"] = "tampered"
        output = self.normalize(row, {"aircraft_sn": "text", "app_id": "text"})
        self.assertEqual(output["normalization"]["status"], "partial")
        self.assertEqual(output["normalization"]["records"][0]["values"], {"app_id": "app"})
        self.assertEqual(output["normalization"]["issues"][0]["code"], "NORMALIZATION_INPUT_MISMATCH")

    def test_rule_callback_receives_read_only_input(self):
        row = self.row({"aircraft_sn": "SN"})
        def bad_provider(record, observation):
            record["parsed_snapshot"]["fields"][0]["value"] = "changed"
        normalizer = Normalizer(bad_provider, run_id=uuid4(), version="test-v1")
        output = normalizer.normalize(row, source_ref=self.source(row))
        self.assertEqual(output["normalization"]["status"], "failed")
        self.assertEqual(row["parsed_snapshot"]["fields"][0]["value"], "SN")

    def test_failed_target_never_produces_usable_results(self):
        row = self.row({"aircraft_sn": "SN"})
        normalizer = Normalizer(self.provider({"aircraft_sn": "text"}), run_id=uuid4(), version="test-v1")
        output = normalizer.normalize(row, source_ref=self.source(row), target_status="failed")
        self.assertEqual(output["normalization"]["status"], "failed")
        self.assertEqual(output["normalization"]["records"], [])
        self.assertEqual(observation_counts(output)["excluded"], 1)

    def test_setting_and_capability_have_no_invented_control_event_role(self):
        row = self.row({"manual_control_enabled": False})
        output = self.normalize(row, {"manual_control_enabled": {"operation": "boolean", "context": {"event_role": None}}})
        self.assertEqual(output["normalization"]["status"], "partial")
        self.assertEqual(output["normalization"]["records"], [])
        self.assertEqual(output["normalization"]["issues"][0]["code"], "NORMALIZATION_RULE_MISSING")

    def test_compound_response_is_not_encoded_into_scalar_text(self):
        row = self.row({"request_result": {}, "flight_mode": "HOVER"})
        output = self.normalize(row, {"request_result": {"operation": "text", "context": {"event_role": "response"}}, "flight_mode": "code"})
        self.assertEqual(output["normalization"]["status"], "partial")
        self.assertEqual(output["normalization"]["issues"][0]["code"], "NORMALIZATION_VALUE_INVALID")
        self.assertEqual(next(item for item in output["normalization"]["records"] if item["table"] == "control")["values"]["request_result"], None)

    def test_failed_or_unreadable_evidence_cannot_confirm_an_origin(self):
        row = self.row({"raw_position_x": 1.0})
        params = {"source_unit": "m", "frame": "NED", "origin": {"x": 0, "y": 0, "z": 0}}
        scope = {"segment_key": "flight", "record_seq_first": 0, "record_seq_last": 0}
        config = {"overrides": [self.override(row, "raw_position_x", params, scope=scope)]}
        normalizer = Normalizer(self.provider({"raw_position_x": "local"}), run_id=uuid4(), version="test-v1", config=config)
        normalizer.register_evidence(row, self.source(row), target_status="failed")
        with self.assertRaises(ValueError):
            normalizer.seal_evidence()
        error = Diagnostic("PARSE_DECODE_FAILED", "Unreadable origin", "test")
        bad = replace(self.raw, fields=(ParsedField("proof", value_state="unreadable", diagnostic=error),), parsed_record_id=uuid4())
        proof_row = self.mapper.map(bad, MappingSource("test/source", "a" * 64))
        config = {"overrides": [self.override(proof_row, "raw_position_x", params, path="/parsed_snapshot/fields/0",
            scope={"segment_key": "flight", "record_seq_first": 1, "record_seq_last": 1})]}
        normalizer = Normalizer(self.provider({"raw_position_x": "local"}), run_id=uuid4(), version="test-v1", config=config)
        normalizer.register_evidence(proof_row, self.source(proof_row))
        with self.assertRaises(ValueError):
            normalizer.seal_evidence()

    def test_conflicting_parameters_are_not_selected_arbitrarily(self):
        row = self.row({"raw_sample_time": 1000})
        item = self.override(row, "raw_sample_time", {"source_unit": "ms", "epoch": "unix"})
        output = self.normalize(row, {"raw_sample_time": "time"}, {"overrides": [item, deepcopy(item)]})
        self.assertEqual(output["normalization"]["status"], "partial")
        self.assertEqual(output["normalization"]["issues"][0]["code"], "NORMALIZATION_RULE_MISSING")

    def test_output_cannot_lie_about_explicit_null(self):
        row = self.row({"aircraft_sn": "SN"})
        output = self.normalize(row, {"aircraft_sn": "text"})
        output["normalization"]["records"][0]["values"]["serial_number"] = None
        output["normalization"]["records"][0]["quality"]["serial_number"]["status"] = "source_null"
        with self.assertRaises(ValueError):
            validate_normalized_record(output, row)

    def test_later_verified_evidence_can_anchor_the_same_confirmed_segment(self):
        row = self.row({"raw_sample_time": 1250000})
        anchor = {"counter": 1000000, "utc_s": 1735689600.0, "rate": 1000000}
        raw_anchor = replace(self.raw, fields=(ParsedField("confirmed_clock_pair", anchor, data_type="object",
            locator={"row_index": 2}),), parsed_record_id=uuid4(), locator={"row_index": 2})
        later = self.mapper.map(raw_anchor, MappingSource("test/source", "a" * 64))
        override = self.override(row, "raw_sample_time", {"anchor": anchor},
            scope={"segment_key": "verified-clock", "record_seq_first": 0, "record_seq_last": 1})
        override["evidence_refs"] = [self.source(later, path="/parsed_snapshot/fields/0")]
        normalizer = Normalizer(self.provider({"raw_sample_time": "time"}), run_id=uuid4(), version="test-v1", config={"overrides": [override]})
        normalizer.register_evidence(row, self.source(row))
        normalizer.register_evidence(later, self.source(later))
        normalizer.seal_evidence()
        output = normalizer.normalize(row, source_ref=self.source(row))
        self.assertEqual(output["normalization"]["records"][0]["values"]["sample_time_utc_s"], 1735689600.25)
        self.assertEqual(output["normalization"]["bases"][0]["anchor_record_ref"]["record_id"], later["record_ref"]["record_id"])
        self.assertEqual(row["normalization"], None)

    def test_real_column_cannot_silently_lose_integer_precision(self):
        row = self.row({"roll": 1.25})
        output = self.normalize(row, {"roll": {"operation": "angle", "parameters": {"source_unit": "deg", "axis_definition": "verified-roll-up"}}})
        output["normalization"]["records"][0]["values"]["roll_deg"] = 2**53 + 1
        with self.assertRaises(ValueError):
            validate_normalized_record(output, row)

    def test_only_explicit_coordinate_sentinel_rule_marks_a_zero_pair_not_recorded(self):
        row = self.row({"raw_latitude": 0, "raw_longitude": 0})
        output = self.normalize(row, {key: {"operation": "coordinate", "parameters": {
            "source_unit": "deg", "crs": "EPSG:4326", "zero_pair_is_not_recorded": True}} for key in ("raw_latitude", "raw_longitude")})
        self.assertEqual(output["normalization"]["status"], "completed")
        self.assertEqual(output["normalization"]["bases"], [])
        self.assertTrue(all(q["status"] == "not_recorded" for q in output["normalization"]["records"][0]["quality"].values()))

    def test_missing_coordinate_partner_cannot_publish_half_a_position(self):
        row = self.row({"raw_latitude": 37.5})
        output = self.normalize(row, {"raw_latitude": {"operation": "coordinate", "parameters": {"source_unit": "deg", "crs": "EPSG:4326"}}})
        self.assertEqual(output["normalization"]["status"], "partial")
        self.assertEqual(output["normalization"]["issues"][0]["code"], "NORMALIZATION_PAIR_INCOMPLETE")
        self.assertEqual(output["normalization"]["records"][0]["values"], {"latitude_deg": None})

    def test_configuration_from_another_input_is_not_silently_borrowed(self):
        row = self.row({"raw_sample_time": 1000})
        override = self.override(row, "raw_sample_time", {"source_unit": "ms", "epoch": "unix"})
        override["source_input_ref"] = uuid4().hex
        with self.assertRaises(ValueError):
            Normalizer(self.provider({"raw_sample_time": "time"}), run_id=uuid4(), version="test-v1", config={"overrides": [override]})

    def native_control(self, value, *, channel="raw_roll", parameters=None, context=None):
        field = ParsedField(channel, value, data_type=type(value).__name__, locator={"row_index": 1, "column": channel})
        mapper = RecordMapper(lambda record: MappingResult((ObservationDraft("control_aileron", record.fields[0]),)),
            run_id=uuid4(), parser_version="parser-bundle", mapping_version="mapping-v1")
        row = mapper.map(replace(self.raw, fields=(field,), parsed_record_id=uuid4()), MappingSource("test/source", "a" * 64))
        spec = {"control_aileron": {"operation": "native_control", "parameters": {
            "preservation": "native_control", **(parameters or {})}, "context": {
            "event_role": "control_input", "control_stage": "raw", "native_scale": "source",
            "source_channel": channel, "source_path": channel, **(context or {})}}}
        return row, self.normalize(row, spec)

    def test_native_control_preserves_signed_zero_and_finite_values_without_calibration(self):
        for value in (0.0, -0.0, -32768.0, 1.25, 1e20):
            with self.subTest(value=value):
                row, output = self.native_control(value)
                self.assertEqual(output["normalization"]["status"], "completed")
                result = output["normalization"]["records"][0]
                self.assertEqual(struct.pack("!d", result["values"]["control_aileron"]), struct.pack("!d", value))
                quality = result["quality"]["control_aileron"]
                self.assertEqual(quality["status"], "preserved")
                self.assertIsNone(quality["unit"])
                self.assertEqual(quality["context"]["preservation"], "native_control")
                self.assertEqual(quality["context"]["handling"], "direct")
                self.assertEqual(output["parsed_snapshot"], row["parsed_snapshot"])
        _, converted = self.native_control(-4.25, channel="convert_roll", context={"control_stage": "converted"})
        self.assertEqual(converted["normalization"]["status"], "completed")

    def test_native_control_rejects_non_numbers_and_inexact_real_integers(self):
        for value in (True, "1.25", 2**53 + 1):
            with self.subTest(value=value):
                _, output = self.native_control(value)
                self.assertEqual(output["normalization"]["status"], "partial")
                self.assertIsNone(output["normalization"]["records"][0]["values"]["control_aileron"])
                self.assertEqual(output["normalization"]["issues"][0]["code"], "NORMALIZATION_VALUE_INVALID")

    def test_native_control_rejects_calibration_and_incorrect_channel_stage(self):
        for kwargs in ({"parameters": {"scale": 0.01}}, {"parameters": {"source_unit": "deg"}},
                       {"parameters": {"neutral": 0}}, {"parameters": {"range": [-1, 1]}},
                       {"context": {"control_stage": "converted"}}, {"context": {"source_channel": "raw_pitch"}}):
            with self.subTest(kwargs=kwargs):
                _, output = self.native_control(12.5, **kwargs)
                self.assertEqual(output["normalization"]["status"], "partial")
                self.assertEqual(output["normalization"]["issues"][0]["code"], "NORMALIZATION_RULE_MISSING")

    def test_preserved_native_control_output_cannot_change_value_channel_or_stage(self):
        row, original = self.native_control(-0.0)
        for key, value in (("value", 0.0), ("value", 2.0), ("source_channel", "raw_pitch"),
                           ("control_stage", "converted"), ("scale", 0.01), ("source_unit", "deg")):
            with self.subTest(key=key, value=value):
                output = deepcopy(original)
                result = output["normalization"]["records"][0]
                if key == "value":
                    result["values"]["control_aileron"] = value
                else:
                    result["quality"]["control_aileron"]["context"][key] = value
                with self.assertRaises(ValueError):
                    validate_normalized_record(output, row)

    def test_physical_angle_cannot_use_native_control_preservation(self):
        row = self.row({"roll": 12.5})
        output = self.normalize(row, {"roll": {"operation": "native_control", "parameters": {
            "preservation": "native_control"}, "context": {"native_scale": "source", "control_stage": "raw",
            "source_path": "roll", "source_channel": "roll"}}})
        self.assertEqual(output["normalization"]["status"], "partial")
        valid = self.normalize(row, {"roll": {"operation": "angle", "parameters": {
            "source_unit": "deg", "axis_definition": "verified-roll-up"}}})
        quality = valid["normalization"]["records"][0]["quality"]["roll_deg"]
        quality.update(status="preserved", unit=None)
        quality["context"].update(preservation="native_control", native_scale="source", control_stage="raw")
        with self.assertRaises(ValueError):
            validate_normalized_record(valid, row)

    def test_calendar_padding_policy_preserves_source_and_still_requires_timezone(self):
        row = self.row({"media_starttime": " \t2026-09-14 19:05:12.011016\t "})
        parameters = {"source_unit": "calendar", "allow_ascii_padding": True}
        output = self.normalize(row, {"media_starttime": {"operation": "time", "parameters": parameters}})
        self.assertEqual(output["normalization"]["status"], "partial")
        self.assertEqual(output["normalization"]["issues"][0]["code"], "NORMALIZATION_TIME_BASIS_UNCONFIRMED")
        output = self.normalize(row, {"media_starttime": {"operation": "time", "parameters": {
            **parameters, "timezone": "UTC"}}})
        self.assertEqual(output["normalization"]["status"], "completed")
        self.assertEqual(output["parsed_snapshot"], row["parsed_snapshot"])
        self.assertEqual(output["observations"], row["observations"])
        self.assertEqual(output["normalization"]["records"][0]["quality"]["media_start_utc_s"]["context"]["lexical_view"],
                         "ascii_space_tab_padding")

    def test_calendar_padding_does_not_strip_newlines_unicode_or_unapproved_sources(self):
        for text, allow in ((" 2026-09-14 19:05:12", False), ("\n2026-09-14 19:05:12", True),
                            ("\u00a02026-09-14 19:05:12", True)):
            with self.subTest(text=text, allow=allow):
                row = self.row({"media_starttime": text})
                output = self.normalize(row, {"media_starttime": {"operation": "time", "parameters": {
                    "source_unit": "calendar", "timezone": "UTC", "allow_ascii_padding": allow}}})
                self.assertEqual(output["normalization"]["status"], "partial")
                self.assertEqual(output["normalization"]["issues"][0]["code"], "NORMALIZATION_VALUE_INVALID")

    def test_scalar_response_text_preserves_exact_literal_and_source_type(self):
        spec = {"request_result": {"operation": "scalar_result_text", "parameters": {"representation": "literal_scalar"},
            "context": {"event_role": "response"}}}
        for value, expected, source_type in ((False, "0", "boolean"), (True, "1", "boolean"),
                (0, "0", "integer"), (-13, "-13", "integer"), (2**80, str(2**80), "integer")):
            with self.subTest(value=value):
                row = self.row({"request_result": value})
                output = self.normalize(row, spec)
                self.assertEqual(output["normalization"]["status"], "completed")
                result = output["normalization"]["records"][0]
                self.assertEqual(result["values"], {"request_result": expected, "event_role": "response", "link_key": None})
                self.assertEqual(result["quality"]["request_result"]["context"]["source_type"], source_type)
                self.assertEqual(output["observations"], row["observations"])
                for changed in ("value", "source_type", "event_role"):
                    modified = deepcopy(output)
                    target = modified["normalization"]["records"][0]
                    if changed == "value":
                        target["values"]["request_result"] += "changed"
                    elif changed == "event_role":
                        target["values"]["event_role"] = "action"
                    else:
                        target["quality"]["request_result"]["context"]["source_type"] = "string"
                    with self.assertRaises(ValueError):
                        validate_normalized_record(modified, row)

    def test_scalar_response_text_rejects_compounds_float_string_and_unspecified_role(self):
        for value in ({}, [], 1.25, "true"):
            with self.subTest(value=value):
                row = self.row({"request_result": value})
                output = self.normalize(row, {"request_result": {"operation": "scalar_result_text",
                    "parameters": {"representation": "literal_scalar"}, "context": {"event_role": "response"}}})
                self.assertEqual(output["normalization"]["status"], "partial")
                self.assertEqual(output["normalization"]["issues"][0]["code"], "NORMALIZATION_VALUE_INVALID")
        row = self.row({"request_result": True})
        for context, parameters in (({"event_role": "request"}, {"representation": "literal_scalar"}),
                                    ({"event_role": "response"}, {})):
            output = self.normalize(row, {"request_result": {
                "operation": "scalar_result_text", "parameters": parameters, "context": context}})
            self.assertEqual(output["normalization"]["status"], "partial")
            self.assertEqual(output["normalization"]["issues"][0]["code"], "NORMALIZATION_RULE_MISSING")


if __name__ == "__main__":
    unittest.main()
