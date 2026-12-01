"""Keep SDK state labels separate from requests and other platforms' enums."""

import unittest

from plugins.fimi_x8_se.loading.reviewed_semantics import warning_interpretation
from plugins.fimi_x8_se.loading.semantics import SDK_SHA256, reference_interpretation


class IosModeReferenceTests(unittest.TestCase):
    def row(self, **changes):
        return {"platform": "ios", "profile_revision": "1",
                "profile_id": "fimi.x8_se_2022_v2.ios.playback_encrypted",
                "record_ref": {"structure": {"record_structure": "playback / 0C:01 / FcHeart"}},
                **changes}

    def observation(self, code, field="taskMode", common="flight_mode"):
        return {"common_field": common, "raw_value": code, "raw_value_encoding": "native",
                "source_fields": [{"field_path": field, "value": code, "value_encoding": "native"}]}

    def test_sdk_raw_values_and_the_gap_before_comet(self):
        for code, label in ((1, "NORMAL"), (2, "AUTO_TAKE_OFF"), (3, "AUTO_LANDING"),
                            (7, "AUTO_RETURN"), (11, "FOLLOW"), (18, "COMET")):
            with self.subTest(code=code):
                result = reference_interpretation(self.row(), self.observation(code))
                self.assertEqual(result["label"], label)
                self.assertEqual(result["assertion"], "reported_state_code_meaning")
                self.assertEqual(result["evidence"]["sha256"], SDK_SHA256)
        self.assertIsNone(reference_interpretation(self.row(), self.observation(17)))

    def test_other_fields_revisions_and_unverified_codes_stay_unknown(self):
        self.assertIsNone(reference_interpretation(self.row(), self.observation(11, "ctrlModel")))
        self.assertIsNone(reference_interpretation(self.row(), self.observation(True)))
        self.assertIsNone(reference_interpretation(self.row(profile_revision="2"), self.observation(11)))
        self.assertIsNone(reference_interpretation(self.row(), self.observation(99, "flightPhase", "flight_state")))

    def test_encrypted_profile_keeps_verified_sdk_flight_phases(self):
        for code, label in ((2, "TAKE_OFF"), (3, "AERIAL"), (4, "LANDING")):
            value = reference_interpretation(self.row(), self.observation(code, "flightPhase", "flight_state"))
            self.assertEqual(value["label"], label)

    def test_android_warning_definitions_are_not_applied_to_ios(self):
        row = self.row(record_ref={"structure": {"record_structure": "playback / 0C:04 / FcErrCode"}})
        self.assertIsNone(warning_interpretation(row, {"common_field": "warning_event"}))
