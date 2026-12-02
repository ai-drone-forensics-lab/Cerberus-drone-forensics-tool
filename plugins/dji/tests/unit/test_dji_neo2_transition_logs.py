"""Companion stages reach COMMON without inventing actions or shared clocks."""
import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from plugins.dji.models import EvidenceFileRef
from plugins.dji.neo2.aircraft import AircraftSessionTarget
from plugins.dji.neo2.aircraft.common_db import EvidenceBinding
from plugins.dji.neo2.aircraft.evidence_selection import select_neo2_sessions
from plugins.dji.neo2.aircraft.evidence_target import build_target
from plugins.dji.neo2.aircraft.parsing.logs import iter_log_records
from plugins.dji.evidence.registrar import InventoryFile
from plugins.dji.plugin import DjiNeo2Plugin
from plugins.dji.tests.unit.test_dji_neo2_aircraft import _neo2_osd


class Neo2TransitionLogTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)

    def ref(self,name,data):
        path=self.root/name;path.write_bytes(data)
        return EvidenceFileRef('evidence',name,path,hashlib.sha256(data).hexdigest(),name)

    def parse(self,name,role,text):
        ref=self.ref(name,text.encode('utf-8'))
        return list(iter_log_records(ref,'session',role))

    def test_focus_spotlight_and_mot_keep_exact_phase_spans(self):
        text='10.0 INFO >>> StateMot  pre-process\n10.1 INFO >>> StateSpotlight process\n10.2 INFO StateSpotlight >>>\n10.3 INFO StateSpotlighter process\n'
        rows=self.parse('focus.log','focus_track',text)
        self.assertEqual(len(rows),3)
        self.assertEqual([r.captures[0].value for r in rows],['StateMot','StateSpotlight','StateSpotlight'])
        self.assertIn('end',[f.value for f in rows[2].captures])
        raw=text.encode()
        for row in rows:
            for field in row.captures:
                if field.field_path=='focus_track.role':continue
                start=row.byte_offset+field.byte_offset
                self.assertEqual(raw[start:start+field.byte_length].decode(),field.value)

    def test_ml_mission_and_transition_are_low_frequency_source_records(self):
        rows=self.parse('tm.log','target_manager',
            '10.0 INFO [TM] mission_type change from TK_TAILGATE to TK_SPOTLIGHT\n'
            '10.1 INFO [ML] Success to switch to SOT (WAIT_SOT_RESULT -> SOT)\n'
            '10.2 INFO [ML] ml_status=SOT(10.0) ml_ret=TM_SUCCESS ml_err=OK\n'
            '10.3 INFO [ML] ml_status=MOT(10.2) ml_ret=TM_SUCCESS ml_err=OK\n'
            + '10.4 TRACE [ML] SOT: ts=10.3 id=11 center=40,60\n'*1000)
        self.assertEqual([r.record_kind for r in rows],[
            'target_manager.mission_change','target_manager.ml_transition',
            'target_manager.ml_status','target_manager.mot_success'])
        self.assertEqual(next(f.value for f in rows[0].captures if f.field_path=='tm.mission_to'),'TK_SPOTLIGHT')

    def test_motion_file_is_selected_and_bound_to_same_target(self):
        paths=['blackbox/flight0117/flyctrl/FLY-0117-01.DAT',
               'blackbox/flight0117/dji_perception/1/fl_motion_devices.log']
        inventory=[InventoryFile(uuid4(),p,p,1,'a'*64,'COMPUTED','READY') for p in paths]
        candidate,=select_neo2_sessions(inventory)
        self.assertEqual([m.role for m in candidate.members],['representative','fl_motion_log'])
        dat=self.ref('FLY-0117-01.DAT',_neo2_osd());motion=self.ref('fl_motion_devices.log',b'1.0 INFO [FlMotion devices]: ctrl_mode changed: 6 -> 85\n')
        keys=[str(uuid4()),str(uuid4())]
        target=SimpleNamespace(target_id=uuid4(),files=[SimpleNamespace(file_entry_id=k,role=role) for k,role in zip(keys,['representative','fl_motion_log'])])
        selected=build_target(target,dict(zip(keys,[dat,motion])))
        self.assertEqual(selected.fl_motion_log,motion)

    def test_unknown_codes_are_retained_without_converting_their_meaning(self):
        rows=self.parse('unknown.log','target_manager',
            '5.0 INFO [ML] ml_status=UNKNOWN(26)(0.000) ml_ret=UNKNOWN(10) ml_err=TK2_ERR\n'
            '6.0 INFO [TM] mission_type change from UNKNOWN(255) to TK_SPOTLIGHT\n')
        self.assertEqual(len(rows),2)
        fields={f.field_path:f.value for f in rows[0].captures}
        self.assertEqual(fields['ml.state'],'UNKNOWN(26)')
        self.assertEqual(fields['ml.result'],'UNKNOWN(10)')
        self.assertEqual(fields['ml.error'],'TK2_ERR')

    def test_full_pipeline_keeps_stages_separate_from_requests_and_motion_from_osd(self):
        dat=self.ref('FLY-0117-01.DAT',_neo2_osd())
        focus=self.ref('focus_track.log',b'10.0 INFO >>> StateMot pre-process\n10.1 INFO >>> StateSpotlight process\n10.2 INFO >>> StateSpotlight post-process\n')
        manager=self.ref('target_manager.log',
            b'10.0 INFO [TM] mission_type change from TK_TAILGATE to TK_SPOTLIGHT\n'
            b'10.1 INFO [ML] Success to switch to SOT (WAIT_SOT_RESULT -> SOT)\n'
            b'10.2 INFO [ML] ml_status=SOT(10.0) ml_ret=TM_SUCCESS ml_err=OK\n')
        motion=self.ref('fl_motion_devices.log',b'10.0 INFO [FlMotion devices]: ctrl_mode changed: 6 -> 85\n')
        refs=[dat,focus,manager,motion]
        binding=EvidenceBinding(str(uuid4()),str(uuid4()),{r.file_id:str(uuid4()) for r in refs})
        final,common=self.root/'final.jsonl',self.root/'common.db'
        DjiNeo2Plugin().run_aircraft_pipeline(AircraftSessionTarget('session',(dat,),
            focus_track_log=focus,target_manager_log=manager,fl_motion_log=motion),
            jsonl_path=final,common_db_path=common,run_id=str(uuid4()),case_id=str(uuid4()),evidence={'evidence':binding})
        with closing(sqlite3.connect(common)) as c:
            states={r[0] for r in c.execute('select tracking_state from behavior where tracking_state is not null')}
            self.assertTrue({'StateMot','StateSpotlight','SOT'}<=states)
            self.assertEqual(c.execute("select count(*) from behavior where flight_task='TK_SPOTLIGHT'").fetchone()[0],1)
            controls=c.execute('select event_role,observation_role,request_command,command_state from control').fetchall()
            self.assertTrue(controls)
            self.assertTrue(all(row[0]=='command_state' and row[2] is None for row in controls))
            self.assertTrue(any(row[1]=='fl_motion_control_mode' and '6 -> 85' in row[3] for row in controls))
            self.assertEqual(c.execute("select count(*) from behavior b join source_record s using(source_record_id) where s.record_kind='fl_motion.control_mode' and b.flight_mode is not null").fetchone()[0],0)
            ids=[]
            for role,utc,uncertainty in c.execute("select t.observation_role,t.sample_time_utc_s,v.uncertainty_json from time_position t join source_record s using(source_record_id) join value_basis v on v.basis_id=t.time_basis_id where s.record_kind in ('focus_track.state','target_manager.mission_change','fl_motion.control_mode')"):
                self.assertIsNone(utc)
                meta=json.loads(uncertainty)
                ids.append(meta['clock']['id'])
            self.assertEqual(len(set(ids)),3)
            self.assertEqual(c.execute('pragma quick_check').fetchone()[0],'ok')
            self.assertEqual(c.execute('pragma foreign_key_check').fetchall(),[])
