"""Reuse only a live producer projection, retaining artifact and rollback checks."""
from contextlib import closing
import json
import plistlib
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch
from uuid import UUID

import test_hover_mapping_pipeline as mapping_fixture
from cerberus_engine.normalization import bundle
from cerberus_engine.normalization.handoff import verified_common_handoff, _ACTIVE
from cerberus_engine.normalization.routing import CommonRecordRouter
from cerberus_engine.persistence.common import CommonStore
from plugins.hover_x1_pro.normalization import rules_for, NORMALIZATION_VERSION

ROOT = Path(__file__).resolve().parents[3]


class VerifiedGenerationHandoffTests(unittest.TestCase):
    def setUp(self):
        self.f = mapping_fixture.HoverMappingPipelineTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        target = self.f.register('container_metadata', plistlib.dumps({
            'MCMMetadataIdentifier': 'com.zerozerorobotics.hover'}))
        self.m = self.f.run_mapping(target)

    def normalize(self, name='norm'):
        return bundle.normalize_bundle(self.m['manifest_path'], self.f.root/name, rules_for,
            version=NORMALIZATION_VERSION, run_id=UUID('422f80d4-00a9-4a9b-a795-38cf73a21614'))

    def store(self, name='common'):
        store = CommonStore(self.f.root/(name+'.sqlite3'))
        store.initialize(ROOT/'database/common/migrations', native_coordinates=True)
        return store

    def snapshot(self, store):
        with closing(sqlite3.connect(store.path)) as db:
            result = {}
            for table, in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
                columns = [row[1] for row in db.execute('PRAGMA table_info('+table+')')]
                rows = list(db.execute('SELECT * FROM '+table))
                if table == 'common_run':
                    omitted = {columns.index(key) for key in ('started_at_utc', 'finished_at_utc')}
                    rows = [tuple(value for index,value in enumerate(row) if index not in omitted) for row in rows]
                result[table] = sorted(map(repr, rows))
            self.assertEqual(db.execute('PRAGMA quick_check').fetchone()[0], 'ok')
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])
            return result

    def test_live_projection_matches_full_external_validation_without_recompilation(self):
        ordinary = self.normalize('ordinary')
        baseline = self.store('baseline')
        baseline.load_bundle(self.m['manifest_path'], ordinary['manifest_path'], rules_for)
        with verified_common_handoff(self.f.root):
            fast = self.normalize('fast')
            candidate = self.store('candidate')
            with patch.object(CommonRecordRouter, 'validate', side_effect=AssertionError('recompiled')):
                candidate.load_bundle(self.m['manifest_path'], fast['manifest_path'], rules_for)
        self.assertEqual(Path(ordinary['normalized_path']).read_bytes(), Path(fast['normalized_path']).read_bytes())
        self.assertEqual(ordinary['manifest'], fast['manifest'])
        self.assertEqual(self.snapshot(baseline), self.snapshot(candidate))
        self.assertIsNone(_ACTIVE.get())

    def test_artifact_changes_before_loading_reject_and_rollback(self):
        for kind in ('mapped', 'sources', 'normalized', 'mapped_manifest', 'normalized_manifest'):
            with self.subTest(kind=kind), verified_common_handoff(self.f.root):
                normalized = self.normalize(kind)
                paths = {'mapped':self.m['mapped_path'], 'sources':self.m['source_index_path'],
                    'normalized':normalized['normalized_path'], 'mapped_manifest':self.m['manifest_path'],
                    'normalized_manifest':normalized['manifest_path']}
                path = Path(paths[kind]); original = path.read_bytes()
                try:
                    path.write_bytes(original+b' ')
                    store = self.store(kind)
                    with self.assertRaises(ValueError):
                        store.load_bundle(self.m['manifest_path'], normalized['manifest_path'], rules_for)
                    self.assertTrue(all(not rows for rows in self.snapshot(store).values()))
                finally:
                    path.write_bytes(original)

    def test_private_spool_mutation_is_detected_and_rolls_back(self):
        with verified_common_handoff(self.f.root):
            normalized = self.normalize()
            state = _ACTIVE.get()
            state.spool.stream.flush(); state.spool.stream.seek(0)
            state.spool.stream.write(b'!')
            store = self.store()
            with self.assertRaises((ValueError, json.JSONDecodeError)):
                store.load_bundle(self.m['manifest_path'], normalized['manifest_path'], rules_for)
            self.assertTrue(all(not rows for rows in self.snapshot(store).values()))

    def test_late_artifact_change_is_checked_before_consumer_commit(self):
        with verified_common_handoff(self.f.root):
            normalized = self.normalize()
            iterator = bundle.iter_common_inputs(self.m['manifest_path'], normalized['manifest_path'], rules_for)
            next(iterator)
            path = Path(normalized['normalized_path']); path.write_bytes(path.read_bytes()+b' ')
            with self.assertRaises(ValueError):
                list(iterator)

    def test_closed_context_uses_full_external_validation(self):
        with verified_common_handoff(self.f.root):
            normalized = self.normalize()
        with patch.object(CommonRecordRouter, 'validate', wraps=None, side_effect=RuntimeError('external validation')):
            with self.assertRaisesRegex(RuntimeError, 'external validation'):
                list(bundle.iter_common_inputs(self.m['manifest_path'], normalized['manifest_path'], rules_for))

    def test_handoff_is_single_use(self):
        with verified_common_handoff(self.f.root):
            normalized = self.normalize()
            list(bundle.iter_common_inputs(self.m['manifest_path'], normalized['manifest_path'], rules_for))
            with self.assertRaisesRegex(ValueError, 'reused'):
                list(bundle.iter_common_inputs(self.m['manifest_path'], normalized['manifest_path'], rules_for))

    def test_custom_provider_cannot_claim_producer_validation(self):
        with verified_common_handoff(self.f.root), self.assertRaises(ValueError):
            bundle.normalize_bundle(self.m['manifest_path'], self.f.root/'custom', lambda *args: (),
                version=NORMALIZATION_VERSION)

    def test_changed_serialization_cannot_receive_a_generation_receipt(self):
        original = bundle._bytes
        def changed(value):
            if 'normalization' in value and 'record_seq' in value:
                value = dict(value, model='changed after routing')
            return original(value)
        with verified_common_handoff(self.f.root), patch.object(bundle, '_bytes', side_effect=changed):
            with self.assertRaisesRegex(ValueError, 'Published bytes differ'):
                self.normalize()
        self.assertEqual(list((self.f.root/'norm').glob('*.manifest.json')), [])

    def test_cancellation_before_replay_rolls_back(self):
        from threading import Event
        from cerberus_engine.parsing.errors import ParserError
        with verified_common_handoff(self.f.root):
            normalized = self.normalize()
            store = self.store()
            cancelled = Event()
            cancelled.set()
            with self.assertRaises(ParserError) as caught:
                store.load_bundle(self.m['manifest_path'], normalized['manifest_path'], rules_for,
                                  cancel=cancelled)
            self.assertEqual(caught.exception.diagnostic.code, 'NORMALIZE_CANCELLED')
            self.assertTrue(all(not rows for rows in self.snapshot(store).values()))

    def test_manifest_changes_during_publication_cannot_be_sealed(self):
        publish = bundle._publish
        def changed(partial, final):
            publish(partial, final)
            if final.name.endswith('.manifest.json'):
                final.write_bytes(final.read_bytes()+b' ')
        with verified_common_handoff(self.f.root), patch.object(bundle, '_publish', side_effect=changed):
            with self.assertRaisesRegex(ValueError, 'changed before sealing'):
                self.normalize()


if __name__ == '__main__':
    unittest.main()
