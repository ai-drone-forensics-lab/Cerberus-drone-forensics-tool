"""Reviewed message coverage must not manufacture a flight request or execution."""
import json,struct,sqlite3,unittest
from contextlib import closing
import test_fimi_source_parsing as fixtures
from plugins.fimi_x8_se.mapping_handoff import map_prepared_inputs
from plugins.fimi_x8_se.normalization_handoff import normalize_mapped_handoff
from cerberus_engine.persistence.fimi_common_ingestion import ingest_fimi_results
try:
    from cerberus_engine.analysis import run_analysis
except ModuleNotFoundError as error:
    if error.name != "cerberus_engine.analysis":
        raise
    run_analysis = None

class ReviewedMessagesTests(unittest.TestCase):
    def setUp(self):
        self.fixture=fixtures.FimiSourceParsingTests();self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def test_five_wire_layouts_are_decoded_with_their_original_body(self):
        definitions=[(b'\x04\x17',bytes([30,15,0,0]),'AckGetLowPowerOpt'),
                     (b'\x0c\x05',bytes(24),'FcBattery'),(b'\x11\x01',bytes(32),'NoFlyNormal'),
                     (b'\x11\x03',bytes([0,90]),'NfzState'),(b'\x0b\x04',bytes(2),'RcState')]
        for platform in ('android','ios'):
            payload=b''.join(fixtures._playback(group,body,100*n) for n,(group,body,_) in enumerate(definitions))
            records=self.fixture._parse(platform+'.playback','flightPlayback/account/2026-10-30-12-00-00.playback',payload)
            self.assertEqual(len(records),5)
            for record,(_,body,label) in zip(records,definitions):
                self.assertEqual(record.context['parse_status'],'ok')
                self.assertTrue(record.context['structure']['record_structure'].endswith(label))
                raw=next(f for f in record.fields if f.field_path=='raw_body')
                self.assertEqual(raw.value[20:],body)

    def test_wrong_length_and_unsupported_nfz_shape_remain_raw(self):
        malformed=fixtures._playback(b'\x04\x17',bytes(5),100)
        nfz=bytearray(32);struct.pack_into('<H',nfz,0,2<<4)
        malformed+=fixtures._playback(b'\x11\x01',nfz,200)
        records=self.fixture._parse('android.playback','flightPlayback/a.playback',malformed)
        self.assertTrue(all(r.context['parse_status']=='unsupported' for r in records))
        self.assertTrue(all(any(f.field_path=='raw_body' for f in r.fields) for r in records))

    def test_options_reply_reaches_common_without_becoming_user_request(self):
        data=fixtures._playback(b'\x04\x17',bytes([30,15,0,0]),100)
        with self.fixture._prepared('android.playback','flightPlayback/a.playback',data) as (case,p):
            mapped=map_prepared_inputs(case,(p,),case.case_dir/'mapped',registry=self.fixture.registry)
            final=normalize_mapped_handoff(mapped.mapped_manifest,case.case_dir/'final')
            loaded=ingest_fimi_results(case,final.normalized_manifest)
            with closing(sqlite3.connect(loaded.database)) as db:
                role,command,result,action=db.execute('SELECT event_role,request_command,request_result,flight_action FROM control').fetchone()
            self.assertEqual(role,'response');self.assertIsNone(command);self.assertIsNone(action)
            self.assertEqual(json.loads(result),{'lowPowerValue':30,'seriousLowPowerValue':15,'lowPowerOpt':0,'seriousLowPowerOpt':0})
            if run_analysis is None:
                return
            summary=run_analysis(loaded.database,case.case_dir/'analysis.sqlite3')
            self.assertEqual(summary.actions,{})
            with closing(sqlite3.connect(case.case_dir/'analysis.sqlite3')) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM event WHERE event_type='response'").fetchone()[0],1)

    def test_phase_bit_field_is_preserved_but_not_mapped_as_execution(self):
        for value in (0,16,64,80,144):
            body=fixtures._box(0x0A,431,100,((322,'B',value),(68,'B',2),(32,'B',1),(60,'B',2)))
            with self.fixture._prepared('aircraft.blackbox','BLACKBOX/000001.BOX',body) as (case,p):
                mapped=map_prepared_inputs(case,(p,),case.case_dir/'mapped',registry=self.fixture.registry)
                row=json.loads(mapped.mapped.read_text(encoding='utf-8'))
                self.assertFalse(any(o['common_field']=='flight_action' for o in row['observations']))
                original=next(f for f in row['parsed_snapshot']['fields'] if f['field_path']=='takeoff_phase_bits')
                self.assertEqual(original['value'],value)
                self.assertTrue(any(i['code']=='MAPPING_HELD' for i in row['issues']))
