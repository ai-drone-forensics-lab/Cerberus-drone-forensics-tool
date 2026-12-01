"""Case-local, evidence-based DAT/app UTC association after either input loads.

Raw COMMON runs and processing-job results remain intact. A separate, newer
projection of each affected aircraft parsing attempt is selected by the existing
engine contract. No previous-case IDs, wall-clock guesses or extrapolation.
"""
from __future__ import annotations

from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import time

from .terminal_utc import TABLES, _clock, _json, assess_anchors

RULE = 'dji.mavic_air2.auto_terminal_utc.v1'


def _id(run, value):
    return hashlib.sha256((run+'|'+value).encode()).hexdigest() if value is not None else None


def _index(rows):
    found=defaultdict(list)
    for row in rows:
        found[(round(row['lat'],8),round(row['lon'],8))].append(row)
    # A stationary/revisited coordinate spanning time is not an independent
    # clock anchor, even if another source happened to record it nearby.
    return {key:min(group,key=lambda r:r['t']) for key,group in found.items()
            if max(r['t'] for r in group)-min(r['t'] for r in group)<=.3}


def _serials(db, run):
    return {r[0] for r in db.execute('SELECT serial_number FROM aircraft WHERE common_run_id=? AND serial_number IS NOT NULL',(run,))}


