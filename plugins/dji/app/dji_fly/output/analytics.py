"""Evidence-bound analytics observations; time-range matches remain candidates."""
from __future__ import annotations

import hashlib
import json
import math
import shutil
import sqlite3
import tempfile
from datetime import datetime, timezone
from collections import Counter
from contextlib import closing
from pathlib import Path

from plugins.dji.common_db_schema import migrate_common_db
from ..flightrecord.identity import PRODUCT_NAMES
from .common_db import _common, _json, _stamp
from .observations import ensure_observation_schema

VERSION = 'dji_fly.analytics.2'
SENTINELS = {'', '0', '-1', 'none', 'null', 'novalue', 'unknown', 'undefined'}
REQUESTS = {'DJIFLY_takeoff_btn', 'DJIFLY_landing_btn'}
ACTIONS = {'DJIFLY_takeoff_success', 'DJIFLY_landing_success', 'DJIFLY_photo_start',
           'DJIFLY_video_start', 'DJIFLY_video_end', 'DJIFLY_rth_start'}


def identifier(value):
    if value is None or isinstance(value, (dict,list,bool)):
        return None
    return None if str(value).strip().lower() in SENTINELS else str(value)


def epoch_ms(value):
    if type(value) not in (int,float) or not math.isfinite(value):
        return None
    seconds=value/1000
    return seconds if 946684800 <= seconds <= 4102444800 else None


def temporal_evidence(message, reported_utc):
    """Retain firmware clocks separately; their units/timezone are unverified."""
    value=message.get('eventvalue',{})
    if isinstance(value,str):
        try:value=json.loads(value)
        except (ValueError,TypeError):value={}
    if not isinstance(value,dict):value={}
    wall=value.get('fw_time_str');date=None
    if isinstance(wall,str):
        try:date=datetime.strptime(wall,'%Y%m%d%H%M%S').date()
        except ValueError:pass
    conflict=(date is not None and reported_utc is not None
              and abs((datetime.fromtimestamp(reported_utc,timezone.utc).date()-date).days)>1)
    return {'app_recorded_utc_s':reported_utc,
            'firmware_boot_index':value.get('fw_boot_index'),
            'firmware_boot_time_raw':value.get('fw_boot_time'),
            'firmware_wallclock_raw':wall,
            'firmware_timezone':'unverified','firmware_boot_unit':'unverified',
            'occurrence_utc_s':None,'large_date_disagreement':conflict}


def _safe(value):
    if isinstance(value,bytes): return {'bytes_hex':value.hex()}
    if isinstance(value,dict): return {str(k):_safe(v) for k,v in value.items()}
    if isinstance(value,(list,tuple)): return [_safe(v) for v in value]
    if isinstance(value,float) and not math.isfinite(value): return {'nonfinite':str(value)}
    return value


def _snapshots(evidence_db, target):
    with closing(sqlite3.connect(evidence_db)) as db:
        rows=db.execute('''SELECT f.logical_path,t.content_hash_snapshot FROM target_file t
                           JOIN file_entry f ON f.file_entry_id=t.file_entry_id WHERE t.target_id=?''',
                        (target.target_id.bytes,)).fetchall()
    # All files for this input are below the same extraction root. Derive the
    # root using the main file's registered logical path, never a guessed path.
    main=next(path for path,digest in rows if digest==target.sha256 and Path(path).name==target.path.name)
    root=target.path
    for _ in Path(main).parts: root=root.parent
    snapshot={root/path:digest for path,digest in rows}
    for path,digest in snapshot.items():
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=digest:
            raise ValueError('analytics evidence snapshot changed')
    for suffix in ('-wal','-shm'):
        sidecar=Path(str(target.path)+suffix)
        if sidecar.is_file() and sidecar not in snapshot:
            raise ValueError('unregistered analytics SQLite companion')
    return snapshot


