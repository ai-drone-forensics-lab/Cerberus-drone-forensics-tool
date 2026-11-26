#!/usr/bin/env python3
# Development harness for Atom2 raw parsing (stage 1).
# For each test set fixture: build ParsingTargets from evidence_detected.db (profile_key filled as the engine's
# detection leaves it, see engine_targets.py), parse every READY target twice and check
#   - the record_ref / parsed_snapshot contract of Notion "JSONL 필드" (cerberus.mapped.v4), checked here on its own,
#   - per profile: field lists and types copied from Notion "Atom2 > 1. 원본 파싱 규칙" (kept here, separate from
#     parsing/aircraft.py), and every value re-read from the original bytes at the record's locator,
#   - the fields that Notion "Atom2 > 2. 공통 항목 매핑 규칙" maps for the aircraft.
#
#   python plugins/potensic_atom2/tests/parsing_harness.py --testset <atom2 테스트셋> [--fixture aircraft-002] [--report out.md]
import argparse
import base64
import binascii
import collections
import json
import os
import re
import sqlite3
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'plugins'))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import damaged_checks  # noqa: E402
import terminal_checks  # noqa: E402
from notion_terminal import MAPPING_FIELDS as TERMINAL_MAPPING_FIELDS  # noqa: E402
from engine_targets import detected_db  # noqa: E402
from potensic_atom2.parsing import ParseFailed, parse_target, targets_from_db  # noqa: E402

FIXTURES = {'aircraft-001': 'aircraft', 'aircraft-002': 'aircraft', 'android-001': 'android', 'ios-001': 'ios'}

# ---- Notion "JSONL 필드" ----
REF_KEYS = {'record_id', 'source_sequence', 'parent_record_id', 'record_kind', 'structure', 'source', 'decoded',
            'decoder', 'locator_space', 'locator', 'session_id', 'boot_id', 'schema_hash', 'snapshot_id', 'snapshot'}
SOURCE_KEYS = {'source_file', 'source_sha256', 'container_path', 'container_sha256', 'member_path', 'member_sha256'}
SNAP_KEYS = {'fields', 'captures', 'auxiliary', 'context_inputs', 'parse_status', 'errors'}
FIELD_KEYS = {'field_path', 'value_type', 'field_status', 'presence', 'value_encoding', 'value', 'locator',
              'source_semantics', 'parent_ref', 'array_index', 'error_refs'}
ISSUE_KEYS = {'issue_id', 'stage', 'code', 'severity', 'message', 'record_id', 'field_path', 'locator', 'rule_id',
              'cause_issue_ids'}
ENCODINGS = {'native', 'int_decimal', 'ieee754_bits', 'binary_base64', 'component_object', 'external_ref'}
PARSE_STATUS = {'ok', 'partial', 'error', 'unsupported'}
# Spec 10.2 initial codes
SPEC_CODES = {'INPUT_NOT_FOUND', 'INPUT_ACCESS_DENIED', 'INPUT_READ_FAILED', 'UNSUPPORTED_FORMAT',
              'UNSUPPORTED_VERSION', 'PARSE_INVALID_HEADER', 'PARSE_TRUNCATED_RECORD', 'PARSE_CHECKSUM_MISMATCH',
              'NORMALIZE_FAILED', 'STORE_WRITE_FAILED', 'INTERNAL_UNEXPECTED'}
SHA = re.compile(r'^[0-9a-f]{64}$')

