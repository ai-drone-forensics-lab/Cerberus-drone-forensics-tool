"""Exercise the real NEO pipeline through processing-job completion and replacement."""
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
from contextlib import nullcontext, closing
from unittest.mock import patch
import unittest
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0,str(ROOT/'engine/src'))
from plugins.dji.evidence.runner import run_registered_aircraft_target
from plugins.dji.tests.unit.test_dji_evidence_runner import _evidence
from plugins.dji.tests.unit.test_dji_neo_aircraft import _frame, _osd_dat
from plugins.dji.plugin import DjiPlugin

class NeoProcessingTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.db,self.work,self.case_id,self.target,self.mavic,self.file_id=_evidence(self.root)
        self.common=self.root/'common.sqlite3'
        # A clean source with neutral padding, no unanchored flight telemetry.
        self.source=self.work/'FLY-0152-01.DAT'
        data=_osd_dat()[:256]+_frame(999,b'a')+bytes(256)+_frame(999,b'b')
        self.source.write_bytes(data);self.hash=hashlib.sha256(data).hexdigest()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute('update file_entry set sha256=?,size_bytes=? where file_entry_id=?',
                       (self.hash,len(data),self.file_id.bytes))
            db.execute('update target_file set content_hash_snapshot=? where file_entry_id=?',
                       (self.hash,self.file_id.bytes))
        self.case=SimpleNamespace(case_id=self.case_id,case_dir=self.root,evidence_dir=self.root,
            parse_owner={'case_id':str(self.case_id),'session_id':str(uuid4()),'registered':True},
            require_open=lambda:None,activate=lambda:None,execution_context=nullcontext)

    def run_pipeline(self,settings=None,name='final.jsonl'):
        return run_registered_aircraft_target(self.db,self.target,jsonl_path=self.root/name,
            common_db_path=self.common,workspace_root=self.work,case_session=self.case,
            parser_settings=settings)

    def snapshot(self):
        with closing(sqlite3.connect(self.common)) as db:
            return (db.execute('select common_run_id from common_run order by 1').fetchall(),
                    db.execute('select source_record_id from source_record order by 1').fetchall(),
                    db.execute('select type,name,tbl_name,sql from sqlite_schema order by name').fetchall())

    def test_reuse_output_path_and_reader_snapshot(self):
        first=self.run_pipeline();before=self.snapshot()
        with closing(sqlite3.connect(self.common)) as reader:
            reader.execute('begin');reader.execute('select * from common_run').fetchall()
            with patch.object(DjiPlugin,'run_aircraft_pipeline',side_effect=AssertionError('reparsed')):
                second=self.run_pipeline(name='other/location.jsonl')
        self.assertTrue(second.reused);self.assertEqual(first.parse_run_id,second.parse_run_id)
        self.assertEqual(before,self.snapshot())
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).hexdigest(),self.hash)

    def test_changed_settings_replace_atomically_and_rollback(self):
        first=self.run_pipeline();before=self.snapshot()
        from cerberus_engine.jobs import processing
        original=processing.record
        def fail(*args,**kwargs):
            original(*args,**kwargs)
            raise RuntimeError('before commit')
        with patch.object(processing,'record',side_effect=fail):
            with self.assertRaisesRegex(RuntimeError,'before commit'):
                self.run_pipeline({'variant':2})
        self.assertEqual(before,self.snapshot())
        second=self.run_pipeline({'variant':2})
        self.assertNotEqual(first.parse_run_id,second.parse_run_id)
        after=self.snapshot();self.assertEqual(len(after[0]),1);self.assertEqual(len(after[1]),1)
        self.assertEqual(before[2],after[2])

    def test_commit_survives_attempt_report_failure(self):
        from cerberus_engine.jobs import processing
        with patch.object(processing,'finish_attempt',side_effect=OSError('report failure')):
            with self.assertRaisesRegex(OSError,'report failure'):
                self.run_pipeline()
        before=self.snapshot()
        with patch.object(DjiPlugin,'run_aircraft_pipeline',side_effect=AssertionError('reparsed')):
            result=self.run_pipeline()
        self.assertTrue(result.reused)
        with closing(sqlite3.connect(self.common)) as db:
            processing.recover_attempts(db,self.case_id,{})
        attempts=json.loads((self.root/'.processing-attempts.json').read_text())
        self.assertEqual(attempts[0]['state'],'COMPLETE')
        self.assertEqual(before,self.snapshot())

    def test_mapping_version_changes_identity(self):
        first=self.run_pipeline()
        with patch('plugins.dji.neo.aircraft.contract_v4.MAPPING_VERSION','test.mapping.v2'):
            second=self.run_pipeline()
        self.assertFalse(second.reused)
        self.assertNotEqual(first.parse_run_id,second.parse_run_id)
        self.assertEqual(len(self.snapshot()[0]),1)

    def test_partial_result_is_not_reused(self):
        # Restore real OSD content: its absent UTC anchors are explicitly partial.
        data=_osd_dat();self.source.write_bytes(data);digest=hashlib.sha256(data).hexdigest()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute('update file_entry set sha256=?,size_bytes=? where file_entry_id=?',
                       (digest,len(data),self.file_id.bytes))
            db.execute('update target_file set content_hash_snapshot=? where file_entry_id=?',
                       (digest,self.file_id.bytes))
        first=self.run_pipeline();second=self.run_pipeline()
        self.assertFalse(second.reused);self.assertNotEqual(first.parse_run_id,second.parse_run_id)
        self.assertEqual(len(self.snapshot()[0]),1)
