"""Analytics remains app evidence with a verified TAR member relationship."""
import io,sqlite3,tarfile,tempfile,unittest
from pathlib import Path
from contextlib import closing
from plugins.dji.app.dji_fly.android.archive import extract_records
from plugins.dji.app.dji_fly.analytics_runner import run_analytics_artifact


class MavicAnalyticsTests(unittest.TestCase):
    def fixture(self):
        import msgpack
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);root=Path(tmp.name)
        source=root/'analytics.db'
        with closing(sqlite3.connect(source)) as db,db:
            db.execute('CREATE TABLE com_dji_analytics (Timestamp INTEGER,Message BLOB)')
            for index,name in enumerate(['DJIFLY_takeoff_btn','DJIFLY_takeoff_success']):
                blob=msgpack.packb({'type':name,'reportid':str(index),'eventvalue':{'device_type':67,
                    'localtime':1792384771000+index*1000,'flight_uid':'novalue','fcuid':'fixture'}},use_bin_type=True)
                db.execute('INSERT INTO com_dji_analytics VALUES (?,?)',(1792384771000+index*1000,blob))
        archive=root/'internal.tar';raw=source.read_bytes()
        with tarfile.open(archive,'w') as tar:
            entry=tarfile.TarInfo('data/user/0/dji.go.v5/files/analytics.db');entry.size=len(raw)
            tar.addfile(entry,io.BytesIO(raw))
        extraction=extract_records(archive,root/'materialized')
        artifact=next(extraction.rglob('analytics.db'))
        return root,extraction,artifact,archive

    def test_archive_bound_load_keeps_identity_and_execution_unconfirmed(self):
        root,extraction,artifact,archive=self.fixture()
        result=run_analytics_artifact(extraction,artifact,root/'case',platform='android',model_filter='DJI Mavic Air 2',source_archives=(archive,))
        self.assertEqual(result['records'],2);self.assertEqual(result['archive_relations'],1)
        with closing(sqlite3.connect(result['evidence_db'])) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM file_relation WHERE relation_type='extracted_from'").fetchone()[0],1)
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])
        with closing(sqlite3.connect(result['common_db'])) as db:
            self.assertEqual(db.execute('SELECT plugin_id FROM common_run').fetchone()[0],'dji_fly.app')
            self.assertEqual(db.execute('SELECT count(*) FROM control WHERE link_key IS NOT NULL OR session_key IS NOT NULL').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM dji_fly_analytics_observation WHERE flight_uid IS NOT NULL').fetchone()[0],0)
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])

    def test_work_copy_change_is_rejected_before_registration(self):
        root,extraction,artifact,archive=self.fixture();artifact.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError,'differs from original TAR'):
            run_analytics_artifact(extraction,artifact,root/'case',platform='android',source_archives=(archive,))

    def test_archive_change_is_rejected(self):
        root,extraction,artifact,archive=self.fixture()
        with archive.open('ab') as stream:stream.write(b'changed')
        with self.assertRaisesRegex(ValueError,'archive changed'):
            run_analytics_artifact(extraction,artifact,root/'case',platform='android',source_archives=(archive,))

    def test_manifest_cannot_authorize_an_external_archive(self):
        root,extraction,artifact,archive=self.fixture()
        with self.assertRaisesRegex(ValueError,'explicitly selected'):
            run_analytics_artifact(extraction,artifact,root/'case',platform='android')
