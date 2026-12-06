"""Check reviewed units, mixed media subjects, and guarded frame alignment."""

from copy import deepcopy
from dataclasses import replace
import hashlib
import math
import unittest
from unittest.mock import patch
from uuid import uuid4

from test_hover_mapping_aircraft import record, raw
from cerberus_engine.mapping.models import MappingSource
from cerberus_engine.mapping.records import RecordMapper
from cerberus_engine.normalization.conversions import ConversionError
from cerberus_engine.normalization.routing import CommonRecordRouter
from plugins.hover_x1_pro.mapping import map_record
from plugins.hover_x1_pro.normalization import rules_for
from plugins.hover_x1_pro.normalization.project_basis import build_hover_normalization_config
from plugins.hover_x1_pro.normalization.source_definitions import verify_source_bytes
from plugins.hover_x1_pro.normalization.firmware_basis import (HASHES, bind_mapper, bind_source,
    bind_media_source, build_firmware_config, local_position_to_ne, prepare_firmware)


class HoverFirmwareBasisTests(unittest.TestCase):
    def setUp(self):
        self.blobs = {name: ("reviewed " + name).encode() for name in HASHES}
        hashes = {name: hashlib.sha256(blob).hexdigest() for name, blob in self.blobs.items()}
        patcher = patch.dict(HASHES, hashes)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.definition = prepare_firmware({name: (blob, hashes[name]) for name, blob in self.blobs.items()})
        self.version = b"deb version: 8.0.503\n[captain2]: 002b445bb build\n[ffc]: 192605056 build\n"
        patcher = patch("plugins.hover_x1_pro.normalization.firmware_basis.VERSION_HASH", hashlib.sha256(self.version).hexdigest())
        patcher.start()
        self.addCleanup(patcher.stop)

    def prepare(self, original):
        blob = b"registered sample bytes"
        target = verify_source_bytes(input_source_id=original.input_source_id, file_id=original.file_ref,
            content=blob, registered_sha256=hashlib.sha256(blob).hexdigest(), logical_path="143/sample", source_group="143")
        version = verify_source_bytes(input_source_id=original.input_source_id, file_id=uuid4(),
            content=self.version, registered_sha256=hashlib.sha256(self.version).hexdigest(),
            logical_path="143/bin/hover.version", kind="session_version", source_group="143")
        binding = bind_source(self.definition, target, version)
        mapper = RecordMapper(bind_mapper(self.definition, (binding,), map_record), run_id=uuid4(),
            parser_version="test", mapping_version="test")
        row = mapper.map(original, MappingSource(target.logical_path, target.sha256))
        source = {"source_input_ref": original.input_source_id.hex, "source_file_ref": original.file_ref.hex,
            "run_id": row["run_id"], "record_id": row["record_ref"]["record_id"], "profile_id": row["profile_id"],
            "profile_revision": "1", "snapshot_id": row["record_ref"]["snapshot_id"], "observation_id": None, "path": None}
        return row, source, binding

    def route(self, original):
        row, source, binding = self.prepare(original)
        before = deepcopy(row)
        config = build_hover_normalization_config(((row, source),), firmware_definition=self.definition,
                                                  firmware_bindings=(binding,))
        router = CommonRecordRouter(rules_for, run_id=uuid4(), version="test", config=config)
        router.register_evidence(row, source)
        router.seal_evidence()
        result = router.route(row, source_ref=source)
        self.assertEqual(row, before)
        return result

    def test_ulog_angles_are_degrees_and_vertical_speed_is_up_positive(self):
        original = record("ulog_sample", tuple(raw(k, v) for k, v in
            (("roll", 10.0), ("pitch", -20.0), ("yaw", 90.0), ("velocity_x", -1.0),
             ("velocity_y", 2.0), ("velocity_z", 3.0))), profile="ffc_drone_fusion", locator={"dataset": "drone_fusion"})
        result = self.route(original)
        values = {k: v for row in result.common_records for k, v in row["values"].items()}
        self.assertEqual(values["yaw_deg"], 90.0)
        self.assertEqual(values["roll_deg"], 10.0)
        self.assertEqual(values["velocity_x_m_s"], -1.0)
        self.assertEqual(values["velocity_z_m_s"], -3.0)
        self.assertEqual(result.row["normalization"]["status"], "completed")

    def test_waypoint_clock_and_yaw_use_their_own_units(self):
        original = record("waypoint", (raw("t", 1250), raw("yaw", math.pi / 2)), profile="waypoint")
        result = self.route(original)
        values = {k: v for row in result.common_records for k, v in row["values"].items()}
        self.assertEqual(values["boot_elapsed_s"], 1.25)
        self.assertAlmostEqual(values["yaw_deg"], 90.0)

    def test_media_source_two_speed_is_controller_groundspeed_and_height_is_aircraft_hmsl(self):
        original = record("trajectory_sample", tuple(raw("__parsed.trajectory." + k, v) for k, v in
            (("source", 2), ("latitude", 37.0), ("longitude", 127.0), ("altitude", 150.0),
             ("flight_speed", 2.5), ("utc_time", 1792387095000))), profile="trajectory")
        result = self.route(original)
        rows = result.common_records
        speed = next(row for row in rows if "horizontal_speed_m_s" in row["values"])
        height = next(row for row in rows if "height_m" in row["values"])
        self.assertEqual(speed["values"]["horizontal_speed_m_s"], 2.5)
        self.assertEqual(speed["quality"]["horizontal_speed_m_s"]["context"]["source_subject"], "controller_gnss")
        self.assertEqual(height["values"]["height_m"], 150.0)
        self.assertEqual(height["values"]["height_ref"], "msl")
        basis=next(b for b in result.common_bases if b['kind']=='height')
        self.assertEqual(basis['definition']['origin_kind'],'gnss_hmsl')
        self.assertEqual(height["quality"]["height_m"]["context"]["source_subject"], "aircraft")
        gps = next(row for row in rows if "latitude_deg" in row["values"])
        self.assertEqual(gps["values"]["latitude_deg"], 37.0)
        self.assertEqual(gps["quality"]["latitude_deg"]["status"], "preserved")
        self.assertEqual(gps["quality"]["latitude_deg"]["coordinate_frame"], "GNSS_NATIVE")
        self.assertEqual(gps["quality"]["latitude_deg"]["context"]["datum_status"], "unverified")

    def test_media_flight_and_recording_clocks_do_not_share_a_basis(self):
        original = record("trajectory_sample", tuple(raw("__parsed.trajectory." + k, v) for k, v in
            (("source", 1), ("utc_time", 1792387095000), ("flight_time", 10), ("presentation_time", 1250))), profile="trajectory")
        result = self.route(original)
        values = {k: v for row in result.common_records for k, v in row["values"].items()}
        self.assertEqual(values["flight_elapsed_s"], 10)
        self.assertEqual(values["log_elapsed_s"], 1.25)
        references = [row["links"]["time_basis_ref"] for row in result.common_records]
        self.assertEqual(len(set(references)), 3)
        self.assertFalse(result.row["normalization"]["issues"])

    def test_source_one_3d_speed_is_not_mapped_to_horizontal_speed(self):
        original = record("trajectory_sample", (raw("__parsed.trajectory.source", 1),
            raw("__parsed.trajectory.flight_speed", 5.0)), profile="trajectory")
        row, _, _ = self.prepare(original)
        self.assertFalse(any(obs["common_field"] == "horizontal_speed" for obs in row["observations"]))
        self.assertEqual([field["value"] for section in ("fields", "captures", "auxiliary")
                          for field in row["parsed_snapshot"][section]
                          if field["field_path"] == "__parsed.trajectory.flight_speed"], [5.0])
        self.assertTrue(row["issues"])

    def test_proof_cannot_be_forged_or_borrowed_from_another_session(self):
        with self.assertRaises(ValueError):
            prepare_firmware({name: (b"changed", HASHES[name]) for name in HASHES})
        with self.assertRaises(ValueError):
            build_firmware_config({}, ())
        original = record("waypoint", (raw("t", 100),), profile="waypoint")
        row, source, binding = self.prepare(original)
        with self.assertRaises(ValueError):
            build_firmware_config(self.definition, ((row, {**source, "source_input_ref": uuid4().hex}),), bindings=(binding,))

    def test_media_session_link_requires_the_recording_uuid_and_verified_log_bytes(self):
        original = record("trajectory_sample", (), profile="trajectory")
        _, _, binding = self.prepare(original)
        source = verify_source_bytes(input_source_id=original.input_source_id, file_id=uuid4(), content=b"csv",
            registered_sha256=hashlib.sha256(b"csv").hexdigest(), logical_path="HOVER_X1PRO_0111-abcd-1234.csv")
        blob = b'HOVER_X1PRO_0111.mp4 file_uuid { uuid: "abcd-1234" }'
        log = verify_source_bytes(input_source_id=original.input_source_id, file_id=uuid4(), content=blob,
            registered_sha256=hashlib.sha256(blob).hexdigest(), logical_path="143/control_engine.log", source_group="143")
        linked = bind_media_source(self.definition, source, binding.version, log, blob)
        self.assertEqual(linked.association["recording_uuid"], "abcd-1234")
        with self.assertRaises(ValueError):
            bind_media_source(self.definition, source, binding.version, log, b"changed")

    def test_alignment_uses_negative_rotation_and_requires_actual_anchors(self):
        self.assertEqual(tuple(round(v, 8) for v in local_position_to_ne(2, 0, delta_rad=math.pi / 2,
            local_anchor=(1, 0), ne_anchor=(10, 20), orientation_valid=True, same_segment=True)), (10, 19))
        for valid, segment, anchor in ((False, True, (1, 0)), (True, False, (1, 0)), (True, True, None)):
            with self.assertRaises(ConversionError):
                local_position_to_ne(2, 0, delta_rad=0, local_anchor=anchor, ne_anchor=(10, 20),
                    orientation_valid=valid, same_segment=segment)
