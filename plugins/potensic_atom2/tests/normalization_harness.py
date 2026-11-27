#!/usr/bin/env python3
# Development harness for Atom2 normalization (stage 3).
# For each test set fixture: parse_and_map, then normalize_file, and check
#   - the final JSONL file rules and its manifest, and that the parsed and mapped parts of every line are unchanged,
#   - every normalization object against Notion "JSONL 필드" 7-1,
#   - every column against the rows of Notion "정규화 규칙 정리(플러그인 3번)" re-typed in notion_normalization.py,
#     with the value recomputed in exact arithmetic,
#   - that the result rows and bases can be stored in COMMON as they are (migrations of this repo),
#   - the example records, a second run, changed inputs and inputs that must stop the run.
#
#   python plugins/potensic_atom2/tests/normalization_harness.py --testset <atom2 테스트셋> [--fixture ...] [--report out.md]
import argparse
import collections
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from fractions import Fraction
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'plugins'))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import notion_mapping as NM  # noqa: E402
import notion_normalization as N  # noqa: E402
from engine_targets import detected_db  # noqa: E402
from mapping_harness import kind_of, load_line  # noqa: E402
from parsing_harness import FIXTURES, Report  # noqa: E402
import potensic_atom2.normalization.normalizer as Z  # noqa: E402
from potensic_atom2.normalization import NormalizeFailed, normalize_file, normalize_line  # noqa: E402
from potensic_atom2.pipeline import parse_and_map  # noqa: E402

STRUCTURAL = {'common_run_id', 'source_record_id', 'occurrence', 'observation_role', 'evidence_file_id',
              'source_location', 'quality_json', 'aircraft_id', 'device_id', 'session_key', 'time_basis_id',
              'pos_basis_id', 'height_basis_id'}
LINK_COLUMN = {'aircraft_result_ref': 'aircraft_id', 'device_result_ref': 'device_id', 'session_key': 'session_key',
               'time_basis_ref': 'time_basis_id', 'pos_basis_ref': 'pos_basis_id',
               'height_basis_ref': 'height_basis_id'}
PYTHON_TYPE = {'REAL': (int, float), 'INTEGER': (int,), 'TEXT': (str,)}
ERROR_KEYS = {'code', 'message', 'module', 'occurred_at', 'details'}
SAMPLE = 30     # lines of a changed-input run


def common_db():
    con = sqlite3.connect(':memory:')
    for p in sorted((REPO / 'database' / 'common' / 'migrations').glob('*.sql')):
        con.executescript(p.read_text(encoding='utf-8'))
    con.execute('pragma foreign_keys = on')
    return con


def value_columns(con):
    """{result table: {value column: declared type}} from the COMMON migrations."""
    return {t: {name: kind for _, name, kind, _, _, pk in con.execute(f'pragma table_info({t})')
                if name not in STRUCTURAL and not pk} for t in N.LINKS}


class Context:
    """What a run of normalize_file must agree with: the mapped manifest, the run id and the COMMON columns."""

    def __init__(self, mapped, run_id, columns):
        self.mapped, self.run_id, self.columns = mapped, run_id, columns
        self.ranges = sorted((t['record_seq_first'], t['record_seq_last'], t['file_entry_id'], t['status'])
                             for t in mapped['targets'] if t.get('records'))
        self.at, self.config_hash = 0, None
        self.result_ids, self.bases, self.keys = set(), {}, {}

    def target(self, seq):
        while self.ranges[self.at][1] < seq:
            self.at += 1
        return self.ranges[self.at]


def check_basis(b, c):
    if set(b) != N.BASIS_KEYS:
        return [f'basis keys {sorted(set(b) ^ N.BASIS_KEYS)}']
    kind, d, bad = b['kind'], b['definition'], []
    units = {'time': ('s',), 'height': ('m',), 'position': ('deg', 'm', 'deg+m')}.get(kind, ())
    if b['unit'] not in units or (b['time_basis'] in ('UTC', 'relative')) != (kind == 'time') \
            or (b['coordinate_frame'] in ('WGS84', 'NEU', 'WGS84+NEU')) != (kind == 'position') \
            or (kind != 'time' and b['time_basis'] is not None) \
            or (kind != 'position' and b['coordinate_frame'] is not None):
        bad.append(f'basis {b["basis_ref"]}: kind, unit, time basis and frame do not agree')
    clock, parts = N.BASIS_CLOCK.get(b['key'].split('.')[0], (None, None))
    anchor = (d.get('anchor') or {}) if isinstance(d, dict) else {}
    check, near = anchor.get('receipt_check'), anchor.get('near_receipt')
    kept = not (isinstance(check, dict) and check.get('outside'))
    if clock is not None and isinstance(near, dict):    # the narrower bound a logged request measured close by
        low, high = near['camera_minus_phone_s']
        clock = {**clock, 'offset_min_s': clock['offset_min_s'] if low is None else max(low, clock['offset_min_s']),
                 'offset_max_s': min(high, clock['offset_max_s'])}
    uncertainty = {'clock': clock} if clock is not None and kept and (
        parts is None or any(f'.{p}' in b['key'] for p in parts)) else {}
    if not isinstance(d, dict) or not d.get('description') or not isinstance(d.get('scope'), dict) \
            or not isinstance(d.get('evidence_refs'), list) or b['uncertainty'] != uncertainty \
            or b['anchor_record_ref'] is not None or not b['basis_ref'] or not b['key']:
        bad.append(f'basis {b["basis_ref"]}: definition')
    elif (kind == 'height' and (d.get('origin_kind') != 'takeoff' or not b['reference_key'])) \
            or (b['coordinate_frame'] == 'WGS84' and d.get('crs') != 'EPSG:4326') \
            or d['scope'].get('source_input_ref') != c.mapped['input_source_id']:
        bad.append(f'basis {b["basis_ref"]}: origin, CRS or scope')
    elif ('anchor' in d) != bool(d['evidence_refs']) or ('anchor' in d and not isinstance(d['anchor'], dict)) \
            or any(not isinstance(e, dict) or set(e) != N.SOURCE_REF_KEYS or not e['record_id']
                   or e['source_input_ref'] != c.mapped['input_source_id'] for e in d['evidence_refs']):
        bad.append(f'basis {b["basis_ref"]}: anchor and the record it was taken from')
    if c.bases.setdefault(b['basis_ref'], b) != b or c.keys.setdefault((kind, b['key']), b['basis_ref']) != b['basis_ref']:
        bad.append(f'basis {b["basis_ref"]} has another definition on an earlier line')
    return bad