# ---- Notion "Atom2 > 1. 원본 파싱 규칙", section 2 ----
XML_FIELDS = {
    'tracking_config.config_name': 'str', 'tracking_config.min_resp_select': 'float',
    'tracking_config.min_resp_detect': 'float', 'tracking_config.track.init_resp_ratio': 'float',
    'tracking_config.track.min_resp_ratio': 'float', 'tracking_config.track.abs_resp_ratio': 'float',
    'tracking_config.update_template.init_resp_ratio': 'float',
    'tracking_config.update_template.min_resp_ratio': 'float',
    'tracking_config.update_template.abs_resp_ratio': 'float',
    'tracking_config.kalman_filter.observation_cov': 'float', 'tracking_config.learning_rate': 'float',
    'tracking_config.padding_size': 'float', 'tracking_config.max_lost_count': 'int',
}
YAML_FIELDS = {
    'model_parameters.config_name': 'str', 'model_parameters.backbone': 'str', 'model_parameters.neckhead': 'str',
    'model_parameters.backbone_255': 'str', 'model_parameters.backbone_127': 'str',
    'model_parameters.model_version': 'int', 'tracker_configs.window_influence': 'float',
    'tracker_configs.lr': 'float', 'tracker_configs.context_amount': 'float', 'tracker_configs.penalty_k': 'float',
    'tracker_configs.exemplar_static_ratio': 'float', 'tracker_configs.max_lost_count': 'int',
    'tracker_configs.enable_redetection': 'bool', 'tracker_configs.enable_exemplar_update': 'bool',
    'tracker_configs.kf_noise': 'int', 'tracker_configs.kf_meas_cov': 'int', 'tracker_configs.kf_cov_box_factor': 'float',
    'tracker_configs.max_predict_error': 'int', 'state_configs.ref_feat_good_thresh': 'float',
    'state_configs.ref_feat_bad_thresh': 'float', 'state_configs.ref_feat_very_bad_thresh': 'float',
    'state_configs.dnn_feat_good_thresh': 'float', 'state_configs.dnn_feat_bad_thresh': 'float',
    'state_configs.max_box_scale_factor': 'float', 'state_configs.min_box_scale_factor': 'float',
    'state_configs.min_box_size': 'int',
}
HOSTAPD_FIELDS = {
    'hostapd_rid.conf': ['country_code', 'interface', 'driver', 'ssid', 'hw_mode', 'channel', 'ieee80211n',
                         'ieee80211ac', 'ht_capab', 'macaddr_acl', 'auth_algs', 'ignore_broadcast_ssid', 'wpa',
                         'wpa_passphrase', 'wpa_key_mgmt', 'wpa_pairwise', 'rsn_pairwise', 'ctrl_interface',
                         'beacon_int', 'vendor_elements'],
    'hostapd_5G.conf': ['ctrl_interface', 'interface', 'driver', 'ssid', 'hw_mode', 'channel', 'ieee80211n',
                        'ieee80211ac', 'ht_capab', 'vht_oper_chwidth', 'vht_oper_centr_freq_seg0_idx', 'auth_algs',
                        'wpa', 'wpa_passphrase', 'wpa_key_mgmt', 'wpa_pairwise', 'rsn_pairwise'],
    'hostapd_2.4G.conf': ['ctrl_interface', 'interface', 'driver', 'ssid', 'hw_mode', 'channel', 'ieee80211n',
                          'auth_algs', 'wpa', 'wpa_passphrase', 'wpa_key_mgmt', 'wpa_pairwise', 'rsn_pairwise'],
}
SINGLE_FILES = {'fs-version', 'big_pack_md5', 'big_pack_version', 'country_code.txt', 'token', 'cellphone_id'}
NOTION_SETTINGS_PER_ACQUISITION = 190   # "현재 기체의 선택 항목은 보조설정 190개다"
REMOTE_ID = r'start_rtl8821(?:\.sh)?\s+RemoteID\s+(?P<remoteid_band>\S+)\s+(?P<remoteid_arg>\S+)'
SRT_TIME = r'^(?P<cue_start>\d{2}:\d{2}:\d{2},\d{3}) --> (?P<cue_end>\d{2}:\d{2}:\d{2},\d{3})$'
SRT_CAPTURES = ['cue_start', 'cue_end', 'H', 'D', 'HS', 'DS', 'gps_lng', 'gps_lat']
# Values quoted in the Notion rules ("현재 형식" examples and observed times).
NOTION_SRT_EXAMPLE = ('PTSC_0014.SRT', 677, 679, {'cue_start': '00:01:24,515', 'cue_end': '00:01:25,015', 'H': '4.1m',
                                                  'D': '12.3m', 'HS': '0.1m/s', 'DS': '1.5m/s',
                                                  'gps_lng': '127.187675', 'gps_lat': '37.220631'})
NOTION_MEDIA_TIME = ('/app/sd/ATOM_001/DCIM/PTSC_0005.MP4', 1791985701639)
NOTION_MP4_MTIME = {'PTSC_0005.MP4': '2026-10-14 13:53:22', 'PTSC_0014.MP4': '2026-10-14 15:48:40'}
MEDIA_COLUMNS = {'ID': 'INTEGER', 'key': 'INT', 'mtype': 'INT', 'time': 'UNSIGNED BIGINT', 'path': 'VARCHAR(255)'}
# Notion "Atom2 > 2. 공통 항목 매핑 규칙", 2. 기체: fields the mapping needs from stage 1.
MAPPING_FIELDS = {
    'aircraft.probe_result': {'remoteid_arg'},
    'aircraft.srt': {'cue_start', 'gps_lat', 'gps_lng', 'H', 'DS', 'HS'},
    'aircraft.media_db': {'key', 'path', 'mtype', 'time'},
    'aircraft.dcim_mp4': {'file_name', 'mtime'},
}


