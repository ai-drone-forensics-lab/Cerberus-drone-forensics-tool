"""Load the published FIMI stage handoff into the case Common database."""

from contextlib import closing, contextmanager
from copy import deepcopy
import json
import sqlite3
from threading import Event
from types import SimpleNamespace
import unittest
from uuid import uuid4

from plugins.fimi_x8_se.loading import CommonIngestionCancelled, ingest_fimi_results
from plugins.fimi_x8_se.loading.evidence import _apply_session_link
from plugins.fimi_x8_se.mapping.jsonl import map_prepared_inputs
from plugins.fimi_x8_se.normalization.runner import normalize_mapped_handoff
import test_fimi_source_parsing as source_fixtures


def _json(path):
    return json.loads(path.read_bytes())


class FimiCommonLoadTests(unittest.TestCase):
    def test_box_envelope_keeps_sensor_components_and_unknown_tracking(self):
        fixture = source_fixtures.FimiSourceParsingTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        frames = b''.join((
            source_fixtures._box(0x0A, 431, 1200, ((169, 'f', 12.5), (128, 'B', 20))),
            source_fixtures._box(0x32, 519, 1300, ((331, 'f', -2.5),)),
            source_fixtures._box(0x64, 66, 1400, (
                (5, 'f', 3), (9, 'f', 4), (13, 'f', 0),
                (29, 'f', 0), (33, 'f', 0), (37, 'f', 1),
            )),
        ))
        with fixture._prepared('aircraft.blackbox', 'BLACKBOX/000001.BOX', frames) as (case, ready):
            mapped = map_prepared_inputs(case, (ready,), case.case_dir.parent / 'mapped', registry=fixture.registry)
            final = normalize_mapped_handoff(mapped.mapped_manifest, case.case_dir.parent / 'normalized')
            loaded = ingest_fimi_results(case, final.normalized_manifest)
            with closing(sqlite3.connect(loaded.database)) as db:
                envelopes = [json.loads(row[0])['common_observations'] for row in db.execute('''
                    SELECT quality_json FROM time_position
                    WHERE json_type(quality_json, '$.common_observations')='object'
                ''')]
                measurements = {m['measurement_id']: m for e in envelopes for m in e['measurements']}
                self.assertEqual(measurements['home_dist']['value'], 12.5)
                self.assertEqual(measurements['rel_alt']['value'], -2.5)
                for identity, norm in (('imu1.norm', 5), ('imu2.norm', 1)):
                    measurement = measurements[identity]
                    self.assertEqual(measurement['value'], norm)
                    self.assertEqual(measurement['value_kind'], 'derived')
                    self.assertEqual(len(measurement['source_refs']), 3)
                    self.assertTrue(measurement['reference']['key'].endswith('/' + identity.split('.')[0]))
                quality, = db.execute('SELECT quality_json FROM behavior WHERE target_detection_state IS NOT NULL').fetchone()
                quality = json.loads(quality)
                self.assertNotIn('semantic_key', quality['target_detection_state']['context'].get('code_meaning', {}))
                self.assertTrue(any(d['code'] == 'state_semantics_unconfirmed'
                                    for d in quality['common_observations']['diagnostics']))

    @contextmanager
    def _published(self):
        frame = source_fixtures._box(0x0A, 431, 1200, (
            (153, "d", 37.5), (161, "d", 127.25),
            (251, "d", 38.5), (243, "d", 128.25), (60, "B", 2),
        ))
        fixture = source_fixtures.FimiSourceParsingTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        with fixture._prepared("aircraft.blackbox", "BLACKBOX/000001.BOX", frame) as (case, ready):
            output = case.case_dir.parent
            mapped = map_prepared_inputs(case, (ready,), output / "mapped", registry=fixture.registry)
            final = normalize_mapped_handoff(mapped.mapped_manifest, output / "normalized")
            self.assertEqual((mapped.mapped_count, final.normalized_count), (1, 1))
            yield case, ready, final

    def test_common_v5_keeps_source_timing_and_reported_home(self):
        with self._published() as (case, ready, final):
            artifacts = (final.manifest, final.mapped_manifest, final.normalized_manifest, final.normalized)
            seals = [path.read_bytes() for path in artifacts]
            loaded = ingest_fimi_results(case, final.normalized_manifest)
            again = ingest_fimi_results(case, final.normalized.parent)
            self.assertEqual(loaded, again)
            self.assertEqual([path.read_bytes() for path in artifacts], seals)
            self.assertEqual((loaded.common_runs, loaded.source_records, loaded.rejected_records), (1, 1, 0))
            self.assertEqual(_json(loaded.log)["schema_version"], "cerberus.common_load.v1")
            self.assertEqual(_json(loaded.log)["status"], "completed")
            with closing(sqlite3.connect(ready.database_path)) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM parse_run").fetchone()[0], 1)
            with closing(sqlite3.connect(loaded.database)) as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 5)
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                common_ref, manifest_json = db.execute("""
                    SELECT source_input_ref, source_manifest_json FROM common_run WHERE run_status = 'SUCCEEDED'
                    """).fetchone()
                self.assertEqual(common_ref, ready.input_source_id.bytes)
                manifest = json.loads(manifest_json)
                self.assertEqual(manifest["fimi_timing"]["version"], "fimi.common.timing.v1")
                (locator,) = db.execute("SELECT record_locator FROM source_record").fetchone()
                timing = json.loads(locator)["fimi_timing"]
                self.assertTrue(any(field["field_path"] == "ts" for field in timing["fields"]))
                self.assertEqual(db.execute("""
                    SELECT tp.latitude_deg, tp.longitude_deg, vb.coordinate_frame, tp.boot_elapsed_s
                    FROM time_position tp JOIN value_basis vb ON tp.pos_basis_id = vb.basis_id
                    WHERE tp.observation_role = 'home_point'
                    """).fetchall(), [(37.5, 127.25, "GNSS_NATIVE", 1.2)])

    def test_mismatched_mapped_manifest_rejected_before_common_database_is_opened(self):
        with self._published() as (case, _, final):
            document = _json(final.mapped_manifest)
            document["artifact"]["sha256"] = "0" * 64
            final.mapped_manifest.write_text(json.dumps(document), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "mapped manifest differs"):
                ingest_fimi_results(case, final.normalized_manifest)
            self.assertFalse((case.case_dir / "common.sqlite3").exists())

    def test_changed_final_artifact_rolls_back_insertions(self):
        with self._published() as (case, _, final):
            body = final.normalized.read_bytes()
            final.normalized.write_bytes(b" " + body)
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                ingest_fimi_results(case, final.normalized_manifest)
            with closing(sqlite3.connect(case.case_dir / "common.sqlite3")) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM common_run").fetchone()[0], 0)
                self.assertEqual(db.execute("SELECT count(*) FROM source_record").fetchone()[0], 0)
            self.assertEqual(list(final.normalized.parent.glob("*.common_load.json")), [])

    def test_cancelled_load_leaves_no_database_or_report(self):
        with self._published() as (case, _, final):
            cancel = Event()
            cancel.set()
            with self.assertRaises(CommonIngestionCancelled):
                ingest_fimi_results(case, final.normalized_manifest, cancel=cancel)
            self.assertFalse((case.case_dir / "common.sqlite3").exists())
            self.assertEqual(list(final.normalized.parent.glob("*.common_load.json")), [])

    def test_companion_link_is_checked_and_preserves_native_handoff(self):
        input_id, file_id, playback_id, relay_id, session_id = tuple(uuid4() for _ in range(5))
        directory = "cache/FimiLogger/X8SE2022/box/2026-01-01-12-00-00-001"
        files = {
            playback_id: f"cache/FimiLogger/X8SE2022/flightPlayback-pilot/{session_id}/flight.playback",
            relay_id: f"{directory}/2026-01-01-12-00-00-001.relay",
        }

        def registered(incoming_id, requested):
            self.assertEqual(incoming_id, input_id)
            return {"original_path": files[requested]}

        evidence = SimpleNamespace(file=registered)
        proof = {
            "rule": "fimi.playback_relay_ordered_0E05",
            "source_input_ref": str(input_id),
            "playback_file_ref": str(playback_id),
            "relay_file_ref": str(relay_id),
            "matched_record_count": 4,
            "excluded_leading_cache_count": 0,
            "max_clock_residual_ms": 0.5,
            "tolerance_ms": 1,
            "native_session_id": None,
            "sdk_sibling_rule": "fimi.android_sdk_same_recording_directory",
            "sdk_sibling_kind": "fc",
            "sdk_sibling_file_ref": str(file_id),
            "sdk_sibling_directory": directory,
        }
        row = {
            "platform": "android",
            "record_ref": {"source": {"source_file": f"{directory}/2026-01-01-12-00-00-001.fc"},
                           "session_id": None, "structure": {"app_evidence_scope": "registered-app"}},
            "normalization": {"session_link": {"session_id": str(session_id), "evidence": proof},
                              "records": [{"table": "time_position", "links": {"session_key": None}}]},
        }
        original = deepcopy(row)
        projected = _apply_session_link(row, evidence, input_id, file_id)
        self.assertEqual(row, original)
        self.assertEqual(projected["record_ref"]["session_id"], str(session_id))
        self.assertEqual(projected["record_ref"]["structure"]["session_link"], proof)
        self.assertEqual(projected["normalization"]["records"][0]["links"]["session_key"], str(session_id))

        proof["sdk_sibling_file_ref"] = str(uuid4())
        with self.assertRaisesRegex(ValueError, "does not identify its SDK companion"):
            _apply_session_link(row, evidence, input_id, file_id)

    def test_ios_ar1002_companion_preserves_verified_scope(self):
        input_id, file_id, playback_id, relay_id, native_id, session_id = (uuid4() for _ in range(6))
        directory = f"Documents/UAVX8SDK/FlightLog/2026-10-30/{native_id}"
        files = {
            playback_id: f"Documents/playback/{session_id}/flight.playback",
            relay_id: f"{directory}/flight.relay",
        }
        evidence = SimpleNamespace(file=lambda incoming, requested: {"original_path": files[requested]})
        proof = {
            "rule": "fimi.playback_relay_ordered_0E05", "source_input_ref": str(input_id),
            "playback_file_ref": str(playback_id), "relay_file_ref": str(relay_id),
            "matched_record_count": 118, "excluded_leading_cache_count": 1,
            "max_clock_residual_ms": 1, "tolerance_ms": 32, "native_session_id": str(native_id),
        }
        row = {"platform": "ios", "record_ref": {
            "source": {"source_file": f"{directory}/flight.ar1002"},
            "session_id": str(native_id), "structure": {"app_evidence_scope": "registered-app"}},
            "normalization": {"session_link": {"session_id": str(session_id), "evidence": proof},
                              "records": [{"table": "time_position", "links": {"session_key": str(native_id)}}]}}
        original = deepcopy(row)
        result = _apply_session_link(row, evidence, input_id, file_id)
        self.assertEqual(row, original)
        self.assertEqual(result["record_ref"]["session_id"], str(session_id))
        self.assertEqual(result["record_ref"]["structure"]["session_link"]["native_session_id"], str(native_id))
        self.assertEqual(result["normalization"]["records"][0]["links"]["session_key"], str(session_id))
        for change in ("android", "directory", "input", "native", "kind"):
            with self.subTest(change=change):
                invalid = deepcopy(row)
                if change == "android": invalid["platform"] = "android"
                if change == "directory": invalid["record_ref"]["source"]["source_file"] = "other/flight.ar1002"
                if change == "input": invalid["normalization"]["session_link"]["evidence"]["source_input_ref"] = str(uuid4())
                if change == "native": invalid["record_ref"]["session_id"] = str(uuid4())
                if change == "kind": invalid["record_ref"]["source"]["source_file"] = f"{directory}/flight.unknown"
                with self.assertRaises(ValueError):
                    _apply_session_link(invalid, evidence, input_id, file_id)
