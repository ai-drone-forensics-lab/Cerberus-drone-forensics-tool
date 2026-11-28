"""Exercise clock policy and representation isolation with registered original bytes."""
from contextlib import closing, contextmanager
from importlib.util import find_spec
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from cerberus_engine.cases.session import CaseSession
from cerberus_engine.detection.models import ParsingTarget, PreparedParsingInput, TargetFile
from cerberus_engine.evidence.intake import EvidenceInput, open_inputs
from cerberus_engine.plugin_runtime import PluginRegistry
from plugins.fimi_x8_se.engine_flow import process_prepared_inputs
from test_fimi_source_parsing import _box, _playback


class FimiEngineFlowTests(unittest.TestCase):
    @contextmanager
    def _inputs(self, *, split_counterparts=False, ambiguous=False, flight_samples=False):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            epoch = 1_793_505_600_000
            playback = b""; relay = b""
            for elapsed, value, residual in [(0, 1, 0), (1000, 2, 4)]:
                body = bytes([value]) * 3
                playback += _playback(b"\x0e\x05", body, elapsed)
                content = b"\x0e\x05\x00\x00" + body + struct.pack("<Q", epoch + elapsed + residual) + bytes(4)
                relay += b"\xfd" + struct.pack("<H", len(content) + 3) + content
            position = bytearray(32)
            struct.pack_into("<ddf", position, 0, 127.25, 37.5, 1)
            playback += _playback(b"\x0c\x02", position, 1500)
            session = str(uuid4()); stem = "2026-11-01-12-00-00"
            files = {"aircraft": [("BLACKBOX/000001.BOX", "aircraft.blackbox",
                                   _box(0x0A, 431, 1200, ((153,"d",37.4),(161,"d",127.2),
                                                         (251,"d",37.5),(243,"d",127.25))))], "android": []}
            if flight_samples:
                aircraft = b''.join(_box(0x0A, 431, 100000+i*1000, (
                    (251, 'd', 37.5), (243, 'd', 127.25),
                )) for i in range(24))
                files['aircraft'] = [('BLACKBOX/000001.BOX', 'aircraft.blackbox', aircraft)]
                for i in range(2, 22):
                    heart = bytearray(13)
                    struct.pack_into('<hh', heart, 0, 0, 1000+i*10)
                    playback += _playback(b'\x0c\x01', heart, i*1000)
                    position = bytearray(32)
                    struct.pack_into('<ddf', position, 0, 127.25, 37.5, 1)
                    playback += _playback(b'\x0c\x02', position, i*1000)
            for index, prefix in enumerate(["original", "extracted"]):
                package = f"{prefix}/com.fimi.app.x8h/cache/FimiLogger/X8SE2022/"
                if not split_counterparts or index == 0:
                    files["android"].append((f"{package}flightPlayback-account/{session}/{stem}.playback",
                                             "android.playback", playback))
                if not split_counterparts or index == 1:
                    sdk = f"{stem}-010"
                    files["android"].append((f"{package}box/{sdk}/{sdk}.relay", "android.additional_log", relay))
                if ambiguous:
                    files["android"].append((f"{package}flightPlayback-account/{uuid4()}/{stem}.playback",
                                             "android.playback", playback))
            sources = {}
            for platform, members in files.items():
                directory = root / "sources" / platform
                for path, _, payload in members:
                    selected = directory / path
                    selected.parent.mkdir(parents=True, exist_ok=True)
                    selected.write_bytes(payload)
                sources[platform] = EvidenceInput(directory)
            registry = PluginRegistry()
            registry.load_path(Path(__file__).resolve().parents[3] / "plugins/fimi_x8_se/plugin.py")
            with CaseSession(root / "case", aircraft_model="X8 SE 2022 V2") as case:
                batch = open_inputs(case, **sources)
                prepared = []
                mobile_id = None
                for source in batch.evidence:
                    targets = []
                    if source.input_role == "android":
                        mobile_id = source.input_source_id
                    with closing(sqlite3.connect(source.database_path)) as db, db:
                        for path, profile, payload in files[source.input_role]:
                            file_id, original_path, digest, locator, access, size = next(
                                row for row in db.execute("""
                                    SELECT file_entry_id, logical_path, sha256, vfs_path_spec, access_state, size_bytes
                                    FROM file_entry WHERE entry_type='file'
                                """)
                                if row[1].endswith(path))
                            self.assertEqual(digest, sha256(payload).hexdigest())
                            target_id = uuid4()
                            key = "fimi.x8_se_2022_v2." + profile
                            db.execute("""
                                INSERT INTO parsing_target (
                                    target_id, case_id, manufacturer, device_model, data_format,
                                    profile_key, profile_version, decision_source, decision_basis,
                                    target_fingerprint, target_status, created_at
                                ) VALUES (?,?,'FIMI','X8 SE 2022 V2','binary',?,'1','TEST',
                                          'registered bytes',?,'READY','2026-01-01T00:00:00Z')
                            """, (target_id.bytes, case.case_id.bytes, key, target_id.hex))
                            db.execute("""
                                INSERT INTO target_file (target_file_id, target_id, file_entry_id,
                                                         file_role, is_required, content_hash_snapshot)
                                VALUES (?,?,?,'primary',1,?)
                            """, (uuid4().bytes, target_id.bytes, file_id, digest))
                            locator = json.loads(locator)
                            work = source.workspace_path / locator.pop("work_relative_path")
                            member = TargetFile(UUID(bytes=file_id), "primary", True, original_path,
                                                locator, work, access, digest, size, None)
                            targets.append(ParsingTarget(
                                target_id=target_id, case_id=case.case_id,
                                input_source_id=source.input_source_id, source_platform=source.input_role,
                                source_kind="FS_FOLDER", original_uri=sources[source.input_role].path.as_uri(),
                                acquisition_source=None, acquired_at=None, source_metadata={},
                                manufacturer="FIMI", device_model="X8 SE 2022 V2", data_format="binary",
                                format_version=None, profile_key=key, profile_version="1",
                                decision_source="TEST", decision_basis="registered bytes", decision_detail={},
                                files=(member,),
                            ))
                    prepared.append(PreparedParsingInput(case.case_id, source.input_source_id,
                                                        source.database_path, source.workspace_path,
                                                        tuple(targets)))
                yield case, prepared, registry, mobile_id, root
            for platform, members in files.items():
                for path, _, payload in members:
                    self.assertEqual((sources[platform].path / path).read_bytes(), payload)

    def _utc(self, database):
        with closing(sqlite3.connect(database)) as db:
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            return db.execute("SELECT count(*) FROM time_position WHERE sample_time_utc_s IS NOT NULL AND latitude_deg IS NOT NULL").fetchone()[0]

    @unittest.skipUnless(find_spec("cerberus_engine.analysis"), "Requires the analysis PR stack")
    def test_optional_cross_source_clock_in_aircraft_only_device_only_and_mixed_flows(self):
        from cerberus_engine.analysis import run_analysis
        for selected in ('aircraft', 'android', 'both'):
            with self.subTest(selected=selected), self._inputs(flight_samples=True) as (
                    case, prepared, registry, mobile_id, root):
                chosen = prepared if selected == 'both' else [
                    p for p in prepared if (p.input_source_id == mobile_id) == (selected == 'android')]
                flow = process_prepared_inputs(case, chosen, root/'flow', registry=registry,
                                              app_evidence_scopes=({mobile_id: 'verified-phone'}
                                                                   if selected != 'aircraft' else None))
                self.assertEqual(flow.common.rejected_records, 0)
                with closing(sqlite3.connect(flow.common.database)) as db:
                    platforms = {r[0] for r in db.execute('select distinct platform from source_record')}
                    expected = {'aircraft', 'android'} if selected == 'both' else {selected}
                    self.assertEqual(platforms, expected)
                    box_utc = db.execute('''select count(*) from time_position t join source_record s
                        using(source_record_id) where s.platform='aircraft' and t.sample_time_utc_s is not null''').fetchone()[0]
                    self.assertEqual(box_utc > 0, selected == 'both')
                    manifests = [json.loads(r[0]) for r in db.execute('select source_manifest_json from common_run')]
                    self.assertEqual(any(m.get('fimi_flights') for m in manifests), selected == 'both')
                if selected == 'android':
                    self.assertGreater(self._utc(flow.common.database), 0)
                run_analysis(flow.common.database, root/'analysis.sqlite3')
                with closing(sqlite3.connect(root/'analysis.sqlite3')) as db:
                    linked = db.execute("select count(*) from session_link where state='linked'").fetchone()[0]
                    self.assertEqual(linked, 1 if selected == 'both' else 0)
    def test_mixed_original_representations_keep_ids_and_gain_independent_verified_clocks(self):
        with self._inputs() as (case, prepared, registry, mobile_id, root):
            flow = process_prepared_inputs(case, prepared, root/'flow', registry=registry,
                                          app_evidence_scopes={mobile_id:'verified-phone'})
            self.assertEqual(flow.diagnostics, ())
            self.assertEqual(flow.clock_settings['anchor_tolerance_ms'], {'android':32,'ios':5})
            self.assertEqual(self._utc(flow.common.database), 2)
            rows = list(map(json.loads, flow.mapping.mapped.read_bytes().splitlines()))
            mobile = [row for row in rows if row['platform']=='android']
            self.assertEqual(len({row['record_ref']['structure']['app_evidence_scope'] for row in mobile}),2)
            self.assertEqual(len({row['record_ref']['record_id'] for row in rows}),len(rows))
            self.assertEqual(len(rows),11)
            box = next(row for row in rows if row['platform']=='aircraft')['record_ref']
            self.assertEqual(box['structure']['box_file_group_key'],box['locator']['source_input_ref']+'/'+box['locator']['file_entry_id'])
            self.assertTrue(all(row['record_ref']['structure']['app_evidence_scope_basis']['acquisition_scope']=='verified-phone' for row in mobile))
            self.assertTrue((root/'flow/flow.json').is_file())

    def test_unknown_scope_and_explicitly_disabled_clock_withhold_utc_and_report_why(self):
        with self._inputs() as (case, prepared, registry, mobile_id, root):
            unknown = process_prepared_inputs(case, prepared, root/'unknown', registry=registry)
            self.assertEqual(self._utc(unknown.common.database),0)
            self.assertEqual(unknown.diagnostics[0]['code'],'FIMI_APP_SCOPE_REQUIRED')
            disabled = process_prepared_inputs(case, prepared, root/'disabled', registry=registry,
                                               app_evidence_scopes={mobile_id:'verified-phone'},anchor_tolerance_ms=None)
            self.assertEqual(self._utc(disabled.common.database),0)
            self.assertEqual(disabled.diagnostics[0]['code'],'FIMI_APP_CLOCK_DISABLED')

    def test_context_partition_never_pairs_across_roots_or_selects_an_ambiguous_copy(self):
        for settings in ({'split_counterparts':True},{'ambiguous':True}):
            with self.subTest(settings=settings),self._inputs(**settings) as (case, prepared, registry, mobile_id, root):
                flow = process_prepared_inputs(case, prepared, root/'flow', registry=registry,
                                              app_evidence_scopes={mobile_id:'verified-phone'})
                self.assertEqual(self._utc(flow.common.database),0)

    def test_optional_report_failure_keeps_the_committed_load_available(self):
        with self._inputs() as (case, prepared, registry, mobile_id, root):
            with patch('plugins.fimi_x8_se.engine_flow._write_flow_report', side_effect=PermissionError('report locked')):
                flow = process_prepared_inputs(case, prepared, root/'flow', registry=registry,
                                              app_evidence_scopes={mobile_id:'verified-phone'})
            self.assertEqual(flow.common.source_records,11)
            self.assertEqual(self._utc(flow.common.database),2)
            self.assertEqual(flow.diagnostics[-1]['code'],'FIMI_FLOW_REPORT_WRITE_FAILED')


if __name__ == '__main__':
    unittest.main()
