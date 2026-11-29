"""Verify scoped SDK semantics through mapping and Common projection."""
from copy import deepcopy
import unittest

from plugins.fimi_x8_se.loading.projection import project_results
from plugins.fimi_x8_se.loading.semantics import FC_HEART, SDK_SHA256
from plugins.fimi_x8_se.normalization.normalizer import normalize_records
from test_fimi_mapping import field, map_test, parsed


def row(mode=11, phase=3, platform="ios"):
    native = parsed(platform + ".playback", FC_HEART, (
        field("taskMode" if platform == "ios" else "ctrlModel", mode, "uint8" if platform == "ios" else "int8"),
        field("flightPhase", phase, "uint8" if platform == "ios" else "int8"),
    ))
    return next(normalize_records([map_test(native)], run_id="semantic-test"))


def behavior(value):
    return next(r for r in project_results(value) if r["table"] == "behavior")


class FimiSemanticProjectionTests(unittest.TestCase):
    def test_verified_modes_retain_codes_and_field_provenance(self):
        for code, label in ((1,"NORMAL"),(2,"AUTO_TAKE_OFF"),(3,"AUTO_LANDING"),(7,"AUTO_RETURN"),
                            (8,"EMERGENCY_RETURN"),(9,"EMERGENCY_LANDING"),(11,"FOLLOW")):
            with self.subTest(code=code):
                original = row(code); before = deepcopy(original)
                result = behavior(original)
                self.assertEqual(original,before)
                self.assertEqual(result["values"]["flight_mode"],code)
                q = result["quality"]["flight_mode"]
                self.assertEqual(q["status"],"preserved")
                self.assertTrue(q["source_refs"])
                meaning = q["context"]["fimi_interpretation"]
                self.assertEqual((meaning["code"],meaning["label"]),(code,label))
                self.assertEqual(meaning["evidence"]["sha256"],SDK_SHA256)
                self.assertNotIn("flight_action",result["values"])

    def test_phase_meaning_does_not_replace_state_or_assert_command(self):
        result=behavior(row(7,4))
        self.assertEqual(result["values"]["flight_state"],4)
        self.assertEqual(result["quality"]["flight_state"]["context"]["fimi_interpretation"]["label"],"LANDING")
        self.assertEqual(result["quality"]["flight_mode"]["context"]["fimi_interpretation"]["label"],"AUTO_RETURN")
        self.assertFalse(any(r["table"]=="control" for r in project_results(row(7,4))))

    def test_unknown_codes_do_not_inherit_sdk_meanings(self):
        for value in (row(255,255),):
            for q in behavior(value)["quality"].values():
                self.assertNotIn("fimi_interpretation",q["context"])

    def test_artifact_cannot_inject_semantics_or_relabel_unsupported_code(self):
        original=row(255,255)
        for obs in original["observations"]:
            obs["source_semantics"]={"fimi_interpretation":{"label":"FOLLOW"}}
        result=behavior(original)
        self.assertEqual(result["values"]["flight_mode"],255)
        self.assertNotIn("fimi_interpretation",result["quality"]["flight_mode"]["context"])
        original=row()
        next(o for o in original["observations"] if o["common_field"]=="flight_mode")["raw_value"]=7
        self.assertNotIn("flight_mode",behavior(original)["values"])