def check_result(r, d, refs, observations, c, file_ref, used):
    if set(r) != N.RECORD_KEYS:
        return [f'record keys {sorted(set(r) ^ N.RECORD_KEYS)}']
    table, values, quality, links, bad = r['table'], r['values'], r['quality'], r['links'], []
    rid, name = d['record_ref']['record_id'], r['result_id']
    if table not in N.LINKS or not isinstance(name, str) or name in c.result_ids or type(r['occurrence']) is not int \
            or r['occurrence'] < 0 or r['observation_role'] != kind_of(d['record_ref']):
        return [f'record {name}: table, id, occurrence or role']
    c.result_ids.add(name)
    columns = c.columns[table]
    if not values or set(values) - set(columns) or set(quality) != set(values) - N.AUXILIARY or not quality:
        bad.append(f'record {name}: values and quality do not name the same COMMON columns')
        return bad
    if list(links) != N.LINKS[table] or any(links[k] is not None for k in links if not k.endswith('basis_ref')):
        bad.append(f'record {name}: links')
    for k, ref in links.items():
        if k.endswith('basis_ref') and ref is not None:
            used.add(ref)
            if ref not in refs or N.BASIS_LINK[refs[ref]['kind']] != k:
                bad.append(f'record {name}: {k} does not point to a basis of this line')
    loc = r['source_location']
    if not isinstance(loc, dict) or loc.get('record_locator') != d['record_ref']['locator'] or not loc.get('fields'):
        bad.append(f'record {name}: source_location')
    if 'height_m' in values and values.get('height_ref') != (N.HEIGHT_REF if values['height_m'] is not None else None):
        bad.append(f'record {name}: height_ref')
    if 'position_x_m' in values:
        pos = refs.get(links.get('pos_basis_ref'))
        if values.get('local_origin_key') != (pos['reference_key'] if values['position_x_m'] is not None and pos
                                              else None):
            bad.append(f'record {name}: local_origin_key is not the origin of the position basis')
    row_utc = any(col.endswith('_utc_s') and isinstance(q, dict) and q.get('status') == 'valid'
                  for col, q in quality.items())
    for column, q in quality.items():
        value, at = values[column], f'{name} {column}'
        if set(q) != N.QUALITY_KEYS or q['status'] not in N.QUALITY_STATUS or not isinstance(q['context'], dict) \
                or not isinstance(q['rule_id'], str) or not q['rule_id'] or not q['source_refs']:
            bad.append(f'{at}: quality fields')
            continue
        for s in q['source_refs']:
            o = observations.get(s.get('observation_id'))
            if set(s) != N.SOURCE_REF_KEYS or o is None or s['source_input_ref'] != c.mapped['input_source_id'] \
                    or s['source_file_ref'] != file_ref or (s['run_id'], s['record_id']) != (d['run_id'], rid) \
                    or (s['profile_id'], s['profile_revision']) != (d['profile_id'], d['profile_revision']) \
                    or s['snapshot_id'] != d['record_ref']['snapshot_id']:
                bad.append(f'{at}: source_refs')
        unit = next((u for s, u in N.UNIT_OF.items() if column.endswith(s)), None)
        if q['status'] == 'valid':
            kind = columns[column]
            if type(value) not in PYTHON_TYPE[kind] or q['unit'] != unit or q['reason_code'] is not None:
                bad.append(f'{at}: valid value, type or unit')
            want = N.BASIS.get(column)
            # the header of a flight file holds its time itself; every other sample time rests on an anchor
            own_time = kind_of(d['record_ref']) == 'flight_log_header'
            if want is not None:
                b = refs.get(q['basis_refs'][0]) if len(q['basis_refs']) == 1 else None
                # one time basis per row: next to a UTC time an elapsed time rests on the UTC basis too
                of_row = 'UTC' if want[0] == 'time' and row_utc else want[2]
                if b is None or (b['kind'], b['unit'], b['time_basis'], b['coordinate_frame']) != (
                        want[0], want[1], of_row, want[3]) \
                        or (column == 'sample_time_utc_s' and ('anchor' in b['definition']) == own_time) \
                        or (q['time_basis'], q['coordinate_frame']) != want[2:4] \
                        or links.get(N.BASIS_LINK[want[0]]) != b['basis_ref'] \
                        or (b['definition']['scope'].get('source_file_ref') == file_ref) != want[4] \
                        or (b['reference_key'] is not None and not b['reference_key'].endswith(file_ref)):
                    bad.append(f'{at}: basis')
        elif value is not None or q['unit'] is not None or q['basis_refs'] or q['time_basis'] or q['coordinate_frame'] \
                or (q['status'] == 'unavailable') != bool(q['reason_code']):
            bad.append(f'{at}: {q["status"]} must be null with no unit or basis, and only unavailable has a reason')
    return bad


def check_normalization(d, c, file_ref):
    n = d['normalization']
    if not isinstance(n, dict) or list(n) != N.NORMALIZATION_KEYS:
        return ['normalization keys']
    if c.config_hash is None:
        c.config_hash = n['config_hash']
    bad, rid = [], d['record_ref']['record_id']
    if n['run_id'] != c.run_id or n['config_hash'] != c.config_hash or len(n['config_hash']) != 64 \
            or not isinstance(n['version'], str) or not n['version'] or n['status'] not in N.STATUS \
            or n['analysis_results'] != []:
        bad.append('run id, version, config hash or status')
    observations = {o['observation_id']: o for o in d['observations']}
    refs, used, occurrences = {}, set(), collections.defaultdict(list)
    for b in n['bases']:
        bad += check_basis(b, c)
        refs[b.get('basis_ref')] = b
    for r in n['records']:
        bad += check_result(r, d, refs, observations, c, file_ref, used)
        occurrences[r.get('table')].append(r.get('occurrence'))
    if used != set(refs):
        bad.append('bases are not exactly the ones the records use')
    if any(len(set(v)) != len(v) for v in occurrences.values()):
        bad.append('occurrence repeats inside a table')
    ids = [e['issue_id'] for e in d['parsed_snapshot']['errors']] + [i['issue_id'] for i in d['issues']] \
        + [i.get('issue_id') for i in n['issues']]
    if len(ids) != len(set(ids)):
        bad.append('issue ids are not unique in the line')
    results = {r['result_id']: r for r in n['records'] if isinstance(r.get('result_id'), str)}
    for i in n['issues']:
        if not NM.ISSUE_KEYS <= set(i) or set(i) - NM.ISSUE_KEYS - NM.ISSUE_OPTIONAL - {'result_id'}:
            bad.append('issue keys')
        elif i['stage'] not in N.ISSUE_STAGES or i['severity'] not in ('info', 'warning', 'error') or not i['code'] \
                or not i['message'] or i['record_id'] != rid or any(x not in ids for x in i['cause_issue_ids']) \
                or ('observation_id' in i and i['observation_id'] not in observations) \
                or ('result_id' in i and i['result_id'] not in results):
            bad.append(f'issue {i["code"]}')
    open_columns = [(r['result_id'], col, q) for r in results.values() for col, q in r['quality'].items()
                    if isinstance(q, dict) and q.get('status') == 'unavailable']
    for name, col, q in open_columns:
        if not any(i.get('result_id') == name and i['code'] == q['reason_code'] and i['rule_id'] == q['rule_id']
                   for i in n['issues']):
            bad.append(f'{name} {col}: unavailable without its issue')
    status = n['status']
    if (status == 'failed' and (n['records'] or n['bases'] or not n['issues'])) \
            or (status == 'completed' and (n['issues'] or open_columns)) \
            or (status == 'partial' and not (n['records'] and n['issues'])):
        bad.append(f'status {status} with {len(n["records"])} records, {len(n["issues"])} issues')
    return bad


def read_anchors(lines):
    """N.Anchors of an input given as [(line, file ref)]."""
    anchors = N.Anchors()
    for d, file_ref in lines:
        anchors.read(d, file_ref, d['profile_id'].replace('potensic.atom2.', ''), kind_of(d['record_ref']))
    return anchors


