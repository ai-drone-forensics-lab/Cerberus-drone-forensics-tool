from argparse import ArgumentParser
import os
import sqlite3
from uuid import UUID
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import subprocess
import sys
from threading import Event
from time import monotonic, sleep

sys.path[:0]=[str(Path(__file__).resolve().parents[1]/"engine/src"),str(Path(__file__).resolve().parents[1])]

from cerberus_engine.cases.session import CaseSession
from cerberus_engine.detection.service import detect_and_prepare_inputs
from cerberus_engine.evidence.intake import EvidenceInput, open_inputs
from cerberus_engine.parsing.handoff import available_profiles
from cerberus_engine.plugin_runtime import PluginRegistry
from cerberus_engine.plugin_runtime.detection import parser_profiles
from plugins.fimi_x8_se import mapping_handoff
from plugins.fimi_x8_se.engine_flow import process_prepared_inputs


ROLES = ("android", "aircraft", "ios")
MODEL = "X8 SE 2022 V2"


def publish(path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    temporary.replace(path)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def evidence_sources(data):
    if all((data / f"{role}.zip").is_file() for role in ROLES):
        return {role: EvidenceInput((data / f"{role}.zip").resolve(strict=True), input_format="zip") for role in ROLES}
    folders = ("_AND", "_기체", "_iOS")
    formats = ("zip", "tar", "tar")
    acquisitions = {}
    for role, suffix, fmt in zip(ROLES, folders, formats, strict=True):
        name = "XIAOMI_FIMI_X8_SE_2022_V2" + suffix
        acquisitions[role] = EvidenceInput((data / name / f"{name}.{fmt}").resolve(strict=True), input_format=fmt)
    return acquisitions


def evidence_stamps(sources):
    result = {}
    for role, item in sources.items():
        stat = item.path.stat()
        result[role] = {"path": str(item.path), "size_bytes": stat.st_size, "mtime_ns": stat.st_mtime_ns}
    return result


def connection(path):
    return closing(sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=rw", uri=True))


def work_paths(root):
    work = root / "w"
    return [str(item) for item in sorted(work.iterdir())] if work.exists() else []


def inspect(root):
    registry=root/'c/.workspaces.json'
    owned=json.loads(registry.read_text(encoding='utf8')) if registry.exists() else []
    result = {"owned_temporary_paths":[str(Path(r['root'])/r['name']) for r in owned],"provisional_files":[str(p) for r in owned for p in (Path(r['root'])/r['name']).glob('**/provisional.jsonl')],"work_paths": work_paths(root), "workspace_registry_exists": (root / "c/.workspaces.json").exists(),
              "evidence": {}, "common": None}
    ids = read(root / "registered.json")["inputs"]
    roles = {key: role for role, key in ids.items()}
    for role, input_id in ids.items():
        with connection(root / "c/evidence" / f"{input_id}.sqlite3") as db:
            targets = dict(db.execute("SELECT target_status, count(*) FROM parsing_target GROUP BY target_status"))
            attempts = [
                {"id": row[0].lower(), "target": row[1].lower(), "attempt": row[2], "status": row[3], "records": row[4]}
                for row in db.execute("""SELECT hex(parse_run_id), hex(target_id), attempt_number, parse_status,
                    parsed_record_count FROM parse_run ORDER BY target_id, attempt_number""")
            ]
            audit = {}
            for kind, details in db.execute("""SELECT event_type,event_detail FROM audit_event
                      WHERE event_type IN ('workspace_restored','workspace_closed')"""):
                audit.setdefault(kind, []).append(json.loads(details))
            files = db.execute("SELECT count(*) FROM file_entry").fetchone()[0]
        result["evidence"][role] = {"input_id": input_id, "files": files, "targets": targets, "attempts": attempts,
                                    "attempt_statuses": dict(Counter(item["status"] for item in attempts)), "audit": audit}
    common_path = root / "c/common.sqlite3"
    if not common_path.is_file():
        return result
    with connection(common_path) as db:
        common = {role: {"records": 0, "runs": 0, "distinct_record_identities": 0, "duplicate_identity_groups": 0,
                         "duplicate_extra_rows": 0, "parse_run_ids": []} for role in ids}
        for key, platforms, rows in db.execute(
                "SELECT source_input_ref, platform, count(*) FROM source_record GROUP BY source_input_ref, platform"):
            out = common[roles[str(UUID(bytes=key))]]
            out["records"] += rows
            out.setdefault("platform_rows", {})[platforms] = rows
        for key, run_id in db.execute("SELECT source_input_ref, hex(source_parse_run_id) FROM common_run"):
            out = common[roles[str(UUID(bytes=key))]]
            out["runs"] += 1
            out["parse_run_ids"].append(run_id.lower())
        for key, distinct, duplicate, extra in db.execute("""
                SELECT source_input_ref, count(*), sum(copies > 1), sum(copies - 1)
                FROM (SELECT source_input_ref, source_file_ref, record_identity_key, count(*) AS copies
                      FROM source_record GROUP BY source_input_ref, source_file_ref, record_identity_key)
                GROUP BY source_input_ref"""):
            out = common[roles[str(UUID(bytes=key))]]
            out.update(distinct_record_identities=distinct, duplicate_identity_groups=duplicate, duplicate_extra_rows=extra)
        states={}
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='fimi_processing_history'").fetchone():
            states=dict(db.execute('SELECT state,count(*) FROM fimi_processing_history GROUP BY state'))
            open_attempts=db.execute("""SELECT count(*) FROM fimi_processing_history start WHERE start.state='RUNNING'
                AND NOT EXISTS (SELECT 1 FROM fimi_processing_history finish WHERE finish.state<>'RUNNING'
                    AND json_extract(finish.detail_json,'$.execution_id')=start.attempt_id)""").fetchone()[0]
        else:open_attempts=0
        result["common"] = {"load_history_states":states,"unfinished_load_attempts":open_attempts,"roles": common, "total_records": sum(item["records"] for item in common.values()),
                            "total_runs": sum(item["runs"] for item in common.values()),
                            "integrity_check": db.execute("PRAGMA integrity_check").fetchone()[0],
                            "foreign_key_violations": len(db.execute("PRAGMA foreign_key_check").fetchall())}
    return result


CURRENT_ROLE=None

def install_pause(root,point):
    def pause(extra):
        publish(root/'kill-point.json',{'role':CURRENT_ROLE,'point':point,**extra})
        Event().wait(120)
        raise RuntimeError('Supervisor failed to terminate worker')
    if point=='parse':
        original=mapping_handoff._spool_mapping
        count=0
        def spool(destination,run,row):
            nonlocal count
            original(destination,run,row)
            if CURRENT_ROLE=='aircraft':
                count+=1
                if count==10:pause({'parse_run_id':run,'provisional_file':destination.name})
        mapping_handoff._spool_mapping=spool
    elif point=='before-commit':
        from plugins.fimi_x8_se import processing_jobs
        original=processing_jobs.record
        def record(*args,**kwargs):
            original(*args,**kwargs)
            if CURRENT_ROLE=='android':pause({'job_key':args[1]['job_key']})
        processing_jobs.record=record
    elif point=='after-commit':
        from cerberus_engine.persistence import fimi_common_ingestion as loader
        original=loader.write_json
        def write(path,value):
            if CURRENT_ROLE=='android' and value.get('schema_version')=='cerberus.common_load.v1':pause({'log':str(path)})
            return original(path,value)
        loader.write_json=write

def worker(root,data,mode,point):
    global CURRENT_ROLE
    registry=PluginRegistry();registry.load_path(Path('plugins/fimi_x8_se/plugin.py').resolve())
    available=available_profiles(registry);bindings=parser_profiles(registry,available)
    with CaseSession(root/'c',aircraft_model=MODEL,workspace_root=root/'w') as case:
        if mode=='initial':
            sources=evidence_sources(data);batch=open_inputs(case,**sources)
            ids={e.input_role:str(e.input_source_id) for e in batch.evidence}
            publish(root/'registered.json',{'case_id':str(case.case_id),'inputs':ids,'sources':evidence_stamps(sources)})
            install_pause(root,point)
        else:
            before=inspect(root)
            case.activate()
            ids=read(root/'registered.json')['inputs']
            publish(root/(mode+'-activation.json'),{'case_id':str(case.case_id),'cleanup_issues':case.cleanup_issues,
                'old_paths':before['owned_temporary_paths'],'old_paths_exist_after':{p:Path(p).exists() for p in before['owned_temporary_paths']}})
        stages={}
        for role in ROLES:
            CURRENT_ROLE=role
            print(mode,role,'detecting',flush=True)
            ((d,prepared),)=detect_and_prepare_inputs(case,(ids[role],),parser_profiles=bindings,available_profiles=available)
            if prepared is None:raise AssertionError((role,d.status))
            result=process_prepared_inputs(case,(prepared,),root/'results'/role,registry=registry)
            assert result.common is not None
            stages[role]={'targets':len(prepared.targets),'job_key':result.job_key,'reused':result.reused,
                'new_rows':result.common.new_source_records,'records':result.common.source_records,
                'mapping_status':result.mapping.status,'rejected':result.common.rejected_records}
            publish(root/(mode+'-roles.json'),stages)
            print(mode,role,stages[role],flush=True)
    publish(root/(mode+'-close.json'),{'work_paths':work_paths(root),'cleanup_issues':case.cleanup_issues})

def supervise(root,data,point,full):
    started=monotonic();sources=evidence_sources(data);stamp=evidence_stamps(sources)
    root.mkdir(parents=True,exist_ok=False)
    command=[sys.executable,'-B','-u',str(Path(__file__).resolve()),'--root',str(root),'--data',str(data),'--point',point]
    with (root/'initial.log').open('w',encoding='utf8') as log:
        child=subprocess.Popen([*command,'--worker','initial'],stdout=log,stderr=subprocess.STDOUT)
        try:
            while not (root/'kill-point.json').exists() and child.poll() is None:
                if monotonic()-started>14400:raise TimeoutError('Initial worker')
                sleep(.1)
            assert (root/'kill-point.json').exists(),(child.returncode,root/'initial.log')
        finally:
            if child.poll() is None:child.kill()
            child.wait(timeout=30)
    before=inspect(root);publish(root/'after-kill.json',before)
    point_data=read(root/'kill-point.json')
    assert before['owned_temporary_paths']
    if point=='parse':
        assert before['provisional_files']
        assert any(r['status']=='RUNNING' and r['id']==point_data['parse_run_id'].replace('-','') for r in before['evidence']['aircraft']['attempts'])
    if point=='before-commit':assert before['common']['total_records']==0
    if point=='after-commit':assert before['common']['roles']['android']['records']>0
    print('Killed at',point,'prior rows',before['common']['total_records'],flush=True)
    for mode in ('retry','again'):
        with (root/(mode+'.log')).open('w',encoding='utf8') as log:
            child=subprocess.Popen([*command,'--worker',mode],stdout=log,stderr=subprocess.STDOUT)
            code=child.wait()
        assert code==0,(mode,code,root/(mode+'.log'))
        publish(root/(mode+'-inspection.json'),inspect(root))
    expected={'aircraft':449177,'android':50100,'ios':41470} if full else {'aircraft':2250,'android':448,'ios':1614}
    after=read(root/'retry-inspection.json');again=read(root/'again-inspection.json')
    assert after['common']['total_records']==sum(expected.values()),after['common']
    for role,count in expected.items():
        assert after['common']['roles'][role]['records']==count
        assert not after['common']['roles'][role]['duplicate_identity_groups']
        assert after['evidence'][role]['input_id']==before['evidence'][role]['input_id']
    assert after['common']==again['common']
    assert not after['common']['unfinished_load_attempts']
    assert not after['work_paths'] and not again['work_paths'] and not after['provisional_files']
    assert not after['common']['foreign_key_violations'] and after['common']['integrity_check']=='ok'
    activation=read(root/'retry-activation.json');assert not any(activation['old_paths_exist_after'].values())
    retry_roles=read(root/'retry-roles.json');again_roles=read(root/'again-roles.json')
    assert all(v['reused'] and v['new_rows']==0 for v in again_roles.values())
    if point in ('parse','after-commit'):assert retry_roles['android']['reused'] and retry_roles['android']['new_rows']==0
    else:assert not retry_roles['android']['reused']
    if point=='parse':
        prior=point_data['parse_run_id'].replace('-','')
        assert any(r['id']==prior and r['status']=='INTERRUPTED' for r in after['evidence']['aircraft']['attempts'])
        assert any(r['status']=='SUCCEEDED' and r['attempt']==2 for r in after['evidence']['aircraft']['attempts'])
    assert evidence_stamps(sources)==stamp
    report={'status':'PASS','point':point,'full':full,'case_id':read(root/'registered.json')['case_id'],
            'input_stamps_unchanged':True,'expected':expected,'actual':after['common'],
            'retry_roles':retry_roles,'again_roles':again_roles,'cleanup':activation,'elapsed_seconds':round(monotonic()-started,2)}
    publish(root/'result.json',report);print(report['status'],point,report['actual']['total_records'],report['elapsed_seconds'],flush=True)

if __name__=='__main__':
    parser=ArgumentParser();parser.add_argument('--root',type=Path,required=True);parser.add_argument('--data',type=Path,required=True)
    parser.add_argument('--point',choices=('parse','before-commit','after-commit'),required=True)
    parser.add_argument('--worker',choices=('initial','retry','again'));parser.add_argument('--full',action='store_true')
    args=parser.parse_args()
    if args.worker:worker(args.root.resolve(),args.data.resolve(),args.worker,args.point)
    else:supervise(args.root.resolve(),args.data.resolve(),args.point,args.full)
