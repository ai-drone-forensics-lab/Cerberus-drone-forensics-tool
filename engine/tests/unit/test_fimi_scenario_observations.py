"""Check scenario aggregation boundaries and source-clock requirements."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from plugins.fimi_x8_se.scenario_observations import collect_observations, write_observations


def row(sequence, elapsed, kind, values, *, platform="ios", file="one", utc=1000):
    field_values = {"경과시간": elapsed, **values}
    return {
        "run_id": "run", "record_seq": sequence, "platform": platform,
        "profile_id": f"fimi.x8_se_2022_v2.{platform}.playback", "profile_revision": "1",
        "parser_version": "test", "observations": [],
        "record_ref": {"source_sequence": sequence, "record_id": f"record-{file}-{sequence}",
                       "source": {"source_file": file, "source_sha256": "a"*64},
                       "locator": {"source_input_ref": "input", "file_entry_id": file},
                       "structure": {"record_structure": f"playback / {kind}",
                                     "recording_label": "1900-01-01T00:00:00"}},
        "parsed_snapshot": {"parse_status": "ok", "fields": [
            {"field_path": name, "value": value, "field_status": "ok", "presence": "present",
             "value_encoding": "native"} for name, value in field_values.items()]},
        "normalization": {"records": [{"table": "time_position", "quality": {"log_elapsed_s": {
            "context": {"app_record_time_status": "confirmed" if utc is not None else "unconfirmed",
                        "app_record_time_utc_s": utc,
                        "app_record_time_evidence": {"key": "clock"}}}}}]},
    }


class FimiScenarioObservationTests(unittest.TestCase):
    def test_geometry_uses_valid_fixes_and_breaks_across_gaps(self):
        def sport(seq, ms, lon):
            return row(seq, ms, "0C:02 / FcSportState", {"latitude": 0, "longitude": lon,
                       "height": 6.91, "homeDistance": 20.51})
        result = collect_observations([sport(0, 0, 1), sport(1, 1000, 1.001), sport(2, 10000, 2)])
        recording, = result["recordings"]
        self.assertAlmostEqual(recording["path_m"], 111.1949266, places=4)
        self.assertEqual(recording["path_breaks"], 1)
        self.assertEqual(recording["reported_home_distance_m"]["max"], 20.51)
        self.assertEqual(recording["height_reference"], "unconfirmed")

    def test_copy_files_are_separate_and_filename_never_supplies_utc(self):
        a = row(0, 0, "0C:01 / FcHeart", {"taskMode": 11}, file="one", utc=None)
        b = row(0, 0, "0C:01 / FcHeart", {"taskMode": 11}, file="two", utc=None)
        recordings = collect_observations([a, b])["recordings"]
        self.assertEqual(len(recordings), 2)
        self.assertTrue(all(r["modes"][0]["first_utc_s"] is None for r in recordings))

    def test_intervals_stop_at_last_observation_and_count_raw_rc_activity(self):
        rows = [row(0, 0, "0C:01 / FcHeart", {"taskMode": 11}),
                row(1, 100, "0B:02 / RC", {f"rc{i}": 512 for i in range(4)}),
                row(2, 200, "0B:02 / RC", {"rc0": 512, "rc1": 513, "rc2": 512, "rc3": 512}),
                row(3, 400, "0C:01 / FcHeart", {"taskMode": 11}),
                row(4, 500, "0B:02 / RC", {f"rc{i}": 512 for i in range(4)}),
                row(5, 600, "0C:01 / FcHeart", {"taskMode": 1}),
                row(6, 100, "0C:01 / FcHeart", {"taskMode": 1})]
        recording, = collect_observations(rows)["recordings"]
        self.assertEqual(len(recording["modes"]), 3)
        follow = recording["modes"][0]
        self.assertEqual(follow["last_elapsed_s"], .4)
        self.assertEqual(follow["next_elapsed_s"], .6)
        self.assertEqual(follow["rc"]["neutral_samples"], 2)
        self.assertEqual(follow["rc"]["nonneutral_samples"], 1)

    def test_unconfirmed_ios_cache_not_in_scenario_metrics(self):
        r = row(0, -500, "0C:02 / FcSportState", {"latitude": 37, "longitude": 126}, utc=None)
        recording, = collect_observations([r])["recordings"]
        self.assertEqual(recording["sport_samples"], 0)
        self.assertEqual(sum(recording["record_counts"].values()), 1)

    def test_rc_windows_do_not_mix_repeated_elapsed_times_after_reset(self):
        rows = [row(0, 0, "0C:01 / FcHeart", {"taskMode": 11}),
                row(1, 100, "0B:02 / RC", {f"rc{i}": 512 for i in range(4)}),
                row(2, 400, "0C:01 / FcHeart", {"taskMode": 11}),
                row(3, 0, "0C:01 / FcHeart", {"taskMode": 11}),
                row(4, 100, "0B:02 / RC", {f"rc{i}": 513 for i in range(4)}),
                row(5, 400, "0C:01 / FcHeart", {"taskMode": 11})]
        recording, = collect_observations(rows)["recordings"]
        first, second = recording["modes"]
        self.assertEqual(first["rc"]["samples"], 1)
        self.assertEqual(first["rc"]["nonneutral_samples"], 0)
        self.assertEqual(second["rc"]["samples"], 1)
        self.assertEqual(second["rc"]["nonneutral_samples"], 1)

    def test_changed_input_cannot_publish_report(self):
        with TemporaryDirectory() as directory:
            source, target = Path(directory)/"input.jsonl", Path(directory)/"output.json"
            source.write_text(json.dumps(row(0, 0, "0C:01 / FcHeart", {"taskMode": 11}))+"\n", encoding="utf8")
            with self.assertRaisesRegex(ValueError, "changed after publication"):
                write_observations(source, target, expected_sha256="0"*64)
            self.assertFalse(target.exists())
            self.assertFalse(target.with_suffix(".json.partial").exists())


if __name__ == "__main__":
    unittest.main()