def expected_columns(d, anchors, file_ref):
    """What the Notion rows give for one line. anchors: N.Anchors of the whole input.

    Returns ([(table, column, status, value, reason)] of the columns normalization writes, number of observations
    loaded as mapped, common fields without a row).
    """
    profile, kind = d['profile_id'].replace('potensic.atom2.', ''), kind_of(d['record_ref'])
    per_observation, pair, unlisted = [], {}, []
    for o in d['observations']:
        rows = N.rows_for(profile, kind, o['common_field'])
        if rows is None:
            unlisted.append(o['common_field'])
            continue
        entries = []
        for table, column, how, arg in rows:
            if how == 'hold':
                entries.append([table, column, 'unavailable', None, arg])
            elif how == 'direct':
                entries.append([table, column, 'direct', o['raw_value'], None])
            elif how in ('video', 'frame', 'entry', 'named', 'camera'):
                raw, x, reason = o['raw_value'], None, None
                if how == 'camera':
                    x = anchors.camera(file_ref, d['record_ref']['locator']['file_byte_start'], raw)
                    reason = INVALID if x is False else N.ANCHOR if x is None else None
                elif how == 'video':
                    start, cue = anchors.video(file_ref), N.convert('timecode', raw)
                    if start is None:
                        reason = N.ANCHOR
                    elif cue is None:
                        reason = INVALID
                    else:
                        x = Fraction(start, 1000) + cue - N.KST_S
                elif how == 'entry':
                    offset, wall = anchors.entry(file_ref), N.convert('wall_ms', raw)
                    if offset is None:
                        reason = N.ANCHOR
                    elif wall is None:
                        reason = INVALID
                    else:
                        x = wall - offset
                elif how == 'named':
                    offset, wall = anchors.named(file_ref), N.convert('wall_compact', raw)
                    if offset is None:
                        reason = N.ANCHOR
                    elif wall is None:
                        reason = INVALID
                    else:
                        x = wall - offset
                else:
                    clock = anchors.frame(file_ref)
                    if clock is None:
                        reason = N.ANCHOR
                    elif type(raw) is not int:
                        reason = INVALID
                    elif raw < clock[1]:
                        reason = RANGE
                    else:
                        x = Fraction(clock[0] * 1000 + raw - clock[1], 10 ** 6)
                entries.append([table, column, 'valid', float(x), None] if reason is None
                               else [table, column, 'unavailable', None, reason])
            else:
                x, (low, high) = N.convert(arg, o['raw_value']), N.RANGE.get(column, (None, None))
                if x is None:
                    entries.append([table, column, 'unavailable', None, INVALID])
                elif (low is not None and x < low) or (high is not None and x > high):
                    entries.append([table, column, 'unavailable', None, RANGE])
                elif column in N.ZERO_NOT_RECORDED and x == 0:
                    entries.append([table, column, 'not_recorded', None, None])
                else:
                    entries.append([table, column, 'valid', int(x) if column in N.INTEGER_COLUMNS else float(x), None])
            if column in ('latitude_deg', 'longitude_deg'):
                pair[column] = entries[-1]
        per_observation.append(entries)
    if (profile, kind) in N.ZERO_PAIR and len(pair) == 2 and all(
            e[2] in ('valid', 'direct') and type(e[3]) in (int, float) and e[3] == 0 for e in pair.values()):
        for e in pair.values():
            e[2:] = ['not_recorded', None, None]
    out = [tuple(e) for entries in per_observation for e in entries if e[2] != 'direct']
    direct = sum(all(e[2] == 'direct' for e in entries) for entries in per_observation)
    return out, direct, unlisted


def actual_columns(n):
    return [(r['table'], col, q['status'], r['values'][col], q['reason_code'])
            for r in n['records'] for col, q in r['quality'].items()]


class Common:
    """Stores bases and result rows of a run in an empty COMMON DB the way they are written in the JSONL."""

    def __init__(self, mapped, manifest):
        self.con, self.errors, self.rows, self.bases = common_db(), [], collections.Counter(), set()
        self.input = bytes.fromhex(mapped['input_source_id'])
        n = manifest['normalization']
        self.con.execute(
            'insert into common_run (common_run_id, case_ref, plugin_id, mapping_version, normalization_version, '
            'schema_version, config_hash, run_status, started_at_utc, source_manifest_json, source_input_ref, '
            'source_parse_run_id) values (?,?,?,?,?,?,?,?,?,?,?,?)',
            ('run', bytes.fromhex(mapped['case_id']), 'potensic_atom2', mapped['mapping_version'], n['version'],
             'harness', n['config_hash'], 'RUNNING', '2026-01-01T00:00:00Z', '{"inputs":{},"files":{}}', self.input,
             bytes(16)))

    def insert(self, table, row):
        self.con.execute(f'insert into {table} ({",".join(row)}) values ({",".join("?" * len(row))})',
                         list(row.values()))

    def add(self, d, file_ref):
        n, ref, file_id = d['normalization'], d['record_ref'], bytes.fromhex(file_ref)
        if not n['records']:
            return
        try:
            self.insert('source_record', {
                'source_record_id': ref['record_id'], 'common_run_id': 'run', 'source_input_ref': self.input,
                'source_file_ref': file_id, 'platform': d['platform'], 'record_kind': ref['record_kind'],
                'record_locator': json.dumps(ref['locator']), 'source_sequence': ref['source_sequence'],
                'record_identity_key': ref['record_id']})
            for b in n['bases']:
                if b['basis_ref'] not in self.bases:
                    self.bases.add(b['basis_ref'])
                    self.insert('value_basis', {
                        'basis_id': b['basis_ref'], 'common_run_id': 'run', 'basis_kind': b['kind'],
                        'basis_key': b['key'], 'unit': b['unit'], 'time_basis': b['time_basis'],
                        'coordinate_frame': b['coordinate_frame'], 'reference_key': b['reference_key'],
                        'definition_json': json.dumps(b['definition']), 'uncertainty_json': json.dumps(b['uncertainty'])})
            for r in n['records']:
                row = {'common_run_id': 'run', 'source_record_id': ref['record_id'], 'occurrence': r['occurrence'],
                       'observation_role': r['observation_role'], 'evidence_file_id': file_id,
                       'source_location': json.dumps(r['source_location']), 'quality_json': json.dumps(r['quality'])}
                row.update((LINK_COLUMN[k], v) for k, v in r['links'].items())
                row.update((k, json.dumps(v) if k.endswith('_json') and v is not None else v)
                           for k, v in r['values'].items())
                if r['table'] in ('aircraft', 'device'):
                    row[f'{r["table"]}_id'] = r['result_id']
                self.insert(r['table'], row)
                self.rows[r['table']] += 1
        except sqlite3.Error as ex:
            self.errors.append((d['record_seq'], str(ex)))

    def stored(self):
        return {t: self.con.execute(f'select count(*) from {t}').fetchone()[0] for t in self.rows}