class Report:
    def __init__(self):
        self.lines = []
        self.fail = self.todo = self.ok = 0

    def row(self, fixture, check, state, expected, actual, note=''):
        if state == 'FAIL':
            self.fail += 1
        elif state == 'TODO':
            self.todo += 1
        else:
            self.ok += 1
        self.lines.append((fixture, check, state, expected, actual, note))
        print(f'{state:<5} {fixture:<13} {check:<34} expected {str(expected):<6} actual {str(actual):<6} {note}',
              flush=True)


# ---- contract ----

def check_field(f, issue_ids):
    bad = []
    if set(f) - FIELD_KEYS:
        bad.append(f'unknown keys {sorted(set(f) - FIELD_KEYS)}')
    for k in ('field_path', 'value_type', 'field_status', 'locator', 'source_semantics'):
        if k not in f:
            bad.append(f'missing {k}')
    if not isinstance(f.get('field_path'), str) or not f.get('field_path'):
        bad.append('field_path')
    if f.get('locator') is not None and not isinstance(f['locator'], dict):
        bad.append('locator type')
    if not isinstance(f.get('source_semantics'), dict):
        bad.append('source_semantics type')
    status, presence = f.get('field_status'), f.get('presence')
    if status == 'ok':
        if presence == 'present':
            enc = f.get('value_encoding')
            if enc not in ENCODINGS or 'value' not in f:
                bad.append('present without value/value_encoding')
            else:
                bad += check_encoding(enc, f['value'])
        elif presence == 'explicit_null':
            if f.get('value_encoding') != 'native' or f.get('value', 0) is not None:
                bad.append('explicit_null must be native/null')
        elif presence == 'missing':
            if 'value' in f or 'value_encoding' in f:
                bad.append('missing with value')
        else:
            bad.append(f'presence {presence!r}')
        if f.get('error_refs'):
            bad.append('error_refs on ok field')
    elif status == 'error':
        if 'value' in f or 'value_encoding' in f:
            bad.append('error field with value')
        refs = f.get('error_refs')
        if not refs or any(r not in issue_ids for r in refs):
            bad.append('error_refs do not point to parsed_snapshot.errors')
    else:
        bad.append(f'field_status {status!r}')
    return bad


def check_encoding(enc, value):
    if enc == 'native':
        if isinstance(value, bool) or value is None:
            return []
        if isinstance(value, int) and abs(value) > 2 ** 53:
            return ['native int beyond 2^53']
        if isinstance(value, list):
            return [x for v in value for x in check_encoding('native', v)]
        return [] if isinstance(value, (int, float, str, dict)) else [f'native {type(value).__name__}']
    if enc == 'int_decimal':
        return [] if isinstance(value, str) and re.fullmatch(r'-?\d+', value) else ['int_decimal value']
    if enc == 'binary_base64':
        try:
            base64.b64decode(value, validate=True)
            return []
        except (binascii.Error, TypeError):
            return ['binary_base64 value']
    if enc == 'ieee754_bits':
        return [] if isinstance(value, str) and re.fullmatch(r'[0-9a-f]{8}|[0-9a-f]{16}', value) else ['ieee754 value']
    return []


