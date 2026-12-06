"""Exercise FIMI producers against the schema-7 engine consumer from PR #176."""

from contextlib import closing
import importlib.util
import json
import sqlite3
import struct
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
    def test_mobile_unverified_rc_mode_does_not_gain_axis_definitions(self):
        for platform in ('android', 'ios'):
            with self.subTest(platform=platform):
                fixture = mobile_fixtures.AutomaticScopeTests()
                fixture.setUp()
                self.addCleanup(fixture.doCleanups)
                source = fixture.source(platform=platform)
                path, = source.rglob('*.playback')
                frame = mobile_fixtures.playback
                data = (frame(b'\x0e\x05', bytes([5])*3, 0)
                        + frame(b'\x0b\x12', b'\x02', 100)
                        + frame(b'\x0b\x02', struct.pack('<HHHH', 512,512,512,512), 700)
                        + frame(b'\x0e\x05', bytes([6])*3, 1000))
                path.write_bytes(mobile_fixtures.protect(data, platform, 'playback'))
                with CaseSession(fixture.root/'case', aircraft_model='X8 SE 2022 V2') as case:
                    ready = fixture.prepared(case, source, platform)
                    flow = process_prepared_inputs(case, (ready,), fixture.root/'flow', registry=fixture.registry)
                    db = self.analyse(flow.common.database, fixture.root/'analysis.sqlite3')
                    self.assertEqual(db.execute('SELECT count(*) FROM control_axis_definition').fetchone(), (0,))
                    self.assertEqual(db.execute('SELECT count(*) FROM action').fetchone(), (0,))

    def test_mobile_raw_neutral_non_neutral_and_out_of_range_reach_analysis(self):
        for platform in ('android', 'ios'):
            with self.subTest(platform=platform):
                fixture = mobile_fixtures.AutomaticScopeTests()
                fixture.setUp()
                self.addCleanup(fixture.doCleanups)
                source = fixture.source(platform=platform)
                path, = source.rglob('*.playback')
                frame = mobile_fixtures.playback
                heart = bytearray(13)
                heart[6], heart[7] = 3, 11
                data = (frame(b'\x0e\x05', bytes([5])*3, 0)
                        + frame(b'\x0b\x12', b'\x01', 100)
                        + frame(b'\x0c\x01', heart, 200))
                for offset, channels in [(300,(512,512,512,512)), (400,(513,512,512,512)),
                                         (500,(65535,512,512,512))]:
                    data += frame(b'\x0b\x02', struct.pack('<HHHH', *channels), offset)
                data += frame(b'\x0e\x05', bytes([6])*3, 1000)
                path.write_bytes(mobile_fixtures.protect(data, platform, 'playback'))
                with CaseSession(fixture.root/'case', aircraft_model='X8 SE 2022 V2') as case:
                    ready = fixture.prepared(case, source, platform)
                    flow = process_prepared_inputs(case, (ready,), fixture.root/'flow', registry=fixture.registry)
                    db = self.analyse(flow.common.database, fixture.root/'analysis.sqlite3')
                    self.assertEqual(db.execute('SELECT sum(neutral),sum(non_neutral),sum(unknown) FROM control_input_part').fetchone(), (1,1,1))
                    self.assertEqual(db.execute('SELECT count(*) FROM action').fetchone(), (0,))
                    self.assertEqual(db.execute("SELECT count(*) FROM state_interval WHERE semantic_key LIKE 'tracking.%'").fetchone(), (0,))
                    reasons = [json.loads(r[0]) for r in db.execute('SELECT unknown_reasons FROM control_input_part WHERE unknown>0')]
                    self.assertTrue(any('out_of_range' in r for r in reasons), reasons)
                    with closing(sqlite3.connect(flow.common.database)) as common:
                        definitions = [d for q, in common.execute("SELECT quality_json FROM control WHERE event_role='control_input'")
                                       for d in json.loads(q)['common_observations']['control_axes']['definitions'].values()]
                        self.assertTrue(definitions)
                        self.assertTrue(all(d['direction'] is None and d['neutral_band']==[512,512] for d in definitions))
                        self.assertTrue(all(d['source_refs'][0]['field_locator'] for d in definitions))

    def analyse(self, common, destination):
        result = run_analysis(common, destination)
        self.assertEqual(result.status, "done")
        db = sqlite3.connect(destination)
        self.addCleanup(db.close)
        self.assertIn(db.execute("PRAGMA user_version").fetchone(), ((8,), (9,)))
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
            box_fixtures._box(0x0A, 431, 1200, ((169, "f", 12.5), (128, "B", 20), (124, "B", 1), (61, "B", 11))),
            box_fixtures._box(0x32, 519, 1300, ((331, "f", -2.5), (12, "f", .25))),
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
            with closing(sqlite3.connect(loaded.database)) as common:
                quality, = common.execute("SELECT quality_json FROM behavior WHERE target_detection_state IS NOT NULL").fetchone()
                raw = json.loads(quality)["fimi_box_raw_observation"]
                self.assertEqual(raw["raw_codes"]["trk_status"], 20)
                self.assertTrue(raw["raw_mode11_ai1"])
                self.assertIsNone(raw["target_loss"])
                quality, = common.execute("SELECT quality_json FROM control WHERE control_aileron IS NOT NULL").fetchone()
                quality = json.loads(quality)
                raw = quality["fimi_box_raw_observation"]
                self.assertEqual(raw["axes"]["stick_roll"]["numeric_state"], "raw_zero")
                self.assertEqual(raw["axes"]["stick_pitch"]["numeric_state"], "raw_nonzero")
                ref, = raw["axes"]["stick_pitch"]["source_refs"]
                self.assertEqual(ref["field_locator"]["payload_relative_offset"], 12)
                definitions = quality["common_observations"]["control_axes"]["definitions"]
                self.assertTrue(all(d["neutral_band"] is None and d["direction"] is None for d in definitions.values()))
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
                    self.assertEqual(db.execute("SELECT sum(neutral),sum(non_neutral),sum(unknown) FROM control_input_part").fetchone(), (0, 1, 0))
                    keys = {row[0] for row in db.execute("SELECT semantic_key FROM state_interval WHERE semantic_key IS NOT NULL")}
                    self.assertIn("flight.mode.follow", keys)
                    self.assertIn("flight.phase.airborne", keys)
                    with closing(sqlite3.connect(flow.common.database)) as common:
                        self.assertEqual(common.execute("PRAGMA user_version").fetchone(), (5,))
                        required, = common.execute("SELECT quality_json FROM control WHERE event_role='control_input'").fetchone()
                        self.assertEqual(len(json.loads(required)['common_observations']['control_axes']['required_axes']), 4)
