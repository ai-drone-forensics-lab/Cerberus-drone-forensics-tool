"""Mavic publication survives actual child-process termination boundaries."""
import json,os,sqlite3,subprocess,sys,tempfile,textwrap,unittest
from pathlib import Path
from contextlib import closing
ROOT=Path(__file__).resolve().parents[4];sys.path.insert(0,str(ROOT/'engine/src'))
from cerberus_engine.cases.session import CaseSession
from plugins.dji.engine_flow import process_aircraft_input
from plugins.dji.tests.unit.test_dji_mavic_aircraft import _frame


class MavicCrashRecoveryTests(unittest.TestCase):
    def test_process_exit_before_parse_before_commit_and_after_commit(self):
        for mode in ('before_parse','before_commit','after_commit'):
            with self.subTest(mode=mode),tempfile.TemporaryDirectory() as directory:
                root=Path(directory);source=root/'source';source.mkdir();case_dir=root/'case'
                header=b'DJI_LOG_V3 BUILD ';data=header+bytes(256-len(header))+_frame(9999,b'a')+bytes(256)+_frame(9999,b'b')
                flight=source/'blackbox/flyctrl';flight.mkdir(parents=True)
                (flight/'FLY056.DAT').write_bytes(data)
                with CaseSession(case_dir,aircraft_model='DJI Mavic Air 2') as case:
                    first=process_aircraft_input(case,source)
                self.assertEqual(first.status,'completed')
                (root/'registered.json').write_text(json.dumps({'input_id':str(first.intake.input_source_id),
                    'database':str(first.intake.database_path),'target_id':str(first.runs[0].target_id)}))
                def snapshot():
                    with closing(sqlite3.connect(case_dir/'common.sqlite3')) as db:
                        return (db.execute('SELECT common_run_id FROM common_run ORDER BY 1').fetchall(),
                                db.execute('SELECT source_record_id FROM source_record ORDER BY 1').fetchall())
                before=snapshot()
                code=textwrap.dedent('''
                    import os,sys,json
                    from pathlib import Path
                    from uuid import UUID
                    from contextlib import ExitStack
                    from unittest.mock import patch
                    from cerberus_engine.cases.session import CaseSession
                    from cerberus_engine.evidence.intake import restore_input
                    from plugins.dji.evidence.runner import run_registered_aircraft_target
                    root=Path(sys.argv[1]);mode=sys.argv[2]
                    registered=json.loads((root/'registered.json').read_text())
                    def die(*args,**kwargs):os._exit(71)
                    stage={'before_parse':'plugins.dji.plugin.DjiPlugin.run_aircraft_pipeline',
                           'before_commit':'cerberus_engine.jobs.processing.record',
                           'after_commit':'cerberus_engine.jobs.processing.finish_attempt'}[mode]
                    with ExitStack() as stack:
                        stack.enter_context(patch('plugins.dji.mavic_air2.aircraft.mapping.mapper.MAPPING_VERSION','crash.mavic.variant'))
                        stack.enter_context(patch(stage,side_effect=die))
                        with CaseSession(root/'case',aircraft_model='DJI Mavic Air 2') as case:
                            restored=restore_input(case,registered['input_id'])
                            run_registered_aircraft_target(Path(registered['database']),UUID(registered['target_id']),
                                jsonl_path=root/'replace.jsonl',common_db_path=root/'case/common.sqlite3',
                                workspace_root=restored.workspace_path,case_session=case)
                    raise SystemExit(72)
                ''')
                env=os.environ.copy();env['PYTHONPATH']=os.pathsep.join((str(ROOT),str(ROOT/'engine/src'),env.get('PYTHONPATH','')))
                child=subprocess.run([sys.executable,'-B','-c',code,str(root),mode],cwd=ROOT,env=env,capture_output=True,text=True,timeout=60)
                self.assertEqual(child.returncode,71,child.stderr)
                committed=snapshot()
                if mode=='after_commit':
                    self.assertNotEqual(before[0],committed[0]);self.assertEqual(len(committed[0]),1)
                else:self.assertEqual(before,committed)
                with CaseSession(case_dir,aircraft_model='DJI Mavic Air 2') as case:case.activate()
                attempts=json.loads((case_dir/'.processing-attempts.json').read_text())
                self.assertEqual(attempts[-1]['state'],'COMPLETE' if mode=='after_commit' else 'INTERRUPTED')
                self.assertEqual(committed,snapshot())
                with closing(sqlite3.connect(case_dir/'common.sqlite3')) as db:
                    self.assertEqual(db.execute('PRAGMA quick_check').fetchone()[0],'ok')
                    self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])
