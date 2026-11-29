"""Persist source-scoped code meanings without inventing Analysis actions."""
from contextlib import closing
import json,sqlite3,struct,unittest
from plugins.fimi_x8_se.mapping import map_prepared_inputs
from plugins.fimi_x8_se.normalization import normalize_mapped_handoff
from plugins.fimi_x8_se.loading import ingest_fimi_results
from cerberus_engine.analysis import run_analysis
import test_fimi_source_parsing as fixtures

class FimiSemanticLoadingTests(unittest.TestCase):
    def test_native_heartbeat_to_common_to_analysis_keeps_observation_and_meaning_separate(self):
        fixture=fixtures.FimiSourceParsingTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        data=bytearray(20);data[6]=3;data[7]=11
        struct.pack_into("<HH",data,0,10,1000)
        frames=fixtures._playback(b'\x0c\x01',bytes(data),1000)
        with fixture._prepared('ios.playback','playback/2026-10-30-14-05-40.playback.decrypted',frames) as (case,ready):
            root=case.case_dir.parent
            mapped=map_prepared_inputs(case,(ready,),root/'mapped',registry=fixture.registry)
            final=normalize_mapped_handoff(mapped.mapped_manifest,root/'normalized')
            loaded=ingest_fimi_results(case,final.normalized_manifest)
            self.assertEqual(loaded.rejected_records,0)
            self.assertEqual(loaded,ingest_fimi_results(case,final.normalized_manifest))
            with closing(sqlite3.connect(loaded.database)) as db:
                code,quality=db.execute('select flight_mode,quality_json from behavior where flight_mode is not null').fetchone()
                self.assertEqual(code,"11")
                self.assertEqual(json.loads(quality)['flight_mode']['context']['fimi_interpretation']['label'],'FOLLOW')
                self.assertEqual(db.execute('pragma integrity_check').fetchone()[0],'ok')
                self.assertEqual(db.execute('pragma foreign_key_check').fetchall(),[])
            target=root/'analysis.sqlite3';run_analysis(loaded.database,target)
            with closing(sqlite3.connect(target)) as db:
                self.assertEqual(db.execute('select count(*) from action').fetchone()[0],0)
                # This fixture has no independently verified app clock anchor. A code
                # meaning cannot grant a time or invent a state event.
                self.assertEqual(db.execute('select time_status from norm_record').fetchone()[0],'unconfirmed')
                self.assertEqual(db.execute('select count(*) from event').fetchone()[0],0)
