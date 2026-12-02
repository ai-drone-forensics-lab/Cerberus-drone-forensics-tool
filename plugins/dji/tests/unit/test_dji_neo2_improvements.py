"""Regression checks for canonical states, clock handoff and source scope."""
import binascii
import hashlib
import io
import json
import random
import tempfile
import unittest
from unittest.mock import patch
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from plugins.dji.models import EvidenceFileRef
from plugins.dji.neo2.aircraft.records import AircraftRecord,AircraftField
from plugins.dji.neo2.aircraft.contracts import from_aircraft_record
from plugins.dji.neo2.aircraft.mapping.mapper import map_aircraft_record
from plugins.dji.neo2.aircraft.normalization.normalizer import normalize_aircraft_record
from plugins.dji.neo2.aircraft.normalization.origin import TakeoffOriginCollector
from plugins.dji.neo2.aircraft.contract_v4 import mapping_document,normalization_document,identity
from plugins.dji.neo2.aircraft.parsing.dat import crc16,_next_sync
from plugins.dji.neo2.aircraft.evidence_selection import select_neo2_sessions
from plugins.dji.evidence.registrar import InventoryFile
from plugins.dji.stages import NormalizedField


def record(kind,file='a',seq=0,ticket=3840000,values=()):
    raw=AircraftRecord(str(uuid4()),'dat.'+kind,'session','evidence',file,'a'*64,file,seq*100,100,seq,'ok',
                       fields=tuple(AircraftField(k,'int',v,0,1) for k,v in values),ticket=ticket)
    return from_aircraft_record(raw)


