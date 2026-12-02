"""Replay actual companion logs with freshly decoded selected DAT frames.

The prior JSONL is used ONLY as a frame-offset index; every selected DAT frame
is read again from the original, CRC checked and decoded with its in-file schema.
This is an isolated selected-record test, not a full acquisition intake rerun.
"""
import argparse
import hashlib
import json
import sqlite3
import sys
import time
from collections import Counter
from contextlib import closing
from pathlib import Path
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[4]
sys.path.insert(0,str(ROOT))


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--aircraft-root',type=Path,required=True)
    cli.add_argument('--frame-index',type=Path,required=True)
    cli.add_argument('--output-root',type=Path,required=True)
    cli.add_argument('--engine-root',type=Path,required=True)
    cli.add_argument('--dependency-path',type=Path,action='append',default=[])
    cli.add_argument('--companions-only',action='store_true',help='Validate all companion shapes without DAT clock anchoring')
    args=cli.parse_args()
    sys.path.insert(0,str(args.engine_root.resolve()/'engine/src'))
    for dep in args.dependency_path:sys.path.insert(0,str(dep.resolve()))
    from plugins.dji.models import EvidenceFileRef
    from plugins.dji.neo2.aircraft.records import AircraftRecord, record_id, sha256_file, PARSER_VERSION
    from plugins.dji.neo2.aircraft.contracts import from_aircraft_record
    from plugins.dji.neo2.aircraft.parsing.dat import learn_session_schemas, crc16, _field_values
    from plugins.dji.neo2.aircraft.parsing.logs import iter_log_records
    from plugins.dji.neo2.aircraft.mapping.mapper import map_aircraft_record
    from plugins.dji.neo2.aircraft.jsonl import write_mapping_jsonl, normalize_jsonl_in_place
    from plugins.dji.neo2.aircraft.common_db import EvidenceBinding, load_common_db
    from plugins.dji.neo2.aircraft.contract_v4 import MAPPING_VERSION, NORMALIZATION_VERSION
    from cerberus_engine.analysis.runner import run_analysis, ENGINE_VERSION

    started=time.monotonic()
    out=args.output_root.resolve()/('transition-'+uuid4().hex[:8])
    out.mkdir(parents=True)
    source=args.aircraft_root.resolve()
    frames=[];refs={};session=None
    with args.frame_index.open(encoding='utf-8') as stream:
        for line in stream:
            d=json.loads(line);ref=d['record_ref']
            if not ref['record_kind'].startswith('dat.') or ref['record_kind']=='dat.frame':continue
            session=session or ref['session_id']
            assert session==ref['session_id']
            logical=ref['source']['source_file'];path=(source/logical).resolve()
            assert path.is_relative_to(source)
            if logical not in refs:
                refs[logical]=EvidenceFileRef('aircraft',logical,path,ref['source']['source_sha256'],logical)
                assert sha256_file(refs[logical])==ref['source']['source_sha256']
            frames.append((logical,ref['locator']['byte_offset'],ref['locator']['byte_length'],
                           ref['source_sequence'],ref['schema_hash'],ref['record_kind']))
            if args.companions_only:break
    assert frames
    schemas=None if args.companions_only else learn_session_schemas(tuple(refs.values()))
    # All three logs must belong to the explicitly indexed flight directory.
    flight=Path(frames[0][0]).parent.parent
    logs=[]
    for role,name in [('focus_track','focus_track.log'),('target_manager','target_manager.log'),('fl_motion','fl_motion_devices.log')]:
        logical=(flight/'dji_perception/1'/name).as_posix();path=(source/logical).resolve()
        assert path.is_relative_to(source)
        with path.open('rb') as f:sha=hashlib.file_digest(f,'sha256').hexdigest()
        refs[logical]=EvidenceFileRef('aircraft',logical,path,sha,logical)
        logs.append((role,refs[logical]))
    counts=Counter()
    new_kinds={'target_manager.mission_change','target_manager.ml_transition','target_manager.ml_status','fl_motion.control_mode'}

    def records():
        handles={name:ref.path.open('rb') for name,ref in refs.items() if ref.path.suffix.upper()=='.DAT'}
        try:
            for logical,offset,length,sequence,fingerprint,kind in ([] if args.companions_only else frames):
                ref=refs[logical];f=handles[logical];f.seek(offset);frame=f.read(length)
                assert len(frame)==length and frame[0]==0x55 and int.from_bytes(frame[1:3],'little')==length
                assert crc16(frame[:-2])==int.from_bytes(frame[-2:],'little')
                record_type=int.from_bytes(frame[4:6],'little');ticket=int.from_bytes(frame[6:10],'little')
                payload=bytes(v^(ticket&255) for v in frame[10:-2])
                spec=schemas.selected(record_type,len(payload));schema=schemas.selected_schema(record_type,len(payload))
                assert spec is not None and schema.fingerprint()==fingerprint and 'dat.'+spec[0]==kind
                fields,issues=_field_values(payload,spec)
                raw=AircraftRecord(record_id(ref.expected_sha256,logical,offset),kind,session,'aircraft',logical,
                    ref.expected_sha256,logical,offset,length,sequence,'partial' if issues else 'ok',
                    fields=fields,issues=issues,record_type=record_type,raw_header=frame[3],ticket=ticket,schema_hash=fingerprint)
                counts[kind]+=1
                yield map_aircraft_record(from_aircraft_record(raw))
            for role,ref in logs:
                for raw in iter_log_records(ref,session,role):
                    counts[raw.record_kind]+=1
                    yield map_aircraft_record(from_aircraft_record(raw))
        finally:
            for f in handles.values():f.close()

    final=out/'mapped.jsonl';parse_id=str(uuid4());input_id=str(uuid4())
    write_mapping_jsonl(records(),final,run_id=parse_id)
    print(json.dumps({'stage':'parsed','records':dict(counts),'directory':str(out)}),flush=True)
    file_ids={name:str(uuid4()) for name in refs}
    normalize_jsonl_in_place(final,input_id=input_id,file_ids=file_ids)
    print('normalized',flush=True)
    common,analysis=out/'common.sqlite3',out/'analysis.sqlite3'
    load_common_db(final,common,case_id=str(uuid4()),evidence={'aircraft':EvidenceBinding(input_id,parse_id,file_ids)})
    print('loaded',flush=True)
    summary=run_analysis(common,analysis)
    print('analysis '+summary.status,flush=True)
    report={'scope':('actual full three companion logs; no DAT UTC anchoring' if args.companions_only else
                     'actual full three companion logs + selected DAT frames freshly CRC/schema validated'),
            'directory':str(out),'parser':PARSER_VERSION,'mapping':MAPPING_VERSION,'normalization':NORMALIZATION_VERSION,
            'engine':ENGINE_VERSION,'counts':dict(counts),'common_checks':{},'analysis_checks':{},
            'sources':{name:{'path':str(ref.path),'sha256':sha256_file(ref)} for name,ref in refs.items()}}
    assert all(report['sources'][name]['sha256']==ref.expected_sha256 for name,ref in refs.items())
    with closing(sqlite3.connect(common)) as c:
        source_kinds=dict(c.execute('select source_record_id,record_kind from source_record'))
        added_db_ids={rid for rid,kind in source_kinds.items() if kind in new_kinds or kind=='focus_track.state'}
        checks=report['common_checks']
        checks['integrity']=c.execute('pragma quick_check').fetchone()[0]
        checks['fk_errors']=len(c.execute('pragma foreign_key_check').fetchall())
        checks['spotlight_states']=c.execute("select count(*) from behavior where tracking_state='StateSpotlight'").fetchone()[0]
        checks['ml_sot_states']=c.execute("select count(*) from behavior where tracking_state='SOT'").fetchone()[0]
        checks['spotlight_tasks']=c.execute("select count(*) from behavior where flight_task='TK_SPOTLIGHT'").fetchone()[0]
        checks['motion_transitions']=c.execute("select count(*) from control where observation_role='fl_motion_control_mode'").fetchone()[0]
        checks['motion_utc_rows']=c.execute("select count(*) from time_position t join source_record s using(source_record_id) where s.record_kind='fl_motion.control_mode' and t.sample_time_utc_s is not null").fetchone()[0]
        checks['motion_flight_mode_rows']=c.execute("select count(*) from behavior b join source_record s using(source_record_id) where s.record_kind='fl_motion.control_mode' and b.flight_mode is not null").fetchone()[0]
        checks['tm_transition_utc_rows']=c.execute("select count(*) from time_position t join source_record s using(source_record_id) where s.record_kind='target_manager.ml_transition' and t.sample_time_utc_s is not null").fetchone()[0]
        checks['extra_requests']=sum(role=='request' for rid,role in c.execute('select source_record_id,event_role from control') if rid in added_db_ids)
        for name in ('spotlight_states','ml_sot_states','spotlight_tasks','motion_transitions'):assert checks[name]>0,(name,checks)
        assert (checks['tm_transition_utc_rows']==0 if args.companions_only else checks['tm_transition_utc_rows']>0)
        for name in ('motion_utc_rows','motion_flight_mode_rows','extra_requests','fk_errors'):assert checks[name]==0,(name,checks)
    with closing(sqlite3.connect(analysis)) as a:
        checks=report['analysis_checks']
        checks['integrity']=a.execute('pragma quick_check').fetchone()[0]
        checks['fk_errors']=len(a.execute('pragma foreign_key_check').fetchall())
        checks['extra_requests_or_actions']=0;checks['new_state_events']=0
        for kind,rid in a.execute('select e.event_type,n.source_record_id from event e join norm_record n using(record_id)'):
            if rid not in added_db_ids:continue
            checks['extra_requests_or_actions']+=kind in {'request','start','end'}
            checks['new_state_events']+=kind=='state_change'
        assert checks['extra_requests_or_actions']==0 and checks['new_state_events']>0
        assert checks['fk_errors']==0
    report['seconds']=time.monotonic()-started
    report['passed']=summary.status=='done' and report['common_checks']['integrity']==report['analysis_checks']['integrity']=='ok'
    (out/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=True),flush=True)


if __name__=='__main__':main()
