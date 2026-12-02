"""RC display offsets and bounded NEO clock evidence through COMMON DB."""
import json
import sqlite3
import struct
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from plugins.dji.app.dji_fly.flightrecord.binary_v14 import parse_record
from plugins.dji.app.dji_fly.flightrecord.prepared_v2 import PreparedRecord, PreparedFile
from plugins.dji.app.dji_fly.flightrecord.stages_v14 import map_record
from plugins.dji.app.dji_fly.flightrecord.clock import assess_osd_clock, control_cycle_links
from plugins.dji.app.dji_fly.evidence.registrar import AppTarget
from plugins.dji.app.dji_fly.output.jsonl import publish_jsonl
from plugins.dji.app.dji_fly.output.common_db import load_common_db


def rc_payload():
    data=bytearray(19);data[:7]=b'\0\0\0\0\1\0\x70'
    struct.pack_into('<HHHH',data,7,364,1024,1684,919)
    data[18]=0xf8  # Tail differs between acquired platforms; never a stick.
    return bytes(data)


def cycles(model='DJI NEO 2', mode='stable'):
    rows=[];size={'DJI NEO 2':85,'DJI NEO':84}[model]
    def add(typ,payload):
        rec=PreparedRecord(len(rows),typ,len(rows)*100,len(payload),'a'*64,0,0,'b'*64,1,None,bytes(payload))
        rows.append(parse_record(rec,model=model))
    def custom(tick):
        p=bytearray(18);delta=1000 if mode=='unstable' and tick>=7 else 0
        struct.pack_into('<q',p,10,1792450000000+tick*100+delta);add(5,p)
    add(62,rc_payload());custom(0)
    for tick in range(1,14):
        p=bytearray(size);struct.pack_into('<H',p,42,0 if mode=='reset' and tick==7 else tick)
        add(1,p)
        if mode=='ambiguous':add(1,p)
        add(62,rc_payload());custom(tick)
    add(62,rc_payload())
    return tuple(rows)


class RcClockTests(unittest.TestCase):
    def test_rc62_exact_layout_and_model_guard(self):
        for model in ('DJI NEO','DJI NEO 2'):
            parsed=cycles(model)[0]
            self.assertEqual(parsed.structure,'rc_display')
            self.assertEqual([(f.payload_offset,f.value) for f in parsed.fields],
                             [(7,364),(9,1024),(11,1684),(13,919)])
            self.assertEqual(len(map_record(parsed,model=model)),4)
        record=cycles()[0].record
        self.assertEqual(parse_record(record).parse_status,'unsupported_layout')
        self.assertEqual(parse_record(record,model='DJI Mavic Air 2').parse_status,'unsupported_layout')
        bad=bytearray(rc_payload());struct.pack_into('<H',bad,7,65535)
        raw=PreparedRecord(0,62,0,19,'',0,0,'',1,None,bytes(bad))
        parsed=parse_record(raw,model='DJI NEO 2')
        self.assertEqual(parsed.parse_status,'invalid_value')
        self.assertEqual(parsed.record.payload,bytes(bad))
        self.assertEqual(map_record(parsed,model='DJI NEO 2'),())

    def test_both_neo_models_require_stable_unambiguous_cycles(self):
        for model in ('DJI NEO','DJI NEO 2'):
            records=cycles(model);assessment=assess_osd_clock(records,model)
            self.assertIsNone(assessment.reason)
            self.assertEqual(len(assessment.links),13)
            timed=control_cycle_links(records,assessment.links)
            self.assertEqual(len(timed),13)
            self.assertNotIn(records[0].record.index,timed)
            self.assertNotIn(records[-1].record.index,timed)
        for mode,reason in [('reset','ELAPSED_CLOCK_RESET'),('unstable','CLOCK_OFFSET_UNSTABLE'),
                            ('ambiguous','INSUFFICIENT_UNAMBIGUOUS_CYCLES')]:
            assessment=assess_osd_clock(cycles(mode=mode),'DJI NEO 2')
            self.assertEqual(assessment.reason,reason)
            self.assertEqual(assessment.links,{})

    def test_rc_relative_times_and_custom_anchors_reach_common_without_fake_utc(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);records=cycles();source=root/'original.txt';prepared_path=root/'prepared.bin'
            source.write_bytes(b'original');prepared_path.write_bytes(b'prepared')
            prepared=PreparedFile(source,prepared_path,'a'*64,'b'*64,tuple(r.record for r in records))
            target=AppTarget(uuid4(),uuid4(),uuid4(),uuid4(),uuid4(),source,prepared_path,'a'*64,'b'*64,'DJI NEO 2','android')
            run=uuid4();jsonl=root/'rows.jsonl'
            count=publish_jsonl(jsonl,target,prepared,records,str(run))
            load_common_db(root/'common.db',jsonl,target,run,count)
            with closing(sqlite3.connect(root/'common.db')) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM control WHERE observation_role='rc_display' AND event_role='control_input'").fetchone()[0],15)
                self.assertEqual(db.execute("SELECT count(*),count(sample_time_utc_s) FROM time_position WHERE observation_role='rc_cycle_elapsed'").fetchone(),(13,0))
                self.assertEqual(db.execute("SELECT count(*) FROM time_position WHERE observation_role='osd_cycle_elapsed'").fetchone()[0],13)
                self.assertEqual(db.execute("SELECT count(sample_time_utc_s) FROM time_position WHERE observation_role='osd'").fetchone()[0],0)
                self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])
