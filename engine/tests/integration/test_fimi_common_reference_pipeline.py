"""Real FIMI stage pipeline to Common and the #136 Analysis contract."""
from contextlib import closing
from pathlib import Path
import json,sqlite3,unittest,shutil
import test_fimi_source_parsing as fixtures
from plugins.fimi_x8_se.mapping import map_prepared_inputs
from plugins.fimi_x8_se.normalization import normalize_mapped_handoff
from plugins.fimi_x8_se.loading import ingest_fimi_results
from cerberus_engine.analysis import run_analysis
from cerberus_engine.analysis.store import SCHEMA_VERSION

@unittest.skipUnless(SCHEMA_VERSION>=4,'requires engine PR #136 (Analysis schema4)')
class FimiCommonReferencePipelineTests(unittest.TestCase):
    def test_fimi_native_common_analysis_contract(self):
        self.exercise()

    def exercise(self,output=None):
        fixture=fixtures.FimiSourceParsingTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        frames=[]
        for tick,mode,mask in ((1000,7,0),(2000,7,1<<12),(3000,7,1<<12),(4000,1,0)):
            frames.append(fixtures._box(0x0A,431,tick,((61,'B',mode),(60,'B',3),(32,'B',1),(59,'B',1),(47,'I',mask),(51,'I',(1<<13) if mask else 0),(124,'B',1),(128,'B',20),(241,'B',18),(251,'d',37.),(243,'d',127.))))
            if mask:frames.append(fixtures._box(0x32,519,tick+50,((8,'f',1.),(331,'f',5.25))))
        raw=b''.join(frames)
        with fixture._prepared('aircraft.blackbox','BLACKBOX/000001.BOX',raw) as (case,ready):
            root=case.case_dir.parent;mapped=map_prepared_inputs(case,(ready,),root/'mapped',registry=fixture.registry)
            final=normalize_mapped_handoff(mapped.mapped_manifest,root/'normalized',case=case)
            loaded=ingest_fimi_results(case,final.normalized_manifest)
            self.assertEqual(loaded.rejected_records,0)
            self.assertEqual(loaded,ingest_fimi_results(case,final.normalized_manifest))
            with closing(sqlite3.connect(loaded.database)) as db:
                q=json.loads(db.execute('select quality_json from behavior where flight_mode is not null').fetchone()[0])
                self.assertEqual(q['flight_mode']['context']['code_meaning']['basis'],'cross_source_supported')
                self.assertNotIn('code_meaning',q['target_detection_state']['context'])
                warning_q=json.loads(db.execute('select quality_json from behavior where warning_events_json is not null and warning_events_json != ? order by rowid limit 1',('[0,0,0,0]',)).fetchone()[0])
                assessment=warning_q['warning_events_json']['context']['fimi_warning_condition_assessment']
                self.assertEqual(assessment['definitions'][0]['status'],'matched_reference_predicates')
                self.assertIn('not_interval_wide',assessment['limits'])
                self.assertEqual(q['target_detection_state']['context']['fimi_tracking_assessment']['status'],'unconfirmed')
                self.assertEqual(db.execute('pragma integrity_check').fetchone()[0],'ok');self.assertEqual(db.execute('pragma foreign_key_check').fetchall(),[])
            target=root/'analysis.sqlite3';summary=run_analysis(loaded.database,target)
            self.assertGreater(summary.references['used'],0);self.assertEqual(summary.references['refused'],{})
            with closing(sqlite3.connect(target)) as db:
                labels=[json.loads(v[0])['label'] for v in db.execute("select reference from event where state_item='flight_mode' and reference is not null")]
                self.assertIn('AUTO_RETURN',labels);self.assertIn('NORMAL',labels)
                intervals=db.execute('select code,records,ended_by from warning_interval order by code').fetchall()
                self.assertEqual(intervals,[('FCS-B12',2,'cleared'),('FCS-C13',2,'cleared')])
                self.assertEqual(db.execute("select count(*) from event where state_item in ('tracking_state','target_detection_state') and reference is not null").fetchone()[0],0)
                self.assertEqual(db.execute('select count(*) from action').fetchone()[0],0)
                self.assertEqual(db.execute('pragma integrity_check').fetchone()[0],'ok');self.assertEqual(db.execute('pragma foreign_key_check').fetchall(),[])
            from cerberus_engine.analysis.trace import Tracer
            with Tracer(target,loaded.database,[ready.database_path]) as tracer:
                traced=tracer.trace_row('warning_interval',1)
                self.assertEqual([v['role'] for v in traced['records']],['warning_start','warning_until'])
                self.assertTrue(all(v['missing'] is None and v['evidence'] is not None for v in traced['records']))
            if output is not None:
                output=Path(output);output.mkdir(exist_ok=False)
                shutil.copy2(loaded.database,output/'common.sqlite3');shutil.copy2(target,output/'analysis.sqlite3');(output/'input.BOX').write_bytes(raw)
                shutil.copy2(ready.database_path,output/'evidence.sqlite3')
                (output/'trace.json').write_text(json.dumps(traced,ensure_ascii=False,indent=2),encoding='utf-8')
                (output/'summary.json').write_text(json.dumps({'references':summary.references,'warning_intervals':summary.warning_intervals,'overlaps':summary.overlaps,'intervals':intervals,'actions':summary.actions,'scope':'six generated native BOX frames through real parsing/mapping/normalization/loading/Analysis; not full113'},ensure_ascii=False,indent=2),encoding='utf-8')
