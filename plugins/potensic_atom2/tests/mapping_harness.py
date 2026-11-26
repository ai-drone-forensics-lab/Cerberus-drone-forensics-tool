#!/usr/bin/env python3
# Development harness for Atom2 mapping (stage 2).
# For each test set fixture: run parse_and_map on evidence_detected.db and check
#   - the JSONL file rules (UTF-8, one object per line, LF, no duplicate keys) and the manifest,
#   - every line against Notion "JSONL 필드" (top-level fields, observations, issues, status rules),
#   - that record_ref / parsed_snapshot are exactly what stage 1 returns for the same record,
#   - the observations of every record against the Notion Atom2 mapping table re-typed in notion_mapping.py,
#   - the examples written in the Notion page, a second run, damaged inputs and a failing mapper.
#
#   python plugins/potensic_atom2/tests/mapping_harness.py --testset <atom2 테스트셋> [--fixture ...] [--report out.md]
import argparse
import collections
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import uuid
import types
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'plugins'))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import damaged_checks as D  # noqa: E402
import notion_mapping as N  # noqa: E402
from parsing_harness import ENCODINGS, FIXTURES, Report, check_record  # noqa: E402
from engine_targets import detected_db  # noqa: E402
from potensic_atom2.parsing import (PLUGIN_ID, RECORD_KEY, parse_target, raw_records, raw_to_json,  # noqa: E402
                                    targets_from_db)
from potensic_atom2.pipeline import EngineRecords, parse_and_map  # noqa: E402

MESSAGE_KINDS = ('app_log_message', 'log_header_label', 'camera_log_message')


def no_duplicates(pairs):
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError('duplicate key in JSON object')
    return dict(pairs)


def reject_constant(name):
    raise ValueError(f'{name} is not valid JSON')


def load_line(raw):
    return json.loads(raw.decode('utf-8'), object_pairs_hook=no_duplicates, parse_constant=reject_constant)


OPTIONAL = '(있을 때만)'     # a component of the Notion field column the source writes only at times


def table(platform):
    """Notion rows as {(profile, kind): [(paths, keys, common field, hold, condition, optional paths)]}."""
    out = collections.defaultdict(list)
    for profile, kind, fields, common, hold in N.ROWS[platform]:
        parts = [p.strip().split('=') for p in fields.split(', ')]
        paths = tuple(p[0] for p in parts)
        optional = tuple(p[0] for p in parts if len(p) > 1 and p[1].endswith(OPTIONAL))
        keys = tuple(p[1].removesuffix(OPTIONAL) for p in parts if len(p) > 1)
        out[(profile, kind)].append((paths, keys, common, hold, N.ROW_CONDITIONS.get((profile, kind, common)),
                                     optional))
    return out


def kind_of(ref):
    return ref['structure'].get('message_kind') if ref['record_kind'] in MESSAGE_KINDS else ref['record_kind']


def expected(d, rows):
    """What the Notion table gives for one parsed record: ([(common field, raw value)], [held common fields])."""
    values = d['parsed_snapshot']['fields'] + d['parsed_snapshot']['captures']
    profile = d['profile_id'].replace('potensic.atom2.', '')
    out, held = [], []
    if d['parsed_snapshot']['parse_status'] in ('error', 'unsupported'):
        return out, held
    for paths, keys, common, hold, condition, optional in rows.get((profile, kind_of(d['record_ref'])), ()):
        found = [f for f in values if f['field_path'] in paths]
        if not found:
            continue
        if condition and not any(f['field_path'] == condition[0] and f.get('value') == condition[1] for f in values):
            continue
        if hold:
            held.append((common, hold))
            continue
        if '[]' in paths[0]:
            by = collections.defaultdict(list)
            for f in found:
                by[f.get('array_index')].append(f)
            groups = [by[k] for k in sorted(by)]
        else:
            groups = [found] if len(paths) > 1 else [[f] for f in found]
        for g in groups:
            have = {f['field_path']: f for f in g}
            ok = {p for p in paths if p in have and have[p]['field_status'] == 'ok'
                  and have[p].get('presence') == 'present'}
            if all(p in ok for p in paths if p not in optional):
                out.append((common, have[paths[0]]['value'] if len(paths) == 1
                            else {k: have[p]['value'] for k, p in zip(keys, paths) if p in ok}))
    return out, held