def read_analytics(target,evidence_db):
    try:
        import msgpack
    except ImportError as exc:
        raise RuntimeError('install the msgpack analytics dependency') from exc
    snapshot=_snapshots(evidence_db,target)
    with tempfile.TemporaryDirectory(prefix='dji-analytics-') as directory:
        work=Path(directory)/target.path.name
        for path,digest in snapshot.items():
            copy=work.parent/path.name
            shutil.copyfile(path,copy)
            if hashlib.sha256(copy.read_bytes()).hexdigest()!=digest:
                raise ValueError('analytics SQLite working copy differs from evidence')
        _snapshots(evidence_db,target)
        with closing(sqlite3.connect(f'{work.as_uri()}?mode=ro',uri=True)) as db:
            table='com_dji_analytics' if target.platform=='android' else 'com_uav_analytics'
            columns={r[1].lower() for r in db.execute(f'PRAGMA table_info({table})')}
            if not {'timestamp','message'} <= columns:
                raise ValueError('unsupported analytics SQLite schema')
            for rowid,stamp,blob in db.execute(f'SELECT rowid,Timestamp,Message FROM {table} ORDER BY rowid'):
                error=None; item={}; value={}
                raw=blob if isinstance(blob,bytes) else _json(_safe(blob)).encode('utf-8')
                try:
                    if not isinstance(blob,bytes): raise ValueError('analytics Message is not a BLOB')
                    item=msgpack.unpackb(blob,raw=False,strict_map_key=False)
                    if not isinstance(item,dict): raise ValueError('analytics message is not a map')
                    value=item.get('eventvalue',{})
                    if isinstance(value,str): value=json.loads(value)
                    if not isinstance(value,dict): raise ValueError('analytics eventvalue is not a map')
                except (ValueError,TypeError,UnicodeError, msgpack.exceptions.UnpackException):
                    error='MESSAGE_DECODE_FAILED'
                    item={};value={}
                event=item.get('type') if isinstance(item.get('type'),str) else None
                model=PRODUCT_NAMES.get(value.get('device_type')) if type(value.get('device_type')) is int else None
                if model is None and isinstance(value.get('device_type'),str) and value['device_type'].isdigit():
                    model=PRODUCT_NAMES.get(int(value['device_type']))
                yield {'rowid':rowid,'table':table,'db_timestamp':stamp,'message':_safe(item),
                       'temporal_evidence':temporal_evidence(item,epoch_ms(value.get('localtime'))),
                       'payload_sha256':hashlib.sha256(raw).hexdigest(),'error':error,
                       'raw_payload_hex':raw.hex() if error else None,'event':event,'model':model,
                       'db_message':_safe(blob) if error else None,
                       'epoch_s':epoch_ms(value.get('localtime')),
                       'flight_uid':identifier(value.get('flight_uid')),
                       'app_session_id':identifier(item.get('sessionid')),
                       'event_id':identifier(item.get('reportid'))}
    _snapshots(evidence_db,target)


