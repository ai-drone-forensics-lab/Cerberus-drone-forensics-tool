"""Keep current-hash format history selection correct with unrelated audit rows."""
import json,sqlite3,unittest
from contextlib import closing
from uuid import UUID,uuid4
import test_hover_detection_pipeline as fixtures
from cerberus_engine.cases.session import CaseSession
from cerberus_engine.evidence.intake import EvidenceInput,open_inputs
from cerberus_engine.detection.service import detect_and_prepare_inputs
from cerberus_engine.parsing.handoff import available_profiles
from cerberus_engine.plugin_runtime.detection import parser_profiles
from cerberus_engine.persistence.detection_store import load_ready_targets

class DetectionFormatHistoryTests(unittest.TestCase):
    def test_latest_matching_hash_survives_newer_stale_hash_and_other_files(self):
        f=fixtures.HoverDetectionPipelineTests();f.setUp();self.addCleanup(f.doCleanups)
        f.write('persist/hover.sn',b'board=TEST\nhover=SN-TEST\n')
        with CaseSession(f.folder/'case',aircraft_model='Hover X1 Pro') as case:
            saved,=open_inputs(case,aircraft=EvidenceInput(f.folder/'input')).evidence
            ((_,prepared),)=detect_and_prepare_inputs(case,[saved.input_source_id],parser_profiles=parser_profiles(f.registry,available_profiles(f.registry)),available_profiles=available_profiles(f.registry))
            self.assertIsNotNone(prepared)
            with closing(sqlite3.connect(saved.database_path)) as db, db:
                fid,digest=db.execute("select file_entry_id,sha256 from file_entry where logical_path='persist/hover.sn'").fetchone()
                for marker,sha,at in [('older',digest,'2099-01-01T00:00:00Z'),('expected',digest,'2099-01-02T00:00:00Z'),('stale','0'*64,'2099-01-03T00:00:00Z')]:
                    db.execute('insert into audit_event(audit_event_id,case_id,file_entry_id,event_type,event_detail,occurred_at) values(?,?,?,?,?,?)',(uuid4().bytes,case.case_id.bytes,fid,'file_format_checked',json.dumps({'target_sha256':sha,'marker':marker}),at))
                db.executemany('insert into audit_event(audit_event_id,case_id,event_type,event_detail,occurred_at) values(?,?,?,?,?)',[(uuid4().bytes,case.case_id.bytes,'test_unrelated','{}','2099-01-04T00:00:00Z') for _ in range(200)])
            targets=load_ready_targets(saved.database_path,case.case_id,saved.input_source_id)
            matches=[m for _,members in targets for m in members if m['file_entry_id']==UUID(bytes=fid)]
            self.assertEqual(len(matches),1)
            self.assertEqual(matches[0]['format_check']['marker'],'expected')