def check_line(d, seq, platform, run_id, rows):
    bad = []
    if set(d) != set(N.TOP_KEYS):
        return [f'top-level keys differ: {sorted(set(d) ^ set(N.TOP_KEYS))}']
    fixed = {'schema_version': N.SCHEMA_VERSION, 'run_id': run_id, 'record_seq': seq, 'manufacturer': 'Potensic',
             'platform': platform, 'analysis_observations': [], 'normalization': None}
    bad += [f'{k} is {d[k]!r}' for k, v in fixed.items() if d[k] != v or type(d[k]) is not type(v)]
    if d['model'] not in ('Atom2', None) or (platform == 'aircraft' and d['model'] != 'Atom2'):
        bad.append(f'model {d["model"]!r}')
    for k in ('parser_version', 'mapping_version'):
        if not isinstance(d[k], str) or not d[k]:
            bad.append(k)
    if d['mapping_status'] not in N.RECORD_STATUS:
        bad.append(f'mapping_status {d["mapping_status"]!r}')
    bad += check_record({k: d[k] for k in ('profile_id', 'profile_revision', 'record_ref', 'parsed_snapshot')})
    snap, rid = d['parsed_snapshot'], d['record_ref']['record_id']
    values = snap['fields'] + snap['captures'] + snap['auxiliary']
    obs_ids = [o.get('observation_id') for o in d['observations']]
    if len(obs_ids) != len(set(obs_ids)):
        bad.append('duplicate observation_id')
    for o in d['observations']:
        if set(o) != N.OBSERVATION_KEYS:
            bad.append(f'observation keys {sorted(set(o) ^ N.OBSERVATION_KEYS)}')
            continue
        sf = o['source_fields']
        if o['common_field'] not in N.COMMON_FIELDS or o['mapping_status'] not in ('mapped', 'partial') \
                or o['presence'] not in ('present', 'explicit_null') or o['raw_value_encoding'] not in ENCODINGS \
                or o['source_semantics'] != {} or o['context_refs'] != [] or not sf \
                or not all(isinstance(o[k], str) and o[k] for k in ('observation_id', 'role', 'mapping_rule_id',
                                                                    'mapping_condition_id', 'raw_type')):
            bad.append(f'observation {o["common_field"]}: field values')
        if any(f not in values for f in sf):
            bad.append(f'observation {o["common_field"]}: source_fields are not the parsed fields')
        elif len(sf) == 1 and o['raw_value_encoding'] != 'component_object':    # one field, not a grouped row
            if (o['raw_value'], o['raw_type'], o['raw_value_encoding']) != (sf[0]['value'], sf[0]['value_type'],
                                                                           sf[0]['value_encoding']):
                bad.append(f'observation {o["common_field"]}: raw value differs from its source field')
        elif o['raw_value_encoding'] != 'component_object' or o['raw_type'] != 'object' \
                or list(o['raw_value'].values()) != [f['value'] for f in sf] \
                or len({(str(f.get('parent_ref')), f.get('array_index')) for f in sf}) != 1:
            bad.append(f'observation {o["common_field"]}: component object')
    ids = [e['issue_id'] for e in snap['errors']] + [i.get('issue_id') for i in d['issues']]
    if len(ids) != len(set(ids)):
        bad.append('issue ids are not unique in the line')
    for i in d['issues']:
        if not N.ISSUE_KEYS <= set(i) or set(i) - N.ISSUE_KEYS - N.ISSUE_OPTIONAL:
            bad.append('issue keys')
        elif i['stage'] != 'mapping' or i['severity'] not in ('info', 'warning', 'error') or i['record_id'] != rid \
                or not i['code'] or not i['message'] or any(c not in ids for c in i['cause_issue_ids']) \
                or i.get('observation_id', obs_ids[0] if obs_ids else None) not in obs_ids + [None]:
            bad.append(f'issue {i["code"]}')
    status, parse = d['mapping_status'], snap['parse_status']
    if (status in ('mapped', 'partial')) != bool(d['observations']) or (not d['observations'] and not d['issues']):
        bad.append(f'mapping_status {status} with {len(d["observations"])} observations, {len(d["issues"])} issues')
    if parse in ('error', 'unsupported'):
        causes = {c for i in d['issues'] for c in i['cause_issue_ids']}
        if status != 'upstream_error' or causes != {e['issue_id'] for e in snap['errors']}:
            bad.append('unparsed record must be upstream_error and point to its parsing errors')
    want, held = expected(d, rows)
    key = lambda pairs: sorted((c, json.dumps(v, sort_keys=True, ensure_ascii=False)) for c, v in pairs)  # noqa: E731
    if key(want) != key((o['common_field'], o['raw_value']) for o in d['observations']):
        bad.append(f'observations differ from the Notion table: expected {key(want)[:3]}')
    for common, hold in held:
        if not any(i['rule_id'] and i['rule_id'].endswith('.' + common) and hold in i['message'] for i in d['issues']):
            bad.append(f'hold row {common} has no issue with its reason')
    return bad


