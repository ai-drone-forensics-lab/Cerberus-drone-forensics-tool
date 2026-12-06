"""Check firmware-scoped packet and sample producer evidence."""

from copy import deepcopy
import hashlib
import unittest
from unittest.mock import patch
from uuid import uuid4

from cerberus_engine.mapping.models import MappingSource
from cerberus_engine.mapping.records import RecordMapper
from cerberus_engine.normalization.runtime import Normalizer
from cerberus_engine.parsing.models import ParsedRecord, ParseExecution
from plugins.hover_x1_pro.parsing.common import field
from plugins.hover_x1_pro.mapping import map_record
from plugins.hover_x1_pro.normalization import rules_for
from plugins.hover_x1_pro.normalization.realtime_basis import (
    RealtimeClockDefinition, build_packet_clock_overrides, build_sample_overrides, build_realtime_config,
    prepare_realtime_clock, prepare_realtime_sample,
)


def producer(sample=False):
    blob = b"synthetic reviewed producer"
    digest = hashlib.sha256(blob).hexdigest()
    with patch("plugins.hover_x1_pro.normalization.realtime_basis." + ("_CAPTAIN" if sample else "_BINARY"), digest):
        return (prepare_realtime_sample if sample else prepare_realtime_clock)(blob, registered_sha256=digest)


def mapped_rows(version="ZZ_IMG_H141A_V8.4.15", *, platform="ios", sample_count=1, positions=False, packet_timestamp=None):
    mapper = RecordMapper(map_record, run_id=uuid4(), mapping_version="hover-common-v2", parser_version="test")
    input_id, file_id = uuid4(), uuid4()
    execution = ParseExecution("hover.x1_pro." + platform + ".app_log", "1", "hover_x1_pro", "0.2.2", "hover-raw-v3",
                               "cerberus-parsed-record-draft-v1", manufacturer="Hover", model="Hover X1 Pro")

    def mapped(kind, message, values, line):
        if platform == "android":
            kind = "android_message" if kind == "ios_message" else kind
            message = message.replace("H130PB", "")
            values = tuple((path.replace("H130PB", ""), value) for path, value in values)
        locator = {"kind": "text", "line": line, "byte_offset": line * 100, "byte_length": 100}
        raw = ParsedRecord(uuid4(), uuid4(), input_id, file_id, kind,
            tuple(field(path, value, locator) for path, value in values), locator, "hover-raw-v3", platform=platform,
            context={"structure": {"message_kind": message}}, execution=execution)
        row = mapper.map(raw, MappingSource("Library/Caches/Logs/example.log", "a" * 64))
        source = {"source_input_ref": input_id.hex, "source_file_ref": file_id.hex, "run_id": row["run_id"],
            "record_id": row["record_ref"]["record_id"], "profile_id": row["profile_id"],
            "profile_revision": row["profile_revision"], "snapshot_id": row["record_ref"]["snapshot_id"],
            "observation_id": None, "path": None}
        return row, source

    version_row = mapped("ios_message", "H130PBRpcResponse",
        (("H130PBRpcResponse.get_activate_state_response.sw_version", version),), 1)
    packet = mapped("realtime_packet", "H130PBFlightRealtimeLog",
        (("H130PBFlightRealtimeLog.boot_timestamp", 165394),) +
        ((("H130PBFlightRealtimeLog.timestamp", packet_timestamp),) if packet_timestamp is not None else ()), 2)
    samples = [mapped("realtime_sample", "H130PBFlightRealtimeLog", tuple(
        ("H130PBFlightRealtimeLog.realtime_info[0]." + key, value) for key, value in
        (("timestamp", 1791959235714), ("roll", 0.1), ("pitch", -0.2), ("yaw", 0.3), ("heading", 170.0),
         ("motors_rpm[0]", 21000)) + (("position_e.type", "POSITION_TYPE_GPS"),
         ("position_e.x", 37.5), ("position_e.y", 127.0), ("position_e.z", 100.0),
         ("position_f.type", "POSITION_TYPE_NED"), ("position_f.x", 1.0), ("position_f.y", 2.0),
         ("position_f.z", -3.0), ("gps_status", "FC_GPS_GOOD")) * positions),
         3 + index) for index in range(sample_count)]
    return version_row, packet, *samples


