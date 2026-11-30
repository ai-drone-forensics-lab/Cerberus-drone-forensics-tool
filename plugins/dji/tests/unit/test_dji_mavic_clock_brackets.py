"""Cross-type DAT timing needs bounded same-segment OSD evidence."""
import hashlib
import sqlite3
import tempfile
import unittest
import uuid
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from plugins.dji.models import EvidenceFileRef
from plugins.dji.mavic_air2.aircraft import MavicAircraftTarget
from plugins.dji.mavic_air2.aircraft.parsing.dat import _SELECTED, iter_dat_records
from plugins.dji.mavic_air2.aircraft.mapping.mapper import map_record
from plugins.dji.mavic_air2.aircraft.normalization.normalizer import normalize_document
from plugins.dji.neo.aircraft.common_db import EvidenceBinding
from plugins.dji.plugin import DjiPlugin
from plugins.dji.tests.unit.test_dji_mavic_aircraft import _frame


class Schema:
    def selected(self, typ, size):
        spec = _SELECTED.get(typ)
        return spec if spec and spec[1] == size else None


def fixture(frames):
    return (b'DJI_LOG_V3 BUILD ' + bytes(256-len(b'DJI_LOG_V3 BUILD ')) + b''.join(
        _frame(kind, bytes(payload) if isinstance(payload, bytearray) else bytes(_SELECTED[kind][1]),
               ticket=(counter << 8) | 0x30) for kind, counter, payload in frames))


class MavicClockBracketTests(unittest.TestCase):
    def test_unframed_bytes_are_retained_and_do_not_supply_time_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'FLY057.DAT'
            data = (fixture([(12,30000,None),(20559,35000,None)]) + b'DAMAGE'
                    + _frame(12,bytes(70),ticket=(45000 << 8)|0x30))
            path.write_bytes(data)
            ref = EvidenceFileRef('evidence',path.name,path,hashlib.sha256(data).hexdigest(),path.name)
            with patch('plugins.dji.mavic_air2.aircraft.parsing.dat.learn_schema',return_value=Schema()):
                parsed = list(iter_dat_records(ref,'flight057'))
            self.assertTrue(any(r.record_ref['record_kind']=='dat.invalid_span' for r in parsed))
            state = next(r for r in parsed if r.record_ref['record_kind']=='dat.tz_dronectrl_info_record_data')
            bracket = state.record_ref['structure']['clock_bracket']
            self.assertEqual(bracket['unframed_span_count'],1)
            self.assertEqual((bracket['before_counter'],bracket['after_counter']),(30000,45000))

    def test_only_counter_with_two_nearby_osd_in_one_segment_is_timed(self):
        cases = {
            'valid': ([(12, 30000, None), (20559, 35000, None), (12, 45000, None)], True),
            'outside': ([(12, 30000, None), (20559, 50000, None), (12, 45000, None)], False),
            'reset': ([(12, 30000, None), (20559, 35000, None), (12, 100, None)], False),
            'gap': ([(12, 30000, None), (20559, 35000, None), (12, 60000, None)], False),
            'prefix': ([(20559, 20000, None), (12, 30000, None)], False),
            'suffix': ([(12, 30000, None), (20559, 35000, None)], False),
        }
        with tempfile.TemporaryDirectory() as directory:
            for name, (frames, timed) in cases.items():
                with self.subTest(name=name):
                    path = Path(directory) / (name+'.DAT')
                    data = fixture(frames)
                    path.write_bytes(data)
                    ref = EvidenceFileRef('evidence', name, path, hashlib.sha256(data).hexdigest(), path.name)
                    with patch('plugins.dji.mavic_air2.aircraft.parsing.dat.learn_schema', return_value=Schema()):
                        parsed = list(iter_dat_records(ref, 'flight057'))
                    self.assertEqual([r.record_ref['structure']['record_type'] for r in parsed], [r[0] for r in frames])
                    state = next(r for r in parsed if r.record_ref['record_kind'] == 'dat.tz_dronectrl_info_record_data')
                    final = normalize_document(map_record(state).to_document('run',0), input_id='input',
                                               file_id='file', run_id='norm', config_hash='config')
                    positions = [r for r in final['records'] if r['table'] == 'time_position']
                    self.assertEqual(bool(positions), timed)
                    if timed:
                        self.assertAlmostEqual(positions[0]['values']['log_elapsed_s'], 1/3)
                        basis = next(b for b in final['bases'] if b['kind'] == 'time')
                        self.assertEqual(basis['definition']['bracket']['before_counter'], 30000)
                        self.assertIsNone(positions[0]['values'].get('sample_time_utc_s'))
                    else:
                        self.assertIn('DAT_CLOCK_UNBRACKETED', {i['code'] for i in final['issues']})

    def test_shared_clock_reaches_common_for_state_and_control(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = bytearray(94); state[28] = 1
            airborne = bytearray(94)
            data = fixture([(12,30000,None),(20559,32000,state),(1000,34000,None),
                            (1700,36000,None),(12,45000,None),(20559,47000,airborne),(12,60000,None)])
            path = root/'FLY057.DAT'; path.write_bytes(data)
            ref = EvidenceFileRef('evidence', path.name, path, hashlib.sha256(data).hexdigest(), path.name)
            binding = EvidenceBinding(str(uuid.uuid4()),str(uuid.uuid4()),{ref.file_id:str(uuid.uuid4())})
            with patch('plugins.dji.mavic_air2.aircraft.parsing.dat.learn_schema', return_value=Schema()):
                DjiPlugin().run_aircraft_pipeline(MavicAircraftTarget('flight057',(ref,)),model='mavic_air2',
                    jsonl_path=root/'final.jsonl',common_db_path=root/'common.db',run_id='clocks',
                    case_id=str(uuid.uuid4()),evidence={'evidence':binding})
            with closing(sqlite3.connect(root/'common.db')) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM time_position WHERE log_elapsed_s IS NOT NULL').fetchone()[0],7)
                rows = db.execute('SELECT uncertainty_json FROM value_basis WHERE basis_kind="time"').fetchall()
                import json
                self.assertEqual(len({json.loads(row[0])['clock']['id'] for row in rows}),1)