def read_lines(path):
    with open(path, 'rb') as f:
        return f.read().split(b'\n')


def run_fixture(rep, fixture, platform, fdir, reader, work):
    con = sqlite3.connect(f'file:{detected_db(fdir)}?mode=ro', uri=True)
    run_id, out = f'harness-{fixture}', work / fixture
    rows = table(platform)
    m = parse_and_map(con, reader, out, run_id)
    targets = {t.target_id.hex(): t for t in targets_from_db(con)}
    ready = [t for t in targets.values() if t.status == 'READY' and t.profile]
    parsed = [e for e in m['targets'] if e['status'] == 'parsed']
    ok = m['status'] == 'completed' and len(parsed) == len(ready) and len(m['targets']) == len(targets)
    rep.row(fixture, '[run]', 'PASS' if ok else 'FAIL', len(ready), len(parsed),
            f'{m["file"]["record_count"]} lines, {m["mapping_status_counts"]}' if ok else f'status {m["status"]}')

    path = out / m['file']['name']
    problems, digest, size, seq = [], hashlib.sha256(), 0, 0
    ranges = [(e['record_seq_first'], e['record_seq_last'], e) for e in parsed if e['records']]
    contiguous = [a for a, _, _ in ranges] == [0] + [b + 1 for _, b, _ in ranges[:-1]]

    def stage1():
        for _, _, e in ranges:
            for r in parse_target(con, targets[e['target_id']], reader, {}):
                yield r.to_dict()

    line_bad, stage_bad, counts, hold_counts, rule_ids, example = [], 0, collections.Counter(), collections.Counter(), {}, None
    name, loc, want = N.EXAMPLES.get(fixture, (None, None, None))
    with open(path, 'rb') as f:
        if f.read(3) == b'\xef\xbb\xbf':
            problems.append('file starts with a BOM')
        f.seek(0)
        reference = stage1()
        for raw in f:
            digest.update(raw)
            size += len(raw)
            if not raw.endswith(b'\n') or raw in (b'\n', b'\r\n') or raw.endswith(b'\r\n'):
                problems.append(f'line {seq + 1}: line ending or empty line')
            try:
                d = load_line(raw)
            except ValueError as ex:
                problems.append(f'line {seq + 1}: {ex}')
                seq += 1
                continue
            bad = check_line(d, seq, platform, run_id, rows)
            if bad and len(line_bad) < 5:
                line_bad.append((seq, bad[:2]))
            ref = next(reference, None)
            if ref is None or any(ref[k] != d[k] for k in ('profile_id', 'profile_revision', 'record_ref',
                                                           'parsed_snapshot')):
                stage_bad += 1
            profile, kind = d['profile_id'].replace('potensic.atom2.', ''), kind_of(d['record_ref'])
            for o in d['observations']:
                counts[(profile, kind, o['common_field'])] += 1
                rule_ids.setdefault(o['mapping_rule_id'], set()).add((profile, kind, o['common_field']))
            for i in d['issues']:
                if i['code'] == 'MAPPING_ON_HOLD':
                    hold_counts[(profile, kind, i['rule_id'].rsplit('.', 1)[-1])] += 1
            if name and d['record_ref']['source']['source_file'].endswith(name) \
                    and all(d['record_ref']['locator'].get(k) == v for k, v in loc.items()):
                example = {o['common_field']: o['raw_value'] for o in d['observations']}
            seq += 1
        if next(reference, None) is not None:
            stage_bad += 1
    published = {'sha256': digest.hexdigest(), 'size_bytes': size, 'record_count': seq}
    if any(m['file'][k] != v for k, v in published.items()):
        problems.append('manifest hash, size or count differs from the file')
    if list(out.glob('*.partial')):
        problems.append('.partial file left behind')
    if not contiguous or sum(e['records'] for e in parsed) != seq:
        problems.append('target record ranges do not cover the file')
    rep.row(fixture, '[file] JSONL과 manifest', 'FAIL' if problems else 'PASS', seq, seq,
            f'{problems[:3]}' if problems else f'{size:,} B, UTF-8, LF, no duplicate keys; manifest matches')
    rep.row(fixture, '[contract] JSONL 필드', 'FAIL' if line_bad else 'PASS', seq, seq,
            f'{line_bad[:2]}' if line_bad else 'top-level, observation, issue and status rules on every line')
    rep.row(fixture, '[stage 1 preserved]', 'FAIL' if stage_bad else 'PASS', seq, seq - stage_bad,
            'record_ref and parsed_snapshot equal a fresh parse' if not stage_bad else 'lines differ from a fresh parse')

    put = {(p, k, c) for (p, k), rs in rows.items() for _, _, c, hold, _, _ in rs if not hold}
    hold = {(p, k, c) for (p, k), rs in rows.items() for _, _, c, h, _, _ in rs if h}
    table_bad = []
    if len(N.ROWS[platform]) != N.NOTION_ROW_COUNTS[platform]:
        table_bad.append(f'harness table has {len(N.ROWS[platform])} rows')
    if set(counts) - put:
        table_bad.append(f'observations outside the 넣음 rows: {sorted(set(counts) - put)[:3]}')
    if set(hold_counts) - hold or set(counts) & hold:
        table_bad.append('hold rows produced observations or unknown hold issues')
    if any(len(v) != 1 for v in rule_ids.values()) or len(rule_ids) != len(counts):
        table_bad.append('mapping_rule_id is not one-to-one with table rows')
    seen_put, seen_hold = len(set(counts) & put), len(set(hold_counts) & hold)
    rep.row(fixture, f'[Notion 매핑표 {len(N.ROWS[platform])}행]', 'FAIL' if table_bad or line_bad else 'PASS',
            f'{len(put)}+{len(hold)}', f'{seen_put}+{seen_hold}',
            f'{table_bad}' if table_bad else f'{sum(counts.values()):,} observations from {seen_put} 넣음 rows, '
            f'{sum(hold_counts.values()):,} hold issues from {seen_hold} 보류 rows; rows without data in this input: '
            f'{len(put) + len(hold) - seen_put - seen_hold}')
    if name:
        rep.row(fixture, '[Notion 예시]', 'PASS' if example == want else 'FAIL', len(want), len(example or {}),
                f'{name} {loc}' if example == want else f'got {example}')

    m2 = parse_and_map(con, reader, work / f'{fixture}-rerun', run_id)
    same = m2['file'] == m['file']
    rep.row(fixture, '[rerun]', 'PASS' if same else 'FAIL', '-', '-', 'same run_id gives a byte-identical file'
            if same else 'file differs between runs')
    shutil.rmtree(work / f'{fixture}-rerun', ignore_errors=True)
    run_engine_records(rep, fixture, con, reader, ready, m, path, work)
    run_damaged(rep, fixture, platform, con, reader, ready, rows, work)
    shutil.rmtree(out, ignore_errors=True)


