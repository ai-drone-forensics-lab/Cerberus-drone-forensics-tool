"""Regression coverage for false events, evidence retries, and app observations."""
import io
import json
import sqlite3
import tarfile
import tempfile
import unittest
import struct
from pathlib import Path
from contextlib import closing
from uuid import uuid4

from plugins.dji.app.dji_fly.runner import run_dji_fly
from plugins.dji.app.dji_fly.output.common_db import _active_warnings, _warning_transitions
from plugins.dji.tests.unit.test_dji_fly_app_pipeline import _fixture


class AnalysisSemanticsTests(unittest.TestCase):
    def test_explicit_analytics_selection_keeps_original_row_identity(self):
        try: import msgpack
        except ImportError: self.skipTest('msgpack dependency is not installed')
        from plugins.dji.app.dji_fly.evidence.registrar import register_media_target,begin_parse_run,finish_parse_run
        from plugins.dji.app.dji_fly.output.analytics import publish_analytics
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);extraction,keys=_fixture(root)
            folder=next(extraction.rglob('Documents'))/'uavanalytics';folder.mkdir()
            path=folder/'analytics.db'
            with closing(sqlite3.connect(path)) as db:
                db.execute('CREATE TABLE com_uav_analytics (Timestamp INTEGER,Message BLOB)')
                for model,stamp in (('158',1700000000000),('158',1700000001000),('182',1700000000000)):
                    data={'type':'DJIFLY_takeoff_success','eventvalue':{'device_type':model,'localtime':stamp,'flight_uid':'novalue'}}
                    db.execute('INSERT INTO com_uav_analytics VALUES (?,?)',(stamp,msgpack.packb(data,use_bin_type=True)))
                db.commit()
            case=root/'case';run_dji_fly(extraction,keys,case)
            evidence=case/'evidence/dji_fly.sqlite3'
            target=register_media_target(evidence,case_dir=case,original_root=extraction,media_path=path,platform='ios',artifact_kind='analytics')
            run=begin_parse_run(evidence,target);output=case/'selected.jsonl'
            count=publish_analytics(case/'common.db',output,target,run,evidence,
                                    model_filter='DJI NEO 2',utc_window=(1700000000,1700000001))
            finish_parse_run(evidence,run,count=count)
            rows=[json.loads(line) for line in output.read_text().splitlines()]
            self.assertEqual(count,1);self.assertEqual(rows[0]['rowid'],1)
            self.assertIsNone(rows[0]['flight_uid'])
            with closing(sqlite3.connect(case/'common.db')) as db:
                selected=db.execute('SELECT source_manifest_json FROM common_run WHERE source_parse_run_id=?',(run.bytes,)).fetchone()[0]
                self.assertEqual(json.loads(selected)['selection']['utc_window_half_open'],[1700000000,1700000001])
                self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])

    def test_changed_wal_is_rejected_before_reading_app_evidence(self):
        from plugins.dji.app.dji_fly.evidence.registrar import register_media_target
        from plugins.dji.app.dji_fly.output.media import publish_media_jsonl
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);extraction,keys=_fixture(root);case=root/'case'
            media=next(extraction.rglob('DJIPlaybackDatabase.sqlite'))
            with closing(sqlite3.connect(media)) as writer:
                writer.execute('PRAGMA journal_mode=WAL');writer.execute('PRAGMA wal_autocheckpoint=0')
                writer.execute("INSERT INTO DJIPlayback_MediaMap VALUES ('new-1',1,'a.jpg','ph://a',1)");writer.commit()
                # Register the baseline after enabling WAL. Changing journal
                # mode itself changes the main-file hash and is a separate
                # earlier rejection from the WAL mutation under test.
                run_dji_fly(extraction,keys,case)
                target=register_media_target(case/'evidence/dji_fly.sqlite3',case_dir=case,original_root=extraction,media_path=media)
                main=media.read_bytes()
                writer.execute("INSERT INTO DJIPlayback_MediaMap VALUES ('new-2',2,'b.jpg','ph://b',1)");writer.commit()
                self.assertEqual(media.read_bytes(),main)
                with self.assertRaisesRegex(ValueError,'snapshot changed'):
                    publish_media_jsonl(root/'rejected.jsonl',target,uuid4(),evidence_db=case/'evidence/dji_fly.sqlite3')
                self.assertFalse((root/'rejected.jsonl').exists())

    def test_clock_requires_unambiguous_model_validated_cycles(self):
        from plugins.dji.app.dji_fly.flightrecord.prepared_v2 import PreparedRecord
        from plugins.dji.app.dji_fly.flightrecord.binary_v14 import parse_record
        from plugins.dji.app.dji_fly.flightrecord.clock import osd_clock_links
        records=[]
        def add(typ,payload):
            records.append(parse_record(PreparedRecord(len(records),typ,len(records)*100,len(payload),'',0,0,'',1,None,bytes(payload))))
        def custom(ms):
            payload=bytearray(18);struct.pack_into('<q',payload,10,ms);add(5,payload)
        base=1792450000000;custom(base)
        for tick in range(1,11):
            payload=bytearray(70);struct.pack_into('<H',payload,42,tick);add(1,payload);custom(base+tick*100)
        self.assertEqual(len(osd_clock_links(tuple(records),'DJI Mavic Air 2')),10)
        self.assertEqual(osd_clock_links(tuple(records),'DJI NEO 2'),{})
        custom(base+1000)  # duplicate closing CUSTOM makes the last cycle ambiguous
        self.assertEqual(osd_clock_links(tuple(records),'DJI Mavic Air 2'),{})

    def test_rc62_keeps_payload_without_assuming_rc4_axis_layout(self):
        from plugins.dji.app.dji_fly.flightrecord.prepared_v2 import PreparedRecord
        from plugins.dji.app.dji_fly.flightrecord.binary_v14 import parse_record
        from plugins.dji.app.dji_fly.flightrecord.stages_v14 import map_record
        raw=bytes(range(19))
        parsed=parse_record(PreparedRecord(0,62,100,19,'',0,0,'',1,'RC',raw))
        self.assertEqual(parsed.parse_status,'unsupported_layout')
        self.assertEqual(parsed.record.payload,raw)
        self.assertEqual(map_record(parsed,model='DJI NEO 2'),())

    def test_sustained_warning_is_one_activation_and_can_reactivate(self):
        previous=None;events=[]
        for value in (False,True,True,False,True):
            grouped={'warning_event':[{'source_field':'osd.is_compass_error',
                'normalized_value':value,'normalization_status':'preserved'}]}
            emitted,previous=_warning_transitions(grouped,previous)
            if emitted:events.extend(json.loads(emitted))
        self.assertEqual(len(events),2)
        self.assertEqual({event['event_boundary'] for event in events},{'became_active'})

    def test_warning_flags_preserve_unknown_codes_without_fabricated_warnings(self):
        def item(source,value,status='preserved'):
            return {'source_field':source,'normalized_value':value,'normalization_status':status}
        for values in ((False,False,0),(False,False,3),(None,None,None)):
            grouped={'warning_event':[item(s,v) for s,v in zip(
                ('osd.is_compass_error','osd.is_motor_blocked','osd.voltage_warning'),values)]}
            self.assertIsNone(_active_warnings(grouped))
        self.assertEqual(len(json.loads(_active_warnings({'warning_event':[
            item('osd.is_compass_error',True),item('osd.voltage_warning',2),
            item('osd.is_motor_blocked',False)]}))),2)

    def test_android_acquisition_folder_discovers_nested_tar(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);extraction,keys=_fixture(root)
            source=next(extraction.rglob('FlightRecord_*.txt'))
            acquisition=root/'android';(acquisition/'external').mkdir(parents=True)
            with tarfile.open(acquisition/'external'/'external.tar','w') as tar:
                tar.add(source,arcname='storage/emulated/0/Android/data/dji.go.v5/files/FlightRecord/'+source.name)
            result=run_dji_fly(acquisition,keys,root/'case',platform='android')
            self.assertEqual(len(result),1)
            self.assertEqual(result[0].record_count,4)
            self.assertTrue((root/'case/android_extracted/archive_sources.json').is_file())

    def test_one_bad_key_does_not_hide_other_files_or_failed_original(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);extraction,keys=_fixture(root)
            source=next(extraction.rglob('FlightRecord_*.txt'))
            second=source.with_name('FlightRecord_second.txt');second.write_bytes(source.read_bytes())
            text=keys.read_text();bad=text.replace('FlightRecord_test.txt','FlightRecord_second.txt').replace(
                'Key (hex): '+bytes(range(32)).hex(),'Key (hex): '+bytes(32).hex())
            keys.write_text(text+'\n'+bad)
            results=run_dji_fly(extraction,keys,root/'case')
            self.assertEqual(sum(r.kind=='flightrecord' for r in results),1)
            report=json.loads((root/'case/batch_report.json').read_text())
            self.assertEqual(len(report['failures']),1)
            self.assertEqual(report['failures'][0]['reason'],'KEY_IV_OR_CIPHERTEXT_VALIDATION_FAILED')
            with closing(sqlite3.connect(root/'case/evidence/dji_fly.sqlite3')) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM dji_fly_conversion_attempt WHERE status='FAILED'").fetchone()[0],1)
                self.assertEqual(db.execute("SELECT count(*) FROM file_entry WHERE logical_path LIKE '%FlightRecord_second.txt'").fetchone()[0],1)

    def test_analytics_sentinels_and_reported_actions_never_create_flight_links(self):
        try: import msgpack
        except ImportError: self.skipTest('msgpack dependency is not installed')
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);extraction,keys=_fixture(root)
            folder=next(extraction.rglob('Documents'))/'uavanalytics';folder.mkdir()
            path=folder/'analytics.db'
            with closing(sqlite3.connect(path)) as db:
                db.execute('CREATE TABLE com_uav_analytics (Timestamp INTEGER,Message BLOB)')
                for kind,model in (('DJIFLY_takeoff_btn','158'),('DJIFLY_takeoff_success','67')):
                    blob=msgpack.packb({'type':kind,'sessionid':'one-app-session','reportid':kind,
                        'eventvalue':{'device_type':model,'localtime':1792450000000,
                                      'flight_uid':'novalue','landing_btn_result':'2'}},use_bin_type=True)
                    db.execute('INSERT INTO com_uav_analytics VALUES (?,?)',(1792450000000,blob))
                db.execute('INSERT INTO com_uav_analytics VALUES (?,?)',(1792450000000,b'\xc1'))
                db.commit()
            before=path.read_bytes()
            results=run_dji_fly(extraction,keys,root/'case')
            self.assertEqual(path.read_bytes(),before)
            self.assertEqual(sum(r.record_count for r in results if r.kind=='analytics'),3)
            with closing(sqlite3.connect(root/'case/common.db')) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM dji_fly_analytics_observation WHERE flight_uid IS NOT NULL').fetchone()[0],0)
                self.assertEqual(db.execute('SELECT count(*) FROM dji_fly_analytics_observation WHERE decode_error IS NOT NULL').fetchone()[0],1)
                self.assertEqual(db.execute("SELECT event_role,link_key,session_key,request_result FROM control WHERE observation_role='app_analytics' ORDER BY control_id").fetchall(),
                                 [('request',None,None,None),('action',None,None,None)])
                self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])
                self.assertEqual(db.execute('SELECT count(*) FROM dji_fly_flight_candidate').fetchone()[0],0)
                self.assertEqual(db.execute('''SELECT count(DISTINCT s.common_run_id) FROM source_record s
                    JOIN dji_fly_analytics_observation a USING(source_record_id)''').fetchone()[0],1)
                self.assertEqual(db.execute('SELECT count(DISTINCT model) FROM dji_fly_analytics_observation').fetchone()[0],2)