def check_record(d):
    bad = []
    for k in ('profile_id', 'profile_revision'):
        if not isinstance(d.get(k), str) or not d[k]:
            bad.append(k)
    ref, snap = d.get('record_ref', {}), d.get('parsed_snapshot', {})
    if set(ref) != REF_KEYS:
        bad.append(f'record_ref keys {sorted(set(ref) ^ REF_KEYS)}')
        return bad
    if set(snap) != SNAP_KEYS:
        bad.append(f'parsed_snapshot keys {sorted(set(snap) ^ SNAP_KEYS)}')
        return bad
    seq = ref['source_sequence']
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
        bad.append('source_sequence')
    if not isinstance(ref['record_id'], str) or not ref['record_id']:
        bad.append('record_id')
    if not isinstance(ref['record_kind'], str) or not ref['record_kind']:
        bad.append('record_kind')
    for k in ('structure',):
        if not isinstance(ref[k], dict):
            bad.append(k)
    if not isinstance(ref['locator'], dict) or not ref['locator']:
        bad.append('locator must be a non-empty object (COMMON source_record.record_locator)')
    if ref['locator_space'] not in ('source', 'decoded') or (ref['decoded'] is None and ref['locator_space'] != 'source'):
        bad.append('locator_space')
    for k in ('parent_record_id', 'session_id', 'boot_id', 'schema_hash', 'snapshot_id'):
        if ref[k] is not None and not isinstance(ref[k], str):
            bad.append(k)
    for k in ('decoded', 'decoder', 'snapshot'):
        if ref[k] is not None and not isinstance(ref[k], dict):
            bad.append(k)
    src = ref['source']
    if not isinstance(src, dict) or set(src) != SOURCE_KEYS or not src.get('source_file'):
        bad.append('source keys')
    else:
        for k in ('source_sha256', 'container_sha256', 'member_sha256'):
            if src[k] is not None and not SHA.match(src[k]):
                bad.append(k)
        if (src['container_path'] is None) != (src['member_path'] is None):
            bad.append('container_path/member_path must both be set or both null')
    if snap['parse_status'] not in PARSE_STATUS:
        bad.append('parse_status')
    for k in ('fields', 'captures', 'auxiliary', 'context_inputs', 'errors'):
        if not isinstance(snap[k], list):
            bad.append(k)
    issues = snap['errors']
    ids = [i.get('issue_id') for i in issues]
    if len(ids) != len(set(ids)):
        bad.append('duplicate issue_id')
    for i in issues:
        if set(i) - ISSUE_KEYS - {'parent_ref', 'array_index', 'observation_id'} or not ISSUE_KEYS <= set(i):
            bad.append('issue keys')
        elif i['stage'] != 'parsing' or i['severity'] not in ('info', 'warning', 'error') \
                or i['code'] not in SPEC_CODES or i['record_id'] != ref['record_id'] \
                or not isinstance(i['cause_issue_ids'], list):
            bad.append(f'issue {i.get("issue_id")}')
    values = snap['fields'] + snap['captures'] + snap['auxiliary']
    for f in values:
        bad += [f'{f.get("field_path")}: {b}' for b in check_field(f, set(ids))]
    has_err = bool(issues) or any(f.get('field_status') == 'error' for f in values)
    if (snap['parse_status'] == 'ok') == has_err:
        bad.append('parse_status disagrees with errors')
    try:
        json.dumps(d, allow_nan=False)
    except ValueError:
        bad.append('NaN/Infinity in JSON')
    return bad


# One file of these profiles is one session of the source ("Atom2 > 1. 원본 파싱 규칙": a flight log file has one
# type0 header, a PTSC subtitle file belongs to one video).
SESSION_FILE_PROFILES = {'aircraft.srt', 'android.flight_replay', 'ios.flight_log'}


# ---- independent re-reads ----

def slice_ok(raw, loc, value):
    s, e = loc.get('file_byte_start'), loc.get('file_byte_end')
    return s is not None and raw[s:e] == value.encode('utf-8')


def values_of(d, area=None):
    snap = d['parsed_snapshot']
    areas = [area] if area else ['fields', 'captures']
    return [f for a in areas for f in snap[a]]