# (name, fixture, profile, file, mutation, status of the changed line, common field that must be missing)
SCENARIOS = [
    ('SRT cue without body', 'aircraft-002', 'aircraft.srt', 'PTSC_0007.SRT', D.drop_line(3), 'partial',
     'raw_latitude'),
    ('invalid UTF-8 in a mapped value', 'android-001', 'android.app_log', 'APP_LOG_20261014141210.log',
     D.first_value_byte('FlightRevGps', 'lat'), 'partial', 'raw_latitude'),
    ('frame cut short', 'android-001', 'android.flight_replay', '1791959915087.txt', D.cut_tail(10),
     'upstream_error', None),
    ('wire checksum on a request', 'ios-001', 'ios.app_log', 'iOS_APP_LOG_20261014133938.log',
     D.flip_hex('cam_msg_0x68'), 'partial', 'request_parameters'),
]
STOPS = [('header lv 2 -> 3', 'android-001', 'android.flight_replay', '1791959915087.txt',
          D.replace_once(b'"lv":2', b'"lv":3'), 'UNSUPPORTED_VERSION')]


def _find(ready, profile, file_name):
    return next((t for t in ready if t.profile.key == profile and t.primary.logical_path.endswith(file_name)), None)


def _without_seq(path):
    """The lines of a mapped JSONL without their place in the file, sorted."""
    out = []
    with open(path, encoding='utf-8') as f:
        for text in f:
            line = json.loads(text)
            line.pop('record_seq')
            out.append(json.dumps(line, sort_keys=True, ensure_ascii=False))
    return sorted(out)


