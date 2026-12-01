"""Exercise FIMI producers against the schema-7 engine consumer from PR #176."""

from contextlib import closing
import importlib.util
import json
import sqlite3
import unittest

from cerberus_engine.analysis.runner import run_analysis
from cerberus_engine.cases.session import CaseSession
from plugins.fimi_x8_se.loading import ingest_fimi_results
from plugins.fimi_x8_se.mapping.jsonl import map_prepared_inputs
from plugins.fimi_x8_se.normalization.runner import normalize_mapped_handoff
from plugins.fimi_x8_se.pipeline import process_prepared_inputs
import test_fimi_source_parsing as box_fixtures
import test_fimi_automatic_scope as mobile_fixtures


@unittest.skipUnless(importlib.util.find_spec("cerberus_engine.analysis.observations"),
                     "Requires the common.observations.v1 engine consumer (PR #176)")
class FimiObservationConsumerTests(unittest.TestCase):
    def analyse(self, common, destination):
        result = run_analysis(common, destination)
        self.assertEqual(result.status, "done")
        db = sqlite3.connect(destination)
        self.addCleanup(db.close)
        self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (8,))
        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
        self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(db.execute(
            "SELECT count(*) FROM observation_diagnostic WHERE origin='engine'"
        ).fetchone(), (0,))
        return db

    def test_box_measurements_and_unknown_controls_reach_analysis(self):
        fixture = box_fixtures.FimiSourceParsingTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        frames = b"".join((
            box_fixtures._box(0x0A, 431, 1200, ((169, "f", 12.5), (128, "B", 20))),
            box_fixtures._box(0x32, 519, 1300, ((331, "f", -2.5),)),
            box_fixtures._box(0x64, 66, 1400, (
                (5, "f", 3), (9, "f", 4), (13, "f", 0),
                (29, "f", 0), (33, "f", 0), (37, "f", 1),
            )),
        ))
        with fixture._prepared("aircraft.blackbox", "BLACKBOX/000001.BOX", frames) as (case, ready):
            root = case.case_dir.parent
            mapped = map_prepared_inputs(case, (ready,), root / "mapped", registry=fixture.registry)
            final = normalize_mapped_handoff(mapped.mapped_manifest, root / "normalized")
            loaded = ingest_fimi_results(case, final.normalized_manifest)
            db = self.analyse(loaded.database, root / "analysis.sqlite3")
            found = db.execute("""SELECT s.quantity, v.value, s.value_kind, s.reference_status,
                s.time_status, s.timeline FROM measurement_value v
                JOIN measurement_series s USING (series_id) ORDER BY s.quantity, v.value""").fetchall()
            self.assertEqual([(r[0], r[1]) for r in found], [
                ("acceleration_norm", 1.0), ("acceleration_norm", 5.0),
                ("distance_from_home", 12.5), ("height", -2.5),
            ])
            self.assertTrue(all(row[4] == "unavailable" and row[5] is None for row in found))
            self.assertEqual(db.execute("SELECT count(*) FROM control_axis_definition").fetchone(), (4,))
            self.assertEqual(db.execute("SELECT sum(neutral),sum(non_neutral),sum(unknown) FROM control_input_part").fetchone(), (0, 0, 1))
            self.assertEqual(db.execute("SELECT count(*) FROM state_interval WHERE semantic_key LIKE 'tracking.%'").fetchone(), (0,))
            self.assertGreater(db.execute("SELECT count(*) FROM observation_diagnostic WHERE origin='producer' AND code='state_semantics_unconfirmed'").fetchone()[0], 0)

    def test_protected_mobile_measurements_time_and_semantics(self):
        for platform in ("android", "ios"):
            with self.subTest(platform=platform):
                fixture = mobile_fixtures.AutomaticScopeTests()
                fixture.setUp()
                self.addCleanup(fixture.doCleanups)
                source = fixture.source(platform=platform)
                with CaseSession(fixture.root / "case", aircraft_model="X8 SE 2022 V2") as case:
                    prepared = fixture.prepared(case, source, platform)
                    flow = process_prepared_inputs(case, (prepared,), fixture.root / "flow", registry=fixture.registry)
                    self.assertIsNotNone(flow.common, flow.diagnostics)
                    self.assertFalse(flow.common.rejected_records)
                    db = self.analyse(flow.common.database, fixture.root / "analysis.sqlite3")
                    values = db.execute("""SELECT s.quantity, v.value, s.reference_status,
                        s.time_status, s.timeline FROM measurement_value v
                        JOIN measurement_series s USING (series_id) ORDER BY s.quantity""").fetchall()
                    self.assertEqual(len(values), 2)
                    self.assertEqual([row[0] for row in values], ["distance_from_home", "height"])
                    self.assertAlmostEqual(values[0][1], 20.51, places=4)
                    self.assertEqual(values[1][1], 2.5)
                    self.assertTrue(all(row[2:] == ("unconfirmed", "available", "utc") for row in values))
                    self.assertEqual(db.execute("SELECT sum(neutral),sum(non_neutral),sum(unknown) FROM control_input_part").fetchone(), (0, 0, 1))
                    keys = {row[0] for row in db.execute("SELECT semantic_key FROM state_interval WHERE semantic_key IS NOT NULL")}
                    self.assertIn("flight.mode.follow", keys)
                    self.assertIn("flight.phase.airborne", keys)
                    with closing(sqlite3.connect(flow.common.database)) as common:
                        self.assertEqual(common.execute("PRAGMA user_version").fetchone(), (5,))
                        required, = common.execute("SELECT quality_json FROM control WHERE event_role='control_input'").fetchone()
                        self.assertEqual(len(json.loads(required)['common_observations']['control_axes']['required_axes']), 4)
