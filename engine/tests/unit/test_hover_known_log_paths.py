"""Known HOVER log names enter probing without relying on S3 coverage."""
from io import BytesIO
from pathlib import Path
import unittest

from cerberus_engine.detection.catalog import catalog_rules


class HoverKnownLogPathTests(unittest.TestCase):
    def setUp(self):
        self.rule = next(rule for rule in catalog_rules() if rule.key == "HOV03")

    def test_numeric_rotations_and_obstacle_log_are_path_candidates(self):
        self.assertEqual(self.rule.version, "3")
        for name in ("track_manager.0.log", "track_manager.12.log", "track_manager.0001.log",
                     "obstacle_avoidance.log"):
            with self.subTest(name=name):
                self.assertIn("S2", self.rule.match(name, ()))
        self.assertEqual(self.rule.match("logs/track_manager_log/track_manager.12.log", ()), ("S1", "S2"))
        self.assertEqual(self.rule.match("logs/obstacle_avoidance_log/obstacle_avoidance.log", ()), ("S1", "S2"))

    def test_rotations_do_not_widen_arbitrary_log_names(self):
        for name in ("track_manager.x.log", "track_manager.1backup.log", "track_manager.1.old.log",
                     "track_manager.-1.log", "track_manager..log", "unrelated.12.log",
                     "obstacle_avoidance.1.log"):
            with self.subTest(name=name):
                self.assertEqual(self.rule.match(name, ()), ())

    def test_path_match_still_requires_actual_hover_content(self):
        for name in ("track_manager.0.log", "obstacle_avoidance.log"):
            self.assertIn("S2", self.rule.match(name, ()))
            self.assertNotEqual(self.rule.probe(BytesIO(b"ordinary log text\n"), Path(name)).status, "identified")
            checked = self.rule.probe(BytesIO(
                b"[1 2026-10-30 12:00:00] [I|captain]: Enter Mission: follow\n"), Path(name))
            self.assertEqual(checked.status, "identified")


if __name__ == "__main__":
    unittest.main()