class HoverRealtimeBasisTests(unittest.TestCase):
    def test_packet_wall_clock_is_bound_without_replacing_sample_time(self):
        pairs = mapped_rows(packet_timestamp=1791959236999)
        config = build_realtime_config(pairs, packet_definition=producer(), sample_definition=producer(True))
        normalizer = Normalizer(rules_for, run_id=uuid4(), version="test", config=config)
        for row, source in pairs:
            normalizer.register_evidence(row, source)
        normalizer.seal_evidence()
        result = normalizer.normalize(pairs[1][0], source_ref=pairs[1][1])
        utc = [r["values"]["sample_time_utc_s"] for r in result["normalization"]["records"] if "sample_time_utc_s" in r["values"]]
        self.assertEqual(utc, [1791959236.999])
        packet_bases = result["normalization"]["bases"]
        boot_basis, = [b for b in packet_bases if b["time_basis"] == "relative"]
        self.assertTrue(boot_basis["uncertainty"]["clock"]["id"].startswith("hover.packet-monotonic:"))
        self.assertEqual(boot_basis["definition"]["source_definition"]["clock_scope"]["kind"], "observed_boot_interval")
        wall_basis, = [b for b in packet_bases if b["time_basis"] == "UTC"]
        self.assertIn("clock_scope", wall_basis["definition"]["source_definition"])
        self.assertEqual(wall_basis["uncertainty"]["source_boot_interval"]["clock_id"], boot_basis["uncertainty"]["clock"]["id"])
        sample = normalizer.normalize(pairs[2][0], source_ref=pairs[2][1])
        self.assertEqual([r["values"]["sample_time_utc_s"] for r in sample["normalization"]["records"] if "sample_time_utc_s" in r["values"]], [1791959235.714])

    def test_gps_and_source_local_values_are_kept_in_separate_compatible_rows(self):
        from cerberus_engine.normalization.routing import CommonRecordRouter
        from plugins.hover_x1_pro.normalization.project_basis import build_hover_normalization_config
        pairs = mapped_rows(positions=True)
        config = build_hover_normalization_config(pairs, packet_definition=producer(), sample_definition=producer(True))
        router = CommonRecordRouter(rules_for, run_id=uuid4(), version="test", config=config)
        for row, source in pairs:
            router.register_evidence(row, source)
        router.seal_evidence()
        row, source = pairs[-1]
        routed = router.route(row, source_ref=source)
        values = {key: value for result in routed.common_records for key, value in result["values"].items()}
        self.assertEqual(values["height_m"], 0.0)
        self.assertEqual(values["position_z_m"], 3.0)
        self.assertEqual(values["latitude_deg"], 37.5)
        self.assertFalse(routed.row["normalization"]["issues"])

    def test_android_uses_the_same_reviewed_producer_without_ios_field_names(self):
        pairs = mapped_rows(platform="android")
        config = build_realtime_config(pairs, packet_definition=producer(), sample_definition=producer(True))
        self.assertEqual(len(config["overrides"]), 7)
        self.assertTrue(all(item["source_field"].startswith("FlightRealtimeLog.") for item in config["overrides"]))
        normalizer = Normalizer(rules_for, run_id=uuid4(), version="test", config=config)
        for row, source in pairs:
            normalizer.register_evidence(row, source, target_status="parsed")
        normalizer.seal_evidence()
        result = normalizer.normalize(*pairs[-1][:1], source_ref=pairs[-1][1], target_status="parsed")
        self.assertEqual(result["normalization"]["status"], "completed")

    def test_static_sample_definitions_are_coalesced_without_merging_packet_clocks(self):
        pairs = mapped_rows(sample_count=2)
        config = build_realtime_config(pairs, packet_definition=producer(), sample_definition=producer(True))
        self.assertEqual(len(config["overrides"]), 7)
        normalizer = Normalizer(rules_for, run_id=uuid4(), version="test", config=config)
        for row, source in pairs:
            normalizer.register_evidence(row, source, target_status="parsed")
        normalizer.seal_evidence()
        for row, source in pairs[-2:]:
            self.assertEqual(normalizer.normalize(row, source_ref=source, target_status="parsed")["normalization"]["status"], "completed")

    def test_unknown_or_changed_producer_is_rejected(self):
        for prepare in (prepare_realtime_clock, prepare_realtime_sample):
            with self.subTest(prepare=prepare.__name__), self.assertRaises(ValueError):
                prepare(b"unknown", registered_sha256=hashlib.sha256(b"unknown").hexdigest())
        with self.assertRaises(ValueError):
            build_packet_clock_overrides(RealtimeClockDefinition(), {}, {}, version_evidence=({}, {}))

    def test_packet_clock_is_normalized_with_its_own_evidence(self):
        version, packet, _ = mapped_rows()
        row, source = packet
        before = deepcopy(row)
        config = build_packet_clock_overrides(producer(), row, source, version_evidence=version)
        normalizer = Normalizer(rules_for, run_id=uuid4(), version="test", config=config)
        for evidence in (version, packet):
            normalizer.register_evidence(*evidence, target_status="parsed")
        normalizer.seal_evidence()
        result = normalizer.normalize(row, source_ref=source, target_status="parsed")
        self.assertEqual(result["normalization"]["status"], "completed")
        self.assertEqual(row, before)
        self.assertFalse(config["overrides"][0]["source_definition"]["suspend_time_included"])

    def test_sample_uses_child_timestamp_and_independent_angle_units(self):
        version, packet, sample = mapped_rows()
        row, source = sample
        config = build_sample_overrides(producer(True), row, source, version_evidence=version)
        self.assertEqual(len(config["overrides"]), 6)
        normalizer = Normalizer(rules_for, run_id=uuid4(), version="test", config=config)
        for evidence in (version, packet, sample):
            normalizer.register_evidence(*evidence, target_status="parsed")
        normalizer.seal_evidence()
        result = normalizer.normalize(row, source_ref=source, target_status="parsed")
        self.assertEqual(result["normalization"]["status"], "completed")
        self.assertTrue(all("realtime_info[0]" in item["source_field"] for item in config["overrides"]))
        self.assertEqual(next(item["parameters"]["source_unit"] for item in config["overrides"]
                              if item["common_field"] == "heading"), "deg")
        values = {key: value for record in result["normalization"]["records"] for key, value in record["values"].items()}
        self.assertEqual(values["sample_time_utc_s"], 1791959235.714)
        self.assertAlmostEqual(values["roll_deg"], 5.729577951308233)
        self.assertAlmostEqual(values["pitch_deg"], -11.459155902616466)
        self.assertAlmostEqual(values["yaw_deg"], 17.188733853924695)
        self.assertEqual(values["heading_deg"], 170.0)
        self.assertEqual(values["motor_rpm_json"], 21000)

    def test_other_firmware_file_and_source_index_are_rejected(self):
        for problem in ("firmware", "file", "hash", "index"):
            with self.subTest(problem=problem):
                version, packet, _ = mapped_rows(version="other" if problem == "firmware" else "ZZ_IMG_H141A_V8.4.15")
                if problem == "file":
                    version[1]["source_file_ref"] = uuid4().hex
                elif problem == "hash":
                    version[0]["record_ref"]["source"]["source_sha256"] = "b" * 64
                elif problem == "index":
                    packet[1]["record_id"] = str(uuid4())
                with self.assertRaises(ValueError):
                    build_packet_clock_overrides(producer(), *packet, version_evidence=version)

    def test_packet_and_child_producers_cannot_be_interchanged(self):
        version, packet, sample = mapped_rows()
        with self.assertRaises(ValueError):
            build_packet_clock_overrides(producer(), *sample, version_evidence=version)
        with self.assertRaises(ValueError):
            build_sample_overrides(producer(True), *packet, version_evidence=version)

    def test_bundle_resolves_original_version_without_manual_record_numbers(self):
        pairs = mapped_rows()
        base = {"overrides": []}
        config = build_realtime_config(iter(reversed(pairs)), packet_definition=producer(),
            sample_definition=producer(True), base_config=base)
        self.assertEqual(len(config["overrides"]), 7)
        self.assertEqual(base, {"overrides": []})

    def test_profile_units_do_not_invent_a_firmware_proof_for_unknown_versions(self):
        for supplied_version in (False, True):
            with self.subTest(supplied_version=supplied_version):
                pairs = mapped_rows(version="unsupported-firmware")
                selected = pairs if supplied_version else pairs[1:]
                config = build_realtime_config(selected, packet_definition=producer(), sample_definition=producer(True))
                self.assertEqual(config["overrides"], [])
                normalizer = Normalizer(rules_for, run_id=uuid4(), version="test", config=config)
                for evidence in pairs:
                    normalizer.register_evidence(*evidence, target_status="parsed")
                normalizer.seal_evidence()
                for row, source in pairs[1:]:
                    result = normalizer.normalize(row, source_ref=source, target_status="parsed")
                    self.assertEqual(result["normalization"]["status"],
                                     "completed" if row["record_ref"]["record_kind"] == "realtime_packet" else "partial")
                    for record in result["normalization"]["records"]:
                        for column, quality in record["quality"].items():
                            if column == "motor_rpm_json":
                                self.assertIsNone(record["values"][column])
                                self.assertEqual(quality["reason_code"], "NORMALIZATION_UNIT_UNCONFIRMED")
                            else:
                                self.assertIsNotNone(record["values"][column])
                                self.assertEqual(quality["status"], "valid")
                            self.assertNotIn("source_definition", quality["context"])

    def test_absent_producer_definitions_do_not_abort_or_accept_unverified_objects(self):
        pairs = mapped_rows()
        self.assertEqual(build_realtime_config(pairs), {"overrides": []})
        with self.assertRaisesRegex(ValueError, "verified realtime producer"):
            build_realtime_config(pairs, packet_definition=RealtimeClockDefinition())


if __name__ == "__main__":
    unittest.main()
