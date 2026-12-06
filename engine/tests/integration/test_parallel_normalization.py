"""Compare ordered process output and transaction validation with serial output."""
from pathlib import Path
from unittest.mock import patch
from uuid import UUID
import unittest
from test_verified_generation_handoff import VerifiedGenerationHandoffTests
from cerberus_engine.normalization import bundle, parallel
from cerberus_engine.normalization.handoff import verified_common_handoff, _ACTIVE
from plugins.hover_x1_pro.normalization import rules_for, NORMALIZATION_VERSION

class ParallelNormalizationTests(VerifiedGenerationHandoffTests):
    def normalize_parallel(self, name):
        return bundle.normalize_bundle(self.m['manifest_path'], self.f.root/name, rules_for,
            version=NORMALIZATION_VERSION, workers=4,
            run_id=UUID('422f80d4-00a9-4a9b-a795-38cf73a21614'))

    def test_parallel_bytes_database_and_cleanup_match_serial(self):
        with verified_common_handoff(self.f.root):
            ordinary = self.normalize('serial')
            baseline = self.store('serial')
            baseline.load_bundle(self.m['manifest_path'], ordinary['manifest_path'], rules_for)
        with verified_common_handoff(self.f.root), patch.object(parallel, 'CHUNK_RECORDS', 1):
            candidate = self.normalize_parallel('parallel')
            root = Path(_ACTIVE.get().spool.holder.name)
            store = self.store('parallel')
            store.load_bundle(self.m['manifest_path'], candidate['manifest_path'], rules_for)
        self.assertFalse(root.exists())
        self.assertEqual(Path(ordinary['normalized_path']).read_bytes(), Path(candidate['normalized_path']).read_bytes())
        self.assertEqual(ordinary['manifest'], candidate['manifest'])
        self.assertEqual(self.snapshot(baseline), self.snapshot(store))

    def test_cross_chunk_flights_and_boot_reset_keep_complete_sessions(self):
        import test_hover_mapping_pipeline as fixture
        from test_hover_sessions import packet
        self.f = fixture.HoverMappingPipelineTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        payload = ''.join(packet('ios', state, timestamp, boot) for state, timestamp, boot in (
            ('idle',100000,1000), ('flying',101000,2000), ('flying',102000,3000),
            ('idle',103000,4000), ('idle',104000,100), ('flying',105000,1100),
            ('idle',106000,2100)))
        self.m = self.f.run_mapping(self.f.register('app_log', payload.encode()))
        self.assertGreater(self.m['manifest']['file']['record_count'], 4)
        self.test_parallel_bytes_database_and_cleanup_match_serial()

    def test_worker_context_change_rejects_without_publishing(self):
        export = parallel._export
        def changed(*args):
            path, digest = export(*args)
            path.write_bytes(path.read_bytes()+b' ')
            return path, digest
        with verified_common_handoff(self.f.root), patch.object(parallel, '_export', changed):
            with self.assertRaisesRegex(ValueError, 'Worker context changed'):
                self.normalize_parallel('bad-context')
        self.assertFalse(list((self.f.root/'bad-context').glob('*.manifest.json')))
        self.assertFalse(list((self.f.root/'bad-context').glob('.normalization-workers-*')))

    def test_invalid_worker_count_rejects_before_reading(self):
        for workers in (True, 0, 5, 1.5):
            with self.subTest(workers=workers), verified_common_handoff(self.f.root):
                with self.assertRaisesRegex(ValueError, 'workers must'):
                    bundle.normalize_bundle('missing', self.f.root/'invalid', rules_for,
                        version=NORMALIZATION_VERSION, workers=workers)

    def test_parallel_projection_tampering_rolls_back(self):
        with verified_common_handoff(self.f.root), patch.object(parallel, 'CHUNK_RECORDS', 1):
            candidate = self.normalize_parallel('parallel')
            spool = _ACTIVE.get().spool
            projection = spool.receipts[-1][0]
            with projection.open('r+b') as stream:
                stream.write(b'!')
            store = self.store('tampered')
            with self.assertRaises(ValueError):
                store.load_bundle(self.m['manifest_path'], candidate['manifest_path'], rules_for)
            self.assertTrue(all(not rows for rows in self.snapshot(store).values()))

if __name__ == '__main__':
    unittest.main()