def discover(db):
    """Find uniquely corresponding monotone tracks, scoped by case and serial."""
    runs=[dict(r) for r in db.execute("SELECT * FROM common_run WHERE run_status IN ('SUCCEEDED','PARTIAL') ORDER BY started_at_utc,common_run_id")]
    raw=[r for r in runs if r['parser_version'].startswith('dji.mavic_air2.aircraft.parser.')
         and r['normalization_version'] in ('dji.mavic_air2.aircraft.normalization.v11',
                                            'dji.mavic_air2.aircraft.normalization.v12')]
    apps=[r for r in runs if r['parser_version']=='dji_fly.binary_v14.4'
          and json.loads(r['source_manifest_json']).get('producer',{}).get('verified_model')=='DJI Mavic Air 2']
    if not raw or not apps:
        return [],([{'reason':'UTC_BOTH_INPUTS_REQUIRED','aircraft_runs':len(raw),'terminal_runs':len(apps)}] if raw or apps else [])
    latest={}
    for run in raw:latest[(run['source_input_ref'],run['source_parse_run_id'])]=run
    raw=list(latest.values())
    # A repeated projection of one acquired file is not another independent
    # aircraft or another vote for a match.
    latest={}
    for run in apps:
        manifest=json.loads(run['source_manifest_json'])
        latest[(run['source_input_ref'],_json(manifest['files']))]=run
    apps=list(latest.values())
    air=[];rejected=[];clock_cache={}
    for run in raw:
        serials=_serials(db,run['common_run_id'])
        if len(serials)!=1:continue
        groups=defaultdict(list)
        for r in db.execute('''SELECT t.source_record_id,t.log_elapsed_s AS t,t.latitude_deg AS lat,
                t.longitude_deg AS lon,t.height_m AS height,t.time_basis_id,s.source_file_ref
                FROM time_position t JOIN source_record s USING(source_record_id)
                WHERE t.common_run_id=? AND t.latitude_deg IS NOT NULL AND t.longitude_deg IS NOT NULL
                AND t.log_elapsed_s IS NOT NULL AND t.sample_time_utc_s IS NULL''',(run['common_run_id'],)):
            basis=r['time_basis_id']
            if basis not in clock_cache:
                try:clock_cache[basis]=_clock(db,basis)
                except (ValueError,KeyError,TypeError):clock_cache[basis]=None
            clock=clock_cache[basis]
            if clock is not None:groups[(r['source_file_ref'],clock)].append(dict(r))
        for (file_ref,clock),rows in groups.items():
            air.append({'run':run,'file':file_ref,'clock':clock,'index':_index(rows),'serials':serials})
    plans=[]
    for app in apps:
        run=app['common_run_id'];serials=_serials(db,run)
        if len(serials)!=1:continue
        rows=[];custom={}
        for r in db.execute('''SELECT t.*,s.source_file_ref FROM time_position t
                JOIN source_record s USING(source_record_id) WHERE t.common_run_id=?
                AND t.observation_role='custom_clock' AND t.sample_time_utc_s IS NOT NULL''',(run,)):
            custom[r['source_record_id']]=(r['sample_time_utc_s'],r['source_file_ref'])
        for r in db.execute("SELECT t.*,s.source_file_ref FROM time_position t JOIN source_record s USING(source_record_id) WHERE t.common_run_id=? AND t.observation_role='osd' AND t.sample_time_utc_s IS NOT NULL AND t.flight_elapsed_s IS NOT NULL AND t.latitude_deg IS NOT NULL AND t.longitude_deg IS NOT NULL",(run,)):
            link=json.loads(r['quality_json']).get('clock_link') or {}
            current=custom.get(link.get('custom_record_id'));previous=custom.get(link.get('previous_custom_record_id'))
            if (link.get('rule')!='dji.mavic_air2.osd_custom_cycle.v1'
                    or link.get('association_role')!='osd_custom_cycle'
                    or link.get('osd_record_id')!=r['source_record_id']
                    or link.get('flight_elapsed_s')!=r['flight_elapsed_s']
                    or link.get('sample_time_utc_s')!=r['sample_time_utc_s']
                    or current is None or previous is None
                    or current[1]!=r['source_file_ref'] or previous[1]!=r['source_file_ref']
                    or current[0]!=r['sample_time_utc_s'] or not 0<current[0]-previous[0]<=.5):continue
            rows.append({'source_record_id':r['source_record_id'],'t':r['flight_elapsed_s'],
                'utc':r['sample_time_utc_s'],'lat':r['latitude_deg'],'lon':r['longitude_deg'],'height':r['height_m']})
        app_index=_index(rows);candidates=[]
        for aircraft in air:
            if aircraft['run']['case_ref']!=app['case_ref'] or aircraft['serials']!=serials:continue
            anchors=[];heights=0;bad_height=False
            for key in app_index.keys() & aircraft['index'].keys():
                a,m=aircraft['index'][key],app_index[key]
                if a['height'] is not None and m['height'] is not None:
                    heights+=1
                    bad_height |= abs(a['height']-m['height'])>.2
                anchors.append({'air_ref':a['source_record_id'],'mobile_ref':m['source_record_id'],
                    'dat_s':a['t'],'mobile_elapsed_s':m['t'],'mobile_utc_s':m['utc']})
            if len(anchors)<20:continue
            anchors.sort(key=lambda a:(a['dat_s'],a['mobile_elapsed_s'],a['air_ref'],a['mobile_ref']))
            excluded=set()
            for i,(a,b) in enumerate(zip(anchors,anchors[1:])):
                if b['mobile_elapsed_s']<=a['mobile_elapsed_s'] or b['mobile_utc_s']<=a['mobile_utc_s']:
                    excluded.update((i,i+1))
            try:
                if bad_height or heights<.9*len(anchors):raise ValueError('UTC_HEIGHT_CROSSCHECK_FAILED')
                if len(excluded)>max(2,int(len(anchors)*.005)):raise ValueError('UTC_EXCESSIVE_ORDER_ANOMALIES')
                kept=[a for i,a in enumerate(anchors) if i not in excluded]
                assessment=assess_anchors(kept)
            except ValueError as exc:
                rejected.append({'aircraft_run':aircraft['run']['common_run_id'],'terminal_run':run,'reason':str(exc)})
                continue
            candidates.append({**assessment,'rule':RULE,'source_common_run_id':aircraft['run']['common_run_id'],
                'terminal_common_run_id':run,'source_file_ref':aircraft['file'].hex(),'clock':list(aircraft['clock']),
                'anchors':kept,'excluded_anchors':[anchors[i] for i in sorted(excluded)],
                'status':'estimated','utc_origin':'CUSTOM app update clock','extrapolation':False})
        if len(candidates)==1:plans.extend(candidates)
        elif len(candidates)>1:rejected.append({'terminal_run':run,'reason':'UTC_AIRCRAFT_MATCH_AMBIGUOUS'})
        else:rejected.append({'terminal_run':run,'reason':'UTC_NO_UNAMBIGUOUS_TRACK_MATCH','eligible_utc_osd_records':len(rows)})
    # Overlapping proposals from separate files are not silently averaged or
    # selected by timestamp proximity. Keep both original relative clocks.
    conflicts=set()
    for i,a in enumerate(plans):
        for j,b in enumerate(plans[:i]):
            if (a['source_common_run_id'],a['source_file_ref'],a['clock'])==(b['source_common_run_id'],b['source_file_ref'],b['clock']) and max(a['dat_span_s'][0],b['dat_span_s'][0])<=min(a['dat_span_s'][1],b['dat_span_s'][1]):
                conflicts.update((i,j))
    if conflicts:rejected.append({'reason':'UTC_OVERLAPPING_TERMINAL_PROPOSALS','count':len(conflicts)})
    return [p for i,p in enumerate(plans) if i not in conflicts],rejected


