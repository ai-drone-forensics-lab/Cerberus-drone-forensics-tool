"""Mavic reuse, transactional replacement, interruption and partial retry."""
import hashlib,json,sqlite3,struct,tempfile
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4,UUID
from contextlib import nullcontext,closing
from unittest.mock import patch
from plugins.dji.tests.unit import test_dji_neo_processing as _neo_tests
from plugins.dji.tests.unit.test_dji_evidence_runner import _evidence
from plugins.dji.tests.unit.test_dji_mavic_aircraft import _frame
from plugins.dji.plugin import DjiPlugin


class MavicProcessingTests(_neo_tests.NeoProcessingTests):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
        self.db,self.work,self.case_id,neo,self.target,ignored=_evidence(self.root)
        self.common=self.root/'common.sqlite3';self.source=self.work/'FLY056.DAT'
        with closing(sqlite3.connect(self.db)) as db:
            self.file_id=UUID(bytes=db.execute("SELECT file_entry_id FROM target_file WHERE target_id=? AND file_role='representative'",(self.target.bytes,)).fetchone()[0])
        self.set_source(b'DJI_LOG_V3 BUILD '+bytes(256-len(b'DJI_LOG_V3 BUILD '))+_frame(9999,b'a')+bytes(256)+_frame(9999,b'b'))
        self.case=SimpleNamespace(case_id=self.case_id,case_dir=self.root,evidence_dir=self.root,
            parse_owner={'case_id':str(self.case_id),'session_id':str(uuid4()),'registered':True},
            require_open=lambda:None,activate=lambda:None,execution_context=nullcontext)

    def set_source(self,data):
        self.source.write_bytes(data);self.hash=hashlib.sha256(data).hexdigest()
        with closing(sqlite3.connect(self.db)) as db,db:
            db.execute('UPDATE file_entry SET sha256=?,size_bytes=? WHERE file_entry_id=?',(self.hash,len(data),self.file_id.bytes))
            db.execute('UPDATE target_file SET content_hash_snapshot=? WHERE file_entry_id=?',(self.hash,self.file_id.bytes))

    def test_mapping_version_changes_identity(self):
        first=self.run_pipeline()
        with patch('plugins.dji.mavic_air2.aircraft.mapping.mapper.MAPPING_VERSION','test.mavic.mapping.v2'):
            second=self.run_pipeline()
        self.assertFalse(second.reused);self.assertNotEqual(first.parse_run_id,second.parse_run_id)
        self.assertEqual(len(self.snapshot()[0]),1)

    def test_changed_settings_replace_atomically_and_rollback(self):
        first=self.run_pipeline();before=self.snapshot()
        from cerberus_engine.jobs import processing
        original=processing.record
        def fail(*args,**kwargs):
            original(*args,**kwargs);raise RuntimeError('before commit')
        with patch.object(processing,'record',side_effect=fail):
            with self.assertRaisesRegex(RuntimeError,'before commit'):self.run_pipeline({'variant':2})
        self.assertEqual(before,self.snapshot())
        second=self.run_pipeline({'variant':2})
        self.assertNotEqual(first.parse_run_id,second.parse_run_id)
        after=self.snapshot();self.assertEqual(len(after[0]),1);self.assertEqual(len(after[1]),2)
        self.assertEqual(before[2],after[2])

    def test_partial_result_is_not_reused(self):
        self.set_source(b'DJI_LOG_V3 BUILD '+bytes(256-len(b'DJI_LOG_V3 BUILD '))+_frame(2096,struct.pack('<II',20261019,123456)+bytes(64)))
        first=self.run_pipeline();second=self.run_pipeline()
        self.assertFalse(second.reused);self.assertNotEqual(first.parse_run_id,second.parse_run_id)
        self.assertEqual(len(self.snapshot()[0]),1)

    def test_keyboard_interrupt_records_interrupted_attempt(self):
        with patch.object(DjiPlugin,'run_aircraft_pipeline',side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):self.run_pipeline()
        attempts=json.loads((self.root/'.processing-attempts.json').read_text())
        self.assertEqual(attempts[-1]['state'],'INTERRUPTED')
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT parse_status FROM parse_run WHERE target_id=?",(self.target.bytes,)).fetchone()[0],'INTERRUPTED')
