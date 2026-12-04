"""Contract checks for the aircraft parsing stage using source-like bytes."""

from __future__ import annotations

import hashlib
import json
import math
import struct
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from plugins.dji.models import EvidenceFileRef
from plugins.dji.neo.aircraft import (
    AircraftSessionTarget, DjiNeoAircraftParser, map_aircraft_record,
)
from plugins.dji.neo.aircraft.parsing.dat import crc16, iter_dat_records
from plugins.dji.neo.aircraft.parsing.logs import iter_log_records
from plugins.dji.neo.aircraft.normalization import (
    TakeoffOriginCollector, build_dat_clock, normalize_aircraft_record,
)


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
        ("int16_t", "relative_height"),
        ("int16_t", "vgx"), ("int16_t", "vgy"), ("int16_t", "vgz"),
        ("int16_t", "pitch"), ("int16_t", "roll"), ("int16_t", "yaw"),
        ("uint8_t", "mode1"),
        *(('uint8_t', f'tail{index}') for index in range(53)),
    ]
    frames = [_frame(65533, b"Op.[config]\nname\tosd_general_data\ntype\t12\x00")]
    frames += [_frame(65533, f"Op.{primitive}\t{leaf} 0\x00".encode())
               for primitive, leaf in declarations]
    payload = bytearray(84)
    struct.pack_into("<dd", payload, 0, 2.0, 0.5)
    struct.pack_into("<hhhh", payload, 16, 13, -4, 5, -2)
    struct.pack_into("<hhhB", payload, 24, -3, 4, 5, 7)
    frames.append(_frame(12, bytes(payload)))
    return bytes(header) + b"".join(frames)


