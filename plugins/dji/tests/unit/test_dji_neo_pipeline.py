from __future__ import annotations

import json
import math
import struct
import tempfile
import unittest
from pathlib import Path

from plugins.dji.plugin import DjiNeoPlugin
from test_dji_neo_parser import _write_pair


def _recover_payload(*, serial: str = "0000ABC123") -> bytes:
    payload = bytearray(110)
    payload[0] = 182
    payload[1] = 6
    payload[5:21] = serial.encode().ljust(16, b"\x00")
    payload[21:53] = b"DJI Neo".ljust(32, b"\x00")
    return bytes(payload)


def _osd_payload(*, gps_valid: bool = True, gps_level: int = 3) -> bytes:
    payload = bytearray(84)
    struct.pack_into("<dd", payload, 0, 2.214, 0.654)
    struct.pack_into("<h", payload, 16, 123)
    payload[33] = 0x80 if gps_valid else 0
    payload[34] = (gps_level & 0x0F) << 2
    payload[36] = 12
    struct.pack_into("<H", payload, 42, 345)
    return bytes(payload)


class DjiNeoPipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.root = Path(self._temporary.name)

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def test_vertical_slice_keeps_raw_mapping_then_normalizes(self) -> None:
        custom_payload = struct.pack(
            "<BBffq", 0, 0, 1.5, 20.0, 1_700_000_000_123
        )
        fixture = _write_pair(
            self.root,
            [
                {"record_type": 13, "payload": _recover_payload()},
                {"record_type": 1, "payload": _osd_payload()},
                {"record_type": 5, "payload": custom_payload},
            ],
        )

        results = list(DjiNeoPlugin().iter_records(fixture.target()))
        by_structure = {
            result.mapped_record.parsed_record.record_ref.record_structure: result
            for result in results
        }

        osd = by_structure["osd_general_data"]
        raw = {
            item.common_field: item.source_field.value
            for item in osd.mapped_record.observations
        }
        normalized = {item.field: item for item in osd.fields}
        self.assertAlmostEqual(raw["raw_longitude"], 2.214)
        self.assertAlmostEqual(raw["raw_latitude"], 0.654)
        self.assertEqual(raw["raw_altitude"], 123)
        self.assertEqual(raw["raw_flight_elapsed"], 345)
        self.assertAlmostEqual(
            normalized["longitude_deg"].value, 2.214 * 180 / math.pi
        )
        self.assertAlmostEqual(
            normalized["latitude_deg"].value, 0.654 * 180 / math.pi
        )
        self.assertEqual(normalized["height_m"].value, 12.3)
        self.assertEqual(normalized["height_m"].height_ref, "takeoff_relative")
        self.assertEqual(normalized["flight_elapsed_s"].value, 34.5)
        self.assertEqual(
            normalized["flight_elapsed_s"].time_basis, "motor_start_relative"
        )
        self.assertEqual(normalized["longitude_deg"].coordinate_frame, "WGS84")

        custom = by_structure["custom"]
        custom_raw = custom.mapped_record.observations_named("raw_sample_time")[0]
        self.assertEqual(custom_raw.source_field.value, 1_700_000_000_123)
        self.assertEqual(
            custom.fields_named("sample_time_utc_s")[0].value,
            1_700_000_000.123,
        )
        self.assertEqual(
            custom.fields_named("sample_time_utc_s")[0].time_basis, "UTC"
        )

        recover = by_structure["recover"]
        self.assertEqual(recover.fields_named("aircraft.model")[0].value, "DJI NEO")
        self.assertEqual(
            recover.fields_named("aircraft.serial_number")[0].value,
            "0000ABC123",
        )
        json.dumps([result.to_dict() for result in results], allow_nan=False)

    def test_invalid_gps_marks_both_coordinates_unavailable(self) -> None:
        fixture = _write_pair(
            self.root,
            [
                {"record_type": 13, "payload": _recover_payload()},
                {
                    "record_type": 1,
                    "payload": _osd_payload(gps_valid=False, gps_level=3),
                },
            ],
        )

        results = list(DjiNeoPlugin().iter_records(fixture.target()))
        osd = next(
            result
            for result in results
            if result.mapped_record.parsed_record.record_ref.record_structure
            == "osd_general_data"
        )
        longitude = osd.fields_named("longitude_deg")[0]
        latitude = osd.fields_named("latitude_deg")[0]

        self.assertIsNone(longitude.value)
        self.assertIsNone(latitude.value)
        self.assertEqual(longitude.quality, "unavailable")
        self.assertEqual(longitude.reason_code, "GPS_VALID_FLAG_FALSE")
        self.assertEqual(latitude.reason_code, "GPS_VALID_FLAG_FALSE")

    def test_empty_recover_serial_is_source_null_not_missing_record(self) -> None:
        fixture = _write_pair(
            self.root,
            [{"record_type": 13, "payload": _recover_payload(serial="")}],
        )

        result = next(DjiNeoPlugin().iter_records(fixture.target()))
        serial = result.fields_named("aircraft.serial_number")[0]

        self.assertIsNone(serial.value)
        self.assertEqual(serial.quality, "source_null")
        self.assertEqual(serial.reason_code, "EMPTY_SOURCE_IDENTIFIER")

    def test_custom_time_is_not_merged_into_osd_record(self) -> None:
        fixture = _write_pair(
            self.root,
            [
                {"record_type": 13, "payload": _recover_payload()},
                {"record_type": 1, "payload": _osd_payload()},
                {
                    "record_type": 5,
                    "payload": struct.pack(
                        "<BBffq", 0, 0, 0.0, 0.0, 1_700_000_000_000
                    ),
                },
            ],
        )

        results = list(DjiNeoPlugin().iter_records(fixture.target()))
        osd = next(
            item
            for item in results
            if item.mapped_record.parsed_record.record_ref.record_structure
            == "osd_general_data"
        )
        custom = next(
            item
            for item in results
            if item.mapped_record.parsed_record.record_ref.record_structure == "custom"
        )

        self.assertFalse(osd.fields_named("sample_time_utc_s"))
        self.assertFalse(custom.fields_named("longitude_deg"))
        self.assertNotEqual(
            osd.mapped_record.parsed_record.record_ref.record_index,
            custom.mapped_record.parsed_record.record_ref.record_index,
        )

    def test_opaque_record_survives_all_stages_without_interpretation(self) -> None:
        fixture = _write_pair(
            self.root,
            [
                {"record_type": 13, "payload": _recover_payload()},
                {
                    "record_type": 56,
                    "payload": b"opaque",
                    "status": "outer_xor_decoded_inner_unverified",
                },
            ],
        )

        results = list(DjiNeoPlugin().iter_records(fixture.target()))
        opaque = results[1]

        self.assertEqual(
            opaque.mapped_record.parsed_record.parse_status, "not_decoded"
        )
        self.assertEqual(opaque.mapped_record.mapping_status, "not_applicable")
        self.assertEqual(opaque.normalization_status, "not_applicable")
        self.assertFalse(opaque.fields)


if __name__ == "__main__":
    unittest.main()

