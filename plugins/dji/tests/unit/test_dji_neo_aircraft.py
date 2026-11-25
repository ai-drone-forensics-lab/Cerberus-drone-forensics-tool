"""Contract checks for the aircraft parsing stage using source-like bytes."""

from __future__ import annotations

import hashlib
import json
import struct
import tempfile
import unittest
from pathlib import Path

from plugins.dji.models import EvidenceFileRef
from plugins.dji.neo.aircraft import (
    AircraftSessionTarget, DjiNeoAircraftParser, map_aircraft_record,
)
from plugins.dji.neo.aircraft.parsing.dat import crc16, iter_dat_records
from plugins.dji.neo.aircraft.parsing.logs import iter_log_records


def _frame(record_type: int, payload: bytes, ticket: int = 0x1234) -> bytes:
    length = 12 + len(payload)
    header = struct.pack("<BH B H I", 0x55, length, 9, record_type, ticket)
    encrypted = bytes(byte ^ (ticket & 0xFF) for byte in payload)
    data = header + encrypted
    return data + struct.pack("<H", crc16(data))


def _osd_dat() -> bytes:
    header = bytearray(256)
    header[16:22] = b"BUILD "
    header[242:252] = b"DJI_LOG_V3"
    declarations = [
        ("double", "longtitude"), ("double", "latitude"),
        *(('int16_t', f'gap{index}') for index in range(4)),
        ("int16_t", "pitch"), ("int16_t", "roll"), ("int16_t", "yaw"),
        ("uint8_t", "mode1"),
        *(('uint8_t', f'tail{index}') for index in range(53)),
    ]
    frames = [_frame(65533, b"Op.[config]\nname\tosd_general_data\ntype\t12\x00")]
    frames += [_frame(65533, f"Op.{primitive}\t{leaf} 0\x00".encode())
               for primitive, leaf in declarations]
    payload = bytearray(84)
    struct.pack_into("<dd", payload, 0, 2.0, 0.5)
    struct.pack_into("<hhhB", payload, 24, -3, 4, 5, 7)
    frames.append(_frame(12, bytes(payload)))
    return bytes(header) + b"".join(frames)


class NeoAircraftParserTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def ref(self, name: str, data: bytes) -> EvidenceFileRef:
        path = self.root / name
        path.write_bytes(data)
        return EvidenceFileRef("evidence-1", name, path,
                               expected_sha256=hashlib.sha256(data).hexdigest(),
                               logical_name=f"blackbox/flight0152/{name}")

    def test_dat_uses_in_file_schema_and_preserves_raw_values(self) -> None:
        ref = self.ref("FLY-0152-01.DAT", _osd_dat())
        records = list(iter_dat_records(ref, "flight0152"))
        osd = next(record for record in records if record.record_kind == "dat.osd_general_data")
        values = {field.field_path: field.value for field in osd.fields}
        self.assertEqual(values["osd_general_data.longtitude"], 2.0)
        self.assertEqual(values["osd_general_data.latitude"], 0.5)
        self.assertEqual(values["osd_general_data.pitch"], -3)
        self.assertEqual(values["osd_general_data.mode1"], 7)
        self.assertEqual(osd.record_id, f"{ref.expected_sha256}:{ref.logical_name}:{osd.byte_offset}")
        self.assertEqual(osd.ticket, 0x1234)

    def test_bad_crc_is_reported_and_next_valid_frame_is_found(self) -> None:
        data = _osd_dat()
        bad = bytearray(_frame(12, bytes(84)))
        bad[-1] ^= 1
        ref = self.ref("FLY-0152-02.DAT", data[:256] + bytes(bad) + data[256:])
        records = list(iter_dat_records(ref, "flight0152"))
        self.assertTrue(any(issue.code == "DAT_CRC_MISMATCH"
                            for record in records for issue in record.issues))
        self.assertTrue(any(record.record_kind == "dat.osd_general_data" for record in records))

    def test_resync_gap_is_located_without_claiming_a_frame(self) -> None:
        data = _osd_dat()
        ref = self.ref("FLY-0152-01.DAT", data[:256] + b"\x00\x00\x00" + data[256:])
        target = AircraftSessionTarget("flight0152", (ref,))
        record = next(item for item in DjiNeoAircraftParser().iter_records(target)
                      if item.record_ref.record_kind == "dat.invalid_span")
        issue = record.parsed_snapshot.errors[0]
        self.assertEqual(issue.code, "DAT_RESYNC_GAP")
        self.assertEqual(issue.stage, "parse")
        self.assertEqual(issue.severity, "warning")
        self.assertEqual(issue.rule_id, "dji.neo.dat.frame.resync.v1")
        self.assertEqual(issue.locator.source_byte_offset, 256)
        self.assertEqual(issue.locator.byte_length, 3)
        self.assertIsNone(issue.locator.frame_byte_offset)

    def test_duplicate_source_observations_and_partial_box_are_retained(self) -> None:
        cam = self.ref("cam.log", (
            "10-19 13:00:00.000  123  456 I DUSS51 : get product SN: ABC123\n"
            "10-19 13:00:01.000  123  456 I DUSS51 : get product SN: ABC123\n"
        ).encode())
        sn_records = list(iter_log_records(cam, "flight0152", "camera"))
        self.assertEqual(len(sn_records), 2)
        self.assertNotEqual(sn_records[0].record_id, sn_records[1].record_id)

        manager = self.ref("target_manager.log", (
            "1.000 INFO [send] AppMultiObjectBox95: box num 2\n"
            "[10] center 0.494 0.654, size 0.254 0.691, rect_mode 1\n"
            "1.001 INFO [TM] CMD: [1513] SOT_INDEX index=10 mission_type=10 "
            "start_timeout=2.000 result_timeout=2.000 mark 0 (Success to start ML SOT)\n"
        ).encode())
        records = list(iter_log_records(manager, "flight0152", "target_manager"))
        self.assertEqual([record.record_kind for record in records],
                         ["target_manager.boxes", "target_manager.sot_index"])
        self.assertEqual(records[0].parse_status, "partial")
        self.assertEqual(records[0].issues[0].code, "BOX_COUNT_MISMATCH")
        self.assertEqual(records[1].captures[-1].value, "Success to start ML SOT")

    def test_session_keeps_multiple_dat_segments_separate(self) -> None:
        first = self.ref("FLY-0152-01.DAT", _osd_dat())
        second = self.ref("FLY-0152-02.DAT", _osd_dat())
        target = AircraftSessionTarget("flight0152", (first, second))
        records = list(DjiNeoAircraftParser().iter_records(target))
        osd = [record for record in records
               if record.record_ref.record_kind == "dat.osd_general_data"]
        self.assertEqual(len(osd), 2)
        self.assertNotEqual(osd[0].record_ref.record_id, osd[1].record_ref.record_id)

    def test_parsed_record_contract_and_mapping_preserve_raw_dat(self) -> None:
        ref = self.ref("FLY-0152-01.DAT", _osd_dat())
        target = AircraftSessionTarget("flight0152", (ref,))
        parsed = next(record for record in DjiNeoAircraftParser().iter_records(target)
                      if record.record_ref.record_kind == "dat.osd_general_data")
        self.assertEqual(parsed.record_ref.source.source_file_id, ref.file_id)
        self.assertEqual(parsed.record_ref.source.member_path, ref.logical_name)
        self.assertEqual(parsed.record_ref.ticket, 0x1234)
        longitude = next(field for field in parsed.parsed_snapshot.fields
                         if field.field_path == "osd_general_data.longtitude")
        self.assertEqual(longitude.value, 2.0)
        self.assertEqual(longitude.locator.locator_space, "xor_decoded_payload")
        self.assertEqual(longitude.locator.frame_byte_offset,
                         parsed.record_ref.locator.byte_offset)
        self.assertEqual(longitude.locator.payload_byte_offset, 0)
        self.assertEqual(longitude.locator.source_byte_offset,
                         parsed.record_ref.locator.byte_offset + 10)

        mapped = map_aircraft_record(parsed)
        observation = next(item for item in mapped.observations
                           if item.common_field == "raw_longitude")
        self.assertIs(observation.source_field, longitude)
        self.assertEqual(observation.source_field.value, 2.0)
        output = mapped.to_dict()
        self.assertIn("record_ref", output)
        self.assertIn("parsed_snapshot", output)
        self.assertIsNone(output["normalization"])
        self.assertEqual(output["observations"][0]["source_field"]["value"], 2.0)
        json.dumps(output, allow_nan=False)

    def test_mapper_keeps_duplicate_sn_and_partial_box_fields(self) -> None:
        dat = self.ref("FLY-0152-01.DAT", _osd_dat())
        cam = self.ref("cam.log", (
            "10-19 13:00:00.000  123  456 I DUSS51 : get product SN: ABC123\n"
            "10-19 13:00:01.000  123  456 I DUSS51 : get product SN: ABC123\n"
        ).encode())
        manager = self.ref("target_manager.log", (
            "1.000 INFO [send] AppMultiObjectBox95: box num 1\n"
            "[7] center 0.25, size 0.5\n"
        ).encode())
        target = AircraftSessionTarget("flight0152", (dat,), cam_log=cam,
                                       target_manager_log=manager)
        from plugins.dji.plugin import DjiPlugin
        mapped = list(DjiPlugin().iter_mapped_aircraft_records(target, model="neo"))
        serials = [item for item in mapped
                   if item.parsed_record.record_ref.record_kind == "camera.product_sn"]
        self.assertEqual(len(serials), 2)
        self.assertNotEqual(serials[0].parsed_record.record_ref.record_id,
                            serials[1].parsed_record.record_ref.record_id)
        self.assertEqual([item.observations[0].source_field.value for item in serials],
                         ["ABC123", "ABC123"])
        box = next(item for item in mapped
                   if item.parsed_record.record_ref.record_kind == "target_manager.boxes")
        self.assertEqual(box.mapping_status, "partial")
        self.assertEqual({item.role for item in box.observations},
                         {"item[0].id", "item[0].center.x", "item[0].size.w"})
        self.assertEqual(box.parsed_record.parsed_snapshot.errors[0].code,
                         "BOX_ITEM_PARTIAL")
        self.assertEqual(box.parsed_record.parsed_snapshot.errors[0].stage, "parse")
        self.assertEqual(box.parsed_record.parsed_snapshot.errors[0].severity, "error")
        self.assertEqual(box.parsed_record.parsed_snapshot.errors[0].locator.locator_space,
                         "source_file")
        missing = [field for field in box.parsed_record.parsed_snapshot.captures
                   if field.presence == "missing"]
        self.assertEqual({field.field_path for field in missing},
                         {"boxes.items[0].center.y", "boxes.items[0].size.h"})
        serialized = box.to_dict()
        self.assertTrue(all("value" not in field for field in
                            serialized["parsed_snapshot"]["captures"]
                            if field["presence"] == "missing"))

    def test_field_read_error_has_issue_reference_without_fake_value(self) -> None:
        data = _osd_dat()
        payload = bytearray(84)
        struct.pack_into("<dd", payload, 0, float("nan"), 0.5)
        ref = self.ref("FLY-0152-01.DAT", data[:-96] + _frame(12, bytes(payload)))
        target = AircraftSessionTarget("flight0152", (ref,))
        parsed = next(record for record in DjiNeoAircraftParser().iter_records(target)
                      if record.record_ref.record_kind == "dat.osd_general_data")
        error_field = next(field for field in parsed.parsed_snapshot.fields
                           if field.field_path == "osd_general_data.longtitude")
        self.assertEqual(error_field.field_status, "error")
        self.assertEqual(error_field.error_refs[0], parsed.parsed_snapshot.errors[0].issue_id)
        self.assertEqual(parsed.parsed_snapshot.errors[0].rule_id,
                         "dji.neo.dat.field.numeric.v1")
        self.assertEqual(parsed.parsed_snapshot.errors[0].locator.frame_byte_offset,
                         parsed.record_ref.locator.byte_offset)
        self.assertEqual(parsed.parsed_snapshot.errors[0].locator.payload_byte_offset, 0)
        mapped = map_aircraft_record(parsed)
        self.assertEqual(mapped.mapping_status, "partial")
        self.assertFalse(any(item.common_field == "raw_longitude"
                             for item in mapped.observations))
        self.assertTrue(any(item.common_field == "raw_latitude"
                            for item in mapped.observations))
        serialized = mapped.to_dict()
        field = next(item for item in serialized["parsed_snapshot"]["fields"]
                     if item["field_path"] == "osd_general_data.longtitude")
        self.assertNotIn("value", field)
        json.dumps(serialized, allow_nan=False)

    def test_partial_box_keeps_available_coordinates(self) -> None:
        manager = self.ref("target_manager.log", (
            "1.000 INFO [send] AppMultiObjectBox95: box num 1\n"
            "[7] center 0.25, size 0.5\n"
        ).encode())
        record = next(iter_log_records(manager, "flight0152", "target_manager"))
        values = {field.field_path: field.value for field in record.captures}
        self.assertEqual(record.parse_status, "partial")
        self.assertEqual(values["boxes.items[0].id"], 7)
        self.assertEqual(values["boxes.items[0].center.x"], 0.25)
        self.assertEqual(values["boxes.items[0].size.w"], 0.5)
        self.assertNotIn("boxes.items[0].center.y", values)

    def test_sot_stage_keeps_nested_parenthetical_text(self) -> None:
        manager = self.ref("target_manager.log", (
            "277.712 INFO [TM] CMD: [1513] SOT_INDEX index=10 mission_type=10 "
            "start_timeout=2.000 result_timeout=2.000 "
            "mark 1 (Start switch to SOT (index)...), cost 11 ms\n"
        ).encode())
        record = next(iter_log_records(manager, "flight0152", "target_manager"))
        values = {field.field_path: field.value for field in record.captures}
        self.assertEqual(values["sot.stage_text"], "Start switch to SOT (index)...")

    def test_zero_box_array_is_present_and_read_only_in_memory(self) -> None:
        manager = self.ref("target_manager.log",
                           b"1.000 INFO [send] AppMultiObjectBox95: box num 0\n")
        from plugins.dji.neo.aircraft.contracts import from_aircraft_record
        raw = next(iter_log_records(manager, "flight0152", "target_manager"))
        mapped = map_aircraft_record(from_aircraft_record(raw))
        field = next(item.source_field for item in mapped.observations
                     if item.common_field == "target_bbox")
        self.assertEqual(field.value, ())
        self.assertEqual(field.presence, "present")
        self.assertEqual(mapped.to_dict()["observations"][0]["source_field"]["value"], [])

    def test_repeated_log_values_keep_their_own_source_spans(self) -> None:
        line = ("277.960 INFO [TM] CMD: [1513] SOT_INDEX index=10 mission_type=10 "
                "start_timeout=2.000 result_timeout=2.000 mark 0 "
                "(Success to start ML SOT), cost 258 ms\n").encode()
        ref = self.ref("target_manager.log", line)
        raw = next(iter_log_records(ref, "flight0152", "target_manager"))
        captures = {field.field_path: field for field in raw.captures}
        for field_path, expected_prefix, token in (
            ("sot.index", b"index=", b"10"),
            ("sot.mission_type", b"mission_type=", b"10"),
            ("sot.start_timeout", b"start_timeout=", b"2.000"),
            ("sot.result_timeout", b"result_timeout=", b"2.000"),
            ("sot.mark", b"mark ", b"0"),
        ):
            field = captures[field_path]
            self.assertEqual(line[field.byte_offset:field.byte_offset + field.byte_length], token)
            self.assertEqual(line[field.byte_offset - len(expected_prefix):field.byte_offset],
                             expected_prefix)
        self.assertNotEqual(captures["sot.index"].byte_offset,
                            captures["sot.mission_type"].byte_offset)

    def test_multibyte_and_invalid_text_before_capture_keep_byte_locator(self) -> None:
        line = (b"10-19 13:00:00.000  123  456 I DUSS51 : "
                + "메모 ".encode() + b"\xff get product SN: ABC123\n")
        ref = self.ref("cam.log", line)
        raw = next(iter_log_records(ref, "flight0152", "camera"))
        capture = raw.captures[0]
        self.assertEqual(capture.byte_offset, line.index(b"ABC123"))
        self.assertEqual(line[capture.byte_offset:capture.byte_offset + capture.byte_length],
                         b"ABC123")
        from plugins.dji.neo.aircraft.contracts import from_aircraft_record
        parsed = from_aircraft_record(raw)
        self.assertEqual(parsed.parsed_snapshot.captures[0].locator.source_byte_offset,
                         line.index(b"ABC123"))
        json.dumps(parsed.to_dict(), allow_nan=False)

    def test_present_null_and_missing_are_distinct(self) -> None:
        from plugins.dji.neo.aircraft.contracts import NeoLocator, NeoParsedField
        locator = NeoLocator("source_text_block", 0, 0)
        for value in (0, False, "", ()):
            field = NeoParsedField("example", "raw", value, locator)
            self.assertEqual(field.presence, "present")
            self.assertIn("value", field.to_dict())
        explicit_null = NeoParsedField("example", "raw", None, locator,
                                       presence="explicit_null")
        missing = NeoParsedField("example", "raw", None, locator,
                                 presence="missing")
        self.assertIsNone(explicit_null.to_dict()["value"])
        self.assertNotIn("value", missing.to_dict())

    def test_rejects_changed_snapshot_before_parsing(self) -> None:
        ref = self.ref("FLY-0152-01.DAT", _osd_dat())
        ref.path.write_bytes(ref.path.read_bytes() + b"changed")
        with self.assertRaisesRegex(Exception, "PARSE_CHECKSUM_MISMATCH"):
            list(iter_dat_records(ref, "flight0152"))


if __name__ == "__main__":
    unittest.main()
