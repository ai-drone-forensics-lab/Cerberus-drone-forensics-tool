"""Height joins carry a verified BOX witness, not a guessed mobile datum."""

from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from engine.tests.integration import test_fimi_source_parsing as fixtures
from plugins.fimi_x8_se.loading import ingest_fimi_results
from plugins.fimi_x8_se.loading.box_evidence import BoxBootEvidence
from plugins.fimi_x8_se.loading.height_evidence import BoxHeightEvidence
from plugins.fimi_x8_se.loading.projection import project_results
from plugins.fimi_x8_se.mapping.jsonl import map_prepared_inputs
from plugins.fimi_x8_se.normalization.runner import normalize_mapped_handoff


class HeightEvidenceTests(unittest.TestCase):
    def test_artifact_cannot_grant_its_own_height_receipt(self):
        fixture, context = self.prepared(self.frames())
        with context as (case, ready):
            mapped = map_prepared_inputs(case, (ready,), case.case_dir.parent / "mapped", registry=fixture.registry)
            final = normalize_mapped_handoff(mapped.mapped_manifest, case.case_dir.parent / "final")
            from plugins.fimi_x8_se.loading import loader
            original = loader._load

            def forged(data):
                value = original(data)
                if isinstance(value.get("normalization"), dict):
                    value["_verified_fimi_height"] = {"value_m": 999.}
                return value

            # Inject after normal JSON decoding, before the private-receipt guard.
            with patch.object(loader, "_load", forged):
                with self.assertRaisesRegex(ValueError, "private verification receipt"):
                    ingest_fimi_results(case, final.normalized_manifest)
            with closing(sqlite3.connect(case.case_dir / "common.sqlite3")) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM source_record").fetchone(), (0,))

    def prepared(self, frames):
        fixture = fixtures.FimiSourceParsingTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        return fixture, fixture._prepared("aircraft.blackbox", "BLACKBOX/000001.BOX", b"".join(frames))

    def frames(self, nav_tick=1004):
        return [fixtures._box(0x32, 519, 1000, ((331, "f", 12.5),)),
                fixtures._box(0x0A, 431, nav_tick, ((251, "d", 37.5), (243, "d", 127.25), (241, "B", 12))),
                fixtures._box(0x32, 519, 1020, ((331, "f", 13.5),))]

    def test_loader_attaches_height_to_navigation_with_original_source_trace(self):
        fixture, context = self.prepared(self.frames())
        with context as (case, ready):
            root = case.case_dir.parent
            mapped = map_prepared_inputs(case, (ready,), root / "mapped", registry=fixture.registry)
            final = normalize_mapped_handoff(mapped.mapped_manifest, root / "final")
            seal = final.normalized.read_bytes()
            loaded = ingest_fimi_results(case, final.normalized_manifest)
            self.assertEqual(final.normalized.read_bytes(), seal)
            with closing(sqlite3.connect(loaded.database)) as db:
                native = db.execute("SELECT height_m,height_ref,height_basis_id FROM time_position WHERE height_m=12.5 AND observation_role='box_attitude'").fetchone()
                nav = db.execute("SELECT height_m,height_ref,height_basis_id,quality_json FROM time_position WHERE latitude_deg=37.5").fetchone()
                self.assertIsNotNone(nav)
                self.assertEqual(nav[:3], native)
                quality = json.loads(nav[3])["height_m"]
                self.assertEqual(quality["status"], "valid")
                self.assertAlmostEqual(quality["context"]["apart_s"], .004)
                self.assertEqual(quality["context"]["source_boot_ms"], 1000)
                self.assertIn("/observations/", quality["source_refs"][0]["path"])
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            # Both the current and older readers can consume a height in the
            # position row itself; no downstream nearest-height join is needed.
            from cerberus_engine.analysis.runner import run_analysis
            analysis = root / "analysis.sqlite3"
            summary = run_analysis(loaded.database, analysis)
            self.assertEqual(summary.status, "done")
            with closing(sqlite3.connect(analysis)) as db:
                self.assertEqual(db.execute("SELECT alt_m,height_ref FROM norm_record WHERE lat=37.5").fetchone(),
                                 (12.5, "relative"))

    def test_tied_disagreeing_heights_are_not_published_as_navigation_height(self):
        fixture, context = self.prepared(self.frames(nav_tick=1010))
        with context as (case, ready):
            mapped = map_prepared_inputs(case, (ready,), case.case_dir.parent / "mapped", registry=fixture.registry)
            final = normalize_mapped_handoff(mapped.mapped_manifest, case.case_dir.parent / "final")
            loaded = ingest_fimi_results(case, final.normalized_manifest)
            with closing(sqlite3.connect(loaded.database)) as db:
                self.assertEqual(db.execute("SELECT height_m FROM time_position WHERE latitude_deg=37.5").fetchone(), (None,))

    def test_reset_clock_disables_height_join(self):
        frames = self.frames()
        frames[-1] = fixtures._box(0x32, 519, 900, ((331, "f", 13.5),))
        fixture, context = self.prepared(frames)
        with context as (case, ready):
            mapped = map_prepared_inputs(case, (ready,), case.case_dir.parent / "mapped", registry=fixture.registry)
            boot = BoxBootEvidence()
            heights = BoxHeightEvidence(boot)
            rows = [json.loads(line) for line in mapped.mapped.read_text(encoding="utf-8").splitlines()]
            for row in rows:
                boot.observe(row)
                heights.observe(row)
            self.assertIsNone(heights.for_row(rows[1], None, None))

    def test_mobile_join_requires_flight_and_clock_receipts_and_preserves_reported_height(self):
        from engine.tests.unit.test_fimi_normalization import FC_POSITION, mapped, parsed
        from plugins.fimi_x8_se.normalization.normalizer import normalize_records
        row = mapped("android", FC_POSITION, "playback", 0,
                     [parsed("height", 105., semantics={"unit": "m"}),
                      parsed("latitude", 37.5, semantics={"unit": "deg"}),
                      parsed("longitude", 127.25, semantics={"unit": "deg"})],
                     [("raw_altitude", "height"), ("raw_latitude", "latitude"), ("raw_longitude", "longitude")])
        row = next(normalize_records([row], run_id="norm"))
        original = deepcopy(row)
        boot = SimpleNamespace(files={("box", "file"): {"eligible": True, "count": 2, "sha256": "a" * 64}})
        heights = BoxHeightEvidence(boot)
        source = {"source_input_ref": "box", "source_file_ref": "file", "run_id": "mapping",
                  "record_id": "height-record", "profile_id": "fimi.x8_se_2022_v2.aircraft.blackbox",
                  "profile_revision": "1", "path": "/parsed_snapshot/fields/1"}
        heights.samples[("box", "file")][1000] = {"identity": ("box", "file"), "source_sha256": "a" * 64,
            "value_m": 12.5, "source_boot_ms": 1000, "source_ref": source}
        flight = {"utc_minus_boot_s": 100., "clock_valid_boot_span_s": [0., 2.],
                  "aircraft": {"identity": ["box", "file"], "sha256": "a" * 64},
                  "key": "flight", "receipt_uncertainty_s": .2}
        clock = {"utc_s": 101.004}
        self.assertIsNone(heights.for_row(row, None, clock))
        self.assertIsNone(heights.for_row(row, flight, None))
        receipt = heights.for_row(row, flight, clock)
        self.assertIsNotNone(receipt)
        projected = project_results({**row, "_verified_fimi_height": receipt})
        position = next(result for result in projected if result["table"] == "time_position")
        self.assertEqual(position["values"]["height_m"], 12.5)
        self.assertEqual(position["values"]["height_ref"], "takeoff_relative")
        self.assertEqual(position["quality"]["height_m"]["context"]["reported_mobile_height"]["value_m"], 105.)
        self.assertEqual(row, original)
        self.assertIsNone(heights.nearest(("box", "other"), "a" * 64, 1000))
        self.assertIsNone(heights.nearest(("box", "file"), "b" * 64, 1000))
        self.assertIsNone(heights.nearest(("box", "file"), "a" * 64, 1300))


if __name__ == "__main__":
    unittest.main()