def read_json(path):
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def run_fixture(rep, fixture, platform, fdir, reader, work, columns):
    con = sqlite3.connect(f'file:{detected_db(fdir)}?mode=ro', uri=True)
    out, run_id = work / fixture, f'harness-norm-{fixture}'
    mapped = parse_and_map(con, reader, out, f'harness-{fixture}')
    mapped_path = out / mapped['file']['name']
    manifest_path = out / f'harness-{fixture}.mapped.manifest.json'
    m = normalize_file(manifest_path, out, run_id)
    path = out / m['file']['name']
    ok = m['status'] == 'completed' and m['file']['record_count'] == mapped['file']['record_count'] \
        and m['run_id'] == mapped['run_id'] and m['normalization']['run_id'] == run_id
    rep.row(fixture, '[run]', 'PASS' if ok else 'FAIL', mapped['file']['record_count'], m['file']['record_count'],
            f'{m["normalization_status_counts"]}')

    c, common = Context(mapped, run_id, columns), Common(mapped, m)
    with open(mapped_path, 'rb') as g:
        anchors = read_anchors((load_line(raw), c.target(i)[2]) for i, raw in enumerate(g))
    c.at = 0
    kept = {'media': collections.defaultdict(list), 'mp4': {}, 'cues': collections.defaultdict(list), 'header': {},
            'frames': collections.defaultdict(list), 'zone': collections.defaultdict(list),
            'entries': collections.defaultdict(list), 'labels': collections.defaultdict(list)}
    problems, line_bad, kept_bad, rule_bad = [], [], 0, []
    digest, size, seq = hashlib.sha256(), 0, 0
    statuses, column_counts, issue_counts = collections.Counter(), {}, collections.Counter()
    dispositions, rows_seen, example = collections.Counter(), set(), None
    samples = collections.defaultdict(list)
    wanted = {(p, f) for _, fx, p, f, *_ in CHANGES if fx == fixture}
    name, loc, want = N.EXAMPLES.get(fixture, (None, None, None))
    with open(path, 'rb') as f, open(mapped_path, 'rb') as g:
        if f.read(3) == b'\xef\xbb\xbf':
            problems.append('file starts with a BOM')
        f.seek(0)
        for raw in f:
            digest.update(raw)
            size += len(raw)
            before = g.readline()
            if not raw.endswith(b'\n') or raw.endswith(b'\r\n') or not raw.strip():
                problems.append(f'line {seq + 1}: line ending or empty line')
            try:
                d, source = load_line(raw), load_line(before)
            except ValueError as ex:
                problems.append(f'line {seq + 1}: {ex}')
                seq += 1
                continue
            n = d['normalization']
            if list(d) != NM.TOP_KEYS or dump({**d, 'normalization': None}) != before \
                    or source['normalization'] is not None:
                kept_bad += 1
            _, _, file_ref, _ = c.target(seq)
            bad = check_normalization(d, c, file_ref)
            want_columns, direct, unlisted = expected_columns(d, anchors, file_ref)
            if unlisted:
                bad.append(f'no Notion row for {unlisted[:3]}')
            if sorted(map(repr, want_columns)) != sorted(map(repr, actual_columns(n))):
                bad.append(f'columns differ from the Notion rows: expected {sorted(map(repr, want_columns))[:2]}')
            used = {s['observation_id'] for r in n['records'] for q in r['quality'].values() for s in q['source_refs']}
            if len(used) + direct != len(d['observations']):
                bad.append(f'{len(d["observations"])} observations, {len(used)} normalized, {direct} loaded as mapped')
            if bad and len(line_bad) < 5:
                line_bad.append((seq, bad[:2]))
            common.add(d, file_ref)
            statuses[n['status']] += 1
            issue_counts.update(i['code'] for i in n['issues'])
            dispositions.update(normalized=len(used), direct=direct, excluded=0)
            profile, kind = d['profile_id'].replace('potensic.atom2.', ''), kind_of(d['record_ref'])
            member = d['record_ref']['source']['member_path']
            if (profile, kind) == ('aircraft.media_db', 'media_info_row'):
                kept['media'][file_ref].append(before)
            elif (profile, kind) == ('aircraft.dcim_mp4', 'dcim_entry'):
                kept['mp4'][N._video(member, '.mp4')] = (file_ref, before)
            elif (profile, kind) == ('aircraft.srt', 'state_sample'):
                kept['cues'][(file_ref, N._video(member, '.srt'))].append(before)
            elif profile in ('android.flight_replay', 'ios.flight_log'):
                if kind == 'flight_log_header':
                    kept['header'][file_ref] = before
                elif kind == 'state_sample' and len(kept['frames'][file_ref]) < SAMPLE:
                    kept['frames'][file_ref].append(before)
            elif profile in ('android.app_log', 'ios.app_log'):
                if kind in N.ZONE_ENTRIES or kind == N.ZONE_REQUEST[0]:
                    if len(kept['zone'][file_ref]) < SAMPLE:
                        kept['zone'][file_ref].append(before)
                elif profile == 'android.app_log' and kind in N.NAMED_KINDS:
                    kept['labels'][file_ref].append(before)
                elif len(kept['entries'][file_ref]) < SAMPLE \
                        and any(o['common_field'] == 'raw_sample_time' for o in d['observations']):
                    kept['entries'][file_ref].append(before)
            for r in n['records']:
                for col, q in r['quality'].items():
                    column_counts.setdefault(f'{r["table"]}.{col}', collections.Counter())[q['status']] += 1
            for o in d['observations']:
                key = (profile, kind, o['common_field'])
                if key in N.ROWS:
                    rows_seen.add(key)
                if (profile, o['common_field']) in wanted and len(samples[(profile, o['common_field'])]) < SAMPLE:
                    samples[(profile, o['common_field'])].append(before)
            if name and d['record_ref']['source']['source_file'].endswith(name) \
                    and all(d['record_ref']['locator'].get(k) == v for k, v in loc.items()):
                example = {r['table']: r['values'] for r in n['records']}
            seq += 1
        if g.readline():
            problems.append('mapped file has more lines')
    if {'sha256': digest.hexdigest(), 'size_bytes': size, 'record_count': seq} != {k: m['file'][k] for k in (
            'sha256', 'size_bytes', 'record_count')}:
        problems.append('manifest hash, size or count differs from the file')
    if any(m['input'].get(k) != mapped['file'][k] for k in ('name', 'sha256', 'size_bytes', 'record_count')):
        problems.append('manifest does not name the mapped file it read')
    if list(out.glob('*.normalized.jsonl.partial')):
        problems.append('.partial file left behind')
    recount = {'normalization_status_counts': dict(sorted(statuses.items())), 'issue_counts': dict(sorted(issue_counts.items())),
               'column_status_counts': {k: dict(sorted(v.items())) for k, v in sorted(column_counts.items())},
               'observation_counts': dict(dispositions) or {'normalized': 0, 'direct': 0, 'excluded': 0}}
    for k, v in recount.items():
        if m[k] != v:
            problems.append(f'manifest {k} differs from the lines')
    config = json.dumps(m['normalization']['config'], sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    if hashlib.sha256(config.encode('utf-8')).hexdigest() != m['normalization']['config_hash'] \
            or (c.config_hash or m['normalization']['config_hash']) != m['normalization']['config_hash'] \
            or sorted(b['basis_ref'] for b in m['bases']) != sorted(c.bases):
        problems.append('manifest config hash or bases differ from the lines')
    rep.row(fixture, '[file] 최종 JSONL과 manifest', 'FAIL' if problems else 'PASS', seq, seq,
            f'{problems[:3]}' if problems else f'{size:,} B, UTF-8, LF, no duplicate keys; manifest counts and hash match')
    rep.row(fixture, '[stages 1-2 preserved]', 'FAIL' if kept_bad else 'PASS', seq, seq - kept_bad,
            'every line equals its mapped line apart from normalization' if not kept_bad else 'lines changed')
    rep.row(fixture, '[contract] normalization', 'FAIL' if line_bad else 'PASS', seq, seq,
            f'{line_bad[:2]}' if line_bad else f'{len(c.result_ids):,} result rows, {len(c.bases)} bases; object, '
            'quality, links, issue and status rules on every line')

    here = {k for k in N.ROWS if k[0].startswith(platform)}
    absent = sum(v.get('not_recorded', 0) for v in column_counts.values())
    valid = sum(v.get('valid', 0) for v in column_counts.values())
    held = sum(v.get('unavailable', 0) for v in column_counts.values())
    rep.row(fixture, f'[Notion 정규화 규칙 {len(here)}항목]', 'FAIL' if rule_bad or line_bad else 'PASS', len(here),
            len(rows_seen), f'{rule_bad}' if rule_bad else f'{valid:,} values equal the exact result, {held:,} columns '
            f'held with the reason of their row, {absent:,} zero coordinates marked not recorded, '
            f'{dispositions["direct"]:,} observations left to the direct load; '
            f'rows without data in this input: {len(here) - len(rows_seen)}')
    stored = common.stored()
    ok = not common.errors and stored == dict(common.rows) and sum(stored.values()) == len(c.result_ids)
    rep.row(fixture, '[COMMON] 결과 행 저장', 'PASS' if ok else 'FAIL', len(c.result_ids), sum(stored.values()),
            f'{common.errors[:2]}' if common.errors else f'{dict(stored)} and {len(common.bases)} value_basis rows '
            'accepted by the COMMON constraints')
    if name:
        rep.row(fixture, '[Notion 예시]', 'PASS' if example == want else 'FAIL', len(want), len(example or {}),
                f'{name} {loc}' if example == want else f'got {example}')

    m2 = normalize_file(manifest_path, work / f'{fixture}-rerun', run_id)
    same = m2['file'] == m['file']
    rep.row(fixture, '[rerun]', 'PASS' if same else 'FAIL', '-', '-', 'same run id gives a byte-identical file'
            if same else 'file differs between runs')
    shutil.rmtree(work / f'{fixture}-rerun', ignore_errors=True)
    run_changed(rep, fixture, mapped, samples, columns, work)
    run_anchored(rep, fixture, mapped, kept, samples, columns, work)
    shutil.rmtree(out, ignore_errors=True)


# ---- changed inputs ----

def _observation(d, common):
    return next(o for o in d['observations'] if o['common_field'] == common)


def set_raw(common, value, parsed=True):
    """Gives one observation another raw value; parsed=False leaves the parsed field as it was."""
    def change(d):
        o = _observation(d, common)
        snap = d['parsed_snapshot']
        twins = [x for x in snap['fields'] + snap['captures'] if x in o['source_fields']]
        o['raw_value'] = value
        if parsed:
            for x in twins + o['source_fields']:
                x['value'] = value
    return change


def set_null(common):
    def change(d):
        o = _observation(d, common)
        snap = d['parsed_snapshot']
        twins = [x for x in snap['fields'] + snap['captures'] if x in o['source_fields']]
        o.update(raw_value=None, presence='explicit_null')
        for x in twins + o['source_fields']:
            x.update(value=None, presence='explicit_null')
    return change


def drop(common):
    def change(d):
        d['observations'].remove(_observation(d, common))
    return change


def other_record(d):
    """Gives a copied line an identity of its own."""
    d['record_ref']['record_id'] = hashlib.sha256(d['record_ref']['record_id'].encode()).hexdigest()


def no_locator(d):
    d['record_ref']['locator'] = {}


def both(*changes):
    def change(d):
        for c in changes:
            c(d)
    return change


INVALID, RANGE, PAIR = ('NORMALIZATION_VALUE_INVALID', 'NORMALIZATION_VALUE_OUT_OF_RANGE',
                        'NORMALIZATION_PAIR_INCOMPLETE')
SRT, IOS, AGPS = 'aircraft.srt', 'ios.flight_log', 'android.app_log'
U, V = 'unavailable', 'valid'
# (name, fixture, profile, common field a sample line must carry, change, line status,
#  {column: (status, reason)} or None when the column must be absent, issue code that must be present)
CHANGES = [
    ('latitude text is not a number', 'aircraft-002', SRT, 'raw_latitude', set_raw('raw_latitude', '37.22x'), 'partial',
     {'latitude_deg': (U, INVALID), 'longitude_deg': (U, PAIR), 'height_m': (V, None), 'log_elapsed_s': (V, None)}, INVALID),
    ('latitude above 90', 'aircraft-002', SRT, 'raw_latitude', set_raw('raw_latitude', '95.000000'), 'partial',
     {'latitude_deg': (U, RANGE), 'longitude_deg': (U, PAIR), 'height_m': (V, None)}, RANGE),
    ('height in another unit', 'aircraft-002', SRT, 'raw_altitude', set_raw('raw_altitude', '4.1ft'), 'partial',
     {'height_m': (U, INVALID), 'latitude_deg': (V, None), 'longitude_deg': (V, None)}, INVALID),
    ('cue minute above 59', 'aircraft-002', SRT, 'raw_log_elapsed', set_raw('raw_log_elapsed', '00:61:00,000'),
     'partial', {'log_elapsed_s': (U, INVALID), 'sample_time_utc_s': (U, N.ANCHOR), 'latitude_deg': (V, None)}, INVALID),
    ('observation differs from the parsed field', 'aircraft-002', SRT, 'raw_latitude',
     set_raw('raw_latitude', '37.000000', parsed=False), 'partial',
     {'latitude_deg': None, 'longitude_deg': (U, PAIR), 'height_m': (V, None)}, 'NORMALIZATION_INPUT_MISMATCH'),
    ('explicit null height', 'aircraft-002', SRT, 'raw_altitude', set_null('raw_altitude'), 'partial',
     {'height_m': ('source_null', None), 'latitude_deg': (V, None)}, None),
    ('record without locator', 'aircraft-002', SRT, 'raw_latitude', no_locator, 'failed', {},
     'NORMALIZATION_INPUT_INVALID'),
    ('both coordinates zero', 'aircraft-002', SRT, 'raw_latitude',
     both(set_raw('raw_latitude', '0.000000'), set_raw('raw_longitude', '0.000000')), 'partial',
     {'latitude_deg': ('not_recorded', None), 'longitude_deg': ('not_recorded', None), 'height_m': (V, None)}, None),
    ('only latitude zero', 'aircraft-002', SRT, 'raw_latitude', set_raw('raw_latitude', '0.000000'), 'partial',
     {'latitude_deg': (V, None), 'longitude_deg': (V, None)}, None),
    ('speed without its unit', 'aircraft-002', SRT, 'raw_latitude', set_raw('vertical_speed', '0.4'), 'partial',
     {'vertical_speed_m_s': (U, INVALID), 'horizontal_speed_m_s': (V, None)}, INVALID),
    ('negative horizontal speed', 'aircraft-002', SRT, 'raw_latitude', set_raw('horizontal_speed', '-1.5m/s'),
     'partial', {'horizontal_speed_m_s': (U, RANGE), 'vertical_speed_m_s': (V, None)}, RANGE),
    ('integer latitude given as float', 'ios-001', IOS, 'raw_latitude', set_raw('raw_latitude', 37.2206719), 'partial',
     {'latitude_deg': (U, INVALID), 'longitude_deg': (U, PAIR), 'height_m': (V, None)}, INVALID),
    ('longitude above 180', 'ios-001', IOS, 'raw_longitude', set_raw('raw_longitude', 1900000000), 'partial',
     {'longitude_deg': (U, RANGE), 'latitude_deg': (U, PAIR), 'height_m': (V, None)}, RANGE),
    ('latitude observation missing', 'ios-001', IOS, 'raw_latitude', drop('raw_latitude'), 'partial',
     {'latitude_deg': None, 'longitude_deg': (U, PAIR), 'height_m': (V, None)}, PAIR),
    ('direct latitude above 90', 'android-001', AGPS, 'raw_latitude', set_raw('raw_latitude', 123.5), 'partial',
     {'latitude_deg': (U, RANGE), 'longitude_deg': (U, PAIR), 'height_m': (V, None)}, RANGE),
    ('height given as text', 'android-001', AGPS, 'raw_latitude', set_raw('raw_altitude', '1.5m'), 'partial',
     {'height_m': (U, INVALID)}, INVALID),
    ('direct longitude is text', 'android-001', AGPS, 'raw_longitude', set_raw('raw_longitude', 'abc'), 'partial',
     {'longitude_deg': (U, INVALID), 'latitude_deg': (U, PAIR)}, INVALID),
]
AT = 1      # index of the changed line


def write_input(folder, mapped, raws, status='parsed'):
    """A mapped JSONL of its own for the given lines (record_seq renumbered) with a matching manifest."""
    folder.mkdir(parents=True, exist_ok=True)
    data = b''.join(raws)
    (folder / 'in.mapped.jsonl').write_bytes(data)
    first = load_line(raws[0])
    target = dict(next(t for t in mapped['targets'] if t.get('records') and t['profile_id'] == first['profile_id']),
                  status=status, records=len(raws), record_seq_first=0, record_seq_last=len(raws) - 1)
    manifest = dict(mapped, targets=[target], file={
        'name': 'in.mapped.jsonl', 'sha256': hashlib.sha256(data).hexdigest(), 'size_bytes': len(data),
        'record_count': len(raws), 'record_seq_first': 0, 'record_seq_last': len(raws) - 1})
    path = folder / 'in.mapped.manifest.json'
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding='utf-8')
    return path, manifest