def run_engine_records(rep, fixture, con, reader, ready, direct, direct_path, work):
    """The records as the engine's common parser hands them over (plugin.py) give the same mapped file.

    Then the same with one target left out: without a successful run it must be listed as failed and the lines of
    the other targets must stay as they are.
    """
    execution = types.SimpleNamespace(plugin_id=PLUGIN_ID)

    def feed(out, leave_out=None):
        sink = EngineRecords(con, out, direct['run_id'])
        for t in ready:
            if t is leave_out:
                continue
            for seq, raw in enumerate(raw_records(t, reader, {})):
                sink.consume(types.SimpleNamespace(target_id=uuid.UUID(bytes=t.target_id), source_sequence=seq,
                                                   context={RECORD_KEY: raw_to_json(raw)}, execution=execution))
        return sink.close()

    out = work / f'{fixture}-engine'
    m = feed(out)
    problems = []
    if m['status'] != 'completed' or {e['status'] for e in m['targets']} - {'parsed', 'skipped'}:
        problems.append(f'status {m["status"]}')
    if m['file']['sha256'] != direct['file']['sha256']:
        problems.append('file differs from the direct run')
    rep.row(fixture, '[engine records]', 'FAIL' if problems else 'PASS', len(ready), len(ready),
            f'{problems[:2]}' if problems else 'fed record by record: file byte-identical to the direct run')
    shutil.rmtree(out, ignore_errors=True)

    left = ready[-1]
    m = feed(out, left)
    entry = next(e for e in m['targets'] if e['target_id'] == left.target_id.hex())
    want = {e['target_id']: e['records'] for e in direct['targets'] if e['target_id'] != left.target_id.hex()}
    got = {e['target_id']: e['records'] for e in m['targets'] if e['target_id'] != left.target_id.hex()}
    lines = _without_seq(out / m['file']['name'])
    problems = []
    if m['status'] != 'incomplete' or entry['status'] != 'failed' or entry['records'] != 0 or 'code' not in entry.get('error', {}):
        problems.append(f'status {m["status"]}, target {entry["status"]}')
    if got != want or len(lines) != sum(want.values()) or not set(lines) <= set(_without_seq(direct_path)):
        problems.append('lines of the other targets changed')
    rep.row(fixture, '[engine records] target without a run', 'FAIL' if problems else 'PASS', 'failed', entry['status'],
            f'{problems[:2]}' if problems else f'{left.profile.key}: listed as failed, the other {len(lines)} lines unchanged')
    shutil.rmtree(out, ignore_errors=True)


