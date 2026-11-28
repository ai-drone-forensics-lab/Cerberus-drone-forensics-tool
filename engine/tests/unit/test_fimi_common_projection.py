from copy import deepcopy
from dataclasses import replace
import unittest

from plugins.fimi_x8_se.common_projection import LEGACY_NORMALIZATION_VERSION, project_results
from plugins.fimi_x8_se.normalization import (
    BOX_ATTITUDE, BOX_POSITION, FC_HOME, FC_POSITION, PREVIOUS_VERSIONS, normalize_records,
)
from plugins.fimi_x8_se.physical_evidence import PhysicalEvidence
from test_fimi_mapping import field, map_test, parsed


def finalized(record):
    return next(normalize_records([map_test(record)], run_id="normalization-run"))


class FimiCommonProjectionTests(unittest.TestCase):
    def test_aircraft_only_control_coordinates_are_preserved_but_not_a_navigation_track(self):
        source = parsed('aircraft.blackbox', BOX_ATTITUDE, (
            field('ts', 1234, 'uint32'),
            field('lat', 37.1, 'float64', source_semantics={
                'unit': 'deg', 'coordinate_role': 'control_frame_position'}),
            field('lon', 127.2, 'float64', source_semantics={
                'unit': 'deg', 'coordinate_role': 'control_frame_position'}),
        ))
        source = replace(source, context={'structure': {
            'record_structure': BOX_ATTITUDE, 'checksum_status': 'verified',
            'frame_type': 0x32, 'frame_length': 519}})
        normalized = finalized(source)
        self.assertNotIn('flight_correspondence', normalized['normalization'])
        self.assertEqual([o['raw_value'] for o in normalized['observations']
                          if o['common_field'] in ('raw_latitude', 'raw_longitude')], [37.1, 127.2])
        position = next(r for r in normalized['normalization']['records'] if r['table'] == 'time_position')
        self.assertEqual(position['quality']['latitude_deg']['reason_code'],
                         'FIMI_CONTROL_COORDINATE_NOT_NAVIGATION')
        self.assertEqual(position['quality']['latitude_deg']['context']['decimal_degrees'], 37.1)
        for result in project_results(normalized):
            self.assertIsNone(result['values'].get('latitude_deg'))
            self.assertIsNone(result['values'].get('sample_time_utc_s'))

    def test_direct_box_codes_and_ordered_groups_share_the_normalized_record(self):
        degree = {"unit": "deg", "crs": "EPSG:4326"}
        result = finalized(parsed("aircraft.blackbox", BOX_POSITION, (
            field("ts", 2500, "uint32"), field("ctrl_type", 0, "uint8"),
            field("numsv", 0, "uint8"), field("flight_phase", 0, "uint8"),
            field("navi_state", 7, "uint8"), field("takeoff_phase_bits", 0, "uint8"),
            field("tgt_x", -2.5, "float32"), field("tgt_y", 3.0, "float32"),
            field("lat", 0.0, "float64", source_semantics=degree),
            field("lon", -120.5, "float64", source_semantics=degree),
            *(field(f"motor{index}_rpm", index, "uint16") for index in range(1, 5)),
            *(field(f"FCS-{code}", index, "uint32") for index, code in enumerate("ABCD")),
        )))
        original = deepcopy(result)
        rows = {item["table"]: item for item in project_results(result)}
        self.assertEqual(result, original)
        position = rows["time_position"]
        self.assertEqual(position["result_id"], original["normalization"]["records"][0]["result_id"])
        self.assertEqual(position["values"], {
            "boot_elapsed_s": 2.5, "position_status": 0,
            "satellite_count": 0, "latitude_deg": 0.0, "longitude_deg": -120.5,
        })
        self.assertNotIn("sample_time_utc_s", position["quality"])
        self.assertEqual(original["normalization"]["records"][0]["quality"]["sample_time_utc_s"]["status"],
                         "unavailable")
        basis, = position["bases"]
        self.assertEqual(basis["kind"], "position")
        self.assertEqual(position["links"]["pos_basis_ref"], basis["basis_ref"])
        self.assertEqual(position["quality"]["latitude_deg"]["basis_refs"], [basis["basis_ref"]])
        behavior = rows["behavior"]
        self.assertEqual(behavior["values"], {"flight_state": 0, "target_bbox_json": [-2.5, 3.0],
                                             "motor_rpm_json": [1, 2, 3, 4],
                                             "warning_events_json": [0, 1, 2, 3]})
        self.assertEqual(rows["control"]["values"], {"command_state": 7,
                                                    "event_role": "command_state"})

    def test_box_height_and_attitude_only_use_confirmed_native_units_and_basis(self):
        rows = {item["table"]: item for item in project_results(finalized(parsed(
            "aircraft.blackbox", BOX_ATTITUDE, (
                field("ts", 12, "uint32"),
                field("rel_alt", -5.25, "float32", source_semantics={
                    "unit": "m", "height_ref": "relative", "reference": "takeoff",
                }),
                field("heading_mag", 17.5, "float32", source_semantics={
                    "unit": "deg", "reference": "magnetic_north",
                }),
                field("yaw_true", 19.5, "float32", source_semantics={
                    "unit": "deg", "reference": "magnetic_north",
                }),
                field("stick_roll", -.25, "float32"),
                field("stick_yaw", 4.0, "float32"),
            ),
        )))}
        altitude = rows["time_position"]
        self.assertEqual(altitude["values"]["height_m"], -5.25)
        self.assertEqual(altitude["values"]["height_ref"], "takeoff_relative")
        self.assertEqual(altitude["bases"][0]["definition"]["origin_kind"], "takeoff")
        self.assertEqual(rows["behavior"]["values"], {"heading_deg": 17.5})
        self.assertEqual(rows["control"]["values"], {"control_aileron": -.25, "event_role": "control_input"})

    def test_box_horizontal_speed_is_in_the_final_jsonl_and_reuses_component_observations(self):
        for layout, frame_type, frame_length in ((BOX_POSITION, 0x0A, 431), (BOX_ATTITUDE, 0x32, 519)):
            with self.subTest(layout=layout):
                fields = (
                    field("vel_n", 3.0, "float32", source_semantics={"unit": "m/s", "axis": "north"}),
                    field("vel_e", 4.0, "float32", source_semantics={"unit": "m/s", "axis": "east"}),
                )
                native = parsed("aircraft.blackbox", layout, fields)
                structure = {"record_structure": layout, "checksum_status": "verified",
                             "frame_type": frame_type, "frame_length": frame_length}
                row = finalized(replace(native, context={"structure": structure}))
                computed, = row["normalization"]["records"]
                self.assertEqual(computed["values"], {"horizontal_speed_m_s": 5.0})
                quality = computed["quality"]["horizontal_speed_m_s"]
                self.assertEqual(quality["context"]["operation"], "hypot")
                self.assertEqual([item["path"] for item in quality["source_refs"]],
                                 ["/observations/0", "/observations/1"])
                projected, = project_results(row)
                self.assertEqual(projected["values"], {
                    "horizontal_speed_m_s": 5.0, "velocity_x_m_s": 3.0, "velocity_y_m_s": 4.0,
                })

                unrelated = finalized(replace(native, context={"structure": {**structure, "checksum_status": "failed"}}))
                self.assertFalse(unrelated["normalization"]["records"])
                self.assertFalse(project_results(unrelated))

    def test_mobile_rc_sign_and_mode_evidence_are_kept(self):
        layout = "playback / 0B:02 / RC"
        for platform, kind, expected in (("android", "int16", -7), ("ios", "uint16", 65527)):
            with self.subTest(platform=platform):
                record = parsed(f"{platform}.playback", layout, (field("rc0", expected, kind),))
                self.assertFalse(project_results(finalized(record)))
                mode = {"file_entry_id": str(record.file_ref), "path": "log.playback", "offset": 1,
                        "length": 4, "field": "mode"}
                context = {"structure": {"record_structure": layout, "rc_axis_profile": f"{platform}-mode1",
                                         "rc_mode_sources": [mode]}}
                rc_row, = project_results(finalized(replace(record, context=context)))
                self.assertEqual(rc_row["values"], {"control_aileron": expected, "event_role": "control_input"})

    def test_mobile_motion_uses_verified_reference_and_keeps_zero(self):
        android_pose = finalized(parsed("android.playback", FC_POSITION, (
            field("headingAngle", -1610, "int16", source_semantics={"unit": "0.1 deg"}),
            field("rollAngle", 42, "int16", source_semantics={"unit": "0.1 deg"}),
            field("pitchAngle", 0, "int16", source_semantics={"unit": "0.1 deg"}),
            field("groupSpeed", 0, "int16", source_semantics={"unit": "0.01 m/s"}),
        )))
        result, = project_results(android_pose)
        self.assertEqual(result["table"], "behavior")
        self.assertEqual(result["values"], {"horizontal_speed_m_s": 0.0})
        self.assertEqual(set(result["quality"]), {"horizontal_speed_m_s"})

    def test_source_only_spatial_values_keep_separate_basis_and_lineage(self):
        fields = (field("height", 6.5, "float32"), field("latitude", 37.25, "float64"),
                  field("longitude", 127.5, "float64"))
        row = finalized(parsed("ios.playback", FC_POSITION, (*fields, field("경과시간", 125, "int32"))))
        original = deepcopy(row)
        projected, = project_results(row)
        self.assertEqual(row, original)
        self.assertEqual(projected["values"], {"height_m": 6.5, "height_ref": "unknown", "latitude_deg": 37.25,
                                              "longitude_deg": 127.5, "log_elapsed_s": 0.125})
        for column, context_key in (
            ("height_m", "origin_status"), ("latitude_deg", "datum_status"), ("longitude_deg", "datum_status"),
        ):
            quality = projected["quality"][column]
            self.assertEqual((quality["status"], quality["context"][context_key]), ("preserved", "unconfirmed"))
            self.assertTrue(quality["source_refs"])
        bases = {basis["basis_ref"]: basis for basis in row["normalization"]["bases"]}
        for key in ("height_basis_ref", "pos_basis_ref"):
            self.assertTrue(bases[projected["links"][key]]["definition"]["source_only"])

    def test_box_home_has_its_own_occurrence_and_reuses_the_original_clock(self):
        role = {"unit": "deg", "coordinate_role": "home_point"}
        record = parsed("aircraft.blackbox", BOX_POSITION, (
            field("ts", 1220, "uint32"),
            field("lat", 37.25, "float64"), field("lon", 127.5, "float64"),
            field("home_lat", 37.0, "float64", source_semantics=role),
            field("home_lon", 127.0, "float64", source_semantics=role),
        ))
        row = map_test(record)
        current = next(normalize_records([row]))
        observations = {result["observation_role"]: result for result in project_results(current)}
        nav, home = observations["state_sample"], observations["home_point"]
        self.assertNotEqual(home["occurrence"], nav["occurrence"])
        self.assertEqual(home["values"], {"boot_elapsed_s": 1.22, "latitude_deg": 37.0, "longitude_deg": 127.0})
        self.assertEqual(home["quality"]["latitude_deg"]["coordinate_frame"], "GNSS_NATIVE")
        self.assertEqual(home["quality"]["boot_elapsed_s"], nav["quality"]["boot_elapsed_s"])
        self.assertNotEqual(home["links"]["pos_basis_ref"], nav["links"]["pos_basis_ref"])
        self.assertEqual(home["links"]["time_basis_ref"], nav["links"]["time_basis_ref"])

        source_sha = "a" * 64
        row["record_ref"]["source"]["source_sha256"] = source_sha
        arguments = (row["profile_id"], "1", source_sha, "review", "b" * 64)
        scope = (row["record_ref"]["source_sequence"],)
        nav_proof = PhysicalEvidence("wgs84", *arguments, source_sequences=scope)
        home_proof = PhysicalEvidence("home_wgs84", *arguments, source_sequences=scope)
        for proof, expected in ((nav_proof, "GNSS_NATIVE"), (home_proof, "WGS84")):
            reviewed = next(normalize_records([row], physical_evidence=[proof]))
            home = next(item for item in project_results(reviewed) if item["observation_role"] == "home_point")
            self.assertEqual(home["quality"]["longitude_deg"]["coordinate_frame"], expected)

    def test_mobile_home_requires_a_pair_and_keeps_its_elapsed_time(self):
        fields = (field("경과시간", 125, "int32"), field("home_lat", 0.0, "float64"),
                  field("home_lon", 130.0, "float64"))
        for platform in ("android", "ios"):
            with self.subTest(platform=platform):
                record = parsed(f"{platform}.playback", FC_HOME, fields, kind="raw_record")
                row = finalized(record)
                result, = project_results(row)
                self.assertEqual(result["observation_role"], "home_point")
                self.assertEqual(result["values"], {"log_elapsed_s": 0.125, "latitude_deg": 0.0, "longitude_deg": 130.0})
                self.assertEqual(result["quality"]["latitude_deg"]["coordinate_frame"], "GNSS_NATIVE")
                self.assertNotIn("sample_time_utc_s", result["values"])
                partial = finalized(replace(record, fields=fields[:-1]))
                self.assertFalse(project_results(partial))
                self.assertEqual(partial["normalization"]["records"][0]["values"]["log_elapsed_s"], 0.125)

    def test_older_unqualified_spatial_values_are_filtered_on_common_replay(self):
        row = finalized(parsed("ios.playback", FC_POSITION, (
            field("height", 6.5, "float32"), field("latitude", 37.25, "float64"),
            field("longitude", 127.5, "float64"), field("경과시간", 125, "int32"),
        )))
        pending, = row["normalization"]["records"]
        pending["values"].update(height_m=6.5, latitude_deg=37.25, longitude_deg=127.5, height_ref="unknown")
        pending["quality"]["height_ref"] = deepcopy(pending["quality"]["height_m"])
        for column in ("height_m", "height_ref", "latitude_deg", "longitude_deg"):
            pending["quality"][column].update(status="preserved", reason_code=None)
        for version in PREVIOUS_VERSIONS | {LEGACY_NORMALIZATION_VERSION}:
            with self.subTest(version=version):
                row["normalization"]["version"] = version
                legacy, = project_results(row)
                self.assertEqual(legacy["values"], {"height_m": None, "height_ref": None, "latitude_deg": None,
                                                   "longitude_deg": None, "log_elapsed_s": 0.125})
                self.assertEqual(legacy["quality"]["height_m"]["status"], "unavailable")

    def test_common_requires_both_wgs84_components_from_the_same_observation_group(self):
        degree = {"unit": "deg", "crs": "EPSG:4326"}
        row = finalized(parsed("aircraft.blackbox", BOX_POSITION, (
            field("ts", 1000, "uint32"),
            field("lat", 37.25, "float64", source_semantics=degree),
            field("lon", 127.5, "float64", source_semantics=degree),
        )))
        projected, = project_results(row)
        self.assertEqual(projected["values"], {"boot_elapsed_s": 1.0, "latitude_deg": 37.25, "longitude_deg": 127.5})

        pending = deepcopy(projected)
        row["normalization"]["bases"].extend(pending.pop("bases"))
        pending["quality"]["longitude_deg"]["source_refs"] = pending["quality"]["latitude_deg"]["source_refs"]
        row["normalization"]["records"] = [pending]
        withheld, = project_results(row)
        self.assertEqual(withheld["values"], {"boot_elapsed_s": 1.0, "latitude_deg": None, "longitude_deg": None})
        self.assertEqual(withheld["quality"]["longitude_deg"]["reason_code"], "FIMI_PAIRED_COORDINATE_UNAVAILABLE")
        self.assertIsNone(withheld["links"]["pos_basis_ref"])

    def test_common_app_clock_context_is_published_when_confirmed(self):
        row = finalized(parsed("ios.playback", FC_POSITION, (field("경과시간", 125, "int32"),)))
        pending, = row["normalization"]["records"]
        source = pending["quality"]["log_elapsed_s"]["context"]
        self.assertEqual(source["app_record_time_status"], "unconfirmed")
        normalized, = project_results(row)
        self.assertNotIn("app_record_time_utc_s", normalized["quality"]["log_elapsed_s"]["context"])
        self.assertNotIn("fimi", normalized["quality"]["log_elapsed_s"]["context"])
        self.assertEqual(source["fimi"]["sample_time_abs"]["norm_status"], "unconfirmed")
        source.pop("app_record_time_reason_code")
        source.update(
            app_record_time_status="confirmed",
            app_record_time_utc_s=1700000000.125,
            app_record_time_basis="app_record",
            app_record_time_evidence={"key": "fixture"},
            fimi={"sample_time_abs": {"norm_status": "confirmed", "value": 1700000000.125,
                                      "basis_id": "fixture", "time_basis": "app_record"}},
        )
        normalized, = project_results(row)
        self.assertEqual(normalized["values"], {"log_elapsed_s": .125})
        self.assertEqual(normalized["quality"]["log_elapsed_s"]["context"], source)

    def test_tampered_direct_observation_is_not_written_with_independent_values(self):
        row = finalized(parsed("aircraft.blackbox", BOX_POSITION, (
            field("flight_phase", 2, "uint8"), field("task_mode", 1, "uint8"),
        )))
        state = next(item for item in row["observations"] if item["common_field"] == "flight_state")
        state["raw_value"] = 5
        behavior, = project_results(row)
        self.assertEqual(behavior["values"], {"flight_mode": 1})
