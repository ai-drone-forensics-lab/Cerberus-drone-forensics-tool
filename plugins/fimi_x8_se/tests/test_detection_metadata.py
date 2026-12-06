"""Keep parser-profile identity separate from source observations."""

from pathlib import Path
from contextlib import closing
import json
import sqlite3
from types import SimpleNamespace
from uuid import UUID
import unittest

from plugins.fimi_x8_se.loading.storage import _run_manifest


class DetectionMetadataTests(unittest.TestCase):
    def test_common_load_and_replay_preserve_profile_without_observed_model(self):
        from test_fimi_common_load import FimiCommonLoadTests
        from plugins.fimi_x8_se.loading import ingest_fimi_results

        fixture = FimiCommonLoadTests()
        self.addCleanup(fixture.doCleanups)
        with fixture._published() as (case, _, final):
            loaded = ingest_fimi_results(case, final.normalized_manifest)
            with closing(sqlite3.connect(loaded.database)) as db:
                run_id, raw = db.execute(
                    "SELECT common_run_id, source_manifest_json FROM common_run").fetchone()
                manifest = json.loads(raw)
                detection = manifest.pop("detected_aircraft")
                self.assertEqual(detection["manufacturer"], "XIAOMI")
                self.assertEqual(detection["model"], "FIMI X8 SE 2022 V2")
                self.assertEqual(detection["basis"], "parser_execution_profile")
                tables = ("source_record", "aircraft", "time_position", "control")
                before = {table: db.execute(f"SELECT * FROM {table}").fetchall() for table in tables}
                self.assertTrue(all(row[0] is None for row in db.execute("SELECT model FROM aircraft")))
                db.execute("UPDATE common_run SET source_manifest_json = ? WHERE common_run_id = ?",
                           (json.dumps(manifest), run_id))
                db.commit()
            ingest_fimi_results(case, final.normalized_manifest)
            with closing(sqlite3.connect(loaded.database)) as db:
                restored = json.loads(db.execute("SELECT source_manifest_json FROM common_run").fetchone()[0])
                self.assertEqual(restored["detected_aircraft"], detection)
                self.assertEqual({k: v for k, v in restored.items() if k != "detected_aircraft"}, manifest)
                self.assertEqual({table: db.execute(f"SELECT * FROM {table}").fetchall() for table in tables}, before)
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            ingest_fimi_results(case, final.normalized_manifest)
            with closing(sqlite3.connect(loaded.database)) as db:
                self.assertEqual(json.loads(db.execute("SELECT source_manifest_json FROM common_run").fetchone()[0]), restored)

    def test_manifest_preserves_detection_without_creating_aircraft_observation(self):
        source = UUID(int=1)
        evidence = SimpleNamespace(input=lambda _: (None, {
            "original_uri": "file:///evidence.tar", "source_kind": "TAR",
            "source_platform": "aircraft", "source_sha256": "a" * 64,
        }))
        span = SimpleNamespace(input_id=source, start=0, count=1,
                               profile="fimi.x8_se_2022_v2.aircraft.blackbox", revision="1")
        row = {"manufacturer": "FIMI", "model": "X8 SE 2022 V2", "profile_id": span.profile,
               "schema_version": "cerberus.mapped.v4",
               "normalization": {"run_id": "normalized", "config_hash": "hash"}}
        manifest = _run_manifest({"mapping_run_id": "mapped"}, Path("normalized.jsonl"),
                                 {"sha256": "b" * 64, "record_count": 1}, span, source, evidence, row)
        self.assertEqual(manifest["detected_aircraft"], {
            "manufacturer": "XIAOMI", "model": "FIMI X8 SE 2022 V2",
            "basis": "parser_execution_profile", "profile_id": span.profile,
            "parser_identity": {"manufacturer": "FIMI", "model": "X8 SE 2022 V2"},
        })
        self.assertNotIn("aircraft", manifest)


if __name__ == "__main__":
    unittest.main()