def run_damaged(rep, fixture, platform, con, reader, ready, rows, work):
    run_id = f'harness-{fixture}-damaged'

    def lines(sub, t, rd, **kw):
        m = parse_and_map(con, rd, work / sub, run_id, targets=[t], **kw)
        data = read_lines(work / sub / m['file']['name'])[:-1]
        shutil.rmtree(work / sub, ignore_errors=True)
        return m, data

    for name, fx, profile, file_name, mutate, status, missing in SCENARIOS:
        if fx != fixture:
            continue
        t = _find(ready, profile, file_name)
        _, clean = lines('clean', t, reader)
        patched = D.PatchedReader(reader, t.primary.vfs_path_spec, mutate(reader.sample(t.primary.vfs_path_spec, None).data))
        _, damaged = lines('damaged', t, patched)
        changed = [i for i, (a, b) in enumerate(zip(clean, damaged)) if a != b]
        bad = []
        if len(clean) != len(damaged) or len(changed) != 1:
            bad.append(f'{len(clean)} clean lines, {len(damaged)} damaged, changed {changed[:4]}')
        else:
            d = load_line(damaged[changed[0]])
            bad += check_line(d, changed[0], platform, run_id, rows)
            errors = {e['issue_id'] for e in d['parsed_snapshot']['errors']}
            upstream = [i for i in d['issues'] if i['code'] == 'MAPPING_UPSTREAM_ERROR']
            if d['mapping_status'] != status or not upstream or not all(
                    i['cause_issue_ids'] and set(i['cause_issue_ids']) <= errors for i in upstream):
                bad.append(f'status {d["mapping_status"]}, upstream issues {len(upstream)}')
            if missing and any(o['common_field'] == missing for o in d['observations']):
                bad.append(f'{missing} was mapped from an unread field')
        rep.row(fixture, f'[damaged] {name}', 'FAIL' if bad else 'PASS', status, '-', f'{bad[:2]}' if bad else
                f'line {changed[0]}: {status}, issue points to the parsing error; other {len(clean) - 1} lines unchanged')

    for name, fx, profile, file_name, mutate, code in STOPS:
        if fx != fixture:
            continue
        t = _find(ready, profile, file_name)
        patched = D.PatchedReader(reader, t.primary.vfs_path_spec, mutate(reader.sample(t.primary.vfs_path_spec, None).data))
        m, data = lines('stopped', t, patched)
        e = m['targets'][0]
        ok = m['status'] == 'incomplete' and e['status'] == 'failed' and e['error']['code'] == code \
            and set(e['error']) == {'code', 'message', 'module', 'occurred_at', 'details'} and len(data) == e['records']
        rep.row(fixture, f'[damaged] {name}', 'PASS' if ok else 'FAIL', 'incomplete', m['status'],
                f'target failed with {e.get("error", {}).get("code")}, {len(data)} lines published')

    t = next((x for x in ready if x.profile.key in ('aircraft.hostapd_conf', 'android.map_db', 'ios.flight_log')), None)
    if t is not None:
        _, clean = lines('clean', t, reader)
        calls = [0]

        def failing(parsed):
            calls[0] += 1
            if calls[0] == 2:
                raise RuntimeError('mapper failure injected by the harness')
            from potensic_atom2.mapping import map_record
            return map_record(parsed)

        _, broken = lines('broken', t, reader, mapper=failing)
        changed = [i for i, (a, b) in enumerate(zip(clean, broken)) if a != b]
        ok = len(clean) == len(broken) and changed == [1]
        if ok:
            a, b = load_line(clean[1]), load_line(broken[1])
            ok = b['mapping_status'] == 'error' and b['observations'] == [] and b['normalization'] is None \
                and [i['code'] for i in b['issues']] == ['INTERNAL_UNEXPECTED'] \
                and b['parsed_snapshot'] == a['parsed_snapshot'] and b['record_ref'] == a['record_ref']
        rep.row(fixture, '[damaged] mapper raises', 'PASS' if ok else 'FAIL', 'error', '-',
                'the line keeps its parsed record with mapping_status error; other lines unchanged' if ok
                else f'changed lines {changed[:4]}')


def write_markdown(rep, path):
    out = ['# Atom2 mapping harness', '', f'PASS {rep.ok}, FAIL {rep.fail}, TODO {rep.todo}', '',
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
    work = Path(tempfile.mkdtemp(prefix='atom2map_'))
    try:
        for fixture, platform in FIXTURES.items():
            if args.fixture and fixture not in args.fixture:
                continue
            run_fixture(rep, fixture, platform, testset / fixture, reader, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(f'\nPASS {rep.ok}, FAIL {rep.fail}, TODO {rep.todo}')
    if args.report:
        write_markdown(rep, args.report)
    return 1 if rep.fail else (2 if rep.todo else 0)


if __name__ == '__main__':
    sys.exit(main())
