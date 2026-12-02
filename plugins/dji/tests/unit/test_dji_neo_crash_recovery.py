"""Real child-process exit at NEO job/transaction publication boundaries."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import unittest
from contextlib import closing
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT/'engine/src'))
from cerberus_engine.cases.session import CaseSession
from plugins.dji.engine_flow import process_aircraft_input
from plugins.dji.tests.unit.test_dji_neo_aircraft import _osd_dat, _frame


class NeoCrashRecoveryTests(unittest.TestCase):
    def test_process_exit_before_parse_before_commit_and_after_commit(self):
        for mode in ('before_parse', 'before_commit', 'after_commit'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                root=Path(directory)
                source=root/'flight0152'
                source.mkdir()
                (source/'FLY-0152-01.DAT').write_bytes(_osd_dat()[:-96]+_frame(999,b'a'))
                case_dir=root/'case'
                with CaseSession(case_dir,aircraft_model='DJI NEO') as case:
                    first=process_aircraft_input(case,source)
                self.assertEqual(first.status,'completed')
                (root/'registered.json').write_text(json.dumps({
                    'input_id':str(first.intake.input_source_id),
                    'database':str(first.intake.database_path),
                    'target_id':str(first.runs[0].target_id)}))
                def snapshot():
                    with closing(sqlite3.connect(case_dir/'common.sqlite3')) as db:
                        return (db.execute('select common_run_id from common_run order by 1').fetchall(),
                                db.execute('select source_record_id from source_record order by 1').fetchall(),
                                db.execute('select type,name,tbl_name,sql from sqlite_schema order by name').fetchall())
                before=snapshot()
                code=textwrap.dedent('''
                    import os,sys,json
                    from pathlib import Path
                    from uuid import UUID
                    from contextlib import ExitStack
                    from unittest.mock import patch
                    from cerberus_engine.cases.session import CaseSession
                    from plugins.dji.evidence.runner import run_registered_aircraft_target
                    from cerberus_engine.evidence.intake import restore_input
                    root=Path(sys.argv[1]); mode=sys.argv[2]
                    registered=json.loads((root/'registered.json').read_text())
                    def die(*args,**kwargs): os._exit(71)
                    target={'before_parse':'plugins.dji.plugin.DjiPlugin.run_aircraft_pipeline',
                            'before_commit':'cerberus_engine.jobs.processing.record',
                            'after_commit':'cerberus_engine.jobs.processing.finish_attempt'}[mode]
                    with ExitStack() as stack:
                        stack.enter_context(patch('plugins.dji.neo.aircraft.contract_v4.MAPPING_VERSION','crash.variant'))
                        stack.enter_context(patch(target,side_effect=die))
                        with CaseSession(root/'case',aircraft_model='DJI NEO') as case:
                            restored=restore_input(case,registered['input_id'])
                            run_registered_aircraft_target(Path(registered['database']),
                                UUID(registered['target_id']),jsonl_path=root/'replacement.jsonl',
                                common_db_path=root/'case/common.sqlite3',
                                workspace_root=restored.workspace_path,case_session=case)
                    raise SystemExit(72)
                ''')
                env=os.environ.copy()
                env['PYTHONPATH']=os.pathsep.join((str(ROOT),str(ROOT/'engine/src'),env.get('PYTHONPATH','')))
                child=subprocess.run([sys.executable,'-B','-c',code,str(root),mode],
                                     cwd=ROOT,env=env,capture_output=True,text=True,timeout=60)
                self.assertEqual(child.returncode,71,child.stderr)
                committed=snapshot()
                self.assertEqual(before[2],committed[2])
                if mode!='after_commit':
                    self.assertEqual(before,committed)
                else:
                    self.assertNotEqual(before[0],committed[0])
                    self.assertEqual(len(committed[0]),1)
                with CaseSession(case_dir,aircraft_model='DJI NEO') as case:
                    case.activate()
                    if mode=='after_commit':
                        from plugins.dji.evidence.runner import run_registered_aircraft_target
                        with patch('plugins.dji.neo.aircraft.contract_v4.MAPPING_VERSION','crash.variant'), \
                             patch('plugins.dji.plugin.DjiPlugin.run_aircraft_pipeline',
                                   side_effect=AssertionError('committed result was reparsed')):
                            reused=run_registered_aircraft_target(
                                first.intake.database_path,first.runs[0].target_id,
                                jsonl_path=root/'another-output.jsonl',
                                common_db_path=case_dir/'common.sqlite3',case_session=case)
                        self.assertTrue(reused.reused)
                attempts=json.loads((case_dir/'.processing-attempts.json').read_text())
                self.assertEqual(attempts[-1]['state'],
                                 'COMPLETE' if mode=='after_commit' else 'INTERRUPTED')
                self.assertEqual(snapshot(),committed)
                with closing(sqlite3.connect(case_dir/'common.sqlite3')) as db:
                    self.assertEqual(db.execute('pragma quick_check').fetchone()[0],'ok')
                    self.assertFalse(db.execute('pragma foreign_key_check').fetchall())
