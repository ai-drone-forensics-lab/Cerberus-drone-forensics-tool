"""Requests and execution observations retain separate source meanings."""
import tempfile
import sqlite3
import uuid
import json
import unittest
from pathlib import Path
from unittest.mock import patch
from contextlib import closing

from plugins.dji.tests.unit.test_dji_mavic_aircraft import _frame, _ref
from plugins.dji.mavic_air2.aircraft.parsing.dat import iter_dat_records, _SELECTED
from plugins.dji.mavic_air2.aircraft.mapping.mapper import map_record
from plugins.dji.mavic_air2.aircraft.normalization.normalizer import normalize_document
from plugins.dji.mavic_air2.aircraft import MavicAircraftTarget, MavicCompanion
from plugins.dji.mavic_air2.aircraft.common_db import EvidenceBinding
from plugins.dji.plugin import DjiPlugin


class ExecutionLogsTests(unittest.TestCase):
    def test_internal_success_failure_and_sot_result_reach_common(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dat = _ref(root, 'FLY056.DAT', b'DJI_LOG_V3 BUILD '+bytes(256-len(b'DJI_LOG_V3 BUILD '))+_frame(9999,b'x'))
            target = _ref(root, 'target_manager.log',
                b'25.981 [INFO] [ML] Failed to switch to WAIT_SOT_RESULT (INVALID_CFG) (WAIT_SOT_STATUS -> WAIT_SEND_MOT)\n'
                b'27.801 [INFO] [ML] Failed to switch to WAIT_SOT_RESULT (CLASS_ERR) (WAIT_SOT_STATUS -> WAIT_SEND_MOT)\n'
                b'107.018 [INFO] [ML] Success to switch to SOT (WAIT_SOT_RESULT -> SOT)\n')
            tracking = _ref(root, 'navi_tracking_info.txt',
                b'[25993790][WARNING] SOT(box) init failed, result().sot_result: -1001\n')
            refs = (dat, target, tracking)
            binding = EvidenceBinding(str(uuid.uuid4()),str(uuid.uuid4()),
                                      {r.file_id:str(uuid.uuid4()) for r in refs})
            DjiPlugin().run_aircraft_pipeline(
                MavicAircraftTarget('session',(dat,),
                    (MavicCompanion('target_manager',target), MavicCompanion('navi_tracking',tracking))),
                model='mavic_air2',jsonl_path=root/'final.jsonl',common_db_path=root/'common.db',
                run_id='responses',case_id=str(uuid.uuid4()),evidence={'mavic-evidence':binding})
            with closing(sqlite3.connect(root/'common.db')) as db:
                rows = db.execute('SELECT request_result, request_parameters_json, command_state, event_role, link_key FROM control').fetchall()
                self.assertEqual(len(rows),4)
                self.assertEqual(sorted(r[0] for r in rows),['-1001','Failed','Failed','Success'])
                self.assertTrue(all(r[3]=='response' and r[4] is None for r in rows))
                failed = [r for r in rows if r[0]=='Failed']
                self.assertEqual({json.loads(r[1])['transition_reason'] for r in failed}, {'INVALID_CFG','CLASS_ERR'})
                self.assertTrue(all(r[2]=='WAIT_SEND_MOT' for r in failed))
                self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')
                self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])
                times=db.execute('SELECT log_elapsed_s,sample_time_utc_s,time_basis_id FROM time_position WHERE log_elapsed_s IS NOT NULL').fetchall()
                self.assertEqual(sorted(r[0] for r in times),[25.981,25.99379,27.801,107.018])
                self.assertTrue(all(r[1] is None for r in times))
                self.assertEqual(len({r[2] for r in times}),2)
            docs = [json.loads(line) for line in (root/'final.jsonl').read_text().splitlines()]
            for doc in docs:
                for record in doc['normalization']['records']:
                    if 'request_result' in record['values']:
                        context=record['quality']['request_result']['context']
                        self.assertEqual(context['physical_success'],'unverified')
                        self.assertEqual(context['request_link'],'unverified')
                        self.assertTrue(record['quality']['request_result']['source_refs'])

    def test_requests_states_ack_and_clock_remain_distinct(self):
        messages = [
            b'[L-MIS][NAVI MISSION] req sub_mode: Tracking on',
            b'[L-MIS][NAVI MISSION] req sub_mode: Tracking off',
            b'[L-API]get_basic_cmd: cmd 6 index 3',
            b'[L-N_MIS]Init plan 0 from requester 5 for reason 18. Pre plan 5',
            b'[L-TAKEOFF]enter auto takeoff plan',
            b'[L-FMU/MOTOR]Start. reason:ACT.Takeoff',
            b'[L-N_MIS]Switch new mis 14 req 4 from mis 3 req 2',
            b'[L-SDK][USER]send ack 0x00',
        ]
        class Schema:
            def selected(self, typ, size):
                return _SELECTED[12] if typ == 12 and size == 70 else None
        with tempfile.TemporaryDirectory() as directory:
            header = b'DJI_LOG_V3 BUILD ' + bytes(256-len(b'DJI_LOG_V3 BUILD '))
            frames = _frame(12, bytes(70), (30000 << 8) | 0x30)
            frames += b''.join(_frame(32768, message, ((30001+i) << 8) | 0x30)
                               for i, message in enumerate(messages))
            frames += _frame(12, bytes(70), (31000 << 8) | 0x30)
            ref = _ref(Path(directory), 'FLY056.DAT', header + frames)
            with patch('plugins.dji.mavic_air2.aircraft.parsing.dat.learn_schema', return_value=Schema()):
                parsed = list(iter_dat_records(ref, 'session'))
            controls = []
            for i, record in enumerate(parsed):
                doc = map_record(record).to_document('parse', i)
                result = normalize_document(doc, input_id='input', file_id='file',
                                            run_id='normal', config_hash='config')
                if record.record_ref['record_kind'] == 'dat.text':
                    self.assertTrue(record.record_ref['structure']['clock_bracket'])
                    self.assertFalse(any(r['values'].get('tracking_state') for r in result['records']))
                    controls.extend(r for r in result['records'] if r['table'] == 'control')
            self.assertEqual(len(controls), len(messages))
            self.assertEqual([c['values']['request_command'] for c in controls[:2]],
                             ['Tracking on', 'Tracking off'])
            for control in controls[2:]:
                self.assertNotIn('request_command', control['values'])
                self.assertNotIn('link_key', control['values'])
            self.assertTrue(all(c['observation_role'] == 'command_state' for c in controls[2:-1]))
            self.assertEqual(controls[-1]['observation_role'], 'response')
            self.assertEqual(controls[-1]['values']['request_result'], '0x00')
            self.assertEqual(controls[-1]['quality']['command_state']['context']['source_role'],
                             'unlinked_sdk_ack')
            binding = EvidenceBinding(str(uuid.uuid4()), str(uuid.uuid4()),
                                      {ref.file_id: str(uuid.uuid4())})
            with patch('plugins.dji.mavic_air2.aircraft.parsing.dat.learn_schema', return_value=Schema()):
                DjiPlugin().run_aircraft_pipeline(
                    MavicAircraftTarget('session', (ref,)), model='mavic_air2',
                    jsonl_path=Path(directory)/'final.jsonl',
                    common_db_path=Path(directory)/'common.db', run_id='execution',
                    case_id=str(uuid.uuid4()), evidence={'mavic-evidence': binding})
            with closing(sqlite3.connect(Path(directory)/'common.db')) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM control').fetchone()[0], 8)
                self.assertEqual(db.execute("SELECT count(*) FROM control WHERE event_role='request'").fetchone()[0], 2)
                self.assertEqual(db.execute('SELECT count(*) FROM control WHERE request_result IS NOT NULL').fetchone()[0], 1)
                self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
                self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])


if __name__ == '__main__':
    unittest.main()
