from base64 import b64encode
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from plugins.fimi_x8_se.normalization import (
    BOX_ATTITUDE, BOX_POSITION, FC_HEART, FC_POSITION, MEDIA, PLAYBACK_RELAY, RELAY,
    SCHEMA, SETTING, normalize_jsonl, normalize_records,
)
from plugins.fimi_x8_se.mapping_rules import RECORD_KINDS, RULES
from plugins.fimi_x8_se.physical_evidence import PhysicalEvidence


def parsed(name, value, *, encoding="native", offset=8, length=4, semantics=None):
    return {"field_path": name, "value_type": type(value).__name__, "field_status": "ok",
            "presence": "present", "value_encoding": encoding, "value": value,
            "locator": {"offset": offset, "length": length}, "source_semantics": semantics or {}}


def mapped(platform, row_kind, file, sequence, fields, bindings=(), *, scope="app-one",
           label="2026-11-01T12:00:00", run="mapping-run"):
    evidence = {"source_input_ref": f"{platform}-evidence", "file_entry_id": file,
                "path": file, "offset": 64 * sequence, "length": 64}
    if platform == "aircraft":
        profile = "sd_media" if row_kind == MEDIA else "blackbox"
    elif row_kind == SETTING:
        profile = "setting"
    elif row_kind == RELAY:
        profile = "additional_log"
    else:
        profile = "playback"
    layout_types = {"app_record_time_ms": "uint64 LE", "relay_body": "bytes"}
    for rule in RULES[f"{platform}.{profile}"].get(row_kind, ()):
        layout_types.update(rule.inputs)
    fields = deepcopy(fields)
    for field in fields:
        field["locator"]["offset"] += evidence["offset"]
        if field["field_path"] in layout_types:
            field["value_type"] = layout_types[field["field_path"]]
    observations = []
    for index, (key, *names) in enumerate(bindings):
        sources = [next(field for field in fields if field["field_path"] == name) for name in names]
        values = [field["value"] for field in sources]
        observations.append({
            "observation_id": f"obs-{index}", "common_field": key, "role": f"state_sample.{key}",
            "mapping_rule_id": "test.rule", "mapping_condition_id": "test.condition",
            "mapping_status": "mapped", "presence": "present",
            "raw_type": sources[0]["value_type"] if len(sources) == 1 else "array",
            "raw_value_encoding": sources[0]["value_encoding"] if len(sources) == 1 else "native",
            "raw_value": values[0] if len(values) == 1 else values, "source_fields": sources,
            "source_semantics": {}, "context_refs": [],
        })
    return {
        "schema_version": SCHEMA, "manufacturer": "FIMI", "model": "X8 SE 2022 V2",
        "platform": platform, "run_id": run, "record_seq": sequence,
        "profile_id": f"fimi.x8_se_2022_v2.{platform}.{profile}", "profile_revision": "1",
        "parser_version": "1", "mapping_version": "1",
        "record_ref": {
            "record_id": f"{file}.{sequence}", "source_sequence": sequence,
            "record_kind": RECORD_KINDS.get(row_kind, "raw_record"),
            "structure": {"record_structure": row_kind, "app_evidence_scope": scope,
                          "recording_label": label, "file_complete": True},
            "source": {"source_file": file}, "decoded": None, "decoder": None,
            "locator_space": "source", "locator": evidence,
            "parent_record_id": None, "session_id": None, "boot_id": None,
            "schema_hash": None, "snapshot_id": None, "snapshot": None,
        },
        "parsed_snapshot": {"fields": fields, "captures": [], "auxiliary": [],
                            "context_inputs": [], "parse_status": "ok", "errors": []},
        "observations": observations, "analysis_observations": [],
        "mapping_status": "mapped" if observations else "unmapped",
        "issues": [], "normalization": None,
    }


def body(value):
    return parsed("relay_body", b64encode(b"\x0e\x05" + bytes([value]) * 5).decode("ascii"),
                  encoding="binary_base64", offset=24, length=7)


def playback(platform, sequence, elapsed, payload, **kwargs):
    return mapped(platform, PLAYBACK_RELAY, "playback", sequence,
                  [parsed("경과시간", elapsed), body(payload)],
                  [("raw_log_elapsed", "경과시간")], **kwargs)


def relay(platform, sequence, time, payload, file="relay", **kwargs):
    return mapped(platform, RELAY, file, sequence,
                  [parsed("app_record_time_ms", time, length=8), body(payload)], **kwargs)


def internally_decoded(row):
    row["profile_id"] += "_encrypted"
    ref = row["record_ref"]
    ref["structure"].update(record_index=ref["source_sequence"], internal_decode={
        "decoder_name": f"fimi-{row['platform']}-flight-log", "decoder_version": "1",
        "output_sha256": "a" * 64, "record_length": 48, "ciphertext_reproduced": True,
    })
    for field in row["parsed_snapshot"]["fields"]:
        original = field["locator"]
        field["locator"] = {"basis": "decoded_record",
                            "relative_byte_offset": original["offset"] - ref["locator"]["offset"],
                            "relative_byte_length": original["length"]}
    return row


def result(row):
    return row["normalization"]["records"][0]