def dump(d):
    return json.dumps(d, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8') + b'\n'


def renumber(raws):
    out = []
    for i, raw in enumerate(raws):
        d = load_line(raw)
        d['record_seq'] = i
        out.append(dump(d))
    return out


def output_lines(manifest_path, folder, run_id, **kw):
    m = normalize_file(manifest_path, folder / 'out', run_id, **kw)
    with open(folder / 'out' / m['file']['name'], 'rb') as f:
        return m, [load_line(x) for x in f]


def run_changed(rep, fixture, mapped, samples, columns, work):
    run_id, base = f'harness-norm-{fixture}-changed', {}
    for (profile, common), raws in samples.items():
        base[(profile, common)] = renumber(raws)

    def clean_run(key):
        path, manifest = write_input(work / 'clean', mapped, base[key])
        _, lines = output_lines(path, work / 'clean', run_id)
        shutil.rmtree(work / 'clean', ignore_errors=True)
        return manifest, lines

    for name, fx, profile, common, change, status, want, code in CHANGES:
        if fx != fixture:
            continue
        raws = base.get((profile, common), [])
        if len(raws) <= AT:
            rep.row(fixture, f'[changed] {name}', 'TODO', status, '-', 'no sample line in this input')
            continue
        manifest, clean = clean_run((profile, common))
        d = load_line(raws[AT])
        change(d)
        path, _ = write_input(work / 'changed', mapped, raws[:AT] + [dump(d)] + raws[AT + 1:])
        _, lines = output_lines(path, work / 'changed', run_id)
        shutil.rmtree(work / 'changed', ignore_errors=True)
        differ = [i for i, (a, b) in enumerate(zip(clean, lines)) if a['normalization'] != b['normalization']]
        bad, n = [], lines[AT]['normalization']
        if len(clean) != len(lines) or differ != [AT]:
            bad.append(f'changed lines {differ[:4]}')
        c = Context(manifest, run_id, columns)
        for i, line in enumerate(lines):
            bad += check_normalization(line, c, c.target(i)[2])[:2]
        got = {col: (q['status'], q['reason_code']) for r in n['records'] for col, q in r['quality'].items()}
        if n['status'] != status or any(got.get(col) != exp for col, exp in want.items()) \
                or (code and code not in [i['code'] for i in n['issues']]):
            bad.append(f'status {n["status"]}, columns { {k: got.get(k) for k in want} }')
        rep.row(fixture, f'[changed] {name}', 'FAIL' if bad else 'PASS', status, n['status'], f'{bad[:2]}' if bad else
                f'line {AT}: {", ".join(f"{k} {v[0] if v else None}" for k, v in want.items()) or "no result rows"}; '
                f'other {len(lines) - 1} lines unchanged')

    key = next((k for k in base if len(base[k]) > AT), None)
    if key is None:
        return
    raws = base[key]
    manifest, clean = clean_run(key)

    calls = [0]

    def breaking(line, run, file_ref, complete=True):
        """normalize_line with a row composition that raises on one line."""
        calls[0] += 1
        original = Z.compose
        if calls[0] == AT + 1:
            def broken(*a):
                raise RuntimeError('failure injected by the harness')
            Z.compose = broken
        try:
            return normalize_line(line, run, file_ref, complete)
        finally:
            Z.compose = original

    path, _ = write_input(work / 'raise', mapped, raws)
    _, lines = output_lines(path, work / 'raise', run_id, normalizer=breaking)
    shutil.rmtree(work / 'raise', ignore_errors=True)
    differ = [i for i, (a, b) in enumerate(zip(clean, lines)) if a != b]
    n = lines[AT]['normalization']
    ok = differ == [AT] and n['status'] == 'failed' and n['records'] == [] and n['bases'] == [] \
        and [i['code'] for i in n['issues']] == ['INTERNAL_UNEXPECTED'] \
        and {**lines[AT], 'normalization': None} == {**clean[AT], 'normalization': None}
    rep.row(fixture, '[changed] normalization raises', 'PASS' if ok else 'FAIL', 'failed', n['status'],
            'the line keeps its parsed and mapped parts with status failed; other lines unchanged' if ok
            else f'changed lines {differ[:4]}')

    path, _ = write_input(work / 'cut', mapped, raws, status='failed')
    m, lines = output_lines(path, work / 'cut', run_id)
    shutil.rmtree(work / 'cut', ignore_errors=True)
    ok = all(x['normalization']['status'] == 'failed' and x['normalization']['records'] == []
             and [i['code'] for i in x['normalization']['issues']] == ['NORMALIZATION_INPUT_INCOMPLETE']
             for x in lines) and m['observation_counts']['normalized'] == m['observation_counts']['direct'] == 0
    rep.row(fixture, '[changed] target not parsed to its end', 'PASS' if ok else 'FAIL', 'failed',
            m['normalization_status_counts'], 'no result row from a target the manifest lists as failed')

    def line(i, **kw):
        d = load_line(raws[i])
        d.update(kw)
        return dump(d)

    # the repeated key has the value the line already carries, so only the duplicate itself can stop the run
    doubled = raws[AT][:-2] + b',"schema_version":"' + NM.SCHEMA_VERSION.encode() + b'"}\n'
    stops = [
        ('unknown schema_version in a line', raws[:AT] + [line(AT, schema_version='cerberus.mapped.v3')] + raws[AT + 1:],
         None, 'UNSUPPORTED_VERSION'),
        ('last line cut short', raws[:-1] + [raws[-1][:-20]], None, 'UNSUPPORTED_FORMAT'),
        ('empty line', raws[:AT] + [b'\n'] + raws[AT:], None, 'UNSUPPORTED_FORMAT'),
        ('duplicate key in a line', raws[:AT] + [doubled] + raws[AT + 1:], None, 'UNSUPPORTED_FORMAT'),
        ('record_seq skips a number', raws[:AT] + raws[AT + 1:], None, 'UNSUPPORTED_FORMAT'),
        ('file changed after its manifest', raws, 'respace', 'NORMALIZE_FAILED'),
        ('manifest of another version', raws, 'version', 'UNSUPPORTED_VERSION'),
        ('mapped file missing', raws, 'remove', 'INPUT_NOT_FOUND'),
    ]
    for name, data, after, code in stops:
        folder = work / 'stop'
        path, manifest = write_input(folder, mapped, data)
        if after == 'respace':      # same objects, other bytes
            (folder / 'in.mapped.jsonl').write_bytes(b'{ ' + raws[0][1:] + b''.join(raws[1:]))
        elif after == 'version':
            path.write_text(json.dumps(dict(manifest, manifest_version='cerberus.mapped_manifest.v0')), encoding='utf-8')
        elif after == 'remove':
            (folder / 'in.mapped.jsonl').unlink()
        try:
            normalize_file(path, folder / 'out', run_id)
            got, error = 'published', {}
        except NormalizeFailed as ex:
            got, error = ex.code, ex.error()
        published = list((folder / 'out').glob('*.normalized.jsonl')) + list((folder / 'out').glob('*.manifest.json'))
        ok = got == code and set(error) == ERROR_KEYS and not published
        rep.row(fixture, f'[stopped] {name}', 'PASS' if ok else 'FAIL', code, got,
                'run stops with the error object and publishes nothing' if ok else f'published {len(published)} files')
        shutil.rmtree(folder, ignore_errors=True)


# ---- values that rest on other records of the input ----

def write_parts(folder, mapped, parts):
    """A mapped JSONL made of lines of several targets: parts is [(file ref of the target, lines)]."""
    folder.mkdir(parents=True, exist_ok=True)
    raws = renumber([raw for _, lines in parts for raw in lines])
    data = b''.join(raws)
    (folder / 'in.mapped.jsonl').write_bytes(data)
    targets, at = [], 0
    for file_ref, lines in parts:
        target = next(t for t in mapped['targets'] if t.get('records') and t['file_entry_id'] == file_ref)
        targets.append(dict(target, status='parsed', records=len(lines), record_seq_first=at,
                            record_seq_last=at + len(lines) - 1))
        at += len(lines)
    manifest = dict(mapped, targets=targets, file={
        'name': 'in.mapped.jsonl', 'sha256': hashlib.sha256(data).hexdigest(), 'size_bytes': len(data),
        'record_count': len(raws), 'record_seq_first': 0, 'record_seq_last': len(raws) - 1})
    path = folder / 'in.mapped.manifest.json'
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding='utf-8')
    return path, manifest