def check_profile(key, target, recs, raw, reader, con):
    """Returns (problems, extra) comparing records of one target with Notion and the original bytes."""
    name = target.primary.logical_path.rsplit('/', 1)[-1].rsplit('!', 1)[-1]
    bad = []
    if key == 'aircraft.tracking_config_xml':
        got = {f['field_path']: f['value_type'] for d in recs for f in values_of(d, 'fields')}
        if got != XML_FIELDS:
            bad.append(f'fields/types differ from Notion: {sorted(set(got.items()) ^ set(XML_FIELDS.items()))[:3]}')
        text = raw.decode('utf-8')
        for d in recs:
            f = d['parsed_snapshot']['fields'][0]
            *parents, tag = d['record_ref']['locator']['element_path'].strip('/').split('/')
            scope = text
            for p in parents:   # narrow to the enclosing element so repeated leaf names are not mixed up
                m = re.search(rf'<{p}\b[^>]*>(.*?)</{p}>', scope, re.S)
                scope = m.group(1) if m else ''
            m = re.search(rf'<{tag}\b[^>]*>([^<]*)</{tag}>', scope)
            conv = {'int': int, 'float': float}.get(f['value_type'], str)
            if not m or conv(m.group(1)) != f['value']:
                bad.append(f'{f["field_path"]} value differs from the XML text')
    elif key == 'aircraft.tracker_yaml':
        got = {f['field_path']: f['value_type'] for d in recs for f in values_of(d, 'fields')}
        if got != YAML_FIELDS:
            bad.append(f'fields/types differ from Notion: {sorted(set(got.items()) ^ set(YAML_FIELDS.items()))[:3]}')
        lines = raw.decode('utf-8').split('\n')
        for d in recs:
            loc, f = d['record_ref']['locator'], d['parsed_snapshot']['fields'][0]
            token = lines[loc['line'] - 1][loc['column'] - 1:].split('#', 1)[0].strip()
            if yaml.safe_load(token) != f['value'] or type(yaml.safe_load(token)) is not type(f['value']):
                bad.append(f'{f["field_path"]} differs from the YAML text at line {loc["line"]}')
    elif key == 'aircraft.rf_power_offset':
        m = re.search(rb'"pwr_offset"\s*:\s*\[([^\]]*)\]', raw)
        expect = [int(x) for x in m.group(1).split(b',')] if m else None
        if len(recs) != 1 or values_of(recs[0])[0]['value'] != expect or values_of(recs[0])[0]['value_type'] != 'list[int]':
            bad.append('pwr_offset differs from the file')
    elif key == 'aircraft.hostapd_conf':
        got = [f['field_path'] for d in recs for f in values_of(d, 'captures')]
        if sorted(got) != sorted(HOSTAPD_FIELDS.get(name, [])):
            bad.append(f'keys differ from Notion: +{sorted(set(got) - set(HOSTAPD_FIELDS.get(name, [])))} '
                       f'-{sorted(set(HOSTAPD_FIELDS.get(name, [])) - set(got))}')
        for d in recs:
            f = d['parsed_snapshot']['captures'][0]
            if f['value_type'] != 'str' or not slice_ok(raw, f['locator'], f['value']):
                bad.append(f'{f["field_path"]} differs from the file bytes')
            line = raw.split(b'\n')[f['locator']['line'] - 1]
            if not line.startswith(f['field_path'].encode() + b'='):
                bad.append(f'{f["field_path"]} line number')
    elif key == 'aircraft.single_value':
        f = values_of(recs[0])[0] if len(recs) == 1 else None
        expect = raw[:-1] if raw.endswith(b'\n') else raw
        if name not in SINGLE_FILES or not f or f['field_path'] != 'raw_text' or f['value_type'] != 'str' \
                or f['value'].encode('utf-8') != expect or not slice_ok(raw, f['locator'], f['value']):
            bad.append('raw_text differs from the file without its final newline')
    elif key == 'aircraft.last_index':
        f = values_of(recs[0])[0] if len(recs) == 1 else None
        if not f or f['field_path'] != 'LastIndex' or not re.fullmatch(r'\d+', f['value']) \
                or not slice_ok(raw, f['locator'], f['value']):
            bad.append('LastIndex differs from the file')
    elif key == 'aircraft.symlink':
        f = values_of(recs[0])[0] if len(recs) == 1 else None
        link = reader.sample(target.primary.vfs_path_spec, 0).link
        if not f or f['field_path'] != 'symlink_target' or f['value'] != link or not link:
            bad.append('symlink_target differs from the entry')
    elif key == 'aircraft.raw_byte':
        f = values_of(recs[0])[0] if len(recs) == 1 else None
        if not f or f['field_path'] != 'raw_byte_hex' or f['value_type'] != 'bytes' \
                or base64.b64decode(f['value']) != raw[:1]:
            bad.append('raw_byte_hex differs from offset 0')
    elif key == 'aircraft.probe_result':
        hits = [(n, m) for n, line in enumerate(raw.decode('utf-8', 'replace').split('\n'), 1)
                for m in [re.search(REMOTE_ID, line)] if m]
        if len(hits) != len(recs):
            bad.append(f'{len(hits)} RemoteID lines, {len(recs)} records')
        for d, (n, m) in zip(recs, hits):
            caps = {f['field_path']: f for f in values_of(d, 'captures')}
            if d['record_ref']['locator']['line'] != n or caps['remoteid_band']['value'] != m['remoteid_band'] \
                    or caps['remoteid_arg']['value'] != m['remoteid_arg'] \
                    or not all(slice_ok(raw, f['locator'], f['value']) for f in caps.values()):
                bad.append(f'line {n} differs')
    elif key == 'aircraft.srt':
        lines = raw.split(b'\n')
        times = [n for n, line in enumerate(lines, 1) if re.match(SRT_TIME, line.decode('utf-8', 'replace'))]
        if len(times) != len(recs):
            bad.append(f'{len(times)} timecode lines, {len(recs)} cue records')
        for d in recs:
            caps = values_of(d, 'captures')
            if [f['field_path'] for f in caps] != SRT_CAPTURES or any(f['value_type'] != 'str' for f in caps):
                bad.append(f'cue at line {d["record_ref"]["locator"]["line_start"]}: captures')
                break
            if not all(slice_ok(raw, f['locator'], f['value']) for f in caps):
                bad.append(f'cue at line {d["record_ref"]["locator"]["line_start"]}: value not at its byte range')
                break
        if name == NOTION_SRT_EXAMPLE[0]:
            ex = [d for d in recs if d['record_ref']['locator']['line_start'] == NOTION_SRT_EXAMPLE[1]
                  and d['record_ref']['locator']['line_end'] == NOTION_SRT_EXAMPLE[2]]
            if not ex or {f['field_path']: f['value'] for f in values_of(ex[0])} != NOTION_SRT_EXAMPLE[3]:
                bad.append('Notion example cue (lines 677-679) differs')
    elif key == 'aircraft.media_db':
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'm.db'
            p.write_bytes(raw)
            c2 = sqlite3.connect(p)
            rows = c2.execute('select rowid, ID, key, mtype, time, path from media_info order by rowid').fetchall()
            c2.close()
        if len(rows) != len(recs):
            bad.append(f'{len(rows)} rows, {len(recs)} records')
        for d, row in zip(recs, rows):
            got = {f['field_path']: (f['value_type'], f.get('value')) for f in values_of(d)}
            want = {c: (t, v) for (c, t), v in zip(MEDIA_COLUMNS.items(), row[1:])}
            if d['record_ref']['locator'] != {'table': 'media_info', 'rowid': row[0]} or got != want:
                bad.append(f'rowid {row[0]} differs')
        if not any(r[5] == NOTION_MEDIA_TIME[0] and r[4] == NOTION_MEDIA_TIME[1] for r in rows) or not any(
                {f['field_path']: f.get('value') for f in values_of(d)}.get('time') == NOTION_MEDIA_TIME[1]
                for d in recs):
            bad.append('Notion PTSC_0005 time 1791985701639 not found')
        snap = recs[0]['record_ref']['snapshot_id'] if recs else None
        if snap != target.fingerprint:
            bad.append('snapshot_id is not the target fingerprint')
    elif key == 'aircraft.dcim_mp4':
        f = {x['field_path']: x for x in values_of(recs[0])} if len(recs) == 1 else {}
        if f.get('file_name', {}).get('value') != name:
            bad.append('file_name differs from the logical path')
        mt = f.get('mtime', {}).get('value')
        if name in NOTION_MP4_MTIME and mt != NOTION_MP4_MTIME[name]:
            bad.append(f'mtime {mt} differs from Notion {NOTION_MP4_MTIME[name]}')
        # TSK converts FAT local times with this machine's time zone; converting back must give the FAT value.
        fe = reader.entry(target.primary.vfs_path_spec)
        local = datetime.fromtimestamp(fe.modification_time.CopyToPosixTimestamp()).strftime('%Y-%m-%d %H:%M:%S')
        if mt != local:
            bad.append(f'mtime {mt} differs from the TSK value read back in local time {local}')
    else:
        bad.append(f'no harness check for profile {key}')
    return bad


