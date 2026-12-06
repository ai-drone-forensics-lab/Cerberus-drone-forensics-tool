"""Exercise bounded FC parsing and conservative RPC state recovery."""
import unittest
from uuid import uuid4

from plugins.hover_x1_pro.parsing.aircraft import _body_fields
from plugins.hover_x1_pro.normalization import NORMALIZATION_VERSION, rules_for
from cerberus_engine.normalization.runtime import Normalizer
from cerberus_engine.parsing.models import ReadRecord
from plugins.hover_x1_pro.parsing.common import field
from plugins.hover_x1_pro.parsing.aircraft import _aircraft_log
from types import SimpleNamespace
from test_hover_normalization_rules import mapped, source_scope


LOCATION = {"kind": "text", "byte_offset": 100, "byte_length": 1000, "line_start": 1, "line_end": 1}


def convert(body):
    fields, structure, _, error, _ = _body_fields(body, LOCATION, "fc.log")
    if error:
        raise error
    row = mapped("aircraft", "app_log", "aircraft_message", fields, structure=structure)
    return row, Normalizer(rules_for, run_id=uuid4(), version=NORMALIZATION_VERSION).normalize(
        row, source_ref=source_scope(row))


def cells(row, key):
    return [r["values"][key] for r in row["normalization"]["records"] if key in r["values"]]


class HoverFieldRepairTests(unittest.TestCase):
    def test_current_report_retains_ground_but_ack_snapshot_does_not(self):
        _, live = convert("Report captain info(idle {})")
        self.assertEqual(cells(live, "on_ground"), [True])
        for state in ("idle", "pre_takeoff", "flying_traj", "fly_back"):
            _, result = convert("CaptainRequest: {}, CaptainRequestAck: {is_ok: true info { " + state + " {} }}, spent time:1")
            self.assertEqual(cells(result, "flight_state"), [state])
            self.assertEqual(cells(result, "on_ground"), [])

    def test_captain_ack_single_success_and_failed_response(self):
        for state, ground in (("idle", []), ("flying_manual", []), ("landing", [])):
            _, result = convert("CaptainRequest: {}, CaptainRequestAck: {is_ok: true info { " + state + " {} }}, spent time:2")
            self.assertEqual(cells(result, "flight_state"), [state])
            self.assertEqual(cells(result, "on_ground"), ground)
        row, _ = convert("CaptainRequest: {}, CaptainRequestAck: {is_ok: false info { idle {} }}, spent time:2")
        self.assertFalse(any(o["common_field"] == "flight_state" for o in row["observations"]))

    def test_captain_ack_ambiguous_state_is_not_selected(self):
        row, _ = convert("CaptainRequest: {}, CaptainRequestAck: {is_ok: true info { idle {} flying_manual {} }}, spent time:2")
        self.assertFalse(any(o["common_field"] == "flight_state" for o in row["observations"]))

    def test_trajectory_body_clock_is_separate_from_log_header(self):
        text = ('[5117.594 2026-10-19 14:18:46] [I|TrajectoryData]: write csv info:utc_time: 1792387126537\n'
                'source: TRAJECTORY_DATA_DRONE\ngps_status: FC_GPS_GOOD\nlatitude: 37.5\nlongitude: 127.0\naltitude: 13.06\n')
        locator = {"kind": "text", "byte_offset": 0, "byte_length": len(text.encode()), "line_start": 1, "line_end": 7}
        records = list(_aircraft_log(ReadRecord((field("text", text, locator),), locator),
                                    SimpleNamespace(logical_path="control_engine.log", profile_key="hover.x1_pro.aircraft.app_log", profile_version="1")))
        self.assertEqual(len(records), 2)
        parent, sample = records
        self.assertEqual(sample.parent_key, parent.record_key)
        self.assertEqual(sample.record_kind, "trajectory_log_sample")
        self.assertFalse(any(f.field_path == "utc_time" for f in parent.fields))
        self.assertFalse(any(f.field_path.startswith("__parsed.log.") for f in sample.fields))
        self.assertTrue(any(f.field_path == "utc_time" for f in sample.fields))

    def test_rpc_states_and_transitional_ground(self):
        for parent, state, ground in (("get_flight_status_response", "idle", []),
                ("heartbeat_info_response", "flying_manual", []),
                ("heartbeat_info_response", "landing", [])):
            content = state + " {}"
            if parent == "heartbeat_info_response":
                content = "captain_info { " + content + " }"
            _, result = convert("[rpc] { " + parent + " { " + content + " } }")
            self.assertEqual(cells(result, "flight_state"), [state])
            self.assertEqual(cells(result, "on_ground"), ground)

    def test_ambiguous_rpc_is_not_selected(self):
        row, result = convert("[rpc] { heartbeat_info_response { captain_info { idle {} landing {} } } }")
        self.assertFalse(any(o["common_field"] == "flight_state" for o in row["observations"]))
        self.assertEqual(cells(result, "on_ground"), [])

    def test_repeated_rpc_parent_does_not_select_first_state(self):
        row, _ = convert("[rpc] { heartbeat_info_response { captain_info { idle {} } captain_info { flying_traj {} } } }")
        self.assertFalse(any(o["common_field"] == "flight_state" for o in row["observations"]))

    def test_fc_retains_components_and_holds_unproven_units(self):
        body = ("Fc Info: timestamp: 123 Qtimestamp: 456 flight_state: FLIGHT_CONTROL_STATE_FLYING "
                "navigation_info { q { x: 0 y: 0 z: 0 w: 1 } position_f { x: 2 y: 3 z: -4 } "
                "position_e { x: 37 y: 127 z: 8 } velocity_f { x: 1 } drone_geo_yaw_deg: 5 "
                "drone_motor_rpm: 100 drone_motor_rpm: 200 }")
        row, result = convert(body)
        fields = row["parsed_snapshot"]["fields"]
        self.assertTrue(any(f["field_path"] == "navigation_info.q.w" for f in fields))
        self.assertEqual(cells(result, "heading_deg"), [5])
        self.assertEqual(cells(result, "flight_state"), ["FLIGHT_CONTROL_STATE_FLYING"])
        self.assertEqual(cells(result, "on_ground"), [False])
        self.assertEqual(cells(result, "latitude_deg"), [None])
        self.assertEqual(cells(result, "position_x_m"), [None])
        self.assertEqual(cells(result, "height_m"), [None])
        self.assertEqual(cells(result, "sample_time_utc_s"), [])
        self.assertEqual(len(cells(result, "motor_rpm_json")), 2)

    def test_fc_empty_objects_do_not_synthesize_coordinates(self):
        row, _ = convert("Fc Info: timestamp: 0 navigation_info { position_e {} position_f {} }")
        self.assertFalse(any(o["common_field"] in {"raw_latitude", "raw_longitude", "raw_position_x"}
                             for o in row["observations"]))

    def test_fc_truncated_message_rejected(self):
        with self.assertRaises(Exception):
            convert("Fc Info: navigation_info { q { x: 1 }")
