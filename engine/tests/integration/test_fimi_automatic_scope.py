"""Run automatic FIMI scope resolution through the public processing pipeline."""

from contextlib import closing
from dataclasses import replace
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from io import BytesIO
from zipfile import ZipFile
from uuid import uuid4

from cerberus_engine.cases.session import CaseSession
from cerberus_engine.detection.service import detect_and_prepare_inputs
from cerberus_engine.evidence.intake import EvidenceInput, open_inputs
from cerberus_engine.parsing.handoff import available_profiles
from cerberus_engine.plugin_runtime import PluginRegistry
from cerberus_engine.plugin_runtime.detection import parser_profiles
from plugins.fimi_x8_se.pipeline import process_prepared_inputs
from plugins.fimi_x8_se.mapping.acquisition import automatic_app_scopes
from plugins.fimi_x8_se.mapping.acquisition import AUTO_SCOPE_PREFIX
from plugins.fimi_x8_se.mapping.jsonl import _source_metadata
from plugins.fimi_x8_se.parsing.fd_codec import format_key


EPOCH = 1700000000000
LABEL = '2026-10-30-14-00-00-001'


def playback(group, payload, elapsed):
    message = b'\xfe' + bytes(15) + group + bytes(2) + payload
    return b'\xfd\x00' + struct.pack('<Hi', len(message) + 8, elapsed) + message


def relay(value, time):
    data = bytearray(22)
    struct.pack_into('<BH', data, 0, 0xFD, len(data))
    data[3:10] = b'\x0e\x05\x00\x00' + bytes([value]) * 3
    struct.pack_into('<Q', data, 10, time)
    return data


def protect(data, platform, kind):
    from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
    from cryptography.hazmat.primitives.ciphers import Cipher, modes
    from cryptography.hazmat.primitives.padding import PKCS7

    result = bytearray()
    offset = 0
    header = 8 if kind == 'playback' else 3
    length_offset = 2 if kind == 'playback' else 1
    while offset < len(data):
        length = struct.unpack_from('<H', data, offset + length_offset)[0]
        record = data[offset:offset + length]
        pad = PKCS7(64).padder()
        encrypt = Cipher(TripleDES(format_key(platform, kind) * 3), modes.ECB()).encryptor()
        payload = encrypt.update(pad.update(record[header:]) + pad.finalize()) + encrypt.finalize()
        outer = bytearray(record[:header])
        struct.pack_into('<H', outer, length_offset, header + len(payload))
        result += outer + payload
        offset += length
    return result


class AutomaticScopeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.registry = PluginRegistry()
        self.registry.load_path(Path(__file__).resolve().parents[3] / 'plugins/fimi_x8_se/plugin.py')

    def source(self, prefix='one', platform='android', mismatch=False, drift=0, reset=False, negative=False):
        root = self.root / 'source' / prefix
        app = root / ('com.fimi.app.x8h' if platform == 'android' else 'AppDomain-com.fimi.x8h')
        if platform == 'android':
            play = app / 'cache/FimiLogger/X8SE2022/flightPlayback-pilot/007a314c-00db-40df-8d6b-ea52d7339fe3'
            sdk = app / f'cache/FimiLogger/X8SE2022/box/{LABEL}'
        else:
            play = app / 'Documents/UAVX8/FlightRecord/pilot/007A314C-00DB-40DF-8D6B-EA52D7339FE3'
            sdk = app / 'Documents/UAVX8SDK/FlightLog/2026-10-30/007A314C-00DB-40DF-8D6B-EA52D7339FE3'
        play.mkdir(parents=True)
        sdk.mkdir(parents=True)
        sport = bytearray(36)
        struct.pack_into('<ddf', sport, 0, 126.5, 37.5, 2.5)
        struct.pack_into('<f', sport, 32, 20.51)
        heart = bytearray(13)
        heart[6], heart[7] = 3, 11
        points = (playback(b'\x0e\x05', bytes([5]) * 3, 0)
                  + playback(b'\x0b\x12', b'\x01', 100)
                  + playback(b'\x0c\x02', sport, 500)
                  + playback(b'\x0c\x01', heart, 600)
                  + playback(b'\x0b\x02', struct.pack('<HHHH', 512, 900, 0, 1023), 700)
                  + playback(b'\x0e\x05', bytes([6]) * 3, 1000))
        if negative:
            points = (playback(b'\x0e\x05', bytes([5])*3, -1000)
                      + playback(b'\x0b\x12', b'\x01', -900)
                      + playback(b'\x0c\x01', heart, -500)
                      + playback(b'\x0b\x02', struct.pack('<HHHH', 512, 900, 0, 1023), -400)
                      + playback(b'\x0c\x02', sport, -300)
                      + playback(b'\x0e\x05', bytes([6])*3, 1000))
        if reset:
            points += playback(b'\x0b\x02', struct.pack('<HHHH', 512, 512, 512, 512), 100)
        (play / f'{LABEL}.playback').write_bytes(protect(points, platform, 'playback'))
        (sdk / f'{LABEL}.relay').write_bytes(protect(
            relay(8 if mismatch else 5, EPOCH-1000 if negative else EPOCH)
            + relay(6, EPOCH + 1000 + drift), platform, 'relay'))
        return root

    def prepared(self, case, source, platform):
        registered, = open_inputs(case, **{platform: EvidenceInput(source)}).evidence
        available = available_profiles(self.registry)
        (detection, prepared), = detect_and_prepare_inputs(case, (registered.input_source_id,),
            parser_profiles=parser_profiles(self.registry, available), available_profiles=available)
        self.assertIsNotNone(prepared, [(c.original_path, c.reason) for c in detection.candidates])
        return prepared

    def test_default_pipeline_generates_app_utc_without_scope_arguments(self):
        source = self.source()
        with CaseSession(self.root / 'case', aircraft_model='X8 SE 2022 V2') as case:
            prepared = self.prepared(case, source, 'android')
            result = process_prepared_inputs(case, (prepared,), self.root / 'flow', registry=self.registry)
            self.assertIsNotNone(result.common)
            self.assertIsNotNone(result.scenario_observations, result.diagnostics)
            scenario = json.loads(result.scenario_observations.read_text(encoding='utf-8'))
            recording, = scenario['recordings']
            self.assertEqual(recording['position_samples'], 1)
            self.assertEqual(recording['trajectory_samples'][0]['utc_s'], (EPOCH + 500) / 1000)
            self.assertEqual(recording['reported_height_m']['max'], 2.5)
            self.assertFalse(any(d['code'] == 'FIMI_APP_SCOPE_REQUIRED' for d in result.diagnostics))
            with closing(sqlite3.connect(result.common.database)) as db:
                times = [row[0] for row in db.execute('SELECT sample_time_utc_s FROM time_position WHERE sample_time_utc_s IS NOT NULL')]
                self.assertTrue(times)
                self.assertIn((EPOCH + 500) / 1000, times)
                self.assertEqual(db.execute('SELECT count(model) FROM aircraft').fetchone()[0], 0)
                self.assertEqual(db.execute('SELECT count(request_command)+count(flight_action) FROM control').fetchone()[0], 0)
                quality, = db.execute("""SELECT quality_json FROM time_position
                    WHERE json_extract(quality_json, '$.height_m.context.fimi_reported_home_distance') IS NOT NULL""").fetchone()
                context = json.loads(quality)['height_m']['context']
                self.assertAlmostEqual(context['fimi_reported_home_distance']['value_m'], 20.51, places=4)
                self.assertFalse(context['fimi_reported_home_distance']['computed_from_coordinates'])
                self.assertEqual(context['fimi_height_assessment']['reported_value']['value_m'], 2.5)
                self.assertEqual(context['fimi_height_assessment']['origin_status'], 'unconfirmed')
                observations = json.loads(quality)['common_observations']
                measurements = {m['quantity']: m for m in observations['measurements']}
                self.assertAlmostEqual(measurements['distance_from_home']['value'], 20.51, places=4)
                self.assertEqual(measurements['height']['reference']['status'], 'unconfirmed')
                self.assertEqual(measurements['height']['time_ref']['status'], 'available')
                self.assertTrue(measurements['height']['source_refs'][0]['field_locator'])
                control_quality, = db.execute("SELECT quality_json FROM control WHERE event_role='control_input'").fetchone()
                axes = json.loads(control_quality)['common_observations']['control_axes']
                self.assertEqual(len(axes['required_axes']), 4)
                self.assertEqual(len(axes['definitions']), 4)
                for definition in axes['definitions'].values():
                    self.assertEqual(definition['unit'], 'raw')
                    self.assertEqual(definition['neutral_band'], [512, 512])
                    self.assertEqual((definition['minimum'], definition['maximum']), (0, 1023))
                    self.assertIsNone(definition['direction'])
                mode_quality, = db.execute('SELECT quality_json FROM behavior WHERE flight_mode IS NOT NULL').fetchone()
                meaning = json.loads(mode_quality)['flight_mode']['context']['code_meaning']
                self.assertEqual(meaning['semantic_key'], 'flight.mode.follow')
                for table, predicate, expected in (('behavior', 'flight_mode IS NOT NULL', 600),
                                                    ('control', "event_role='control_input'", 700)):
                    utc, clock_id = db.execute(f"""SELECT t.sample_time_utc_s,
                        json_extract(v.uncertainty_json,'$.clock.id') FROM {table} b
                        JOIN time_position t USING(source_record_id)
                        JOIN value_basis v ON v.basis_id=t.time_basis_id
                        WHERE {predicate} AND t.sample_time_utc_s IS NOT NULL""").fetchone()
                    self.assertEqual(utc, (EPOCH + expected)/1000)
                    self.assertIsNotNone(clock_id)
                    stored_clock, = db.execute(f"""SELECT json_extract(s.record_locator,
                        '$.fimi_timing.loading_projection.clock_id') FROM source_record s
                        JOIN {table} b USING(source_record_id) WHERE {predicate}""").fetchone()
                    self.assertEqual(stored_clock, clock_id)
            again = process_prepared_inputs(case, (prepared,), self.root / 'retry', registry=self.registry)
            self.assertTrue(again.reused)
            self.assertIsNotNone(again.scenario_observations, again.diagnostics)
            self.assertFalse(any(d['code'] == 'FIMI_FLOW_REPORT_WRITE_FAILED' for d in again.diagnostics))

    def test_explicit_empty_scopes_disable_automatic_utc(self):
        source = self.source()
        with CaseSession(self.root / 'case', aircraft_model='X8 SE 2022 V2') as case:
            prepared = self.prepared(case, source, 'android')
            result = process_prepared_inputs(case, (prepared,), self.root / 'flow', registry=self.registry,
                                             app_evidence_scopes={})
            self.assertTrue(any(d['code'] == 'FIMI_APP_SCOPE_REQUIRED' for d in result.diagnostics))
            with closing(sqlite3.connect(result.common.database)) as db:
                self.assertEqual(db.execute('SELECT count(sample_time_utc_s) FROM time_position').fetchone()[0], 0)

    def test_receipt_clock_is_recomputed_before_common_projection(self):
        from plugins.fimi_x8_se.mapping.jsonl import map_prepared_inputs
        from plugins.fimi_x8_se.normalization.runner import normalize_mapped_handoff
        from plugins.fimi_x8_se.normalization.normalizer import _Anchors
        from plugins.fimi_x8_se.loading.app_clock import AppClockVerifier

        source = self.source()
        with CaseSession(self.root / 'case', aircraft_model='X8 SE 2022 V2') as case:
            prepared = self.prepared(case, source, 'android')
            mapped = map_prepared_inputs(case, (prepared,), self.root/'mapped', registry=self.registry)
            final = normalize_mapped_handoff(mapped.mapped_manifest, self.root/'normalized',
                                             anchor_tolerance_ms={'android': 32, 'ios': 5})
            anchors = _Anchors({'android': 32, 'ios': 5})
            for line in mapped.mapped.read_text(encoding='utf8').splitlines():
                anchors.observe(json.loads(line))
            rows = [json.loads(line) for line in final.normalized.read_text(encoding='utf8').splitlines()]
            heart = next(r for r in rows if r['record_ref']['structure']['record_structure'].endswith('FcHeart'))
            verifier = AppClockVerifier(anchors)
            receipt = verifier.verify(heart)
            self.assertEqual(receipt['utc_s'], (EPOCH+600)/1000)
            tampered = deepcopy(heart)
            for result in tampered['normalization']['records']:
                if 'log_elapsed_s' in result['quality']:
                    result['quality']['log_elapsed_s']['context']['app_record_time_utc_s'] += 1
            with self.assertRaisesRegex(ValueError, 'sealed source evidence'):
                verifier.verify(tampered)
            wrong_file = deepcopy(heart)
            wrong_file['record_ref']['locator']['file_entry_id'] = str(uuid4())
            with self.assertRaisesRegex(ValueError, 'another source file'):
                verifier.verify(wrong_file)

    def test_playback_reset_does_not_publish_mode_or_control_utc(self):
        source = self.source(reset=True)
        with CaseSession(self.root/'case', aircraft_model='X8 SE 2022 V2') as case:
            prepared = self.prepared(case, source, 'android')
            result = process_prepared_inputs(case, (prepared,), self.root/'flow', registry=self.registry)
            with closing(sqlite3.connect(result.common.database)) as db:
                self.assertEqual(db.execute('SELECT count(sample_time_utc_s) FROM time_position').fetchone()[0], 0)
                self.assertGreater(db.execute("SELECT count(*) FROM control WHERE event_role='control_input'").fetchone()[0], 0)

    def test_verified_negative_ios_offsets_keep_utc_without_negative_elapsed(self):
        source = self.source(platform='ios', negative=True)
        with CaseSession(self.root/'case', aircraft_model='X8 SE 2022 V2') as case:
            prepared = self.prepared(case, source, 'ios')
            result = process_prepared_inputs(case, (prepared,), self.root/'flow', registry=self.registry)
            self.assertIsNotNone(result.common)
            with closing(sqlite3.connect(result.common.database)) as db:
                for table, condition, offset in (('behavior', 'flight_mode IS NOT NULL', -500),
                                                  ('control', "event_role='control_input'", -400)):
                    utc, elapsed = db.execute(f"""SELECT t.sample_time_utc_s,t.log_elapsed_s
                        FROM {table} b JOIN time_position t USING(source_record_id)
                        WHERE {condition} AND t.sample_time_utc_s IS NOT NULL""").fetchone()
                    self.assertEqual(utc, (EPOCH+offset)/1000)
                    self.assertIsNone(elapsed)
                utc, elapsed = db.execute('''SELECT sample_time_utc_s,log_elapsed_s FROM time_position
                    WHERE latitude_deg IS NOT NULL AND sample_time_utc_s IS NOT NULL''').fetchone()
                self.assertEqual(utc, (EPOCH-300)/1000)
                self.assertIsNone(elapsed)

    def test_observation_report_failure_keeps_committed_load_reusable(self):
        source = self.source()
        with CaseSession(self.root / 'case', aircraft_model='X8 SE 2022 V2') as case:
            prepared = self.prepared(case, source, 'android')
            with patch('plugins.fimi_x8_se.scenario_observations.write_observations', side_effect=OSError('unavailable')):
                result = process_prepared_inputs(case, (prepared,), self.root / 'flow', registry=self.registry)
            self.assertIsNotNone(result.common)
            self.assertIsNone(result.scenario_observations)
            self.assertTrue(any(d['code'] == 'FIMI_SCENARIO_OBSERVATIONS_FAILED' for d in result.diagnostics))
            again = process_prepared_inputs(case, (prepared,), self.root / 'retry', registry=self.registry)
            self.assertTrue(again.reused)
            self.assertIsNotNone(again.scenario_observations, again.diagnostics)

    def test_old_unscoped_result_is_not_adopted_as_automatic_utc(self):
        source = self.source()
        with CaseSession(self.root / 'case', aircraft_model='X8 SE 2022 V2') as case:
            prepared = self.prepared(case, source, 'android')
            old = process_prepared_inputs(case, (prepared,), self.root / 'old', registry=self.registry,
                                          app_evidence_scopes={})
            self.assertIsNotNone(old.common)
            current = process_prepared_inputs(case, (prepared,), self.root / 'current', registry=self.registry)
            self.assertFalse(current.reused)
            self.assertNotEqual(old.job_key, current.job_key)
            with closing(sqlite3.connect(current.common.database)) as db:
                count = db.execute("""SELECT count(t.sample_time_utc_s) FROM time_position t
                    JOIN common_run r USING(common_run_id) WHERE r.run_status IN ('SUCCEEDED','PARTIAL')""").fetchone()[0]
                self.assertGreater(count, 0)

    def test_unmatched_bodies_do_not_get_utc_from_the_filename(self):
        source = self.source(mismatch=True)
        with CaseSession(self.root / 'case', aircraft_model='X8 SE 2022 V2') as case:
            prepared = self.prepared(case, source, 'android')
            result = process_prepared_inputs(case, (prepared,), self.root / 'flow', registry=self.registry)
            with closing(sqlite3.connect(result.common.database)) as db:
                self.assertEqual(db.execute('SELECT count(sample_time_utc_s) FROM time_position').fetchone()[0], 0)

    def test_ios_default_pipeline_uses_the_app_domain(self):
        source = self.source(platform='ios')
        with CaseSession(self.root / 'case', aircraft_model='X8 SE 2022 V2') as case:
            prepared = self.prepared(case, source, 'ios')
            result = process_prepared_inputs(case, (prepared,), self.root / 'flow', registry=self.registry)
            self.assertTrue(result.clock_settings['app_evidence_scopes'])
            recording, = json.loads(result.scenario_observations.read_text(encoding='utf-8'))['recordings']
            self.assertEqual(recording['modes'][0]['label'], 'FOLLOW')
            self.assertEqual(recording['raw_flight_phases'][0]['label'], 'AERIAL')
            with closing(sqlite3.connect(result.common.database)) as db:
                times = {row[0] for row in db.execute('SELECT sample_time_utc_s FROM time_position')}
                self.assertIn((EPOCH + 500) / 1000, times)
                quality, = db.execute('SELECT quality_json FROM behavior WHERE flight_mode IS NOT NULL').fetchone()
                self.assertEqual(json.loads(quality)['flight_mode']['context']['code_meaning']['label'], 'FOLLOW')

    def test_same_label_in_different_roots_cannot_match(self):
        one, two = self.source('one'), self.source('two')
        next(one.rglob('*.relay')).unlink()
        next(two.rglob('*.playback')).unlink()
        with CaseSession(self.root / 'case', aircraft_model='X8 SE 2022 V2') as case:
            prepared = self.prepared(case, self.root / 'source', 'android')
            result = process_prepared_inputs(case, (prepared,), self.root / 'flow', registry=self.registry)
            with closing(sqlite3.connect(result.common.database)) as db:
                self.assertEqual(db.execute('SELECT count(sample_time_utc_s) FROM time_position').fetchone()[0], 0)

    def test_same_root_in_different_nested_containers_cannot_match(self):
        one = self.source()
        archive = self.root / 'combined.zip'
        with ZipFile(archive, 'w') as outer:
            for extension in ('playback', 'relay'):
                member = next(one.rglob('*.' + extension))
                with BytesIO() as data:
                    with ZipFile(data, 'w') as inner:
                        inner.writestr(member.relative_to(one).as_posix(), member.read_bytes())
                    outer.writestr(extension + '.zip', data.getvalue())
        with CaseSession(self.root / 'case', aircraft_model='X8 SE 2022 V2') as case:
            prepared = self.prepared(case, archive, 'android')
            result = process_prepared_inputs(case, (prepared,), self.root / 'flow', registry=self.registry)
            self.assertTrue(result.clock_settings['app_evidence_scopes'])
            with closing(sqlite3.connect(result.common.database)) as db:
                self.assertEqual(db.execute('SELECT count(sample_time_utc_s) FROM time_position').fetchone()[0], 0)

    def test_pair_in_one_nested_container_can_anchor(self):
        source = self.source()
        archive = self.root / 'combined.zip'
        with BytesIO() as data:
            with ZipFile(data, 'w') as inner:
                for member in source.rglob('*'):
                    if member.is_file():
                        inner.writestr(member.relative_to(source).as_posix(), member.read_bytes())
            with ZipFile(archive, 'w') as outer:
                outer.writestr('acquisition.zip', data.getvalue())
        with CaseSession(self.root / 'case', aircraft_model='X8 SE 2022 V2') as case:
            prepared = self.prepared(case, archive, 'android')
            result = process_prepared_inputs(case, (prepared,), self.root / 'flow', registry=self.registry)
            self.assertTrue(result.clock_settings['app_evidence_scopes'])
            with closing(sqlite3.connect(result.common.database)) as db:
                times = {row[0] for row in db.execute('SELECT sample_time_utc_s FROM time_position')}
                self.assertIn((EPOCH + 500) / 1000, times)

    def test_clock_residual_limit_still_applies(self):
        source = self.source(drift=1000)
        with CaseSession(self.root / 'case', aircraft_model='X8 SE 2022 V2') as case:
            prepared = self.prepared(case, source, 'android')
            result = process_prepared_inputs(case, (prepared,), self.root / 'flow', registry=self.registry)
            with closing(sqlite3.connect(result.common.database)) as db:
                self.assertEqual(db.execute('SELECT count(sample_time_utc_s) FROM time_position').fetchone()[0], 0)

    def test_external_or_changed_registration_cannot_supply_automatic_scope(self):
        source = self.source()
        with CaseSession(self.root / 'case', aircraft_model='X8 SE 2022 V2') as case:
            prepared = self.prepared(case, source, 'android')
            metadata = _source_metadata(case, (prepared,), self.root / 'flow')
            changed = {prepared.input_source_id: {**metadata[prepared.input_source_id], 'external_processing': 'decode'}}
            self.assertEqual(automatic_app_scopes((prepared,), changed), ({}, {}))
            target = prepared.targets[0]
            member = replace(target.files[0], content_hash_snapshot='0' * 64)
            tampered = replace(prepared, targets=(replace(target, files=(member,)), *prepared.targets[1:]))
            with self.assertRaisesRegex(ValueError, 'registration changed'):
                automatic_app_scopes((tampered,), metadata)

    def test_scope_rejection_has_a_reason_and_reserved_ids_cannot_be_supplied(self):
        source = self.source()
        with CaseSession(self.root / 'case', aircraft_model='X8 SE 2022 V2') as case:
            prepared = self.prepared(case, source, 'android')
            metadata = _source_metadata(case, (prepared,), self.root / 'flow')
            target = prepared.targets[0]
            member = replace(target.files[0], original_path='unknown/record.relay')
            changed = replace(prepared, targets=(replace(target, files=(member,)), *prepared.targets[1:]))
            diagnostics = []
            self.assertEqual(automatic_app_scopes((changed,), metadata, diagnostics=diagnostics), ({}, {}))
            self.assertEqual(diagnostics[0]['reason'], 'APP_ROOT_UNCONFIRMED')
            with self.assertRaisesRegex(ValueError, 'must be derived'):
                process_prepared_inputs(case, (prepared,), self.root / 'flow', registry=self.registry,
                    app_evidence_scopes={prepared.input_source_id: AUTO_SCOPE_PREFIX + 'unverified'})
            self.assertFalse((self.root / 'flow').exists())

    def test_conflicting_container_hash_withholds_the_scope(self):
        source = self.source()
        with CaseSession(self.root / 'case', aircraft_model='X8 SE 2022 V2') as case:
            prepared = self.prepared(case, source, 'android')
            member = prepared.targets[0].files[0]
            with closing(sqlite3.connect(prepared.database_path)) as db, db:
                locator = json.loads(db.execute('SELECT vfs_path_spec FROM file_entry WHERE file_entry_id=?',
                                               (member.file_entry_id.bytes,)).fetchone()[0])
                locator.setdefault('metadata', {})['container_sha256'] = '0' * 64
                db.execute('UPDATE file_entry SET vfs_path_spec=? WHERE file_entry_id=?',
                           (json.dumps(locator), member.file_entry_id.bytes))
            metadata = _source_metadata(case, (prepared,), self.root / 'flow')
            diagnostics = []
            self.assertEqual(automatic_app_scopes((prepared,), metadata, diagnostics=diagnostics), ({}, {}))
            self.assertEqual(diagnostics[0]['reason'], 'CONTAINER_PROVENANCE_MISMATCH')
