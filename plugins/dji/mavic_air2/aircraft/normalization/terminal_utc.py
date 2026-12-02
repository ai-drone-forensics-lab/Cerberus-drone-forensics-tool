"""Publish a separate COMMON DB with explicitly reviewed DAT/app clock links.

This opt-in post-normalization stage revalidates every supplied anchor against
COMMON source records. It never extrapolates, changes source databases, or
relates companion clocks. The UTC origin is the app update clock, not a claim
about external UTC accuracy or sensor acquisition time.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import statistics
import tempfile
from datetime import datetime, timezone
from contextlib import closing

RULE = 'dji.mavic_air2.terminal_utc.v1'
TABLES = ('source_record', 'value_basis', 'aircraft', 'device', 'time_position',
          'behavior', 'control', 'media', 'app_info', 'analysis_input')


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(',', ':'))


def _open(path):
    db = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)
    db.row_factory = sqlite3.Row
    return db


def _percentile(values, fraction):
    ordered = sorted(values)
    return ordered[min(len(ordered)-1, math.ceil(fraction*len(ordered))-1)]


def assess_anchors(anchors):
    """Accept independent, monotone common-position anchors on one DAT stretch."""
    if len(anchors) < 20:
        raise ValueError('UTC_ANCHORS_INSUFFICIENT')
    for key in ('air_ref', 'mobile_ref'):
        if len({a[key] for a in anchors}) != len(anchors):
            raise ValueError('UTC_ANCHORS_AMBIGUOUS')
    if any(not math.isfinite(a[k]) for a in anchors
           for k in ('dat_s', 'mobile_elapsed_s', 'mobile_utc_s')):
        raise ValueError('UTC_ANCHOR_TIME_INVALID')
    if any(b['dat_s'] <= a['dat_s'] or b['mobile_elapsed_s'] <= a['mobile_elapsed_s']
           or b['mobile_utc_s'] <= a['mobile_utc_s'] for a,b in zip(anchors, anchors[1:])):
        raise ValueError('UTC_ANCHOR_ORDER_OR_RESET')
    lo,hi = anchors[0]['dat_s'], anchors[-1]['dat_s']
    if hi-lo < 60:
        raise ValueError('UTC_CALIBRATION_SPAN_SHORT')
    offsets = [a['mobile_utc_s']-a['dat_s'] for a in anchors]
    offset = statistics.median(offsets)
    errors = [abs(t-offset) for t in offsets]
    rate = (anchors[-1]['mobile_utc_s']-anchors[0]['mobile_utc_s'])/(hi-lo)
    if abs(rate-1) > .001 or max(errors) > .25 or _percentile(errors,.95) > .08:
        raise ValueError('UTC_CLOCK_UNSTABLE')
    thirds = [[a['mobile_utc_s']-a['dat_s'] for a in anchors
               if lo+k*(hi-lo)/3 <= a['dat_s'] <= lo+(k+1)*(hi-lo)/3] for k in range(3)]
    if any(len(part)<4 for part in thirds):
        raise ValueError('UTC_CALIBRATION_COVERAGE_INSUFFICIENT')
    holdout = _percentile([abs(t-statistics.median(thirds[0])) for t in thirds[2]],.95)
    if holdout > .08:
        raise ValueError('UTC_HOLDOUT_FAILED')
    return {'offset_s':offset, 'dat_span_s':[lo,hi], 'anchor_count':len(anchors),
            'offset_p95_s':_percentile(errors,.95), 'offset_max_s':max(errors),
            'late_holdout_p95_s':holdout, 'rate_ratio':rate,
            'uncertainty_s':.5, 'uncertainty_scope':'log alignment only',
            'sensor_sampling_offset':'unverified', 'external_utc_accuracy':'unverified'}


def _point(db, record_id, *, aircraft):
    column = 'log_elapsed_s' if aircraft else 'flight_elapsed_s'
    source=db.execute('SELECT common_run_id FROM source_record WHERE source_record_id=?',(record_id,)).fetchone()
    if source is None:raise ValueError('UTC_ANCHOR_RECORD_MISSING')
    rows = db.execute(f'''SELECT t.*,s.source_file_ref,s.source_input_ref
        FROM time_position t JOIN source_record s USING(source_record_id)
        WHERE t.common_run_id=? AND t.source_record_id=? AND t.{column} IS NOT NULL
        AND t.latitude_deg IS NOT NULL AND t.longitude_deg IS NOT NULL''',(source[0],record_id)).fetchall()
    if len(rows) != 1:
        raise ValueError('UTC_ANCHOR_RECORD_AMBIGUOUS')
    return rows[0]


def _clock(db, basis_id):
    row = db.execute('SELECT definition_json,uncertainty_json FROM value_basis WHERE basis_id=?',
                     (basis_id,)).fetchone()
    definition,uncertainty = json.loads(row[0]), json.loads(row[1] or '{}')
    clock = uncertainty.get('clock',{}).get('id','')
    if not clock.startswith('dji.mavic_air2.dat.'):
        raise ValueError('UTC_DAT_CLOCK_REQUIRED')
    return (clock, definition['scope']['segment'], definition['origin_counter'])


def _serials(db, run):
    return {r[0] for r in db.execute('SELECT serial_number FROM aircraft WHERE common_run_id=? AND serial_number IS NOT NULL',(run,))}


def _finalize_derived_runs(db, plans, counts):
    """Give each changed projection its own run identity and retain its parent."""
    # App audit tables reference the global source ID; their run-leading
    # indexes do not support parent FK checks during projection rebinding.
    for table in ('dji_fly_run_record','dji_fly_diagnostic'):
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():
            db.execute(f'CREATE INDEX IF NOT EXISTS ix_{table}_source_ref ON {table}(source_record_id)')
    db.execute('PRAGMA defer_foreign_keys=ON')
    versions=[]
    for run in {p['common_run_id'] for p in plans}:
        old=dict(db.execute('SELECT * FROM common_run WHERE common_run_id=?',(run,)).fetchone())
        manifest=json.loads(old['source_manifest_json'])
        previous=manifest.get('post_normalization',{})
        ids=[c['basis_id'] for c,p in zip(counts,plans) if p['common_run_id']==run]
        stage={'rule':RULE,'source_common_run_id':run,
            'original_normalization_version':previous.get('original_normalization_version',old['normalization_version']),
            'original_config_hash':previous.get('original_config_hash',old['config_hash']),
            'alignment_basis_ids':ids}
        new_run=hashlib.sha256(_json(stage).encode()).hexdigest()
        manifest['post_normalization']=stage
        new={**old,'common_run_id':new_run,
             'normalization_version':stage['original_normalization_version']+'+terminal_utc.v1',
             'config_hash':hashlib.sha256(_json(stage).encode()).hexdigest(),
             'source_manifest_json':_json(manifest),
             'started_at_utc':datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00','Z'),
             'finished_at_utc':datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00','Z')}
        db.execute(f"INSERT INTO common_run ({','.join(new)}) VALUES ({','.join('?' for _ in new)})",tuple(new.values()))
        for table in TABLES:
            if table == 'value_basis':
                # Definitions remain byte-for-byte unchanged. Reinsert their
                # ownership in the derived projection; never disable the
                # canonical trigger that forbids definition updates.
                db.execute('CREATE TEMP TABLE utc_basis_ownership AS SELECT * FROM value_basis WHERE common_run_id=?',(run,))
                db.execute('DELETE FROM value_basis WHERE common_run_id=?',(run,))
                columns=[r[1] for r in db.execute('PRAGMA table_info(value_basis)')]
                expressions=["?" if col=='common_run_id' else col for col in columns]
                db.execute(f"INSERT INTO value_basis ({','.join(columns)}) SELECT {','.join(expressions)} FROM utc_basis_ownership",(new_run,))
                db.execute('DROP TABLE utc_basis_ownership')
            else:
                db.execute(f'UPDATE {table} SET common_run_id=? WHERE common_run_id=?',(new_run,run))
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='dji_fly_flight_candidate' AND type='table'").fetchone():
            db.execute('UPDATE dji_fly_flight_candidate SET flight_common_run_id=? WHERE flight_common_run_id=?',(new_run,run))
        db.execute('DELETE FROM common_run WHERE common_run_id=?',(run,))
        versions.append({'source_common_run_id':run,'derived_common_run_id':new_run})
    return versions


def _review(air, mobile, review_dir):
    review_dir=Path(review_dir)
    review=json.loads((review_dir/'report.json').read_text(encoding='utf8'))
    plans=[]
    for entry in review['review_summary']:
        raw=json.loads((review_dir/f"anchors_air{entry['air_session']}_{next(p['mobile_run'] for p in review['pairs'] if p['air_session']==entry['air_session'] and p.get('kept_matches',0))}.json").read_text(encoding='utf8'))
        excluded=set()
        for i,(a,b) in enumerate(zip(raw,raw[1:])):
            if b['mobile_elapsed_s'] <= a['mobile_elapsed_s']:
                excluded.update((i,i+1))
        if len(excluded) != entry['order_anomaly_anchor_exclusions']:
            raise ValueError('UTC_REVIEW_EXCLUSIONS_CHANGED')
        anchors=[a for i,a in enumerate(raw) if i not in excluded]
        if len(anchors) != entry['remaining_anchors']:
            raise ValueError('UTC_REVIEW_ANCHOR_COUNT_CHANGED')
        sources=set(); terminal_runs=set(); clocks=set(); height_comparisons=0
        for anchor in anchors:
            a=_point(air,anchor['air_ref'],aircraft=True)
            m=_point(mobile,anchor['mobile_ref'],aircraft=False)
            if a['log_elapsed_s'] != anchor['dat_s'] or m['flight_elapsed_s'] != anchor['mobile_elapsed_s'] or m['sample_time_utc_s'] != anchor['mobile_utc_s']:
                raise ValueError('UTC_ANCHOR_SOURCE_CHANGED')
            if (round(a['latitude_deg'],8),round(a['longitude_deg'],8)) != (round(m['latitude_deg'],8),round(m['longitude_deg'],8)):
                raise ValueError('UTC_ANCHOR_POSITION_MISMATCH')
            if a['height_m'] is not None and m['height_m'] is not None:
                height_comparisons += 1
                if abs(a['height_m']-m['height_m'])>.2:
                    raise ValueError('UTC_ANCHOR_HEIGHT_MISMATCH')
            link=json.loads(m['quality_json']).get('clock_link',{})
            if link.get('association_role') != 'osd_custom_cycle' or link.get('osd_record_id') != anchor['mobile_ref'] or link.get('sample_time_utc_s') != m['sample_time_utc_s']:
                raise ValueError('UTC_TERMINAL_CYCLE_UNVERIFIED')
            sources.add((a['common_run_id'],a['source_file_ref']))
            terminal_runs.add(m['common_run_id']); clocks.add(_clock(air,a['time_basis_id']))
        if len(sources)!=1 or len(terminal_runs)!=1 or len(clocks)!=1:
            raise ValueError('UTC_CROSS_FILE_OR_CLOCK_ANCHORS')
        if height_comparisons < .9*len(anchors):
            raise ValueError('UTC_HEIGHT_CROSSCHECK_INSUFFICIENT')
        run,file_ref=next(iter(sources)); mobile_run=next(iter(terminal_runs))
        ar=air.execute('SELECT case_ref,plugin_id,normalization_version FROM common_run WHERE common_run_id=?',(run,)).fetchone()
        mr=mobile.execute('SELECT case_ref,normalization_version FROM common_run WHERE common_run_id=?',(mobile_run,)).fetchone()
        if ar['case_ref'] != mr['case_ref'] or ar['plugin_id'] != 'dji.mavic_air2.aircraft' or mr['normalization_version'] != 'dji_fly.binary_v14.normalization.7':
            raise ValueError('UTC_CASE_OR_PROFILE_MISMATCH')
        if ar['normalization_version'] not in ('dji.mavic_air2.aircraft.normalization.v11',
                                               'dji.mavic_air2.aircraft.normalization.v12'):
            raise ValueError('UTC_AIRCRAFT_NORMALIZATION_PROFILE_UNVERIFIED')
        serials=_serials(air,run)
        if len(serials)!=1 or serials != _serials(mobile,mobile_run):
            raise ValueError('UTC_AIRCRAFT_IDENTITY_MISMATCH')
        plan=assess_anchors(anchors)
        plan.update(rule=RULE,common_run_id=run,source_file_ref=file_ref.hex(),
                    clock=list(next(iter(clocks))),terminal_common_run_id=mobile_run,
                    anchors=anchors,height_comparisons=height_comparisons,
                    excluded_anchor_refs=[raw[i] for i in sorted(excluded)],
                    status='estimated',utc_origin='CUSTOM app update clock',extrapolation=False)
        plans.append(plan)
    if not plans:
        raise ValueError('UTC_REVIEW_EMPTY')
    for i,a in enumerate(plans):
        for b in plans[i+1:]:
            if (a['common_run_id'],a['source_file_ref'],a['clock']) == (b['common_run_id'],b['source_file_ref'],b['clock']) and max(a['dat_span_s'][0],b['dat_span_s'][0]) <= min(a['dat_span_s'][1],b['dat_span_s'][1]):
                raise ValueError('UTC_ALIGNMENT_INTERVALS_OVERLAP')
    return plans


def publish_verified_terminal_utc(aircraft_common, terminal_common, review_dir, destination, *, progress=None):
    """Revalidate an explicit reviewed plan and publish a new, combined COMMON DB.

    Old mobile runs are not imported. Original aircraft rows outside the reviewed
    intervals retain their relative clocks. Source DBs and JSONL remain intact.
    """
    destination=Path(destination).resolve()
    if destination.exists() or destination in (Path(aircraft_common).resolve(),Path(terminal_common).resolve()):
        raise FileExistsError('UTC destination must be a new file')
    with closing(_open(aircraft_common)) as air, closing(_open(terminal_common)) as mobile:
        source_versions=(air.execute('PRAGMA data_version').fetchone()[0],mobile.execute('PRAGMA data_version').fetchone()[0])
        if progress:progress('Revalidating reviewed source anchors')
        plans=_review(air,mobile,review_dir)
        destination.parent.mkdir(parents=True,exist_ok=True)
        handle,name=tempfile.mkstemp(prefix='.mavic-utc-',suffix='.db',dir=destination.parent)
        os.close(handle); temporary=Path(name)
        try:
            with closing(sqlite3.connect(temporary,uri=True)) as db:
                mobile.backup(db)
                db.row_factory=sqlite3.Row
                db.execute('PRAGMA cache_size=-131072')
                # Isolated unpublished bulk copy: validate all FKs below before
                # enabling enforcement for the alignment transaction.
                db.execute('PRAGMA foreign_keys=OFF')
                db.execute('ATTACH DATABASE ? AS original',(Path(aircraft_common).resolve().as_uri()+'?mode=ro',))
                db.execute('BEGIN IMMEDIATE')
                # Keep existing app artifacts; replace only the old FlightRecord
                # projections with the newly verified terminal runs.
                runs=[r[0] for r in air.execute("SELECT common_run_id FROM common_run WHERE parser_version NOT LIKE 'dji_fly.binary_v14.%'")]
                for table in ('common_run',)+TABLES:
                    if progress:progress('Copying '+table)
                    columns=[r[1] for r in db.execute(f'PRAGMA table_info({table})')]
                    # INTEGER domain primary keys are regenerated when merging.
                    columns=[col for col in columns if not (col.endswith('_id') and next(r[2] for r in db.execute(f'PRAGMA table_info({table})') if r[1]==col)=='INTEGER')]
                    names=','.join(columns)
                    placeholders=','.join('?' for _ in runs)
                    # Almost the whole acquisition is retained. Read in physical
                    # order once instead of random hash-index reads per run.
                    db.execute(f'INSERT INTO {table} ({names}) SELECT {names} FROM original.{table} NOT INDEXED WHERE common_run_id IN ({placeholders})',runs)
                for table in ('dji_fly_analytics_observation','dji_fly_analytics_clock_evidence'):
                    ddl=air.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone()
                    if ddl is None:continue
                    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone() is None:
                        db.execute(ddl[0])
                    db.execute(f'''INSERT INTO {table} SELECT a.* FROM original.{table} a
                        WHERE EXISTS (SELECT 1 FROM source_record s WHERE s.source_record_id=a.source_record_id)''')
                candidate_ddl=air.execute("SELECT sql FROM sqlite_master WHERE name='dji_fly_flight_candidate' AND type='table'").fetchone()
                if candidate_ddl is not None:
                    db.execute(candidate_ddl[0])
                    def fingerprint(row):
                        manifest=json.loads(row['source_manifest_json'])
                        return row['source_input_ref'],_json(manifest['files'])
                    new_runs={fingerprint(row):row['common_run_id'] for row in mobile.execute('SELECT * FROM common_run')}
                    for candidate in air.execute('SELECT * FROM dji_fly_flight_candidate'):
                        old=candidate['flight_common_run_id']
                        old_run=air.execute('SELECT * FROM common_run WHERE common_run_id=?',(old,)).fetchone()
                        current=old if old in runs else new_runs.get(fingerprint(old_run))
                        if current is None:raise ValueError('UTC_ARTIFACT_CANDIDATE_REPLACEMENT_MISSING')
                        basis=json.loads(candidate['basis_json'])
                        basis['previous_flight_common_run_id']=old
                        basis['projection_replacement']='same input and original/prepared hashes; candidate only'
                        db.execute('INSERT INTO dji_fly_flight_candidate VALUES (?,?,?,?)',
                                   (candidate['source_record_id'],current,candidate['relation'],_json(basis)))
                if db.execute('PRAGMA foreign_key_check').fetchone() is not None:
                    raise ValueError('UTC_BULK_COPY_FOREIGN_KEY_FAILURE')
                db.commit();db.execute('PRAGMA foreign_keys=ON');db.execute('BEGIN IMMEDIATE')
                counts=[]
                clock_cache={}
                for plan in plans:
                    if progress:progress('Applying bounded link '+str(plan['dat_span_s']))
                    digest=hashlib.sha256(_json(plan).encode()).hexdigest()
                    basis=f'{RULE}:{digest}';run=plan['common_run_id']
                    db.execute('INSERT INTO value_basis (basis_id,common_run_id,basis_kind,basis_key,unit,time_basis,definition_json,uncertainty_json) VALUES (?,?,?,?,?,?,?,?)',
                               (basis,run,'time',basis,'s','UTC',_json(plan),_json({k:plan[k] for k in ('uncertainty_s','uncertainty_scope','sensor_sampling_offset','external_utc_accuracy')})))
                    lo,hi=plan['dat_span_s']; file_ref=bytes.fromhex(plan['source_file_ref'])
                    candidates=db.execute('''SELECT t.source_record_id,t.log_elapsed_s,t.time_basis_id FROM time_position t
                        JOIN source_record s USING(source_record_id) WHERE t.common_run_id=? AND s.source_file_ref=?
                        AND t.log_elapsed_s BETWEEN ? AND ?''',(run,file_ref,lo,hi)).fetchall()
                    times={}
                    for r in candidates:
                        if r['time_basis_id'] not in clock_cache:
                            clock_cache[r['time_basis_id']]=list(_clock(db,r['time_basis_id']))
                        if clock_cache[r['time_basis_id']] != plan['clock']:continue
                        old=times.setdefault(r['source_record_id'],r['log_elapsed_s'])
                        if old != r['log_elapsed_s']:raise ValueError('UTC_RECORD_RELATIVE_TIME_AMBIGUOUS')
                    session_key=f'{RULE}:{digest}'
                    for table,column,pk in (('time_position','sample_time_utc_s','position_id'),('behavior','sample_time_utc_s','behavior_id'),('control','event_time_utc_s','control_id')):
                        for record_id,elapsed in times.items():
                            for r in db.execute(f'SELECT {pk},time_basis_id,{column},quality_json,session_key FROM {table} WHERE common_run_id=? AND source_record_id=?',(run,record_id)).fetchall():
                                if r[column] is not None:
                                    raise ValueError('UTC_EXISTING_ASSIGNMENT_CONFLICT')
                                quality=json.loads(r['quality_json'])
                                quality['utc_alignment']={'rule':RULE,'status':'estimated','basis_id':basis,
                                    'original_time_basis_id':r['time_basis_id'],'original_log_elapsed_s':elapsed,
                                    'original_session_key':r['session_key'],
                                    'utc_origin':'CUSTOM app update clock','uncertainty_s':plan['uncertainty_s'],
                                    'sensor_sampling_offset':'unverified','external_utc_accuracy':'unverified'}
                                db.execute(f'UPDATE {table} SET {column}=?,time_basis_id=?,quality_json=?,session_key=? WHERE {pk}=?',
                                           (elapsed+plan['offset_s'],basis,_json(quality),session_key,r[pk]))
                    counts.append({'basis_id':basis,'source_records':len(times),'dat_span_s':plan['dat_span_s'],
                                   'anchors':len(plan['anchors']),'source_file_ref':plan['source_file_ref']})
                if progress:progress('Finalizing derived run identities')
                versions=_finalize_derived_runs(db,plans,counts)
                if db.execute('PRAGMA foreign_key_check').fetchone() is not None:
                    raise ValueError('UTC_OUTPUT_FOREIGN_KEY_FAILURE')
                db.commit()
                if db.execute('PRAGMA quick_check').fetchone()[0]!='ok':
                    raise ValueError('UTC_OUTPUT_INTEGRITY_FAILURE')
            # Hard-link publication refuses an existing destination atomically.
            if source_versions != (air.execute('PRAGMA data_version').fetchone()[0],mobile.execute('PRAGMA data_version').fetchone()[0]):
                raise ValueError('UTC_SOURCE_DATABASE_CHANGED_DURING_PUBLICATION')
            os.link(temporary,destination)
            return {'rule':RULE,'destination':str(destination),'alignments':counts,
                    'derived_runs':versions,
                    'source_records_aligned':sum(c['source_records'] for c in counts),
                    'source_databases_modified':False,'status':'published'}
        finally:
            temporary.unlink(missing_ok=True)


def main():
    import argparse
    import sys
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--aircraft-common',type=Path,required=True)
    parser.add_argument('--terminal-common',type=Path,required=True)
    parser.add_argument('--review-dir',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    print(_json(publish_verified_terminal_utc(args.aircraft_common,args.terminal_common,args.review_dir,args.output,
               progress=lambda message:print(message,file=sys.stderr,flush=True))))


if __name__=='__main__':main()