def publish_analytics(common_path,jsonl_path,target,run_id,evidence_db, *,
                      model_filter=None, utc_window=None):
    """Store all source rows; map only explicit observed event names.

    App-reported success is an action observation, not independently verified
    execution. No request-response link or flight session is fabricated.
    """
    if model_filter is not None and model_filter not in PRODUCT_NAMES.values():
        raise ValueError('unvalidated analytics model selection')
    if utc_window is not None:
        if (len(utc_window) != 2 or any(type(t) not in (int,float) or not math.isfinite(t) for t in utc_window)
                or utc_window[0] >= utc_window[1]):
            raise ValueError('analytics UTC selection must be a finite increasing interval')
    selection = {'model': model_filter, 'utc_window_half_open': utc_window}
    jsonl_path.parent.mkdir(parents=True,exist_ok=True)
    if jsonl_path.exists(): raise FileExistsError(jsonl_path)
    with closing(sqlite3.connect(common_path)) as db:
        db.execute('PRAGMA foreign_keys=ON')
        migrate_common_db(db); ensure_observation_schema(db)
        db.execute('''CREATE TABLE IF NOT EXISTS dji_fly_analytics_observation (
            source_record_id TEXT PRIMARY KEY REFERENCES source_record(source_record_id),
            payload_sha256 TEXT NOT NULL, event_name TEXT, model TEXT, flight_uid TEXT,
            app_session_id TEXT, event_id TEXT, decode_error TEXT, snapshot_json TEXT NOT NULL) STRICT''')
        db.execute('''CREATE TABLE IF NOT EXISTS dji_fly_flight_candidate (
            source_record_id TEXT NOT NULL REFERENCES source_record(source_record_id),
            flight_common_run_id TEXT NOT NULL REFERENCES common_run(common_run_id),
            relation TEXT NOT NULL CHECK(relation='candidate_only'), basis_json TEXT NOT NULL,
            PRIMARY KEY(source_record_id,flight_common_run_id)) STRICT''')
        db.execute('''CREATE TABLE IF NOT EXISTS dji_fly_analytics_clock_evidence (
            source_record_id TEXT PRIMARY KEY REFERENCES source_record(source_record_id),
            evidence_json TEXT NOT NULL CHECK(json_valid(evidence_json))) STRICT''')
        db.commit(); db.execute('BEGIN IMMEDIATE')
        runs={}; counts=Counter(); errors=Counter(); count=0; excluded=0; date_conflicts=0
        # CUSTOM range is observed UTC. Model+range alone is insufficient to
        # identify one physical aircraft or a request/response pair.
        flights=db.execute('''SELECT r.common_run_id,json_extract(r.source_manifest_json,'$.producer.verified_model'),
                   MIN(t.sample_time_utc_s),MAX(t.sample_time_utc_s) FROM common_run r
                   JOIN time_position t USING(common_run_id) WHERE t.observation_role='custom_clock'
                   AND r.case_ref=? GROUP BY r.common_run_id''',(target.case_id.bytes,)).fetchall()
        temporary=jsonl_path.with_suffix(jsonl_path.suffix+'.tmp')
        try:
            with temporary.open('x',encoding='utf-8') as out:
                for row in read_analytics(target,evidence_db):
                    if ((model_filter is not None and row['model'] != model_filter)
                            or (utc_window is not None and (row['epoch_s'] is None
                                or not utc_window[0] <= row['epoch_s'] < utc_window[1]))):
                        excluded += 1
                        continue
                    model=row['model']; key='artifact'
                    if key not in runs:
                        common_id=str(run_id);runs[key]=common_id
                        # Keep one COMMON run per Evidence attempt. The engine
                        # treats sibling model runs sharing that attempt as retries.
                        plugin='dji_fly.app'
                        manifest={'inputs':{str(target.input_id):{'platform':target.platform}},
                                  'files':{str(target.file_id):target.sha256},
                                  'producer':{'plugin_id':'dji_fly.app','artifact':'analytics',
                                              'model_basis':'per-record eventvalue.device_type',
                                              'flight_association':'candidate_only'},
                                  'selection':selection}
                        _common(db,'common_run',('common_run_id','case_ref','plugin_id','manufacturer',
                            'parser_version','mapping_version','normalization_version','schema_version','config_hash',
                            'run_status','started_at_utc','source_manifest_json','source_input_ref','source_parse_run_id'),
                            (common_id,target.case_id.bytes,plugin,'DJI',VERSION,VERSION,VERSION,'common.v5',
                             hashlib.sha256(_json(manifest).encode()).hexdigest(),'RUNNING',_stamp(),_json(manifest),target.input_id.bytes,run_id.bytes))
                        _common(db,'value_basis',('basis_id','common_run_id','basis_kind','basis_key','unit','time_basis','definition_json'),
                                (common_id+':utc',common_id,'time','analytics_localtime','s','UTC',_json({'source':'eventvalue.localtime','unit':'Unix epoch milliseconds','clock_accuracy':'unverified'})))
                    common_id=runs[key];counts[key]+=1;errors[key]+=bool(row['error'])
                    rid=hashlib.sha256(f'{run_id}:{target.sha256}:{row["table"]}:{row["rowid"]}'.encode()).hexdigest()
                    row.update(source_record_id=rid,common_run_id=common_id)
                    locator={'table':row['table'],'rowid':row['rowid'],'message_sha256':row['payload_sha256']}
                    _common(db,'source_record',('source_record_id','common_run_id','source_input_ref','source_file_ref','platform',
                             'record_kind','record_locator','source_sequence','record_identity_key'),
                             (rid,common_id,target.input_id.bytes,target.file_id.bytes,target.platform,'app_analytics',_json(locator),count,
                              f'{target.sha256}:{row["table"]}:{row["rowid"]}'))
                    db.execute('INSERT INTO dji_fly_analytics_observation VALUES (?,?,?,?,?,?,?,?,?)',
                               (rid,row['payload_sha256'],row['event'],model,row['flight_uid'],row['app_session_id'],row['event_id'],row['error'],_json(row)))
                    temporal=row['temporal_evidence'];date_conflicts+=temporal['large_date_disagreement']
                    db.execute('INSERT INTO dji_fly_analytics_clock_evidence VALUES (?,?)',(rid,_json(temporal)))
                    quality=_json({'event_semantics':'app_reported','flight_link':'unassigned','request_response_link':'unassigned',
                                   'request_semantics':'button_interaction_not_transmission',
                                   'raw_result_codes':'preserved_without_success_failure_interpretation'})
                    base=(common_id,rid,0,target.file_id.bytes,_json(locator),quality)
                    cols=('common_run_id','source_record_id','occurrence','evidence_file_id','source_location','quality_json')
                    if row['epoch_s'] is not None:
                        _common(db,'time_position',cols+('observation_role','time_basis_id','sample_time_utc_s'),
                                base+('analytics_clock',common_id+':utc',row['epoch_s']))
                    if not row['error'] and row['event'] in REQUESTS | ACTIONS:
                        request=row['event'] in REQUESTS
                        _common(db,'control',cols+('observation_role','event_role','request_command','flight_action','control_source','time_basis_id','event_time_utc_s'),
                                base+('app_analytics','request' if request else 'action',row['event'] if request else None,
                                      row['event'] if not request else None,'app_analytics',common_id+':utc' if row['epoch_s'] is not None else None,row['epoch_s']))
                    if model and row['epoch_s'] is not None and not temporal['large_date_disagreement']:
                        for flight,fmodel,start,end in flights:
                            if fmodel==model and start is not None and start-5<=row['epoch_s']<=end+5:
                                db.execute('INSERT INTO dji_fly_flight_candidate VALUES (?,?,?,?)',(rid,flight,'candidate_only',
                                    _json({'model':model,'custom_start_utc_s':start,'custom_end_utc_s':end,'margin_s':5,'physical_aircraft_identity':'unverified'})))
                    out.write(_json(row)+'\n');count+=1
            for key,common_id in runs.items():
                db.execute('UPDATE common_run SET run_status=?,finished_at_utc=? WHERE common_run_id=?',('PARTIAL' if errors[key] else 'SUCCEEDED',_stamp(),common_id))
                db.execute('INSERT INTO dji_fly_diagnostic(common_run_id,stage,reason_code,detail_json) VALUES (?,?,?,?)',
                           (common_id,'summary','ANALYTICS_COVERAGE',_json({'records':counts[key],'decode_errors':errors[key],'flight_link':'candidate_only',
                            'selection':selection,'excluded_by_selection':excluded,
                            'firmware_large_date_disagreements':date_conflicts,
                            'occurrence_time':'unverified; app timestamps are reporting observations'})))
            temporary.replace(jsonl_path)
            db.commit()
        finally:
            if temporary.exists(): temporary.unlink()
    return count
