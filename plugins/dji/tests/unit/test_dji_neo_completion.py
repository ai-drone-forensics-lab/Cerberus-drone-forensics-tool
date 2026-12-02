"""NEO identity, event semantics and shared height-origin regression tests."""
import hashlib
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from plugins.dji._shared.errors import ParseError
from plugins.dji.models import EvidenceFileRef
from plugins.dji.evidence.registrar import InventoryFile
from plugins.dji.neo.aircraft.contracts import from_aircraft_record
from plugins.dji.neo.aircraft.contract_v4 import mapping_document, normalization_document
from plugins.dji.neo.aircraft.evidence_selection import select_neo_sessions
from plugins.dji.neo.aircraft.mapping.mapper import map_aircraft_record
from plugins.dji.neo.aircraft.normalization.normalizer import normalize_aircraft_record
from plugins.dji.neo.aircraft.parsing.product import read_product
from plugins.dji.neo.aircraft.parsing.dat import iter_dat_records
from plugins.dji.neo.aircraft.parsing.logs import iter_log_records
from plugins.dji.stages import NormalizedField
from plugins.dji.tests.unit.test_dji_neo_aircraft import _osd_dat, _frame


class NeoCompletionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def ref(self, name, content):
        path = self.root / name
        path.write_bytes(content)
        return EvidenceFileRef('evidence', name, path,
                               hashlib.sha256(content).hexdigest(), name)

    def project(self, raw, **changes):
        mapped = map_aircraft_record(from_aircraft_record(raw))
        data = mapping_document(mapped, run_id='mapped', record_seq=0)
        norm = replace(normalize_aircraft_record(mapped), **changes)
        return normalization_document(data, norm, input_id='input', file_id='file',
                                      normalization_run_id='normalized', config_hash='config')

    def test_sot_roles_preserve_original_records(self):
        suffixes = ('', ' mark 1 (Start switch to SOT (index)...)',
                    ' mark 0 (Success to start ML SOT)')
        ref = self.ref('target_manager.log', ''.join(
            f'{10+i}.000 INFO [TM] CMD: [1513] SOT_INDEX index=10 mission_type=10{s}\n'
            for i, s in enumerate(suffixes)).encode())
        raw = list(iter_log_records(ref, 'flight0152', 'target_manager'))
        controls = [next(r for r in self.project(item)['records'] if r['table']=='control')
                    for item in raw]
        self.assertEqual([r['observation_role'] for r in controls],
                         ['request', 'command_state', 'response'])
        self.assertEqual(len({r.record_id for r in raw}), 3)
        self.assertIn('request_result', controls[-1]['values'])
        self.assertTrue(controls[-1]['quality']['request_result']['source_refs'])

    def test_height_reference_shared_only_with_verified_same_origin(self):
        ref = self.ref('FLY-0152-01.DAT', _osd_dat())
        raw = next(r for r in iter_dat_records(ref, 'flight0152')
                   if r.record_kind == 'dat.osd_general_data')
        height = NormalizedField(field='height_m', value=1.2, unit='meter',
            quality='valid', method='verified', basis_ref='height.rule',
            source_common_fields=('raw_altitude',), height_ref='takeoff_relative')
        first = self.project(raw, fields=(height,), height_origin_record_id='origin1')
        second = self.project(replace(raw, record_id='other-record'),
                              fields=(height,), height_origin_record_id='origin1')
        third = self.project(raw, fields=(height,), height_origin_record_id='origin2')
        self.assertEqual(first['bases'], second['bases'])
        self.assertNotEqual(first['bases'][0]['basis_ref'], third['bases'][0]['basis_ref'])
        refs = [r['quality']['height_m']['source_refs'] for doc in (first,second)
                for r in doc['records'] if r['table']=='time_position']
        self.assertNotEqual(refs[0], refs[1])

    def test_product_model_requires_both_acquired_identifiers(self):
        for i, product in enumerate(({'type':'WA521','drone_type':182}, {'type':'WA521'})):
            ref = self.ref(f'export{i}.json', json.dumps({'product_info':product}).encode())
            doc = self.project(read_product(ref, 'aircraft-global'))
            models = [r['values'].get('model') for r in doc['records'] if r['table']=='aircraft']
            self.assertEqual(models, ['DJI NEO'] if i==0 else [])
        bad = self.ref('bad.json', b'{"product_info":{"type":"WA020","drone_type":158}}')
        with self.assertRaises(ParseError):
            read_product(bad, 'aircraft-global')
        duplicate = self.ref('duplicate.json', b'{"product_info":{},"product_info":{}}')
        self.assertEqual(read_product(duplicate, 'aircraft-global').parse_status, 'error')

    def test_metadata_selection_never_crosses_acquisition_root(self):
        def item(path, digest='a'*64):
            return InventoryFile(uuid4(),path,path,100,digest,'COMPUTED','READY')
        dat = item('one/blackbox/flight0152/flyctrl/FLY-0152-01.DAT')
        metadata = item('one/blackbox/info/export_list.json')
        unrelated = item('two/blackbox/info/export_list.json')
        target, = select_neo_sessions((dat,metadata,unrelated))
        self.assertEqual([m.file for m in target.members if m.role=='export_list_json'],[metadata])
        conflict = item('one/blackbox/system/info/export_list.json','b'*64)
        with self.assertRaises(ValueError):
            select_neo_sessions((dat,metadata,conflict))

    def test_product_metadata_reaches_common_through_pipeline_binding(self):
        import sqlite3
        from contextlib import closing
        from plugins.dji.plugin import DjiNeoPlugin
        from plugins.dji.neo.aircraft.records import AircraftSessionTarget
        from plugins.dji.neo.aircraft.common_db import EvidenceBinding
        dat = self.ref('FLY-0152-01.DAT', _osd_dat()[:256]+_frame(999,b'a'))
        product = self.ref('export_list.json', b'{"product_info":{"sn":"1581ABCDEFGHIJKLMNOP","type":"WA521","drone_type":182}}')
        binding = EvidenceBinding(str(uuid4()),str(uuid4()),
                                  {r.file_id:str(uuid4()) for r in (dat,product)})
        common = self.root/'common.db'
        DjiNeoPlugin().run_aircraft_pipeline(
            AircraftSessionTarget('flight0152',(dat,),export_list_json=product),
            jsonl_path=self.root/'final.jsonl',common_db_path=common,
            run_id='metadata-pipeline',case_id=str(uuid4()),evidence={'evidence':binding})
        with closing(sqlite3.connect(common)) as db:
            self.assertEqual(db.execute('select model,serial_number from aircraft').fetchone(),
                             ('DJI NEO','1581ABCDEFGHIJKLMNOP'))
            self.assertFalse(db.execute('pragma foreign_key_check').fetchall())

    def test_api_receipt_is_not_mobile_request_or_execution_success(self):
        payload = b'[L-API]get basic_cmd:cmd 12 index 3'
        ref = self.ref('API.DAT', _osd_dat()[:256]+_frame(32768,payload))
        raw = next(r for r in iter_dat_records(ref,'flight0152')
                   if r.record_kind=='dat.l_api_command')
        self.assertEqual(raw.fields[0].value,12)
        self.assertEqual(payload[raw.fields[0].byte_offset:
                                 raw.fields[0].byte_offset+raw.fields[0].byte_length],b'12')
        control = next(r for r in self.project(raw)['records'] if r['table']=='control')
        self.assertEqual(control['observation_role'],'command_state')
        self.assertNotIn('request_result',control['values'])
        self.assertNotIn('request_command',control['values'])