def _clone(db, source, run):
    db.create_function('dji_utc_id',1,lambda v:_id(run,v))
    derived={'source_record_id','parent_record_id','anchor_record_id','aircraft_id','device_id',
             'basis_id','time_basis_id','pos_basis_id','height_basis_id','media_id'}
    for table in TABLES:
        info=db.execute(f'PRAGMA table_info({table})').fetchall()
        columns=[r[1] for r in info if not (r[5] and r[2]=='INTEGER')]
        expressions=['?' if c=='common_run_id' else f'dji_utc_id({c})' if c in derived else c for c in columns]
        db.execute(f"INSERT INTO {table} ({','.join(columns)}) SELECT {','.join(expressions)} FROM {table} WHERE common_run_id=?",(run,source))


def _stamp(db, source):
    latest=db.execute('SELECT MAX(started_at_utc) FROM common_run WHERE source_input_ref=? AND source_parse_run_id=?',
                      (source['source_input_ref'],source['source_parse_run_id'])).fetchone()[0]
    for _ in range(3):
        now=datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00','Z')
        if now>latest:return now
        time.sleep(.5)
    raise ValueError('UTC_PROCESSING_CLOCK_NOT_ADVANCED')


def align_common_db(path):
    """Automatically add immutable projections once both source types exist.

    Called after successful batch commits from either loader entry point. A
    repeated call with the same evidence is a no-op. All changes are atomic.
    """
    path=Path(path)
    if not path.is_file():return {'status':'waiting_for_inputs','rule':RULE}
    with closing(sqlite3.connect(path)) as db:
        db.row_factory=sqlite3.Row;db.execute('PRAGMA foreign_keys=ON');db.execute('PRAGMA cache_size=-131072')
        # Serialize discovery and publication with other plugin writers.
        db.execute('BEGIN IMMEDIATE');db.execute('PRAGMA defer_foreign_keys=ON')
        try:
            plans,rejected=discover(db)
            by_run=defaultdict(list)
            for plan in plans:by_run[plan['source_common_run_id']].append(plan)
            expected=set()
            for source,group in by_run.items():
                group.sort(key=lambda p:(p['source_file_ref'],p['dat_span_s']))
                expected.add(hashlib.sha256(_json({'rule':RULE,'source':source,'plans':group}).encode()).hexdigest())
            revoked=[]
            for row in db.execute("SELECT common_run_id,source_manifest_json FROM common_run WHERE normalization_version LIKE '%+auto_terminal_utc.v1' AND run_status IN ('SUCCEEDED','PARTIAL')").fetchall():
                stage=json.loads(row['source_manifest_json']).get('utc_projection',{})
                if stage.get('rule')==RULE and row['common_run_id'] not in expected:
                    db.execute("UPDATE common_run SET run_status='CANCELLED' WHERE common_run_id=?",(row['common_run_id'],))
                    revoked.append(row['common_run_id'])
            produced=[]
            for source,group in by_run.items():
                group.sort(key=lambda p:(p['source_file_ref'],p['dat_span_s']))
                fingerprint=hashlib.sha256(_json({'rule':RULE,'source':source,'plans':group}).encode()).hexdigest()
                if db.execute('SELECT 1 FROM common_run WHERE common_run_id=?',(fingerprint,)).fetchone():
                    db.execute('UPDATE common_run SET run_status=(SELECT run_status FROM common_run WHERE common_run_id=?) WHERE common_run_id=?',(source,fingerprint))
                    produced.append({'common_run_id':fingerprint,'status':'reused'});continue
                for table in ('dji_fly_run_record','dji_fly_diagnostic'):
                    if db.execute("SELECT 1 FROM sqlite_master WHERE name=? AND type='table'",(table,)).fetchone():
                        db.execute(f'CREATE INDEX IF NOT EXISTS ix_{table}_source_ref ON {table}(source_record_id)')
                old=dict(db.execute('SELECT * FROM common_run WHERE common_run_id=?',(source,)).fetchone())
                manifest=json.loads(old['source_manifest_json'])
                manifest['utc_projection']={'rule':RULE,'source_common_run_id':source,'plans':group}
                stamp=_stamp(db,old)
                new={**old,'common_run_id':fingerprint,'normalization_version':old['normalization_version']+'+auto_terminal_utc.v1',
                    'config_hash':fingerprint,'source_manifest_json':_json(manifest),'started_at_utc':stamp,'finished_at_utc':stamp}
                db.execute(f"INSERT INTO common_run ({','.join(new)}) VALUES ({','.join('?' for _ in new)})",tuple(new.values()))
                _clone(db,source,fingerprint)
                counts=[];clock_cache={}
                for plan in group:
                    basis=hashlib.sha256(_json(plan).encode()).hexdigest()
                    db.execute('INSERT INTO value_basis (basis_id,common_run_id,basis_kind,basis_key,unit,time_basis,definition_json,uncertainty_json) VALUES (?,?,?,?,?,?,?,?)',
                        (basis,fingerprint,'time',RULE+':'+basis,'s','UTC',_json(plan),_json({k:plan[k] for k in ('uncertainty_s','uncertainty_scope','sensor_sampling_offset','external_utc_accuracy')})))
                    lo,hi=plan['dat_span_s']
                    times={}
                    for r in db.execute('''SELECT t.source_record_id,t.log_elapsed_s,t.time_basis_id FROM time_position t
                            JOIN source_record s USING(source_record_id) WHERE t.common_run_id=? AND s.source_file_ref=? AND t.log_elapsed_s BETWEEN ? AND ?''',
                            (source,bytes.fromhex(plan['source_file_ref']),lo,hi)):
                        if r['time_basis_id'] not in clock_cache:clock_cache[r['time_basis_id']]=list(_clock(db,r['time_basis_id']))
                        if clock_cache[r['time_basis_id']]!=plan['clock']:continue
                        previous=times.setdefault(r['source_record_id'],r['log_elapsed_s'])
                        if previous!=r['log_elapsed_s']:raise ValueError('UTC_SOURCE_TIME_AMBIGUOUS')
                    for record,elapsed in times.items():
                        target=_id(fingerprint,record);utc=elapsed+plan['offset_s']
                        for table,column in (('time_position','sample_time_utc_s'),('behavior','sample_time_utc_s'),('control','event_time_utc_s')):
                            if db.execute(f'SELECT 1 FROM {table} WHERE common_run_id=? AND source_record_id=? AND {column} IS NOT NULL',(fingerprint,target)).fetchone():
                                raise ValueError('UTC_EXISTING_ASSIGNMENT_CONFLICT')
                            db.execute(f'''UPDATE {table} SET {column}=?,
                                quality_json=json_set(quality_json,'$.utc_alignment',json_object(
                                  'rule',?,'status','estimated','source_common_run_id',?,
                                  'source_record_id',?,'original_time_basis_id',time_basis_id,
                                  'original_session_key',session_key,'original_log_elapsed_s',?,
                                  'basis_id',?,'uncertainty_s',0.5,'sensor_sampling_offset','unverified',
                                  'external_utc_accuracy','unverified')),
                                time_basis_id=?,session_key=? WHERE common_run_id=? AND source_record_id=?''',
                                (utc,RULE,source,record,elapsed,basis,basis,RULE+':'+basis,fingerprint,target))
                    counts.append({'span_s':plan['dat_span_s'],'anchors':len(plan['anchors']),'source_records':len(times)})
                produced.append({'common_run_id':fingerprint,'source_common_run_id':source,'status':'created','intervals':counts})
            # FK enforcement stays enabled throughout; commit validates all
            # deferred clone references without rescanning unrelated case data.
            db.commit()
            result={'rule':RULE,'status':'completed' if plans else 'waiting_for_verified_matches','runs':produced,'rejected':rejected,'revoked_common_runs':revoked}
        except BaseException:
            db.rollback();raise
    # Publication is part of the plugin call, before its caller hashes COMMON.
    if plans or rejected or revoked:
        report=path.with_name(path.name+'.mavic_utc.json');tmp=report.with_suffix(report.suffix+'.tmp')
        tmp.write_text(_json(result),encoding='utf8');tmp.replace(report)
    return result