def run_fixture(rep, fixture, platform, fdir, reader):
    con = sqlite3.connect(f'file:{detected_db(fdir)}?mode=ro', uri=True)
    targets = targets_from_db(con)
    # APK is not a handled input; the test set DB still lists APK members and one target inside base.apk.
    ready = [t for t in targets if t.status == 'READY' and '.apk!' not in t.primary.logical_path]
    unprofiled = [t for t in ready if t.profile is None]
    if not ready or len(unprofiled) == len(ready):
        rep.row(fixture, '[targets]', 'TODO', len(ready), 0, f'no parsing profiles for {platform} yet')
        return
    rep.row(fixture, '[targets]', 'FAIL' if unprofiled else 'PASS', len(ready), len(ready) - len(unprofiled),
            f'without profile: {[t.primary.logical_path for t in unprofiled][:2]}' if unprofiled else
            'every READY target has a profile')
    fat_cache, by_target, failures = {}, {}, []
    for t in ready:
        if t.profile is None:
            continue
        try:
            by_target[t.target_id] = [r.to_dict() for r in parse_target(con, t, reader, fat_cache)]
        except ParseFailed as ex:
            failures.append((t, ex.error()))
    rep.row(fixture, '[parse]', 'FAIL' if failures else 'PASS', len(by_target) + len(failures), len(by_target),
            f'{failures[0][0].primary.logical_path}: {failures[0][1]}' if failures else
            f'{sum(map(len, by_target.values()))} records')
    rerun = {}
    for t in ready:
        if t.target_id in by_target:
            rerun[t.target_id] = [r.to_dict() for r in parse_target(con, t, reader, fat_cache)]
    same = rerun == by_target
    rep.row(fixture, '[rerun]', 'PASS' if same else 'FAIL', '-', '-', 'second run gives the same records' if same
            else 'records differ between runs')

    all_recs = [d for v in by_target.values() for d in v]
    bad = [(d['record_ref']['record_id'][:12], b) for d in all_recs for b in check_record(d)]
    rep.row(fixture, '[contract] JSONL 필드', 'FAIL' if bad else 'PASS', len(all_recs), len(all_recs) - len(
        {x for x, _ in bad}), f'{bad[:3]}' if bad else 'record_ref / parsed_snapshot / field / issue rules')
    ids = [d['record_ref']['record_id'] for d in all_recs]
    dup = len(ids) - len(set(ids))
    order = [t for t, v in by_target.items()
             if [d['record_ref']['source_sequence'] for d in v] != list(range(len(v)))
             or any(d['record_ref']['parent_record_id'] is not None for d in v)]
    rep.row(fixture, '[ids and order]', 'FAIL' if dup or order else 'PASS', '-', '-',
            f'duplicate record_id {dup}, bad sequence in {len(order)} targets' if dup or order else
            'record_id unique, source_sequence 0..n-1 per file, no parent records')

    src_bad = []
    for t in ready:
        for d in by_target.get(t.target_id, []):
            s = d['record_ref']['source']
            if s['source_file'] != t.primary.logical_path or s['source_sha256'] != t.primary.sha256:
                src_bad.append(t.primary.logical_path)
                break
            if '!' in t.primary.logical_path and s['container_path'] + '!' + s['member_path'] != t.primary.logical_path:
                src_bad.append(t.primary.logical_path)
                break
    rep.row(fixture, '[source]', 'FAIL' if src_bad else 'PASS', '-', '-', f'{src_bad[:2]}' if src_bad else
            'source file, hash and container/member match file_entry')

    # record_ref.session_id: the file itself where one file is one session of the source, nothing elsewhere
    session_bad, sessions = [], {}
    for t in ready:
        recs = by_target.get(t.target_id, [])
        given = {d['record_ref']['session_id'] for d in recs}
        if t.profile is None or t.profile.key not in SESSION_FILE_PROFILES:
            if given - {None}:
                session_bad.append(f'{t.primary.logical_path}: session_id on a file that is no session')
            continue
        member = t.primary.logical_path.rsplit('!', 1)[-1]
        if recs and (len(given) != 1 or None in given or not next(iter(given)).endswith(member)):
            session_bad.append(f'{t.primary.logical_path}: session_id {sorted(map(str, given))[:2]}')
        elif recs and sessions.setdefault(next(iter(given)), t.target_id) != t.target_id:
            session_bad.append(f'{t.primary.logical_path}: session_id of another file')
    rep.row(fixture, '[session]', 'FAIL' if session_bad else 'PASS', '-', len(sessions),
            f'{session_bad[:2]}' if session_bad else
            f'{len(sessions)} flight log and subtitle files name themselves in session_id, no other record has one')

    status = collections.Counter(d['parsed_snapshot']['parse_status'] for d in all_recs)
    clean = set(status) <= {'ok', 'unsupported'}
    rep.row(fixture, '[status]', 'PASS' if clean else 'FAIL', 'ok', dict(status),
            ('no parsing errors' + (f'; {status["unsupported"]} records outside the profile kept as unsupported'
                                    if status['unsupported'] else '')) if clean else 'records with parsing errors')

    by_profile = collections.defaultdict(list)
    for t in ready:
        if t.target_id in by_target:
            by_profile[t.profile.key].append(t)
    acc = {}
    for key in sorted(by_profile):
        problems, notes, n = [], [], 0
        for t in by_profile[key]:
            raw = reader.sample(t.primary.vfs_path_spec, None).data if key not in (
                'aircraft.dcim_mp4', 'aircraft.symlink') else b''
            recs = by_target[t.target_id]
            n += len(recs)
            found = (check_profile(key, t, recs, raw, reader, con) if key.startswith('aircraft.') else
                     terminal_checks.check_terminal(key, t, recs, raw, reader, acc, notes))
            problems += [f'{t.primary.logical_path.rsplit("/", 1)[-1]}: {p}' for p in found]
        need = MAPPING_FIELDS.get(key) or TERMINAL_MAPPING_FIELDS.get(key)
        if need:
            have = {f['field_path'] for t in by_profile[key] for d in by_target[t.target_id] for f in values_of(d)}
            if need - have:
                problems.append(f'mapping needs {sorted(need - have)}')
        rep.row(fixture, f'[{key}]', 'FAIL' if problems else 'PASS', len(by_profile[key]), n,
                f'{problems[:2]}' if problems else f'{len(by_profile[key])} files, {n} records match Notion and the '
                f'bytes' + (f'; {"; ".join(notes)}' if notes else ''))
    if 'android.app_log' in by_profile:
        union = acc.get('union', set())
        problems = terminal_checks.check_app_log_union(union)
        rep.row(fixture, '[Notion APP_LOG 104+21+16 경로]', 'FAIL' if problems else 'PASS', 141, len(union),
                f'{problems}' if problems else 'every selected class path was read, nothing else')
    if 'ios.app_log' in by_profile:
        problems = terminal_checks.check_ios_facts(acc.get('ios_facts', []))
        rep.row(fixture, '[Notion iOS 로그 예시]', 'FAIL' if problems else 'PASS', '-', '-',
                f'{problems}' if problems else 'GalleryData, file_list, 点击飞机校准, 告警刷新, 飞机飞行状态变化 examples found')
    damaged_checks.run(rep, fixture, ready, by_target, reader, con, check_record)
    if platform != 'aircraft':
        return

    settings = {'aircraft.tracking_config_xml', 'aircraft.tracker_yaml', 'aircraft.rf_power_offset',
                'aircraft.hostapd_conf', 'aircraft.last_index', 'aircraft.single_value', 'aircraft.symlink',
                'aircraft.raw_byte'}
    per_acq = collections.Counter()
    for key in settings & set(by_profile):
        for t in by_profile[key]:
            acq = re.search(r'ATOM2_ACQ_\d{8}_\d{6}', t.primary.logical_path)
            per_acq[acq.group(0) if acq else '?'] += len(by_target[t.target_id])
    ok = per_acq and all(v == NOTION_SETTINGS_PER_ACQUISITION for v in per_acq.values())
    rep.row(fixture, '[Notion 보조설정 190개]', 'PASS' if ok else 'FAIL', NOTION_SETTINGS_PER_ACQUISITION,
            '/'.join(str(v) for v in per_acq.values()), ', '.join(f'{k}: {v}' for k, v in sorted(per_acq.items())))


