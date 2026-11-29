"""Run bounded HOVER UBX decoding through the common parser."""

import hashlib
from datetime import datetime, timezone
from pathlib import Path
import struct
import tempfile
import unittest
from uuid import uuid4

from cerberus_engine.parsing.models import ParsingTarget, TargetFile
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.plugin_runtime import PluginRegistry
from plugins.hover_x1_pro.parsing.ubx import checksum, get_profiles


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








if __name__ == "__main__":
    unittest.main()