class FimiNormalizationTest(unittest.TestCase):
    def test_mobile_on_ground_only_uses_reviewed_original_sequences(self):
        digest = "b" * 64
        rows = []
        for number in range(4):
            row = internally_decoded(mapped(
                "android", FC_HEART, "playback", number, [parsed("flightPhase", 2)],
                [("flight_state", "flightPhase")],
            ))
            row["record_ref"]["source"]["source_sha256"] = digest
            rows.append(row)
        rows[3]["record_ref"]["source"]["source_sha256"] = "c" * 64
        scope = {"profile_id": rows[0]["profile_id"], "profile_revision": "1", "source_sha256": digest,
                 "evidence_id": "box-ground-review", "evidence_sha256": "d" * 64}
        proofs = (PhysicalEvidence("box_grounded", **scope, source_sequences=(0, 3)),
                  PhysicalEvidence("box_airborne", **scope, source_sequences=(1,)))

        normalized = list(normalize_records(rows, physical_evidence=proofs))
        for row, status in zip(normalized[:2], (1, 0), strict=True):
            self.assertEqual(result(row)["values"], {"on_ground": status})
            self.assertEqual(result(row)["quality"]["on_ground"]["context"], {
                "raw_flight_phase": 2,
                "box_ground_evidence": {"evidence_id": "box-ground-review", "evidence_sha256": "d" * 64},
            })
        self.assertTrue(all(not row["normalization"]["records"] for row in normalized[2:]))
        self.assertTrue(all(not row["normalization"]["records"] for row in normalize_records(rows)))
        with self.assertRaisesRegex(ValueError, "Conflicting FIMI on-ground evidence"):
            list(normalize_records(rows, physical_evidence=(
                proofs[0], PhysicalEvidence("box_airborne", **scope, source_sequences=(0,)),
            )))

    def test_mobile_speed_and_ios_heading_group_into_behavior(self):
        speed = {"unit": "0.01 m/s"}
        android = mapped(
            "android", FC_POSITION, "android.playback", 0,
            [parsed("경과시간", 1000), parsed("groupSpeed", 0, semantics=speed),
             parsed("headingAngle", 187, semantics={"unit": "0.1 deg", "usage": "aircraft_map_marker"})],
            [("raw_log_elapsed", "경과시간"), ("horizontal_speed", "groupSpeed"), ("heading", "headingAngle")],
        )
        ios = mapped(
            "ios", FC_POSITION, "ios.playback", 0,
            [parsed("경과시간", 1500), parsed("groundSpeed", 167, semantics=speed),
             parsed("headingAngle", -1610, semantics={"unit": "0.1 deg", "reference": "true_north"})],
            [("raw_log_elapsed", "경과시간"), ("horizontal_speed", "groundSpeed"), ("heading", "headingAngle")],
        )
        rows = list(normalize_records([android, ios]))
        results = [{item["table"]: item for item in row["normalization"]["records"]} for row in rows]
        android_behavior, ios_behavior = (item["behavior"] for item in results)
        self.assertEqual(android_behavior["values"], {"horizontal_speed_m_s": 0.0, "heading_deg": None})
        self.assertEqual(android_behavior["quality"]["heading_deg"]["reason_code"],
                         "FIMI_HEADING_REFERENCE_UNCONFIRMED")
        self.assertEqual(ios_behavior["values"], {"horizontal_speed_m_s": 1.67, "heading_deg": -161.0})
        self.assertEqual(ios_behavior["quality"]["heading_deg"]["context"]["reference"], "true_north")
        self.assertEqual(ios_behavior["quality"]["heading_deg"]["source_refs"][0]["path"], "/observations/2")
        self.assertEqual(results[1]["time_position"]["values"], {"log_elapsed_s": 1.5})
        self.assertEqual(results[1]["time_position"]["occurrence"], ios_behavior["occurrence"])
        self.assertEqual([{**row, "normalization": None} for row in rows], [android, ios])

    def test_mobile_motion_requires_profile_units_and_nonnegative_horizontal_speed(self):
        def speed(raw, unit):
            return mapped("android", FC_POSITION, "playback", 0,
                          [parsed("groupSpeed", raw, semantics={"unit": unit})],
                          [("horizontal_speed", "groupSpeed")])

        wrong_unit, negative, invalid_type = [result(row) for row in normalize_records([
            speed(100, "m/s"), speed(-1, "0.01 m/s"), speed(32768, "0.01 m/s")
        ])]
        for output, reason in zip((wrong_unit, negative, invalid_type), (
            "SOURCE_SEMANTICS_CONFLICT", "FIMI_NEGATIVE_HORIZONTAL_SPEED", "FIMI_INVALID_MOTION_VALUE"
        ), strict=True):
            self.assertIsNone(output["values"]["horizontal_speed_m_s"])
            self.assertEqual(output["quality"]["horizontal_speed_m_s"]["reason_code"], reason)

    def test_wgs84_and_vertical_proofs_apply_only_to_the_registered_original(self):
        def sport(file, sha, *, crs=None, platform="ios", sequence=0):
            fields = [parsed("latitude", 37.25, semantics={"unit": "deg", "crs": crs}),
                      parsed("longitude", 127.5, semantics={"unit": "deg"}),
                      parsed("downVelocity", -125, semantics={"unit": "0.01 m/s"})]
            item = internally_decoded(mapped(
                platform, FC_POSITION, file, sequence, fields,
                [("raw_latitude", "latitude"), ("raw_longitude", "longitude"),
                 ("vertical_speed", "downVelocity")],
            ))
            item["record_ref"]["source"]["source_sha256"] = sha
            return item

        verified = sport("verified", "a" * 64)
        unmatched = sport("unmatched", "b" * 64)
        conflicting = sport("verified", "a" * 64, crs="GCJ-02")
        unordered = sport("verified", "a" * 64)
        unordered["record_ref"]["structure"]["source_sequence_space"] = "decoded"
        proofs = (
            PhysicalEvidence("wgs84", verified["profile_id"], "1", "a" * 64, "wgs-proof", "c" * 64),
            PhysicalEvidence("up_positive_vertical", verified["profile_id"], "1", "a" * 64,
                             "direction-proof", "d" * 64),
        )
        rows = list(normalize_records([verified, unmatched, conflicting, unordered], physical_evidence=proofs))
        results = [{item["table"]: item for item in row["normalization"]["records"]} for row in rows]
        confirmed, no_proof, conflict, no_order = results
        self.assertEqual(confirmed["time_position"]["values"], {"latitude_deg": 37.25, "longitude_deg": 127.5})
        position_basis, = rows[0]["normalization"]["bases"]
        self.assertEqual(position_basis["coordinate_frame"], "WGS84")
        self.assertEqual(position_basis["definition"]["scope"]["source_sha256"], "a" * 64)
        self.assertEqual(position_basis["definition"]["physical_evidence"],
                         {"evidence_id": "wgs-proof", "evidence_sha256": "c" * 64})
        self.assertEqual(confirmed["behavior"]["values"], {"vertical_speed_m_s": -1.25})
        speed_context = confirmed["behavior"]["quality"]["vertical_speed_m_s"]["context"]
        self.assertEqual(speed_context["axis"], "up")
        self.assertEqual(speed_context["physical_evidence"]["evidence_sha256"], "d" * 64)
        self.assertEqual(conflict["time_position"]["quality"]["latitude_deg"]["reason_code"],
                         "SOURCE_SEMANTICS_CONFLICT")
        self.assertIsNone(conflict["time_position"]["values"]["longitude_deg"])
        self.assertEqual(no_proof["time_position"]["values"], {"latitude_deg": 37.25, "longitude_deg": 127.5})
        self.assertEqual(no_proof["time_position"]["quality"]["latitude_deg"]["coordinate_frame"], "GNSS_NATIVE")
        self.assertTrue(rows[1]["normalization"]["bases"][0]["definition"]["source_only"])
        self.assertTrue(all(value is None for item in no_order.values() for value in item["values"].values()))
        for withheld in (no_proof, no_order):
            self.assertEqual(withheld["behavior"]["quality"]["vertical_speed_m_s"]["reason_code"],
                             "FIMI_VERTICAL_DIRECTION_UNCONFIRMED")
        self.assertEqual({**rows[0], "normalization": None}, verified)
        without = next(normalize_records([verified]))
        reordered = next(normalize_records([verified], physical_evidence=reversed(proofs)))
        self.assertNotEqual(rows[0]["normalization"]["config_hash"], without["normalization"]["config_hash"])
        self.assertEqual(rows[0]["normalization"]["config_hash"], reordered["normalization"]["config_hash"])

        android = sport("android-reviewed", "e" * 64, platform="android")
        outside = sport("android-reviewed", "e" * 64, platform="android", sequence=1)
        android_proof = PhysicalEvidence("wgs84", android["profile_id"], "1", "e" * 64,
                                         "android-coordinate-review", "f" * 64, source_sequences=(0,))
        accepted, excluded = map(result, normalize_records([android, outside], physical_evidence=(android_proof,)))
        self.assertEqual(accepted["values"], {"latitude_deg": 37.25, "longitude_deg": 127.5})
        self.assertEqual(excluded["values"], accepted["values"])
        self.assertNotEqual(excluded["links"]["pos_basis_ref"], accepted["links"]["pos_basis_ref"])
        for column in excluded["values"]:
            self.assertEqual(accepted["quality"][column]["coordinate_frame"], "WGS84")
            self.assertEqual(excluded["quality"][column]["coordinate_frame"], "GNSS_NATIVE")
            self.assertEqual(excluded["quality"][column]["status"], "preserved")
            self.assertEqual(excluded["quality"][column]["context"]["decimal_degrees"], accepted["values"][column])

    def test_reviewed_mobile_height_is_bound_to_the_original_and_record_sequence(self):
        def sport(file, sha, sequence, *, reference=None, platform="android"):
            fields = [parsed("height", -0.25, semantics={"unit": "m", "reference": reference})]
            row = internally_decoded(mapped(platform, FC_POSITION, file, sequence, fields,
                                            [("raw_altitude", "height")]))
            row["record_ref"]["source"]["source_sha256"] = sha
            return row

        matched = sport("reviewed", "a" * 64, 2)
        outside = sport("reviewed", "a" * 64, 3)
        different_original = sport("unreviewed", "b" * 64, 2)
        conflicting = sport("reviewed", "a" * 64, 2, reference="home")
        proof = PhysicalEvidence("takeoff_relative_height", matched["profile_id"], "1", "a" * 64,
                                 "box-height-review", "c" * 64, source_sequences=(2,))
        outputs = list(normalize_records([matched, outside, different_original, conflicting],
                                         physical_evidence=(proof,)))
        confirmed, outside_scope, other_file, conflict = map(result, outputs)
        self.assertEqual(confirmed["values"], {"height_m": -0.25, "height_ref": "takeoff_relative"})
        basis, = outputs[0]["normalization"]["bases"]
        self.assertEqual(confirmed["links"]["height_basis_ref"], basis["basis_ref"])
        self.assertEqual(basis["definition"]["scope"]["source_sha256"], "a" * 64)
        self.assertEqual(confirmed["quality"]["height_m"]["context"]["physical_evidence"]["evidence_sha256"],
                         "c" * 64)
        for fallback in (outside_scope, other_file):
            self.assertEqual(fallback["values"], {"height_m": -0.25, "height_ref": "unknown"})
            self.assertEqual(fallback["quality"]["height_m"]["status"], "preserved")
            self.assertEqual(fallback["quality"]["height_m"]["context"]["origin_status"], "unconfirmed")
            self.assertEqual(fallback["quality"]["height_m"]["context"]["height_value_m"], -0.25)
            self.assertIsNotNone(fallback["links"]["height_basis_ref"])
        self.assertEqual(conflict["values"], {"height_m": None})
        self.assertEqual(conflict["quality"]["height_m"]["reason_code"], "SOURCE_SEMANTICS_CONFLICT")
        self.assertEqual({**outputs[0], "normalization": None}, matched)
        ios = sport("ios-reviewed", "d" * 64, 2, platform="ios")
        ios_proof = PhysicalEvidence("takeoff_relative_height", ios["profile_id"], "1", "d" * 64,
                                     "ios-home-and-takeoff-review", "e" * 64, source_sequences=(2,))
        ios_result = result(next(normalize_records([ios], physical_evidence=(ios_proof,))))
        self.assertEqual(ios_result["values"], confirmed["values"])

    def test_reviewed_mobile_attitude_and_android_heading_keep_sign_and_scope(self):
        def sport(file, sha, *, heading_reference=None, sequence=0):
            fields = [parsed("rollAngle", -42, semantics={"unit": "0.1 deg"}),
                      parsed("pitchAngle", 0, semantics={"unit": "0.1 deg"}),
                      parsed("headingAngle", -1750, semantics={"unit": "0.1 deg", "reference": heading_reference})]
            row = internally_decoded(mapped("android", FC_POSITION, file, sequence, fields,
                                            [("roll", "rollAngle"), ("pitch", "pitchAngle"),
                                             ("heading", "headingAngle")]))
            row["record_ref"]["source"]["source_sha256"] = sha
            return row

        verified = sport("reviewed", "a" * 64)
        other_file = sport("unreviewed", "b" * 64)
        conflict = sport("reviewed", "a" * 64, heading_reference="magnetic_north")
        proofs = tuple(PhysicalEvidence(kind, verified["profile_id"], "1", "a" * 64, kind, "c" * 64)
                       for kind in ("box_signed_attitude", "clockwise_true_north_heading"))
        accepted, other, contrasting = map(result, normalize_records([verified, other_file, conflict],
                                                                    physical_evidence=proofs))
        self.assertEqual(accepted["values"], {"roll_deg": -4.2, "pitch_deg": 0.0, "heading_deg": -175.0})
        self.assertEqual(accepted["quality"]["roll_deg"]["context"]["axis"], "body_x")
        self.assertEqual(accepted["quality"]["pitch_deg"]["context"]["axis"], "body_y")
        self.assertEqual(accepted["quality"]["heading_deg"]["context"]["direction"], "clockwise")
        self.assertEqual(other["values"], {"roll_deg": None, "pitch_deg": None, "heading_deg": None})
        for column in ("roll_deg", "pitch_deg"):
            self.assertEqual(other["quality"][column]["reason_code"], "FIMI_ATTITUDE_AXIS_UNCONFIRMED")
        self.assertEqual(contrasting["quality"]["heading_deg"]["reason_code"], "SOURCE_SEMANTICS_CONFLICT")
        self.assertEqual(contrasting["values"], {"roll_deg": -4.2, "pitch_deg": 0.0, "heading_deg": None})

        other_record = sport("reviewed", "a" * 64, sequence=1)
        scoped = tuple(PhysicalEvidence(item.kind, item.profile_id, item.profile_revision, item.source_sha256,
                                        item.evidence_id, item.evidence_sha256, source_sequences=(0,))
                       for item in proofs)
        included, excluded = map(result, normalize_records([verified, other_record], physical_evidence=scoped))
        self.assertEqual(included["values"], accepted["values"])
        self.assertEqual(excluded["values"], other["values"])
        self.assertNotIn("source_sequences", included["quality"]["roll_deg"]["context"]["physical_evidence"])

    def test_box_elapsed_degree_height_and_original_immutability(self):
        degree = {"crs": "EPSG:4326", "unit": "deg"}
        position = mapped(
            "aircraft", BOX_POSITION, "data.BOX", 0,
            [parsed("ts", 12345), parsed("lat", 0.0, semantics=degree),
             parsed("lon", 127.25, semantics=degree)],
            [("raw_boot_elapsed", "ts"), ("raw_latitude", "lat"), ("raw_longitude", "lon")],
        )
        altitude = mapped("aircraft", BOX_ATTITUDE, "data.BOX", 1,
                          [parsed("ts", 0), parsed("rel_alt", -0.25, semantics={
                              "unit": "m", "height_ref": "relative", "reference": "takeoff",
                          })],
                          [("raw_boot_elapsed", "ts"), ("raw_altitude", "rel_alt")])
        rows = list(normalize_records([position, altitude], run_id="norm-run"))
        first = result(rows[0])
        self.assertEqual(first["values"], {"boot_elapsed_s": 12.345, "sample_time_utc_s": None})
        self.assertEqual(first["quality"]["sample_time_utc_s"]["status"], "unavailable")
        self.assertEqual(first["quality"]["sample_time_utc_s"]["context"]["fimi"]["sample_time_abs"],
                         {"value": None, "norm_status": "unconfirmed", "basis_id": None})
        self.assertEqual(rows[0]["observations"][1]["raw_value"], 0.0)
        self.assertEqual(rows[0]["observations"][2]["source_fields"][0]["source_semantics"], degree)
        self.assertTrue(first["links"]["time_basis_ref"])
        self.assertIsNone(first["links"]["pos_basis_ref"])
        second = result(rows[1])
        self.assertEqual(rows[1]["observations"][1]["raw_value"], -0.25)
        self.assertEqual(rows[1]["observations"][1]["source_fields"][0]["source_semantics"]["reference"], "takeoff")
        self.assertNotIn("height_m", second["values"])
        self.assertIsNone(second["links"]["height_basis_ref"])
        self.assertTrue(all(basis["kind"] == "time" for row in rows for basis in row["normalization"]["bases"]))
        self.assertEqual(second["values"]["boot_elapsed_s"], 0)
        self.assertEqual(second["links"]["time_basis_ref"], first["links"]["time_basis_ref"])
        self.assertEqual({**rows[0], "normalization": None}, position)
        self.assertEqual(rows[0]["normalization"]["run_id"], "norm-run")
        self.assertEqual(rows[1]["normalization"]["config_hash"], rows[0]["normalization"]["config_hash"])

    def test_box_wgs84_evidence_requires_exact_original_record_sequences(self):
        verified = mapped("aircraft", BOX_POSITION, "reviewed.BOX", 3,
                          [parsed("lat", 37.25, semantics={"unit": "deg"}),
                           parsed("lon", 127.5, semantics={"unit": "deg"})],
                          [("raw_latitude", "lat"), ("raw_longitude", "lon")])
        verified["record_ref"]["source"]["source_sha256"] = "a" * 64
        neighbor = deepcopy(verified)
        neighbor["record_ref"]["source_sequence"] = 4
        arguments = ("wgs84", verified["profile_id"], "1", "a" * 64, "box-coordinate", "b" * 64)
        with self.assertRaisesRegex(ValueError, "sequence scope"):
            list(normalize_records([verified], physical_evidence=(PhysicalEvidence(*arguments),)))

        proof = PhysicalEvidence(*arguments, source_sequences=(3,))
        included, excluded = map(result, normalize_records([verified, neighbor], physical_evidence=(proof,)))
        self.assertEqual(included["values"], {"latitude_deg": 37.25, "longitude_deg": 127.5})
        self.assertEqual(excluded["values"], included["values"])
        self.assertNotEqual(excluded["links"]["pos_basis_ref"], included["links"]["pos_basis_ref"])
        self.assertEqual(excluded["quality"]["latitude_deg"]["coordinate_frame"], "GNSS_NATIVE")

    def test_exif_dms_and_signed_height_keep_unknown_datum_qualified(self):
        def rational(numerator, denominator=1):
            return {"numerator": numerator, "denominator": denominator}

        fields = [
            parsed("GPS.GPSLatitude", [rational(37), rational(30), rational(9, 2)]),
            parsed("GPS.GPSLatitudeRef", "S"),
            parsed("GPS.GPSLongitude", [rational(127), rational(0), rational(0)]),
            parsed("GPS.GPSLongitudeRef", "E"),
            parsed("GPS.GPSAltitude", rational(15, 2)),
            parsed("GPS.GPSAltitudeRef", 1),
        ]
        bindings = [("raw_latitude", "GPS.GPSLatitude", "GPS.GPSLatitudeRef"),
                    ("raw_longitude", "GPS.GPSLongitude", "GPS.GPSLongitudeRef"),
                    ("raw_altitude", "GPS.GPSAltitude", "GPS.GPSAltitudeRef")]
        without_datum = mapped("aircraft", MEDIA, "DCIM/a.jpg", 0, fields, bindings)
        with_datum = mapped("aircraft", MEDIA, "DCIM/b.jpg", 0,
                            [*fields, parsed("GPS.GPSMapDatum", "WGS-84")], bindings)
        outputs = [result(row) for row in normalize_records([without_datum, with_datum])]
        self.assertIsNone(outputs[0]["values"]["latitude_deg"])
        self.assertIsNone(outputs[0]["values"]["longitude_deg"])
        self.assertEqual(outputs[0]["quality"]["latitude_deg"]["coordinate_frame"], "GNSS_NATIVE")
        self.assertEqual(outputs[0]["quality"]["longitude_deg"]["status"], "unavailable")
        self.assertEqual(outputs[0]["quality"]["latitude_deg"]["context"]["coordinate_role"], "media_exif_gps")
        self.assertAlmostEqual(outputs[0]["quality"]["latitude_deg"]["context"]["decimal_degrees"], -37.50125)
        self.assertIsNone(outputs[1]["values"]["height_m"])
        self.assertNotIn("height_ref", outputs[1]["values"])
        self.assertIsNone(outputs[1]["links"]["height_basis_ref"])
        self.assertEqual(outputs[1]["quality"]["height_m"]["status"], "unavailable")
        self.assertEqual(outputs[1]["quality"]["latitude_deg"]["coordinate_frame"], "WGS84")
        height_context = outputs[1]["quality"]["height_m"]["context"]
        self.assertEqual((height_context["height_value_m"], height_context["height_ref"]), (-7.5, "unknown"))
        height_basis = height_context["fimi"]["height_value_m"]
        self.assertEqual((height_basis["value"], height_basis["norm_status"]), (-7.5, "unconfirmed"))
        self.assertEqual(height_basis["value_basis"]["height_ref"], "unknown")
        self.assertAlmostEqual(outputs[1]["values"]["latitude_deg"], -37.50125)
        self.assertEqual(outputs[1]["values"]["longitude_deg"], 127)
        self.assertNotIn("sample_time_utc_s", outputs[1]["values"])

    def test_platform_setting_units_and_negative_fc_counter(self):
        android = mapped("android", SETTING, "android.setting", 0,
                         [parsed("startupTime", "123"), parsed("data.gpsTimestamp", 1800000000000)],
                         [("raw_boot_elapsed", "startupTime")])
        ios = mapped("ios", SETTING, "ios.setting", 0, [parsed("startupTime", "123.5")],
                     [("raw_boot_elapsed", "startupTime")])
        heart = mapped("android", FC_HEART, "playback", 0,
                       [parsed("startUpTime", -10), parsed("flightTime", 20)],
                       [("raw_boot_elapsed", "startUpTime"), ("raw_sample_time", "startUpTime"),
                        ("raw_flight_elapsed", "flightTime")])
        first, second, third = [result(row) for row in normalize_records([android, ios, heart])]
        self.assertEqual(first["values"], {"boot_elapsed_s": 12.3})
        self.assertEqual(second["values"], {"boot_elapsed_s": 123.5})
        self.assertEqual(third["values"], {"boot_elapsed_s": None, "flight_elapsed_s": 2,
                                          "sample_time_utc_s": None})
        self.assertEqual(third["quality"]["boot_elapsed_s"]["context"]["elapsed_seconds"], -1)

    def test_anchor_uses_median_and_keeps_application_time_distinct(self):
        epoch = 1793505600000
        pts = [playback("android", 0, 0, 5), playback("android", 1, 1000, 6)]
        sport = mapped("android", FC_POSITION, "playback", 2,
                       [parsed("경과시간", 1500), parsed("height", 2.5)],
                       [("raw_log_elapsed", "경과시간"), ("raw_altitude", "height")])
        relays = [relay("android", 0, epoch + 2, 5), relay("android", 1, epoch + 1000, 6)]
        rows = list(normalize_records([*pts, sport, *relays], anchor_tolerance_ms=1))
        first = result(rows[0])["quality"]["log_elapsed_s"]["context"]
        flight = result(rows[2])
        context = flight["quality"]["log_elapsed_s"]["context"]
        self.assertEqual(first["app_record_time_evidence"]["key"], context["app_record_time_evidence"]["key"])
        self.assertEqual(context["app_record_time_utc_s"], (epoch + 1501) / 1000)
        self.assertEqual(context["app_record_time_basis"], "app_record")
        self.assertEqual(context["app_record_time_status"], "confirmed")
        projected = context["fimi"]["sample_time_abs"]
        self.assertEqual(projected["value"], context["app_record_time_utc_s"])
        self.assertEqual(projected["norm_status"], "confirmed")
        self.assertEqual(projected["basis_id"], first["fimi"]["sample_time_abs"]["basis_id"])
        self.assertEqual(projected["source_ref"]["field_locator"]["offset"], 136)
        self.assertEqual(flight["values"], {"log_elapsed_s": 1.5, "height_m": 2.5, "height_ref": "unknown"})
        self.assertEqual(flight["quality"]["height_m"]["context"]["height_value_m"], 2.5)
        self.assertTrue(all(basis["time_basis"] != "UTC" for basis in rows[2]["normalization"]["bases"]))
        self.assertIn("APP_RECORD_UTC_NO_FINAL_STORAGE_ROLE",
                      [item["code"] for item in rows[2]["normalization"]["issues"]])
        definition = context["app_record_time_evidence"]["definition"]
        self.assertEqual((definition["A_ms"], definition["pair_count"], definition["p95_residual_ms"]),
                         (epoch + 1, 2, 1))
        self.assertEqual(definition["evidence_refs"][0]["relay_clock"]["field_locator"]["offset"], 8)
        no_tolerance = result(next(normalize_records([*pts, sport, *relays])))
        self.assertIsNone(no_tolerance["quality"]["log_elapsed_s"]["context"]["app_record_time_utc_s"])

    def test_platform_clock_limits_are_applied_independently_and_recorded(self):
        epoch = 1793505600000
        inputs = []
        for platform in ("android", "ios"):
            inputs.extend([playback(platform, 0, 0, 5), playback(platform, 1, 1000, 6),
                           relay(platform, 0, epoch, 5), relay(platform, 1, epoch + 1004, 6)])
        output = list(normalize_records(inputs, anchor_tolerance_ms={"android": 1, "ios": 5}))
        android = result(output[0])["quality"]["log_elapsed_s"]["context"]
        ios = result(output[4])["quality"]["log_elapsed_s"]["context"]
        self.assertIsNone(android["app_record_time_utc_s"])
        self.assertEqual(ios["app_record_time_utc_s"], (epoch + 2) / 1000)
        self.assertEqual(ios["app_record_time_evidence"]["definition"]["anchor_tolerance_ms"], 5)
        self.assertIn("APP_ANCHOR_RESIDUAL_EXCEEDED", str(output[0]["normalization"]["issues"]))

    def test_invalid_platform_clock_settings_do_not_publish_time(self):
        for limits in ({"android": -1}, {"ios": float("nan")}, {"ios": True}, {"io": 5}):
            with self.subTest(limits=limits), self.assertRaises(ValueError):
                list(normalize_records([playback("ios", 0, 0, 5)], anchor_tolerance_ms=limits))

    def test_internal_decode_keeps_app_clock_and_source_ranges_distinct(self):
        epoch = 1793505600000
        for platform in ("android", "ios"):
            with self.subTest(platform=platform):
                points = [playback(platform, 0, 0, 5), playback(platform, 1, 1000, 6)]
                sport = mapped(platform, FC_POSITION, "playback", 2, [parsed("경과시간", 1500)],
                               [("raw_log_elapsed", "경과시간")])
                relays = [relay(platform, 0, epoch, 5), relay(platform, 1, epoch + 1000, 6)]
                inputs = [internally_decoded(row) for row in [*points, sport, *relays]]
                originals = deepcopy(inputs)
                rows = list(normalize_records(inputs, anchor_tolerance_ms=0))
                flight = result(rows[2])
                context = flight["quality"]["log_elapsed_s"]["context"]
                self.assertEqual(context["app_record_time_utc_s"], epoch / 1000 + 1.5)
                self.assertNotIn("sample_time_utc_s", flight["values"])
                self.assertEqual(inputs, originals)
                for row, original in zip(rows, originals, strict=True):
                    self.assertEqual({**row, "normalization": None}, original)
                first_ref = context["app_record_time_evidence"]["definition"]["evidence_refs"][0]["relay_clock"]
                self.assertEqual(first_ref["field_locator"],
                                 {"basis": "decoded_record", "relative_byte_offset": 8, "relative_byte_length": 8})
                self.assertEqual(first_ref["record_locator"], relays[0]["record_ref"]["locator"])
                self.assertNotIn("decoded_locator", first_ref)

    def test_internal_decode_rejects_unverified_or_ambiguous_locator(self):
        epoch = 1793505600000
        points = [internally_decoded(playback("android", 0, 0, 5)),
                  internally_decoded(playback("android", 1, 1000, 6))]
        relays = [internally_decoded(relay("android", 0, epoch, 5)),
                  internally_decoded(relay("android", 1, epoch + 1000, 6))]
        for damage in ("missing_basis", "mixed_coordinates", "out_of_bounds", "absolute_only",
                       "missing_receipt", "source_sequence_mismatch", "unverified_ciphertext"):
            with self.subTest(damage=damage):
                invalid = deepcopy(relays[0])
                locator = invalid["parsed_snapshot"]["fields"][0]["locator"]
                structure = invalid["record_ref"]["structure"]
                match damage:
                    case "missing_basis":
                        locator.pop("basis")
                    case "mixed_coordinates":
                        locator.update(offset=8, length=8)
                    case "out_of_bounds":
                        locator["relative_byte_offset"] = 41
                    case "absolute_only":
                        invalid["parsed_snapshot"]["fields"][0]["locator"] = {"offset": 8, "length": 8}
                    case "missing_receipt":
                        structure.pop("internal_decode")
                    case "source_sequence_mismatch":
                        structure["record_index"] += 1
                    case "unverified_ciphertext":
                        structure["internal_decode"]["ciphertext_reproduced"] = False
                row = next(normalize_records([*points, invalid, relays[1]], anchor_tolerance_ms=0))
                context = result(row)["quality"]["log_elapsed_s"]["context"]
                self.assertIsNone(context["app_record_time_utc_s"])
                self.assertEqual(context["app_record_time_reason_code"], "APP_ANCHOR_INVALID_LOCATOR")

    def test_encrypted_playback_clock_can_reference_its_original_outer_header(self):
        epoch = 1793505600000
        points = [internally_decoded(playback("android", number, elapsed, payload))
                  for number, elapsed, payload in ((0, 0, 5), (1, 1000, 6))]
        relays = [internally_decoded(relay("android", number, epoch + elapsed, payload))
                  for number, elapsed, payload in ((0, 0, 5), (1, 1000, 6))]
        for row in points:
            ref = row["record_ref"]
            offset = ref["locator"]["offset"] + 4
            ref["structure"]["original_elapsed_offset"] = offset
            ref["structure"]["internal_decode"].update(decoder_version="2", original_elapsed_offset=offset)
            row["parsed_snapshot"]["fields"][0]["locator"] = {"offset": offset, "length": 4}
        normalized = list(normalize_records([*points, *relays], anchor_tolerance_ms=0))
        clock = result(normalized[1])["quality"]["log_elapsed_s"]["context"]
        self.assertEqual(clock["app_record_time_utc_s"], epoch / 1000 + 1)
        self.assertEqual(clock["fimi"]["sample_time_abs"]["source_ref"]["field_locator"],
                         {"offset": 68, "length": 4})

        points[1]["record_ref"]["structure"]["original_elapsed_offset"] += 1
        normalized = list(normalize_records([*points, *relays], anchor_tolerance_ms=0))
        clock = result(normalized[1])["quality"]["log_elapsed_s"]["context"]
        self.assertIsNone(clock["app_record_time_utc_s"])
        self.assertEqual(clock["app_record_time_reason_code"], "APP_ANCHOR_INVALID_LOCATOR")

    def test_ios_cached_record_is_excluded_and_other_scope_cannot_anchor(self):
        epoch = 1793505600000
        ios = [playback("ios", 0, -10000, 1), playback("ios", 1, 0, 5), playback("ios", 2, 1000, 6)]
        relays = [relay("ios", 0, epoch, 5), relay("ios", 1, epoch + 1000, 6)]
        outputs = list(normalize_records([*ios, *relays], anchor_tolerance_ms=0))
        excluded = result(outputs[0])
        cache = excluded["quality"]["log_elapsed_s"]["context"]
        self.assertIsNone(excluded["values"]["log_elapsed_s"])
        self.assertEqual(cache["app_record_time_reason_code"], "APP_ANCHOR_IOS_CACHE_EXCLUDED")
        self.assertEqual(result(outputs[1])["quality"]["log_elapsed_s"]["context"]["app_record_time_utc_s"],
                         epoch / 1000)
        last = dict(ios[-1])
        last["record_ref"] = {**last["record_ref"], "structure":
                              {**last["record_ref"]["structure"], "app_evidence_scope": "different"}}
        rows = list(normalize_records([last, *relays], anchor_tolerance_ms=0))
        self.assertEqual(result(rows[0])["quality"]["log_elapsed_s"]["context"]["app_record_time_reason_code"],
                         "APP_ANCHOR_MISSING_COUNTERPART")

    def test_ambiguous_or_corrupted_relay_cannot_anchor(self):
        epoch = 1793505600000
        pts = [playback("android", 0, 0, 5), playback("android", 1, 1000, 6)]
        relays = [relay("android", 0, epoch, 5), relay("android", 1, epoch + 1000, 6)]
        third = relay("android", 0, epoch, 5, file="another_relay")
        cases = [
            ([*pts, *relays, third], "APP_ANCHOR_AMBIGUOUS_FILES"),
            ([*pts, relays[0], relay("android", 1, epoch + 1000, 2)], "APP_ANCHOR_BODY_MISMATCH"),
            ([*pts, relays[0], relay("android", 1, epoch - 1000, 6)], "APP_ANCHOR_CLOCK_CONFLICT"),
        ]
        for inputs, reason in cases:
            with self.subTest(reason=reason):
                row = next(normalize_records(inputs, anchor_tolerance_ms=1))
                quality = result(row)["quality"]["log_elapsed_s"]
                self.assertEqual(quality["context"]["app_record_time_reason_code"], reason)
                self.assertEqual(quality["status"], "valid")

    def test_duplicate_representation_requires_a_confirmed_shared_source(self):
        epoch = 1793505600000
        pts = [playback("android", 0, 0, 5), playback("android", 1, 1000, 6)]
        relays = [relay("android", 0, epoch, 5), relay("android", 1, epoch + 1000, 6)]
        processed = deepcopy(relays)
        for row in processed:
            ref = row["record_ref"]
            ref["decoded"] = {"locator": {**ref["locator"], "file_entry_id": "decoded-copy"}}
        # Both representations refer to the same original source, with verified locator metadata.
        rows = list(normalize_records([*pts, *relays, *processed], anchor_tolerance_ms=0))
        self.assertEqual(result(rows[0])["quality"]["log_elapsed_s"]["context"]["app_record_time_utc_s"],
                         epoch / 1000)
        # Contradictory metadata makes the representation indeterminate.
        processed[0]["record_ref"]["locator"]["file_entry_id"] = "other-source"
        row = next(normalize_records([*pts, *relays, *processed], anchor_tolerance_ms=0))
        self.assertEqual(result(row)["quality"]["log_elapsed_s"]["context"]["app_record_time_reason_code"],
                         "APP_ANCHOR_CONFLICTING_SOURCES")

    def test_unverified_original_order_blocks_anchor_and_completion(self):
        epoch = 1793505600000
        points = [playback("android", 0, 0, 5), playback("android", 1, 1000, 6)]
        relays = [relay("android", 0, epoch, 5), relay("android", 1, epoch + 1000, 6)]
        points[1]["record_ref"]["structure"]["source_sequence_space"] = "decoded"
        points[1]["issues"].append({"code": "SOURCE_SEQUENCE_UNCONFIRMED", "issue_id": "source-order"})
        rows = list(normalize_records([*points, *relays], anchor_tolerance_ms=0))
        for row in rows[:2]:
            self.assertEqual(row["normalization"]["status"], "partial")
            context = result(row)["quality"]["log_elapsed_s"]["context"]
            self.assertIsNone(context["app_record_time_utc_s"])
            self.assertEqual(context["app_record_time_reason_code"],
                             "APP_ANCHOR_ORIGINAL_ORDER_UNCONFIRMED")
        order_issue = next(item for item in rows[1]["normalization"]["issues"]
                           if item["code"] == "FIMI_ORIGINAL_RECORD_ORDER_UNCONFIRMED")
        self.assertEqual(order_issue["cause_issue_ids"], ["source-order"])

    def test_ios_negative_cache_requires_anchored_clock_coverage(self):
        epoch = 1793505600000
        points = [playback("ios", 0, -9999, 9), playback("ios", 1, -1000, 5), playback("ios", 2, 1000, 6)]
        relays = [relay("ios", 0, epoch - 1000, 5), relay("ios", 1, epoch + 1000, 6)]
        rows = list(normalize_records([*points, *relays], anchor_tolerance_ms=0))
        first = result(rows[0])["quality"]["log_elapsed_s"]["context"]
        second = result(rows[1])["quality"]["log_elapsed_s"]["context"]
        self.assertEqual(first["app_record_time_reason_code"], "APP_ANCHOR_IOS_NEGATIVE_CACHE_UNCONFIRMED")
        self.assertEqual(second["app_record_time_utc_s"], (epoch - 1000) / 1000)

    def test_ios_leading_cache_reversal_does_not_invalidate_the_matched_interval(self):
        epoch = 1793505600000
        early = mapped("ios", FC_HEART, "playback", 0, [parsed("경과시간", -1000)],
                       [("raw_log_elapsed", "경과시간")])
        unpaired = playback("ios", 1, -10000, 9)
        points = [playback("ios", 2, 0, 5), playback("ios", 3, 1000, 6)]
        relays = [relay("ios", 0, epoch, 5), relay("ios", 1, epoch + 1000, 6)]
        rows = list(normalize_records([early, unpaired, *points, *relays], anchor_tolerance_ms=0))
        quality = [result(row)["quality"]["log_elapsed_s"]["context"] for row in rows[:4]]
        self.assertEqual(quality[0]["app_record_time_reason_code"], "APP_ANCHOR_IOS_NEGATIVE_CACHE_CLOCK_CONFLICT")
        self.assertEqual(quality[1]["app_record_time_reason_code"], "APP_ANCHOR_IOS_CACHE_EXCLUDED")
        self.assertIsNone(quality[0]["app_record_time_utc_s"])
        self.assertIsNone(quality[1]["app_record_time_utc_s"])
        self.assertEqual(quality[0]["app_record_time_cache_exclusion"], {
            "reversal_count": 1, "last_reversal_playback_sequence": 1,
            "playback_sequence": 0, "first_matched_playback_sequence": 2,
        })
        self.assertEqual([item["app_record_time_utc_s"] for item in quality[2:]],
                         [epoch / 1000, (epoch + 1000) / 1000])
        self.assertEqual(quality[2]["app_record_time_evidence"]["definition"]["ios_leading_negative_cache_conflict"],
                         {"reversal_count": 1, "last_reversal_playback_sequence": 1})
        self.assertEqual(quality[2]["app_record_time_evidence"]["definition"]["excluded_cache_count"], 2)

    def test_matched_clock_requires_the_parser_profile_and_complete_file(self):
        epoch = 1793505600000
        points = [playback("android", 0, 0, 5), playback("android", 1, 1000, 6)]
        relays = [relay("android", 0, epoch, 5), relay("android", 1, epoch + 1000, 6)]
        for counterparty, reason in (("missing_complete", "APP_ANCHOR_INCOMPLETE_LOG"),
                                     ("wrong_profile", "APP_ANCHOR_MISSING_COUNTERPART"),
                                     ("wrong_kind", "APP_ANCHOR_RECORD_KIND_MISMATCH")):
            with self.subTest(counterparty=counterparty):
                changed = deepcopy(relays)
                for row in changed:
                    if counterparty == "missing_complete":
                        row["record_ref"]["structure"].pop("file_complete")
                    elif counterparty == "wrong_profile":
                        row["profile_id"] = "fimi.x8_se_2022_v2.android.setting"
                    else:
                        row["record_ref"]["record_kind"] = "state_sample"
                row = next(normalize_records([*points, *changed], anchor_tolerance_ms=0))
                context = result(row)["quality"]["log_elapsed_s"]["context"]
                self.assertEqual(context["app_record_time_reason_code"], reason)
                self.assertIsNone(context["fimi"]["sample_time_abs"]["value"])

    def test_normalizer_rejects_changed_observation_type_and_value(self):
        row = mapped("aircraft", MEDIA, "DCIM/a.jpg", 0,
                     [parsed("GPS.GPSAltitude", {"numerator": 7, "denominator": 1}),
                      parsed("GPS.GPSAltitudeRef", 0)],
                     [("raw_altitude", "GPS.GPSAltitude", "GPS.GPSAltitudeRef")])
        for change, expected in (({"raw_type": "string"}, "FIMI_OBSERVATION_TYPE_MISMATCH"),
                                 ({"raw_value": [{"numerator": 8, "denominator": 1}, 0]},
                                  "FIMI_OBSERVATION_VALUE_MISMATCH")):
            with self.subTest(change=change):
                changed = deepcopy(row)
                changed["observations"][0].update(change)
                output = next(normalize_records([changed]))
                self.assertEqual(output["normalization"]["issues"][0]["code"], expected)
                self.assertEqual(output["normalization"]["records"], [])
                self.assertEqual(output["observations"], changed["observations"])

    def test_ios_clock_reversal_overlapping_matched_or_nonnegative_records_remains_a_conflict(self):
        epoch = 1793505600000
        for elapsed, next_elapsed in ((-100, -200), (100, 25), (100, -25)):
            with self.subTest(elapsed=elapsed, next_elapsed=next_elapsed):
                first = playback("ios", 0, elapsed, 5)
                reversal = mapped("ios", FC_HEART, "playback", 1, [parsed("경과시간", next_elapsed)],
                                  [("raw_log_elapsed", "경과시간")])
                last = playback("ios", 2, 1000, 6)
                relays = [relay("ios", 0, epoch + elapsed, 5), relay("ios", 1, epoch + 1000, 6)]
                row = next(normalize_records([first, reversal, last, *relays], anchor_tolerance_ms=0))
                context = result(row)["quality"]["log_elapsed_s"]["context"]
                self.assertEqual(context["app_record_time_reason_code"], "APP_ANCHOR_CLOCK_CONFLICT")
                self.assertIsNone(context["app_record_time_utc_s"])

    def test_ios_matched_anchor_cannot_start_inside_the_reversing_cache(self):
        epoch = 1793505600000
        cache = [
            mapped("ios", FC_HEART, "playback", sequence, [parsed("경과시간", elapsed)],
                   [("raw_log_elapsed", "경과시간")])
            for sequence, elapsed in enumerate((-100, -200))
        ]
        points = [playback("ios", 2, -50, 5), playback("ios", 3, 1000, 6)]
        relays = [relay("ios", 0, epoch - 50, 5), relay("ios", 1, epoch + 1000, 6)]
        rows = list(normalize_records([*cache, *points, *relays], anchor_tolerance_ms=0))
        for row in rows[:4]:
            context = result(row)["quality"]["log_elapsed_s"]["context"]
            self.assertEqual(context["app_record_time_reason_code"], "APP_ANCHOR_CLOCK_CONFLICT")
            self.assertIsNone(context["app_record_time_utc_s"])

    def test_split_inputs_commit_atomically_and_validate_json_lines(self):
        epoch = 1793505600000
        pts = [playback("android", 0, 0, 5), playback("android", 1, 1000, 6)]
        relays = [relay("android", 0, epoch, 5), relay("android", 1, epoch + 1000, 6)]
        for index, row in enumerate(relays, start=len(pts)):
            row["record_seq"] = index
        with TemporaryDirectory() as directory:
            play_path, relay_path, output = (Path(directory) / name for name in ("play.jsonl", "relay.jsonl", "out.jsonl"))
            play_path.write_text("".join(json.dumps(row) + "\n" for row in pts), encoding="utf-8")
            relay_path.write_text("".join(json.dumps(row) + "\n" for row in relays), encoding="utf-8")
            self.assertEqual(normalize_jsonl((play_path, relay_path), output, anchor_tolerance_ms=0), 4)
            committed = output.read_bytes()
            first, second = map(json.loads, committed.splitlines()[:2])
            first_context = result(first)["quality"]["log_elapsed_s"]["context"]
            second_context = result(second)["quality"]["log_elapsed_s"]["context"]
            self.assertEqual(first_context["app_record_time_utc_s"], epoch / 1000)
            self.assertEqual(second_context["app_record_time_utc_s"], epoch / 1000 + 1)
            full = first_context["app_record_time_evidence"]
            reference = second_context["app_record_time_evidence"]
            self.assertEqual(len(full["definition"]["evidence_refs"]), 2)
            self.assertEqual(reference["key"], full["key"])
            self.assertNotIn("evidence_refs", reference["definition"])
            self.assertEqual(reference["artifact_ref"], {
                "run_id": first["run_id"], "record_seq": first["record_seq"],
                "record_id": first["record_ref"]["record_id"],
            })
            with self.assertRaisesRegex(ValueError, "output must differ"):
                normalize_jsonl(play_path, play_path)
            relays[0]["record_seq"] = 1
            relay_path.write_text("".join(json.dumps(row) + "\n" for row in relays), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "relay.jsonl:1: Invalid mapped record sequence"):
                normalize_jsonl((play_path, relay_path), output)
            relay_path.write_text('{"duplicate": 1, "duplicate": 2}\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "relay.jsonl:1: Duplicate JSON key"):
                normalize_jsonl((play_path, relay_path), output)
            self.assertEqual(output.read_bytes(), committed)
            self.assertEqual(list(Path(directory).glob("*.part")), [])

    def test_changed_mapping_input_does_not_replace_published_output(self):
        def mutate_output(*args, **kwargs):
            yield {"normalized": True}
            source.write_text("modified\n", encoding="utf-8")

        with TemporaryDirectory() as directory:
            source = Path(directory) / "mapped.jsonl"
            source.write_text("initial input\n", encoding="utf-8")
            output = Path(directory) / "normalized.jsonl"
            output.write_text("published\n", encoding="utf-8")
            with patch("plugins.fimi_x8_se.normalization._normalize_records", side_effect=mutate_output):
                with self.assertRaisesRegex(ValueError, "Mapped source changed before normalization completed"):
                    normalize_jsonl(source, output)
            self.assertEqual(output.read_text(encoding="utf-8"), "published\n")
