"""NEO2 uses the existing job API; commits and retries stay atomic."""
import hashlib
import json
import sqlite3
from contextlib import closing
from unittest.mock import patch
from uuid import UUID

from plugins.dji.tests.unit import test_dji_neo_processing as neo_jobs
from plugins.dji.tests.unit.test_dji_evidence_runner import _registered
from plugins.dji.tests.unit.test_dji_neo2_aircraft import _neo2_osd


class Neo2ProcessingTests(neo_jobs.NeoProcessingTests):
    def setUp(self):
        super().setUp()
        data = _neo2_osd()[:256] + neo_jobs._frame(999,b'unselected')
        self.source.write_bytes(data); self.hash=hashlib.sha256(data).hexdigest()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute('UPDATE file_entry SET sha256=?,size_bytes=? WHERE file_entry_id=?',
                       (self.hash,len(data),self.file_id.bytes))
            db.execute('UPDATE target_file SET content_hash_snapshot=? WHERE file_entry_id=?',
                       (self.hash,self.file_id.bytes))
            db.execute('UPDATE parsing_target SET device_model=?,profile_key=? WHERE target_id=?',
                       ('DJI NEO 2','dji.neo2.aircraft',self.target.bytes))
            source=UUID(bytes=db.execute('SELECT input_source_id FROM file_entry WHERE file_entry_id=?',
                                        (self.file_id.bytes,)).fetchone()[0])
            _registered(db,self.work,'info/export_list.json',
                        json.dumps({'product_info':{'sn':'TEST-NEO2','type':'WA020','drone_type':158}}).encode(),
                        source,self.target,'export_list_json')

    def test_mapping_version_changes_identity(self):
        first=self.run_pipeline()
        with patch('plugins.dji.neo2.aircraft.contract_v4.MAPPING_VERSION','test.neo2.mapping.v2'):
            second=self.run_pipeline()
        self.assertFalse(second.reused)
        self.assertNotEqual(first.parse_run_id,second.parse_run_id)
        self.assertEqual(len(self.snapshot()[0]),1)

    def test_partial_result_is_not_reused(self):
        data=_neo2_osd();self.source.write_bytes(data);digest=hashlib.sha256(data).hexdigest()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute('UPDATE file_entry SET sha256=?,size_bytes=? WHERE file_entry_id=?',
                       (digest,len(data),self.file_id.bytes))
            db.execute('UPDATE target_file SET content_hash_snapshot=? WHERE file_entry_id=?',
                       (digest,self.file_id.bytes))
        first=self.run_pipeline();second=self.run_pipeline()
        self.assertFalse(second.reused);self.assertNotEqual(first.parse_run_id,second.parse_run_id)
        self.assertEqual(len(self.snapshot()[0]),1)
