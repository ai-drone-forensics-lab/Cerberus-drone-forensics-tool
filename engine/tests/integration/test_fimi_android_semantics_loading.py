from contextlib import closing
import json,sqlite3,struct,unittest
import test_fimi_source_parsing as fixtures
from plugins.fimi_x8_se.mapping import map_prepared_inputs
from plugins.fimi_x8_se.normalization import normalize_mapped_handoff
from plugins.fimi_x8_se.loading import ingest_fimi_results

class FimiAndroidSemanticLoadingTests(unittest.TestCase):
    def test_reference_candidates_and_unknown_height_survive_common_and_repeat(self):
        fixture=fixtures.FimiSourceParsingTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        heart=bytearray(20);heart[6]=3;heart[7]=9
        warnings=struct.pack('<IIII',0,1<<12,1<<13,0)
        sport=bytearray(40);struct.pack_into('<ddf',sport,0,127.,37.,5.25)
        frames=b''.join(fixtures._playback(group,bytes(payload),1000+i) for i,(group,payload) in enumerate(((b'\x0c\x01',heart),(b'\x0c\x04',warnings),(b'\x0c\x02',sport))))
        with fixture._prepared('android.playback','playback/2026-11-04-14-00-49.playback',frames) as (case,ready):
            root=case.case_dir.parent;mapped=map_prepared_inputs(case,(ready,),root/'mapped',registry=fixture.registry)
            final=normalize_mapped_handoff(mapped.mapped_manifest,root/'normalized');loaded=ingest_fimi_results(case,final.normalized_manifest)
            self.assertEqual(loaded.rejected_records,0);self.assertEqual(loaded,ingest_fimi_results(case,final.normalized_manifest))
            with closing(sqlite3.connect(loaded.database)) as db:
                q=json.loads(db.execute('select quality_json from behavior where flight_mode is not null').fetchone()[0])
                meaning=q['flight_mode']['context']['fimi_interpretation']
                self.assertEqual(meaning['label'],'EMERGENCY_LANDING')
                self.assertEqual(meaning['native_label'],'VCM_EMERGENCY_LANDING')
                self.assertFalse(meaning['ui_wording_is_protocol_name'])
                q=json.loads(db.execute('select quality_json from behavior where warning_events_json is not null').fetchone()[0])
                bits=q['warning_events_json']['context']['fimi_warning_interpretation']['active_bits'];self.assertEqual(len(bits),2)
                self.assertEqual(bits[1]['status'],'undefined_in_reference')
                height,reference=db.execute('select height_m,height_ref from time_position where height_m is not null').fetchone();self.assertEqual((height,reference),(5.25,'unknown'))
                self.assertEqual(db.execute('pragma integrity_check').fetchone()[0],'ok');self.assertEqual(db.execute('pragma foreign_key_check').fetchall(),[])