def _gnss_dat() -> bytes:
    header = bytearray(256)
    header[16:22] = b"BUILD "
    header[242:252] = b"DJI_LOG_V3"
    declarations = [
        ("uint32_t", "utc_date_0"), ("uint32_t", "utc_time_0"),
        ("int32_t", "gap_longitude"), ("int32_t", "gap_latitude"),
        ("int32_t", "height_0"),
        *(("uint8_t", f"gap_mid_{index}") for index in range(36)),
        ("uint16_t", "total_svs_num_0"),
        *(("uint8_t", f"gap_end_{index}") for index in range(14)),
        ("uint32_t", "timestamp_0"),
    ]
    frames = [_frame(65533, b"Op.[config]\nname\tgnss_general_data_0\ntype\t2104\x00")]
    frames += [_frame(65533, f"Op.{primitive}\t{leaf} 0\x00".encode())
               for primitive, leaf in declarations]
    payload = bytearray(76)
    struct.pack_into("<II", payload, 0, 20261019, 53542)
    struct.pack_into("<i", payload, 16, 27021)
    struct.pack_into("<H", payload, 56, 17)
    struct.pack_into("<I", payload, 72, 123456789)
    frames.append(_frame(2104, bytes(payload)))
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
        self.assertEqual(values["osd_general_data.relative_height"], 13)
        self.assertEqual(values["osd_general_data.vgx"], -4)
        self.assertEqual(values["osd_general_data.vgy"], 5)
        self.assertEqual(values["osd_general_data.vgz"], -2)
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

    def test_zero_padding_between_valid_frames_keeps_a_neutral_source_record(self) -> None:
        first = _frame(12345, b"\x01")
        second = _frame(65533, b"Op.uint8_t\tflag 0\x00")
        data = _osd_dat()[:256] + first + bytes(256) + second
        ref = self.ref("FLY-0152-01.DAT", data)

        records = list(iter_dat_records(ref, "flight0152"))

        self.assertEqual([record.record_kind for record in records],
                         ["dat.frame", "dat.padding", "dat.self_description"])
        padding = records[1]
        self.assertEqual((padding.byte_offset, padding.byte_length), (256 + len(first), 256))
        self.assertEqual(padding.parse_status, "ok")
        self.assertEqual(padding.issues, ())

    def test_zero_gap_needs_exact_bytes_and_valid_frames_on_both_sides(self) -> None:
        header = _osd_dat()[:256]
        first = _frame(12345, b"\x01")
        second = _frame(12346, b"\x02")
        bad_second = bytearray(second)
        bad_second[-1] ^= 1
        cases = (
            ("short", header + first + bytes(255) + second, 255),
            ("nonzero", header + first + bytes(255) + b"\x01" + second, 256),
            ("before_first", header + bytes(256) + second, 256),
            ("bad_next_crc", header + first + bytes(256) + bytes(bad_second), 256),
        )
        for name, data, gap_length in cases:
            with self.subTest(name=name):
                ref = self.ref(f"{name}.DAT", data)
                records = list(iter_dat_records(ref, "flight0152"))
                gaps = [record for record in records
                        if record.record_kind == "dat.invalid_span"
                        and record.byte_length == gap_length]
                self.assertTrue(gaps)
                self.assertEqual(gaps[0].issues[0].code, "DAT_RESYNC_GAP")
                self.assertFalse(any(record.record_kind == "dat.padding" for record in records))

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
        self.assertEqual(observation.rule_id,
                         "dji.neo.aircraft.osd_general_data.longtitude.to.raw_longitude.v1")
        self.assertEqual(observation.quality, "preserved")
        additional = {(item.common_field, item.role): item.source_field.value
                      for item in mapped.observations}
        self.assertEqual(additional[("raw_altitude", "osd_relative_height")], 13)
        self.assertEqual(additional[("raw_speed_x", None)], -4)
        self.assertEqual(additional[("raw_speed_y", None)], 5)
        self.assertEqual(additional[("raw_speed_z", None)], -2)
        output = mapped.to_dict()
        self.assertIn("record_ref", output)
        self.assertIn("parsed_snapshot", output)
        self.assertIsNone(output["normalization"])
        self.assertEqual(output["observations"][0]["source_field"]["value"], 2.0)
        json.dumps(output, allow_nan=False)

    def test_gnss_clock_fields_keep_source_offsets_for_later_alignment(self) -> None:
        ref = self.ref("FLY-0152-01.DAT", _gnss_dat())
        target = AircraftSessionTarget("flight0152", (ref,))
        parsed = next(record for record in DjiNeoAircraftParser().iter_records(target)
                      if record.record_ref.record_kind == "dat.gnss_general_data_0")
        context = {field.field_path: field for field in parsed.parsed_snapshot.context_inputs}
        for leaf, offset, value in (
            ("utc_date_0", 0, 20261019),
            ("utc_time_0", 4, 53542),
            ("timestamp_0", 72, 123456789),
        ):
            field = context[f"gnss_general_data_0.{leaf}"]
            self.assertEqual(field.value, value)
            self.assertEqual(field.value_type, "uint32_t")
            self.assertEqual(field.locator.payload_byte_offset, offset)
            self.assertEqual(field.locator.source_byte_offset,
                             parsed.record_ref.locator.byte_offset + 10 + offset)
        mapped = map_aircraft_record(parsed)
        self.assertEqual({item.common_field for item in mapped.observations},
                         {"raw_altitude", "raw_satellite_count"})
        self.assertEqual(next(item.role for item in mapped.observations
                              if item.common_field == "raw_altitude"), "gnss_height")
        self.assertEqual(mapped.to_dict()["parsed_snapshot"]["context_inputs"][0]["value"],
                         20261019)
        self.assertIsNone(mapped.to_dict()["normalization"])

    def test_osd_normalization_keeps_raw_and_separates_height_from_gnss(self) -> None:
        ref = self.ref("FLY-0152-01.DAT", _osd_dat())
        parsed = next(item for item in DjiNeoAircraftParser().iter_records(
            AircraftSessionTarget("flight0152", (ref,)))
            if item.record_ref.record_kind == "dat.osd_general_data")
        mapped = map_aircraft_record(parsed)
        normalized = normalize_aircraft_record(mapped)
        fields = {field.field: field for field in normalized.fields}
        self.assertAlmostEqual(fields["longitude_deg"].value, 2 * 180 / math.pi)
        self.assertAlmostEqual(fields["latitude_deg"].value, .5 * 180 / math.pi)
        self.assertEqual(fields["osd_relative_height_m"].value, 1.3)
        self.assertIsNone(fields["height_m"].value)
        self.assertEqual(fields["height_m"].reason_code, "TAKEOFF_ORIGIN_UNVERIFIED")
        self.assertEqual(fields["speed_x_m_s"].value, -.4)
        self.assertEqual(fields["speed_y_m_s"].value, .5)
        self.assertEqual(fields["speed_z_m_s"].value, -.2)
        self.assertAlmostEqual(fields["speed_m_s"].value, math.sqrt(45) / 10)
        self.assertEqual(fields["pitch_deg"].value, -.3)
        self.assertEqual(fields["roll_deg"].value, .4)
        self.assertEqual(fields["yaw_deg"].value, .5)
        self.assertEqual(fields["sample_time_utc_s"].quality, "unavailable")
        self.assertEqual(fields["sample_time_utc_s"].reason_code, "DAT_CLOCK_UNANCHORED")
        self.assertEqual(next(item.source_field.value for item in mapped.observations
                              if item.role == "osd_relative_height"), 13)
        self.assertEqual(normalized.to_dict()["normalization"]["status"], "partial")

    def test_confirmed_takeoff_zero_uses_source_relative_height_without_offset(self) -> None:
        ref = self.ref("FLY-0152-01.DAT", _osd_dat())
        base = next(item for item in DjiNeoAircraftParser().iter_records(
            AircraftSessionTarget("flight0152", (ref,)))
            if item.record_ref.record_kind == "dat.osd_general_data")
        height = next(item for item in base.parsed_snapshot.fields
                      if item.field_path == "osd_general_data.relative_height")
        ground = replace(base,
                         record_ref=replace(base.record_ref, record_kind="dat.fmu_fly_core",
                                            source_sequence=0, ticket=1_000_000),
                         parsed_snapshot=replace(base.parsed_snapshot,
                                                 fields=(replace(height,
                                                                 field_path="fmu_fly_core.flight_state",
                                                                 value=0),)))
        takeoff_osd = replace(base, record_ref=replace(base.record_ref,
                                                      source_sequence=1, ticket=1_100_000),
                              parsed_snapshot=replace(base.parsed_snapshot,
                                                      fields=tuple(replace(field, value=1)
                                                                   if field.field_path == height.field_path
                                                                   else field
                                                                   for field in base.parsed_snapshot.fields)))
        airborne = replace(ground,
                           record_ref=replace(ground.record_ref,
                                              source_sequence=2, ticket=1_100_000),
                           parsed_snapshot=replace(ground.parsed_snapshot,
                                                   fields=(replace(ground.parsed_snapshot.fields[0],
                                                                   value=2),)))
        flight = replace(base,
                         record_ref=replace(base.record_ref,
                                            source_sequence=3, ticket=1_200_000),
                         parsed_snapshot=replace(base.parsed_snapshot,
                                                 fields=tuple(replace(field, value=23)
                                                              if field.field_path == height.field_path
                                                              else field
                                                              for field in base.parsed_snapshot.fields)))
        collector = TakeoffOriginCollector((ref.file_id,))
        for item in (ground, takeoff_osd, airborne, flight):
            collector.observe(item)
        origins = collector.finish()
        self.assertIsNone(origins.for_record(takeoff_osd))
        self.assertFalse(any(field.field == "height_m" for field in
                             normalize_aircraft_record(map_aircraft_record(takeoff_osd),
                                                       origins=origins).fields))
        normalized = normalize_aircraft_record(map_aircraft_record(flight), origins=origins)
        field = next(field for field in normalized.fields if field.field == "height_m")
        self.assertEqual(field.value, 2.3)
        self.assertEqual(field.height_ref, "takeoff_relative")
        self.assertEqual(normalized.height_origin_record_id, takeoff_osd.record_ref.record_id)
        elapsed_record = replace(
            base,
            record_ref=replace(base.record_ref, record_kind="dat.fmu_fly_extend",
                               source_sequence=4, ticket=1_300_000),
            parsed_snapshot=replace(base.parsed_snapshot,
                                    fields=(replace(height,
                                                    field_path="fmu_fly_extend.in_air_time",
                                                    value_type="float", value=12.5),)),
        )
        elapsed_mapped = map_aircraft_record(elapsed_record)
        elapsed_normalized = normalize_aircraft_record(elapsed_mapped, origins=origins)
        self.assertEqual(next(item.value for item in elapsed_normalized.fields
                              if item.field == "flight_elapsed_s"), 12.5)
        from plugins.dji.neo.aircraft.contract_v4 import (mapping_document,
                                                            normalization_document)
        final = normalization_document(
            mapping_document(elapsed_mapped, "run", 0), elapsed_normalized,
            input_id="input", file_id="file", normalization_run_id="normalized",
            config_hash="config")
        position = next(item for item in final["records"]
                        if item["table"] == "time_position")
        self.assertEqual(position["values"]["flight_elapsed_s"], 12.5)
        self.assertIsNotNone(position["links"]["time_basis_ref"])

    def test_dat_clock_requires_consistent_anchor_sequence(self) -> None:
        ref = self.ref("FLY-0152-01.DAT", _gnss_dat())
        base = next(item for item in DjiNeoAircraftParser().iter_records(
            AircraftSessionTarget("flight0152", (ref,)))
            if item.record_ref.record_kind == "dat.gnss_general_data_0")
        anchors = []
        for index in range(16):
            local_ms = 100_000 + index * 200
            expected_utc = 1_792_387_900.34 + local_ms / 1000
            values = {"timestamp_0": local_ms}
            # UTC date and HHMMSS are encoded separately in the DAT record.
            from datetime import datetime, timezone
            wall = datetime.fromtimestamp(expected_utc, timezone.utc)
            values["utc_date_0"] = int(wall.strftime("%Y%m%d"))
            values["utc_time_0"] = int(wall.strftime("%H%M%S"))
            context = tuple(replace(field, value=values[field.field_path.rsplit(".", 1)[-1]])
                            for field in base.parsed_snapshot.context_inputs)
            source = replace(base.record_ref,
                             record_id=f"anchor-{index}",
                             source_sequence=index,
                             ticket=1_000_000 + index * 768_000,
                             locator=replace(base.record_ref.locator,
                                             byte_offset=10_000 + index * 100))
            anchors.append(replace(base, record_ref=source,
                                   parsed_snapshot=replace(base.parsed_snapshot,
                                                           context_inputs=context)))
        clock = build_dat_clock(anchors)
        self.assertEqual(len(clock.segments), 1)
        resolved = clock.resolve(anchors[7])
        self.assertIsNotNone(resolved)
        self.assertLess(abs(resolved.utc_s - (1_792_387_900.34 + 101.4)), .11)
        self.assertLessEqual(resolved.uncertainty_s, .11)
        normalized = normalize_aircraft_record(map_aircraft_record(anchors[7]), clock)
        self.assertEqual(next(field.quality for field in normalized.fields
                              if field.field == "sample_time_utc_s"), "valid")
        self.assertIsNone(clock.resolve(replace(anchors[7], record_ref=replace(
            anchors[7].record_ref, source_sequence=100,
            locator=replace(anchors[7].record_ref.locator, byte_offset=30_000)))))

    def test_dat_clock_discards_pre_fix_utc_and_recovers_after_ticket_step(self) -> None:
        from datetime import datetime, timezone

        ref = self.ref("FLY-0152-01.DAT", _gnss_dat())
        base = next(item for item in DjiNeoAircraftParser().iter_records(
            AircraftSessionTarget("flight0152", (ref,)))
            if item.record_ref.record_kind == "dat.gnss_general_data_0")
        wall_start = datetime(2026, 10, 19, 5, 18, 50, tzinfo=timezone.utc).timestamp()
        anchors = []
        for index in range(28):
            local_ms = 19_200 + index * 200
            satellite_count = 0 if index < 4 else 26
            wall = datetime.fromtimestamp(
                wall_start + (local_ms - 20_000) / 1000
                - (121 if satellite_count == 0 else 0), timezone.utc)
            values = {"utc_date_0": int(wall.strftime("%Y%m%d")),
                      "utc_time_0": int(wall.strftime("%H%M%S")),
                      "timestamp_0": local_ms}
            context = tuple(replace(field, value=values[field.field_path.rsplit(".", 1)[-1]])
                            for field in base.parsed_snapshot.context_inputs)
            fields = tuple(replace(field, value=satellite_count)
                           if field.field_path == "gnss_general_data_0.total_svs_num_0"
                           else field for field in base.parsed_snapshot.fields)
            ticket = 10_000_000 + local_ms * 3840 + (84 * 3840 if index >= 16 else 0)
            source = replace(base.record_ref, record_id=f"gnss-{index}",
                             source_sequence=index, ticket=ticket,
                             locator=replace(base.record_ref.locator,
                                             byte_offset=10_000 + index * 100))
            anchors.append(replace(base, record_ref=source,
                                   parsed_snapshot=replace(base.parsed_snapshot,
                                                           fields=fields, context_inputs=context)))
        clock = build_dat_clock(anchors)
        self.assertEqual(len(clock.segments), 2)
        self.assertIsNone(clock.resolve(anchors[2]))
        self.assertIsNotNone(clock.resolve(anchors[8]))
        self.assertIsNotNone(clock.resolve(anchors[22]))

    def test_crc_verified_split_frame_keeps_two_linked_source_fragments(self) -> None:
        header = _osd_dat()[:256]
        frame = _frame(2096, bytes(range(72)))
        first = self.ref("FLY-0152-01.DAT", header + _frame(1234, b"a") + frame[:31])
        second = self.ref("FLY-0152-02.DAT", header + frame[31:] + _frame(1235, b"b"))
        records = list(DjiNeoAircraftParser().iter_records(
            AircraftSessionTarget("flight0152", (first, second))))
        fragments = [item for item in records
                     if item.record_ref.record_kind == "dat.segment_fragment"]
        self.assertEqual(len(fragments), 2)
        self.assertEqual([item.record_ref.locator.byte_length for item in fragments], [31, 53])
        self.assertEqual({item.record_ref.record_type for item in fragments}, {2096})
        self.assertEqual(len({item.record_ref.continuation_key for item in fragments}), 1)
        self.assertTrue(all(item.parsed_snapshot.parse_status == "ok" for item in fragments))
        self.assertFalse(any(item.record_ref.record_kind == "dat.invalid_span"
                             for item in records))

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
        reasons = {item.field_path: item.reason_code for item in box.unmapped_fields}
        self.assertEqual(reasons["boxes.count"], "SOURCE_METADATA")
        self.assertEqual(reasons["boxes.items[0].center.y"], "SOURCE_MISSING")
        self.assertEqual(reasons["boxes.items[0].size.h"], "SOURCE_MISSING")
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
        unmapped = next(item for item in mapped.unmapped_fields
                        if item.field_path == "osd_general_data.longtitude")
        self.assertEqual(unmapped.reason_code, "SOURCE_READ_ERROR")
        self.assertEqual(unmapped.error_refs, error_field.error_refs)
        self.assertEqual(unmapped.locator, error_field.locator)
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

    def test_explicit_null_with_rule_stays_a_null_observation(self) -> None:
        ref = self.ref("FLY-0152-01.DAT", _osd_dat())
        target = AircraftSessionTarget("flight0152", (ref,))
        parsed = next(item for item in DjiNeoAircraftParser().iter_records(target)
                      if item.record_ref.record_kind == "dat.osd_general_data")
        original = parsed.parsed_snapshot.fields[0]
        null_field = replace(original, value=None, presence="explicit_null")
        snapshot = replace(parsed.parsed_snapshot,
                           fields=(null_field,) + parsed.parsed_snapshot.fields[1:])
        mapped = map_aircraft_record(replace(parsed, parsed_snapshot=snapshot))
        observation = next(item for item in mapped.observations
                           if item.common_field == "raw_longitude")
        self.assertIsNone(observation.source_field.value)
        self.assertEqual(observation.source_field.presence, "explicit_null")
        self.assertIsNone(observation.to_dict()["source_field"]["value"])

    def test_warning_time_is_mapped_as_raw_event_context(self) -> None:
        from plugins.dji.neo.aircraft.contracts import from_aircraft_record
        ref = self.ref("focus_track.log", b"354.832 WARN  kTargetBoxInvalid\n")
        raw = next(iter_log_records(ref, "flight0152", "focus_track"))
        mapped = map_aircraft_record(from_aircraft_record(raw))
        values = {(item.common_field, item.role): item.source_field.value
                  for item in mapped.observations}
        self.assertEqual(values[("warning_event", "warning")], "kTargetBoxInvalid")
        self.assertEqual(values[("warning_event", "raw_time")], "354.832")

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