class Neo2ImprovementTests(unittest.TestCase):
    def test_osd_and_receiver_positions_are_separate_streams(self):
        for kind,expected in [('osd_general_data','telemetry'),('gnss_general_data_0','gnss_receiver'),('osd_home_data','home_point')]:
            p=record(kind);m=map_aircraft_record(p);n=normalize_aircraft_record(m)
            utc=NormalizedField('sample_time_utc_s',1795148000.,'second','valid','fixture','test.utc',('record_ref.ticket',),time_basis='UTC')
            n=replace(n,fields=tuple(f for f in n.fields if f.field!='sample_time_utc_s')+(utc,))
            result=normalization_document(mapping_document(m,'run',0),n,input_id=str(uuid4()),file_id=str(uuid4()),normalization_run_id='norm',config_hash='c')
            primary=next(row for row in result['records'] if row['table']=='time_position')
            self.assertEqual(primary['observation_role'],expected)

    def test_schema_readiness_is_not_repeated_for_ordinary_frames(self):
        from plugins.dji.neo2.aircraft.parsing import dat
        from plugins.dji.tests.unit.test_dji_neo_aircraft import _frame
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'test.DAT'
            header=b'DJI_LOG_V3 BUILD TEST'.ljust(256,b'\x00')
            path.write_bytes(header+_frame(999,b'unknown')*1000)
            ref=EvidenceFileRef('input','file',path)
            with patch.object(dat._SelfDescription,'ready',return_value=False) as ready:
                dat.learn_session_schemas((ref,))
            self.assertEqual(ready.call_count,1)

    def test_crc_keeps_reflected_dji_seed_and_resync_boundaries(self):
        rng=random.Random(3840000)
        for n in (0,1,2,11,76,128,412,1024,65523):
            data=rng.randbytes(n);value=0x3692
            for byte in data:
                value ^= byte
                for _ in range(8):value=(value>>1) ^ (0x8408 if value&1 else 0)
            self.assertEqual(crc16(data),value)
        stream=io.BytesIO(b'\x55abc\x00\x55end')
        self.assertEqual(_next_sync(stream,0,9),0)
        self.assertEqual(_next_sync(stream,1,9),5)
        self.assertIsNone(_next_sync(stream,6,9))

    def test_20559_never_becomes_canonical_ground_or_flight_state(self):
        p=record('tz_dronectrl_info_record_data',values=(('tz_dronectrl_info_record_data.on_ground',1),))
        mapped=map_aircraft_record(p);n=normalize_aircraft_record(mapped)
        d=mapping_document(mapped,'run',0)
        result=normalization_document(d,n,input_id=str(uuid4()),file_id=str(uuid4()),normalization_run_id='norm',config_hash='c')
        self.assertTrue(mapped.observations)
        self.assertFalse(any('on_ground' in x['values'] or 'flight_state' in x['values'] for x in result['records']))
        self.assertIn('DIAGNOSTIC_STATE_ONLY',[x['code'] for x in result['issues']])

    def test_utc_and_relative_clock_are_separate_rows(self):
        p=record('fmu_fly_extend',values=(('fmu_fly_extend.in_air_time',4.0),))
        m=map_aircraft_record(p);n=normalize_aircraft_record(m)
        utc=NormalizedField('sample_time_utc_s',1795148000.0,'second','valid','test UTC','test.utc',('record_ref.ticket',),time_basis='UTC')
        n=replace(n,fields=tuple(f for f in n.fields if f.field!='sample_time_utc_s')+(utc,))
        data=mapping_document(m,'run',0)
        r=normalization_document(data,n,input_id=str(uuid4()),file_id=str(uuid4()),normalization_run_id='norm',config_hash='c')
        rows=[x for x in r['records'] if x['table']=='time_position']
        self.assertEqual(len(rows),3)
        self.assertEqual(len({x['occurrence'] for x in rows}),3)
        for row in rows:
            values=row['values']; counters=[k for k in ('boot_elapsed_s','flight_elapsed_s','log_elapsed_s') if values.get(k) is not None]
            self.assertLessEqual(len(counters),1)
            self.assertFalse(values.get('sample_time_utc_s') is not None and counters)
            self.assertIsNotNone(row['links']['time_basis_ref'])

    def test_global_media_selected_once_and_never_assigned_by_date(self):
        def f(path):return InventoryFile(uuid4(),path,path,1,'a'*64,'COMPUTED','READY')
        selected=select_neo2_sessions(tuple(map(f,('blackbox/flight0116/flyctrl/FLY-0116-01.DAT',
            'blackbox/flight0117/flyctrl/FLY-0117-01.DAT','internal/MISC/NEO2_edcf.db',
            'internal/DCIM/DJI_001/video.SRT','internal/DCIM/DJI_001/video.MP4'))))
        self.assertEqual(len(selected),2)
        roles=[m.role for t in selected for m in t.members]
        self.assertEqual(roles.count('srt'),1);self.assertEqual(roles.count('media'),1);self.assertEqual(roles.count('edcf_db'),1)

    def test_aligned_counter_uses_only_verified_anchor_file_clock(self):
        from plugins.dji.neo2.aircraft.normalization.normalizer import Neo2NormalizedRecord
        p=record('osd_general_data');m=map_aircraft_record(p)
        fields=(NormalizedField('source_elapsed_s',10,'second','valid','log','log',('source.raw_time',),time_basis='relative'),
                NormalizedField('aligned_boot_elapsed_s',12,'second','estimated','alignment','aligned',('source.raw_time',),time_basis='relative'),
                NormalizedField('sample_time_utc_s',1795148000,'second','estimated','UTC','utc',('source.raw_time',),time_basis='UTC'))
        n=Neo2NormalizedRecord(m,fields,'ok',clock_anchor_record_id='anchor',clock_uncertainty_s=.2)
        data=mapping_document(m,'run',0);input_id=str(uuid4());anchor_file=str(uuid4())
        anchor={'source_file_ref':anchor_file,'source_sha256':'b'*64,'session_id':'session'}
        doc=normalization_document(data,n,input_id=input_id,file_id=str(uuid4()),normalization_run_id='norm',config_hash='c',anchor_refs={'anchor':anchor})
        rows=[x for x in doc['records'] if x['observation_role']=='aligned_dat_clock']
        self.assertEqual(len(rows),1);self.assertEqual(rows[0]['values'],{'boot_elapsed_s':12})
        basis=next(x for x in doc['bases'] if x['basis_ref']==rows[0]['links']['time_basis_ref'])
        self.assertEqual(basis['uncertainty']['clock']['id'],'dji.neo2.dat.ticket.'+identity(input_id,anchor_file,'session','b'*64))
        rejected=normalization_document(data,n,input_id=input_id,file_id=str(uuid4()),normalization_run_id='norm',config_hash='c')
        self.assertFalse(any(x['observation_role']=='aligned_dat_clock' for x in rejected['records']))

    def test_app_receipt_time_is_not_firmware_occurrence_time(self):
        from plugins.dji.app.dji_fly.output.analytics import temporal_evidence
        old=temporal_evidence({'eventvalue':{'fw_time_str':'20261117120424','fw_boot_index':114,'fw_boot_time':123}},1795148514)
        self.assertTrue(old['large_date_disagreement'])
        self.assertIsNone(old['occurrence_utc_s']);self.assertEqual(old['firmware_boot_time_raw'],123)
        self.assertFalse(temporal_evidence({'eventvalue':{'fw_time_str':'20261120132438'}},1795148514)['large_date_disagreement'])

    def test_time_only_vp_is_aggregated_without_losing_source_bytes(self):
        from plugins.dji.neo2.aircraft.parsing.other import iter_vp_records
        from plugins.dji.parser_summary import ParserSummary
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'vp.log';data=b'VP_ARM,1.5,wallclock,uninterpreted body\n';path.write_bytes(data)
            ref=EvidenceFileRef('evidence','vp',path,hashlib.sha256(data).hexdigest(),'vp.log')
            summary=ParserSummary('neo2','run',(ref,),{'vp.log':'vp'},frame_kinds=('dat.frame','vp.line'))
            parsed=(from_aircraft_record(x) for x in iter_vp_records(ref,'session'))
            self.assertEqual(list(summary.records(parsed)),[])
            self.assertEqual(summary.excluded_count,1)
            self.assertEqual(sum(x['total_bytes'] for x in summary.files['vp.log']['unsupported_types'].values()),len(data))

    def test_height_origin_does_not_cross_file_or_counter_reset(self):
        c=TakeoffOriginCollector()
        c.observe(record('fmu_fly_core',seq=0,ticket=1000000,values=(('fmu_fly_core.flight_state',1),)))
        for i,t in enumerate((3500000,3600000,3700000),1):
            c.observe(record('osd_general_data',seq=i,ticket=t,values=(('osd_general_data.relative_height',0),)))
        c.observe(record('fmu_fly_core',seq=4,ticket=3840000,values=(('fmu_fly_core.flight_state',2),)))
        inside=record('osd_general_data',seq=5,ticket=4000000)
        c.observe(inside)
        cross=record('osd_general_data',file='b',seq=0,ticket=4100000)
        c.observe(cross)
        reset=record('osd_general_data',seq=6,ticket=100)
        c.observe(reset)
        origins=c.finish()
        self.assertIsNotNone(origins.for_record(inside))
        self.assertIsNone(origins.for_record(cross))
        self.assertIsNone(origins.for_record(reset))