def write_markdown(rep, path):
    out = ['# Atom2 parsing harness', '', f'PASS {rep.ok}, FAIL {rep.fail}, TODO {rep.todo}', '',
           '| fixture | check | result | expected | actual | note |', '|---|---|---|---|---|---|']
    for f, c, s, e, a, note in rep.lines:
        out.append(f'| {f} | {c} | {s} | {e} | {a} | {str(note).replace("|", "/")} |')
    Path(path).write_text('\n'.join(out) + '\n', encoding='utf-8')


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--testset', default=os.environ.get('ATOM2_TESTSET', str(REPO / '.local' / 'testdata' / 'atom2')))
    ap.add_argument('--fixture', nargs='*', choices=list(FIXTURES))
    ap.add_argument('--report', help='write a markdown table to this path')
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    testset = Path(args.testset)
    if not (testset / 'aircraft-001' / 'manifest.json').exists():
        sys.exit(f'test set not found: {testset}')
    from potensic_atom2.parsing.file_access import DfvfsReader
    reader = DfvfsReader()
    rep = Report()
    for fixture, platform in FIXTURES.items():
        if args.fixture and fixture not in args.fixture:
            continue
        run_fixture(rep, fixture, platform, testset / fixture, reader)
    print(f'\nPASS {rep.ok}, FAIL {rep.fail}, TODO {rep.todo}')
    if args.report:
        write_markdown(rep, args.report)
    return 1 if rep.fail else (2 if rep.todo else 0)


if __name__ == '__main__':
    sys.exit(main())