def changed(raw, *changes):
    d = load_line(raw)
    for change in changes:
        change(d)
    return dump(d)


def other_zone(d):
    """Makes a zone entry tell another UTC offset: one hour less, or a request sent one hour later."""
    for f in d['parsed_snapshot']['fields'] + d['parsed_snapshot']['captures']:
        if f['field_path'].endswith('.timeZone'):
            f['value'] -= 1
        elif f['field_path'] == N.ZONE_REQUEST[1]:
            f['value'] += 3600


def other_minute(d, path='log_clock'):
    """Moves the calendar time an entry starts with by two minutes."""
    for f in d['parsed_snapshot']['captures']:
        if f['field_path'] == path:
            v = f['value']
            f['value'] = f'{v[:14]}{(int(v[14:16]) + 2) % 60:02d}{v[16:]}'


def other_first_entry(d):
    """Moves the time of the first entry a header record carries by two minutes."""
    other_minute(d, 'first_entry_clock')


def other_name(d):
    """Gives a header record another time in the name of its log file: the next day."""
    def next_day(v):
        return f'{v[:6]}{int(v[6:8]) % 28 + 1:02d}{v[8:]}'
    o = _observation(d, 'raw_sample_time')
    o['raw_value'] = next_day(o['raw_value'])
    for f in d['parsed_snapshot']['captures'] + o['source_fields']:
        if f['field_path'] == 'file_name_clock':
            f['value'] = o['raw_value']


