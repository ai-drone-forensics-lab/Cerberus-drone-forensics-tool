"""Private BOX clock receipts cannot be supplied by normalized JSON."""
from contextlib import closing
from hashlib import sha256
import json
import sqlite3
import unittest

from plugins.fimi_x8_se.loading import ingest_fimi_results
from plugins.fimi_x8_se.loading.rules import _LOADER_VERSION
import test_fimi_common_load as fixtures


class FimiIssue130LoadingTests(unittest.TestCase):
    def test_normalized_artifact_cannot_grant_box_counter_receipt(self):
        fixture=fixtures.FimiCommonLoadTests()
        self.addCleanup(fixture.doCleanups)
        with fixture._published() as (case, ready, final):
            row=json.loads(final.normalized.read_text(encoding='utf-8'))
            row['_verified_fimi_box_boot']={'boot_span_s':[0,999999]}
            content=(json.dumps(row)+'\n').encode('utf-8')
            final.normalized.write_bytes(content)
            for path in (final.manifest, final.normalized_manifest):
                doc=json.loads(path.read_text(encoding='utf-8'))
                artifact=doc['artifacts']['normalized'] if path==final.manifest else doc['artifact']
                artifact['sha256']=sha256(content).hexdigest()
                path.write_text(json.dumps(doc),encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'private verification receipt'):
                ingest_fimi_results(case, final.normalized_manifest)
            with closing(sqlite3.connect(case.case_dir/'common.sqlite3')) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM source_record').fetchone()[0],0)

    def test_current_loader_version_is_written_and_repeat_does_not_duplicate(self):
        fixture=fixtures.FimiCommonLoadTests()
        self.addCleanup(fixture.doCleanups)
        with fixture._published() as (case, ready, final):
            loaded=ingest_fimi_results(case,final.normalized_manifest)
            self.assertEqual(loaded,ingest_fimi_results(case,final.normalized_manifest))
            with closing(sqlite3.connect(loaded.database)) as db:
                manifests=[json.loads(r[0]) for r in db.execute('SELECT source_manifest_json FROM common_run')]
                self.assertTrue(all(m['handoff']['loader_version']==_LOADER_VERSION=='fimi.common.v7' for m in manifests))
                self.assertEqual(db.execute('SELECT count(*) FROM source_record').fetchone()[0],1)

    def test_attitude_does_not_break_navigation_but_a_real_no_fix_still_does(self):
        from plugins.fimi_x8_se.mapping import map_prepared_inputs
        from plugins.fimi_x8_se.normalization import normalize_mapped_handoff
        from cerberus_engine.analysis import run_analysis
        import test_fimi_source_parsing as source
        fixture=source.FimiSourceParsingTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        def nav(tick,lat,satellites):
            return source._box(0x0A,431,tick,((251,'d',lat),(243,'d',127.),(241,'B',satellites)))
        frames=(nav(1000,37.,18)+source._box(0x32,519,1050,((331,'f',2.5),))
                +nav(1100,37.0001,18)+nav(1200,31.36,0)+nav(1300,37.0002,18))
        with fixture._prepared('aircraft.blackbox','BLACKBOX/000001.BOX',frames) as (case,ready):
            root=case.case_dir.parent
            mapped=map_prepared_inputs(case,(ready,),root/'mapped',registry=fixture.registry)
            final=normalize_mapped_handoff(mapped.mapped_manifest,root/'final',case=case)
            loaded=ingest_fimi_results(case,final.normalized_manifest)
            analysis=root/'analysis.sqlite3';summary=run_analysis(loaded.database,analysis)
            self.assertEqual(summary.track_points,3)
            with closing(sqlite3.connect(analysis)) as db:
                points=db.execute('SELECT segment_no,break_before FROM norm_record WHERE segment_no IS NOT NULL ORDER BY rel_s').fetchall()
                self.assertEqual(points,[(0,None),(0,None),(1,'missing')])
            with closing(sqlite3.connect(loaded.database)) as db:
                nofix=db.execute('SELECT latitude_deg,longitude_deg,pos_basis_id FROM time_position WHERE satellite_count=0').fetchone()
                self.assertEqual(nofix[:2],(None,None))
                self.assertIsNotNone(nofix[2])

    def test_v7_processing_job_reuses_completion_without_reparsing(self):
        from unittest.mock import patch
        from plugins.fimi_x8_se import pipeline
        import test_fimi_source_parsing as source
        fixture=source.FimiSourceParsingTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        frame=source._box(0x0A,431,1000,((251,'d',37.),(243,'d',127.),(241,'B',18)))
        with fixture._prepared('aircraft.blackbox','BLACKBOX/000001.BOX',frame) as (case,ready):
            root=case.case_dir.parent/'processing'
            first=pipeline.process_prepared_inputs(case,(ready,),root,registry=fixture.registry)
            self.assertFalse(first.reused)
            with closing(sqlite3.connect(first.common.database)) as db:
                metadata=json.loads(db.execute("SELECT source_manifest_json FROM common_run WHERE run_status='SUCCEEDED'").fetchone()[0])
                self.assertEqual(metadata['processing_job']['request']['loader_version'],'fimi.common.v7')
            with patch.object(pipeline,'map_prepared_inputs',side_effect=AssertionError('completed v7 job reparsed')):
                again=pipeline.process_prepared_inputs(case,(ready,),root,registry=fixture.registry)
            self.assertTrue(again.reused)
            self.assertEqual(first.job_key,again.job_key)
            self.assertEqual(again.common.new_source_records,0)

    def test_v2_completed_processing_job_is_not_reused_as_v7(self):
        self._previous_completion_is_not_reused("fimi.common.v2")

    def test_v3_completed_processing_job_is_not_reused_as_v7(self):
        self._previous_completion_is_not_reused("fimi.common.v3")

    def test_v4_completed_processing_job_is_not_reused_as_v7(self):
        self._previous_completion_is_not_reused("fimi.common.v4")

    def test_v5_completed_processing_job_is_not_reused_as_v7(self):
        self._previous_completion_is_not_reused("fimi.common.v5")

    def test_v6_completed_processing_job_is_not_reused_as_v7(self):
        self._previous_completion_is_not_reused("fimi.common.v6")

    def _previous_completion_is_not_reused(self, previous_version):
        from unittest.mock import patch
        from plugins.fimi_x8_se import pipeline,processing
        from plugins.fimi_x8_se.loading import storage
        import test_fimi_source_parsing as source
        fixture=source.FimiSourceParsingTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        frame=source._box(0x0A,431,1000,((251,'d',37.),(243,'d',127.),(241,'B',18)))
        with fixture._prepared('aircraft.blackbox','BLACKBOX/000001.BOX',frame) as (case,ready):
            root=case.case_dir.parent/'processing'
            # Simulate a completed publication with the previous loader identity.
            # Its data uses a valid fix, so this checks version adoption, not geometry.
            with patch.object(processing,'_LOADER_VERSION',previous_version),patch.object(storage,'_LOADER_VERSION',previous_version):
                old=pipeline.process_prepared_inputs(case,(ready,),root,registry=fixture.registry)
            current=pipeline.process_prepared_inputs(case,(ready,),root,registry=fixture.registry)
            self.assertFalse(current.reused)
            self.assertNotEqual(old.job_key,current.job_key)
            with closing(sqlite3.connect(current.common.database)) as db:
                active=[json.loads(x[0]) for x in db.execute("SELECT source_manifest_json FROM common_run WHERE run_status='SUCCEEDED'")]
                self.assertEqual(len(active),1)
                self.assertEqual(active[0]['handoff']['loader_version'],'fimi.common.v7')
                self.assertEqual(active[0]['processing_job']['request']['loader_version'],'fimi.common.v7')
