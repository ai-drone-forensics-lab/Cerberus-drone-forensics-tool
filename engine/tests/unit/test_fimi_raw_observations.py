"""Keep numeric observations distinct from unverified physical meanings."""
from copy import deepcopy
import unittest

from plugins.fimi_x8_se.loading.raw_observations import AXES, KEY, box_raw_observation
from plugins.fimi_x8_se.scenario_observations import collect_observations
from test_fimi_box_observations import box, NAV, ATTITUDE


def sample(layout=NAV, **values):
    row = box(0, 1000, layout, **values)
    for i, field in enumerate(row["parsed_snapshot"]["fields"]):
        field["locator"] = {"kind": "binary", "byte_offset": 100+i*4, "byte_length": 4}
    return row


def source(field):
    return {"field_path": field["field_path"], "field_locator": deepcopy(field["locator"])}


class FimiRawObservationTests(unittest.TestCase):
    def test_inactive_target20_is_only_same_record_raw_context(self):
        row = sample(task_mode=11, ai_vision_on=0, trk_status=20)
        original = deepcopy(row)
        value = box_raw_observation(row, source)
        self.assertFalse(value["raw_mode11_ai1"])
        self.assertEqual(value["raw_codes"]["trk_status"], 20)
        self.assertIsNone(value["target_loss"])
        self.assertIsNone(value["same_target_reacquisition"])
        self.assertEqual(value["semantic_status"], "unconfirmed")
        self.assertEqual(row, original)
        self.assertEqual(value["source_refs"][-1]["field_path"], "trk_status")

    def test_missing_and_duplicate_codes_do_not_become_false_or_zero(self):
        row = sample(task_mode=11, trk_status=0)
        row["parsed_snapshot"]["fields"].append(deepcopy(row["parsed_snapshot"]["fields"][-1]))
        value = box_raw_observation(row, source)
        self.assertIsNone(value["raw_mode11_ai1"])
        self.assertNotIn("trk_status", value["raw_codes"])
        self.assertNotIn("ai_vision_on", value["raw_codes"])

    def test_unsupported_profile_revision_layout_and_failed_parse_are_ignored(self):
        for key, value in (("profile_revision", "2"), ("platform", "ios"), ("profile_id", "other")):
            row = sample(trk_status=20);row[key] = value
            self.assertIsNone(box_raw_observation(row, source))
        row = sample(trk_status=20);row["record_ref"]["structure"]["record_structure"] = "unknown"
        self.assertIsNone(box_raw_observation(row, source))
        row = sample(trk_status=20);row["parsed_snapshot"]["parse_status"] = "partial"
        self.assertIsNone(box_raw_observation(row, source))

    def test_exact_numeric_zero_does_not_establish_calibration(self):
        row = sample(ATTITUDE, stick_roll=0., stick_pitch=-0., stick_throttle=.0001, stick_yaw=-1.)
        value = box_raw_observation(row, source)
        self.assertEqual([value["axes"][k]["numeric_state"] for k in AXES],
                         ["raw_zero", "raw_zero", "raw_nonzero", "raw_nonzero"])
        self.assertEqual(value["calibration_status"], "unconfirmed")
        self.assertNotIn("neutral_band", value)
        self.assertNotIn("direction", value)

    def test_missing_nonfinite_ambiguous_or_unlocated_axes_are_unknown(self):
        row = sample(ATTITUDE, stick_roll=0., stick_pitch=float('nan'), stick_throttle=1.)
        row["parsed_snapshot"]["fields"][-1].pop("locator")
        value = box_raw_observation(row, source)
        self.assertEqual([value["axes"][k]["numeric_state"] for k in AXES],
                         ["raw_zero", "unknown", "unknown", "unknown"])
        self.assertTrue(all(value["axes"][k]["raw_value"] is None for k in AXES[1:]))

    def test_report_keeps_separate_streams_and_relative_source_refs(self):
        rows = [sample(task_mode=11, ai_vision_on=1, trk_status=20),
                sample(ATTITUDE, stick_roll=0., stick_pitch=.5)]
        recording, = collect_observations(rows)["aircraft_recordings"]
        tracking = recording["tracking_samples"][0][KEY]
        self.assertTrue(tracking["raw_mode11_ai1"])
        self.assertEqual(recording["raw_control_summary"]["axes"]["stick_roll"], {"raw_zero": 1})
        self.assertEqual(recording["raw_control_summary"]["axes"]["stick_yaw"], {"unknown": 1})
        self.assertIsNone(recording["raw_control_samples"][0]["utc_s"])
        self.assertEqual(recording["position_samples"], 0)