def run_anchored(rep, fixture, mapped, kept, samples, columns, work):
    """Inputs built from lines of the fixture so that a value has, lacks or is refused its reference."""
    run_id, cases = f'harness-norm-{fixture}-anchored', []
    U_, V_ = 'unavailable', 'valid'
    # the shortest subtitle file with more than two cues, the rows of the media DB and the entry of its MP4
    cue_files = sorted((k for k, v in kept['cues'].items() if len(v) > 2 and k[1] in kept['mp4']),
                       key=lambda k: len(kept['cues'][k]))
    if cue_files and kept['media']:
        (srt_ref, video), (media_ref, rows) = cue_files[0], next(iter(kept['media'].items()))
        cues, (mp4_ref, entry) = kept['cues'][(srt_ref, video)], kept['mp4'][video]
        own = next(r for r in rows if N._video(_observation(load_line(r), 'file_path')['raw_value'], '.mp4') == video)
        start, end = _observation(load_line(own), 'media_starttime')['raw_value'], \
            _observation(load_line(entry), 'media_endtime')['raw_value']
        late = f'{end[:14]}{(int(end[14:16]) + 2) % 60:02d}{end[16:]}'      # two minutes off, same calendar day
        cases += [
            ('cue time from the start of its video', [(media_ref, rows), (srt_ref, cues)], srt_ref, V_, None, None,
             lambda b: b['definition']['anchor'].get('value_ms') == start
             and b['definition']['anchor']['check'] == {'fat_time_of_the_mp4': None}),
            ('video start checked against the FAT time of the MP4', [(media_ref, rows), (mp4_ref, [entry]), (srt_ref, cues)],
             srt_ref, V_, None, None,
             lambda b: b['definition']['anchor']['check'].get('fat_time_of_the_mp4') == end
             and abs(b['definition']['anchor']['check']['difference_s']) <= N.TOLERANCE_S),
            ('no row of the media DB for the video', [(srt_ref, cues)], srt_ref, U_, N.ANCHOR, 'info', None),
            ('two start times for one video',
             [(media_ref, rows + [changed(own, other_record, set_raw('media_starttime', start + 60000))]), (srt_ref, cues)],
             srt_ref, U_, N.ANCHOR, 'warning', None),
            ('FAT time of the MP4 two minutes from start plus length',
             [(media_ref, rows), (mp4_ref, [changed(entry, set_raw('media_endtime', late))]), (srt_ref, cues)],
             srt_ref, U_, N.ANCHOR, 'warning', None),
        ]
    flight = next((ref for ref, frames in kept['frames'].items() if ref in kept['header'] and len(frames) > 3), None)
    if flight is not None:
        header, frames = kept['header'][flight], kept['frames'][flight]
        first = _observation(load_line(frames[0]), 'raw_sample_time')['raw_value']
        t = next(f['value'] for f in load_line(header)['parsed_snapshot']['fields'] if f['field_path'] == 't')
        back = frames[:2] + [changed(frames[2], set_raw('raw_sample_time', first - 1))] + frames[3:]
        cases += [
            ('frame time from the header of its file', [(flight, [header] + frames)], flight, V_, None, None,
             lambda b: b['definition']['anchor'] == {'field': 't', 'header_time_ms': t, 'first_tick_us': first,
                                                     'frames': len(frames)}),
            ('flight file without its header', [(flight, frames)], flight, U_, N.ANCHOR, 'info', None),
            ('flight file with two headers', [(flight, [header, changed(header, other_record)] + frames)], flight, U_,
             N.ANCHOR, 'warning', None),
            ('a tick that steps back', [(flight, [header] + back)], flight, U_, N.ANCHOR, 'warning', None),
        ]
    log = next((ref for ref, zone in kept['zone'].items() if len(kept['entries'][ref]) > 1), None)
    if log is not None:
        zone, entries = kept['zone'][log][:1], kept['entries'][log]
        told = N.zone_of(load_line(zone[0]), kind_of(load_line(zone[0])['record_ref']))
        cases += [
            ('entry time from the zone entry of its log', [(log, zone + entries)], log, V_, None, None,
             lambda b: told is not None and b['definition']['anchor']['utc_offset_s'] == told
             and (b['definition']['anchor']['entries'], b['definition']['anchor']['entries_turned_down']) == (1, 0)),
            ('log file without a zone entry', [(log, entries)], log, U_, N.ANCHOR, 'info', None),
            ('zone entries that tell two offsets', [(log, zone + [changed(zone[0], other_record, other_zone)] + entries)],
             log, U_, N.ANCHOR, 'warning', None),
            ('zone entry two minutes from its own entry time', [(log, [changed(zone[0], other_minute)] + entries)],
             log, U_, N.ANCHOR, 'warning', None),
        ]
    named = next((ref for ref, labels in kept['labels'].items() if labels and kept['zone'].get(ref)), None)
    if named is not None:
        sent, labels = kept['zone'][named][:1], kept['labels'][named]
        offset = N.zone_of(load_line(sent[0]), kind_of(load_line(sent[0])['record_ref']))
        cases += [
            ('header time from the name of its log file', [(named, sent + labels)], named, V_, None, None,
             lambda b: offset is not None and b['definition']['anchor']['utc_offset_s'] == offset
             and abs(b['definition']['anchor']['check']['difference_s']) <= N.TOLERANCE_S),
            ('header of a log file without a zone entry', [(named, labels)], named, U_, N.ANCHOR, 'info', None),
            ('first entry two minutes from the time in the file name',
             [(named, sent + [changed(x, other_first_entry) for x in labels])], named, U_, N.ANCHOR, 'warning', None),
            ('header records that give two times for one file name',
             [(named, sent + labels[:1] + [changed(x, other_name) for x in labels[1:]])], named, U_, N.ANCHOR,
             'warning', None),
        ]
    for name, parts, of, status, reason, severity, basis_ok in cases:
        folder = work / 'anchored'
        path, manifest = write_parts(folder, mapped, parts)
        _, lines = output_lines(path, folder, run_id)
        shutil.rmtree(folder, ignore_errors=True)
        c = Context(manifest, run_id, columns)
        refs = [c.target(i)[2] for i in range(len(lines))]
        c.at = 0
        anchors, bad, seen = read_anchors(zip(lines, refs)), [], collections.Counter()
        for i, (d, file_ref) in enumerate(zip(lines, refs)):
            n = d['normalization']
            bad += check_normalization(d, c, c.target(i)[2])[:2]
            want_columns = expected_columns(d, anchors, file_ref)[0]
            if sorted(map(repr, want_columns)) != sorted(map(repr, actual_columns(n))):
                bad.append(f'line {i}: columns differ from the Notion rows')
            if file_ref != of or kind_of(d['record_ref']) == 'flight_log_header':
                continue
            for r in n['records']:
                q = r['quality'].get('sample_time_utc_s')
                if q is None:
                    continue
                seen[q['status']] += 1
                issue = next((x for x in n['issues'] if x.get('result_id') == r['result_id']
                              and x['code'] == q['reason_code']), None)
                basis = next((b for b in n['bases'] if b['basis_ref'] in q['basis_refs']), None)
                if (q['status'], q['reason_code']) != (status, reason) \
                        or (severity is not None and (issue is None or issue['severity'] != severity)) \
                        or (basis_ok is not None and (basis is None or not basis_ok(basis))) \
                        or (status == V_ and n['status'] != 'completed'):
                    bad.append(f'line {i}: sample_time_utc_s {q["status"]} {q["reason_code"]} '
                               f'{issue["severity"] if issue else None}')
        if set(seen) != {status}:
            bad.append(f'sample times {dict(seen)}')
        rep.row(fixture, f'[anchor] {name}', 'FAIL' if bad else 'PASS', status, dict(seen), f'{bad[:2]}' if bad else
                f'{sum(seen.values())} sample times {status}' + (f' ({reason}, {severity})' if reason else
                                                                 ', equal to the value computed from the reference'))


def write_markdown(rep, path):
    out = ['# Atom2 normalization harness', '', f'PASS {rep.ok}, FAIL {rep.fail}, TODO {rep.todo}', '',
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
    reader, rep = DfvfsReader(), Report()
    columns = value_columns(common_db())
    work = Path(tempfile.mkdtemp(prefix='atom2norm_'))
    try:
        for fixture, platform in FIXTURES.items():
            if args.fixture and fixture not in args.fixture:
                continue
            run_fixture(rep, fixture, platform, testset / fixture, reader, work, columns)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(f'\nPASS {rep.ok}, FAIL {rep.fail}, TODO {rep.todo}')
    if args.report:
        write_markdown(rep, args.report)
    return 1 if rep.fail else (2 if rep.todo else 0)


if __name__ == '__main__':
    sys.exit(main())
