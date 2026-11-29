"""Run bounded HOVER UBX decoding through the common parser."""

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
import struct
import tempfile
import unittest
from uuid import uuid4

from cerberus_engine.mapping.models import MappingSource
from cerberus_engine.mapping.records import RecordMapper
from cerberus_engine.normalization.routing import CommonRecordRouter
from cerberus_engine.parsing.models import ParsingTarget, TargetFile
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.plugin_runtime import PluginRegistry
from plugins.hover_x1_pro.parsing.ubx import checksum, get_profiles
from plugins.hover_x1_pro.mapping import map_record
from plugins.hover_x1_pro.normalization import rules_for


def frame(payload, message_class=1, message_id=7):
    body = bytes((message_class, message_id)) + struct.pack("<H", len(payload)) + payload
    return b"\xb5\x62" + body + checksum(body)


def navigation(*, length=92, year=2026, month=10, day=19, valid=7, nano=-250000000):
    payload = bytearray(length)
    struct.pack_into("<I", payload, 0, 123456789)
    struct.pack_into("<H", payload, 4, year)
    payload[6:12] = bytes((month, day, 14, 20, 1, valid))
    struct.pack_into("<i", payload, 16, nano)
    payload[20:24] = bytes((3, 1, 0, 26))
    struct.pack_into("<iiii", payload, 24, -1271234567, 371234567, 187545, -1250)
    return bytes(payload)


class HoverUbxTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        registry = PluginRegistry()
        for definition in get_profiles():
            registry.register(definition)
        self.runner = ParserRunner(registry)

    def parse(self, data):
        path = self.directory / (uuid4().hex + ".ubx")
        path.write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        source = TargetFile(uuid4(), uuid4(), "remote_fly/160.zip/gps_log/gps_log.ubx", "primary", True,
                            path, digest, digest, source_platform="aircraft")
        target = ParsingTarget(uuid4(), uuid4(), "hover.x1_pro.aircraft.gps_ubx", "1", "READY", (source,),
                               manufacturer="Hover", device_model="Hover X1 Pro")
        result = self.runner.run(target)
        self.assertFalse(any(item.code == "INTERNAL_UNEXPECTED" for item in result.diagnostics))
        return result

    @staticmethod
    def values(record):
        return {item.field_path: item.value for item in record.fields if item.value_state == "present"}

    def route(self, record):
        row = RecordMapper(map_record, run_id=uuid4(), parser_version="test", mapping_version="test").map(
            record, MappingSource("remote_fly/160/gps_log.ubx", "a" * 64))
        source = {"source_input_ref": record.input_source_id.hex, "source_file_ref": record.file_ref.hex,
            "run_id": row["run_id"], "record_id": row["record_ref"]["record_id"],
            "profile_id": row["profile_id"], "profile_revision": row["profile_revision"],
            "snapshot_id": row["record_ref"]["snapshot_id"], "observation_id": None, "path": None}
        router = CommonRecordRouter(rules_for, run_id=uuid4(), version="test")
        router.register_evidence(row, source)
        router.seal_evidence()
        return router.route(row, source_ref=source)

    def test_signed_coordinates_height_and_negative_nanoseconds_remain_raw(self):
        source = frame(navigation())
        result = self.parse(source)
        self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
        record, = result.records
        self.assertEqual(record.record_kind, "ubx_nav_pvt")
        values = self.values(record)
        self.assertEqual((values["lat"], values["lon"], values["hMSL"], values["utc"]["nano"]),
                         (371234567, -1271234567, -1250, -250000000))
        self.assertEqual(dict(values["utc"]), {"year": 2026, "month": 10, "day": 19, "hour": 14,
                         "minute": 20, "second": 1, "valid": 7, "nano": -250000000})
        self.assertNotIn("raw_frame", values)
        self.assertEqual(record.locator["byte_length"], len(source))
        lon = next(item for item in record.fields if item.field_path == "lon")
        self.assertEqual(lon.data_type, "int32")
        self.assertEqual(lon.locator["byte_offset"], 30)
        self.assertEqual(source[30:34], struct.pack("<i", -1271234567))

    def test_old_and_current_nav_pvt_lengths_and_unknown_messages_keep_boundaries(self):
        first, extra, last = frame(navigation(length=84)), frame(b"opaque", 10, 4), frame(navigation())
        result = self.parse(first + extra + last)
        self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
        self.assertEqual([record.record_kind for record in result.records], ["ubx_nav_pvt", "ubx_message", "ubx_nav_pvt"])
        self.assertEqual([record.locator["byte_offset"] for record in result.records], [0, len(first), len(first + extra)])
        self.assertNotIn("raw_frame", self.values(result.records[1]))
        self.assertEqual(result.records[1].locator["byte_length"], len(extra))
        self.assertNotIn("lat", self.values(result.records[1]))

    def test_bad_checksum_is_preserved_and_never_decoded_as_a_position(self):
        bad = bytearray(frame(navigation()))
        bad[30] ^= 1
        good = frame(navigation(nano=500000000))
        result = self.parse(bytes(bad) + good)
        self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
        nav = [record for record in result.records if record.record_kind == "ubx_nav_pvt"]
        self.assertEqual(len(nav), 1)
        self.assertEqual(nav[0].locator["byte_offset"], len(bad))
        self.assertTrue(any(item.code == "PARSE_CHECKSUM_INVALID" and item.severity == "warning"
                            for item in result.diagnostics))
        invalid = next(record for record in result.records if record.record_kind == "ubx_invalid_frame")
        self.assertNotIn("raw_frame", self.values(invalid))
        self.assertEqual(invalid.locator["byte_length"], len(bad))
        self.assertNotIn("lat", self.values(invalid))

    def test_truncated_payload_has_a_diagnostic_and_does_not_succeed(self):
        result = self.parse(frame(navigation())[:-4])
        self.assertEqual(result.status, "FAILED")
        self.assertTrue(any(item.code == "PARSE_TRUNCATED_RECORD" for item in result.diagnostics))
        self.assertFalse(any(record.record_kind == "ubx_nav_pvt" for record in result.records))

    def test_sync_split_at_scan_boundary_keeps_leading_bytes_and_source_offset(self):
        prefix = b"#" * 4095
        result = self.parse(prefix + frame(navigation()))
        self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
        first, nav = result.records
        self.assertNotIn("raw_frame", self.values(first))
        self.assertEqual(first.locator["byte_length"], len(prefix))
        self.assertEqual(nav.locator["byte_offset"], len(prefix))

    def test_unrecognized_nav_pvt_length_is_raw_only(self):
        result = self.parse(frame(navigation(length=90)))
        self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
        record, = result.records
        self.assertEqual(record.record_kind, "ubx_message")
        self.assertNotIn("utc", self.values(record))

    def test_unresolved_calendar_is_preserved_for_the_normalizer_to_reject(self):
        result = self.parse(frame(navigation(month=0, day=0, valid=0)))
        self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
        utc = self.values(result.records[0])["utc"]
        self.assertEqual((utc["month"], utc["day"], utc["valid"]), (0, 0, 0))

    def test_parser_mapper_and_normalizer_convert_only_protocol_defined_units(self):
        record, = self.parse(frame(navigation())).records
        result = self.route(record)
        self.assertEqual(result.row["normalization"]["status"], "completed", result.row["normalization"]["issues"])
        values = {name: value for row in result.common_records for name, value in row["values"].items()}
        stamp = datetime(2026, 10, 19, 14, 20, 1, tzinfo=timezone.utc).timestamp() - 0.25
        self.assertEqual(values["sample_time_utc_s"], stamp)
        self.assertAlmostEqual(values["latitude_deg"], 37.1234567)
        self.assertAlmostEqual(values["longitude_deg"], -127.1234567)
        self.assertAlmostEqual(values["height_m"], -1.25)
        self.assertEqual(values["satellite_count"], 26)
        self.assertTrue(any(basis["coordinate_frame"] == "GNSS_NATIVE" for basis in result.common_bases))
        height = next(basis for basis in result.common_bases if basis["kind"] == "height")
        self.assertEqual(height["definition"]["source_height_kind"], "gnss_hmsl")

    def test_mapped_jsonl_contains_rule_values_and_source_ranges_without_binary_copy(self):
        payload = frame(navigation())
        record, = self.parse(payload).records
        row = RecordMapper(map_record, run_id=uuid4(), parser_version="test", mapping_version="test").map(
            record, MappingSource("remote_fly/160/gps_log.ubx", hashlib.sha256(payload).hexdigest()))
        line = json.dumps(row, allow_nan=False)
        self.assertNotIn("binary_base64", line)
        self.assertNotIn("raw_frame", line)
        self.assertEqual(row["record_ref"]["source"]["source_sha256"], hashlib.sha256(payload).hexdigest())
        self.assertEqual({item["common_field"] for item in row["observations"]},
                         {"raw_sample_time", "raw_latitude", "raw_longitude", "raw_altitude",
                          "raw_position_status", "raw_satellite_count"})
        altitude = next(item for item in row["observations"] if item["common_field"] == "raw_altitude")
        locator = altitude["source_fields"][0]["locator"]
        self.assertEqual(struct.unpack("<i", payload[locator["byte_offset"]:locator["byte_offset"] + locator["byte_length"]])[0],
                         altitude["raw_value"])

    def test_invalid_utc_flag_does_not_remove_independently_valid_position(self):
        record, = self.parse(frame(navigation(valid=3))).records
        result = self.route(record)
        values = {name: value for row in result.common_records for name, value in row["values"].items()}
        self.assertIsNone(values["sample_time_utc_s"])
        self.assertAlmostEqual(values["latitude_deg"], 37.1234567)
        self.assertTrue(any(item["code"] == "NORMALIZATION_TIME_BASIS_UNCONFIRMED"
                            for item in result.row["normalization"]["issues"]))

    def test_zero_coordinate_sentinel_is_not_a_normalized_flight_point(self):
        payload = bytearray(navigation())
        struct.pack_into("<ii", payload, 24, 0, 0)
        record, = self.parse(frame(bytes(payload))).records
        result = self.route(record)
        values = {name: value for row in result.common_records for name, value in row["values"].items()}
        self.assertIsNone(values["latitude_deg"])
        self.assertIsNone(values["longitude_deg"])

    def test_stale_no_fix_coordinates_are_excluded_without_losing_valid_utc(self):
        for fix, flags in ((0, 0), (3, 0), (5, 1), (255, 1)):
            with self.subTest(fix=fix, flags=flags):
                payload = bytearray(navigation())
                payload[20], payload[21] = fix, flags
                record, = self.parse(frame(bytes(payload))).records
                result = self.route(record)
                values = {name: value for row in result.common_records for name, value in row["values"].items()}
                self.assertIsNone(values.get("latitude_deg"))
                self.assertIsNone(values.get("longitude_deg"))
                self.assertIsNone(values.get("height_m"))
                self.assertEqual(values["sample_time_utc_s"],
                    datetime(2026, 10, 19, 14, 20, 1, tzinfo=timezone.utc).timestamp() - 0.25)

    def test_invalid_llh_flag_excludes_plausible_position_and_height(self):
        payload = bytearray(navigation())
        payload[78] = 1
        record, = self.parse(frame(bytes(payload))).records
        result = self.route(record)
        values = {name: value for row in result.common_records for name, value in row["values"].items()}
        self.assertIsNone(values.get("latitude_deg"))
        self.assertIsNone(values.get("longitude_deg"))
        self.assertIsNone(values.get("height_m"))
        self.assertIsNotNone(values["sample_time_utc_s"])
        self.assertTrue(result.row["normalization"]["issues"])

    def test_2d_fix_keeps_horizontal_position_but_does_not_claim_a_valid_height(self):
        payload = bytearray(navigation())
        payload[20] = 2
        record, = self.parse(frame(bytes(payload))).records
        result = self.route(record)
        values = {name: value for row in result.common_records for name, value in row["values"].items()}
        self.assertAlmostEqual(values["latitude_deg"], 37.1234567)
        self.assertAlmostEqual(values["longitude_deg"], -127.1234567)
        self.assertIsNone(values.get("height_m"))
        self.assertIsNotNone(values["sample_time_utc_s"])







if __name__ == "__main__":
    unittest.main()
