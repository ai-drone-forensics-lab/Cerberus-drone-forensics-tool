#!/usr/bin/env python3
# Development harness for the COMMON load of Atom2 (stage 4).
# For each test set fixture: parse_and_map, normalize_file, parse_run rows as the executor would record them, then
# load_file into one COMMON DB shared by all fixtures, and check
#   - the DB constraints and that rows of the other evidence stay as they were,
#   - common_run, source_record and value_basis against the paths of Notion "JSONL과 COMMON DB 대응표",
#   - every column of every result row: columns of normalization.records as written in the final JSONL, columns
#     loaded as mapped against the 그대로 저장 rows of Notion (storage form typed again in notion_loading.py),
#   - the rows and occurrences against the row rule of Notion 3-5, composed here a second time,
#   - the example records, the way back to the Evidence DB, a second load through the command line, a new
#     normalization run,
#   - changed lines, run states the fixtures do not produce, and inputs that must stop the load.
#
#   python plugins/potensic_atom2/tests/loading_harness.py --testset <atom2 테스트셋> [--fixture ...] [--report out.md]
import argparse
import collections
import contextlib
import hashlib
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'plugins'))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import notion_loading as L  # noqa: E402
import notion_normalization as N  # noqa: E402
from engine_targets import detected_db  # noqa: E402
from mapping_harness import kind_of, load_line  # noqa: E402
from normalization_harness import dump, write_input  # noqa: E402
from parsing_harness import FIXTURES, Report  # noqa: E402
from potensic_atom2.loading import LoadFailed, load_file, open_common, parse_runs_from_evidence  # noqa: E402
from potensic_atom2.loading.__main__ import main as command_line  # noqa: E402
from potensic_atom2.normalization import normalize_file  # noqa: E402
from potensic_atom2.pipeline import parse_and_map  # noqa: E402

MIGRATIONS = REPO / 'database' / 'common' / 'migrations'
TABLES = ['common_run', 'source_record', 'value_basis'] + L.RESULT_TABLES + ['analysis_input']
ROW_IDS = {'common_run_id', 'source_record_id', 'position_id', 'behavior_id', 'control_id', 'media_record_id',
           'app_info_id', 'aircraft_id', 'device_id'}
STRUCTURAL = ROW_IDS | {'occurrence', 'observation_role', 'evidence_file_id', 'source_location', 'quality_json',
                        'session_key', 'time_basis_id', 'pos_basis_id', 'height_basis_id'}
HEX64 = set('0123456789abcdef')
SAMPLE = 6      # lines of a changed-input load
AT = 2          # index of the changed line


def canonical(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def connect(path):
    con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    return con


def select_runs(con, run_ids):
    con.execute('create temp table if not exists harness_runs (id text primary key)')
    con.execute('delete from harness_runs')
    con.executemany('insert into harness_runs values (?)', [(r,) for r in run_ids])


def rows_of(con, table):
    return con.execute(f'select t.* from {table} t join harness_runs r on t.common_run_id = r.id order by 1')


def digest(con, run_ids):
    """Hash of every row of the given runs."""
    select_runs(con, run_ids)
    h = hashlib.sha256()
    for table in TABLES:
        for row in rows_of(con, table):
            h.update(repr(tuple(row)).encode('utf-8'))
    return h.hexdigest()


def record_parse_runs(evidence_path, mapped):
    """The executor's part: one parse_run row for every target that was attempted. {target_id: parse_run_id}."""
    con, now, out = sqlite3.connect(str(evidence_path)), datetime.now(timezone.utc).isoformat(timespec='milliseconds'), {}
    for t in mapped['targets']:
        if t['status'] == 'skipped':
            continue
        failed = t['status'] == 'failed'
        run = uuid.uuid4().bytes
        con.execute('insert into parse_run (parse_run_id, target_id, attempt_number, plugin_id, plugin_version, '
                    'parser_version, parse_status, error_code, parsed_record_count, started_at, finished_at) '
                    'values (?,?,1,?,?,?,?,?,?,?,?)',
                    (run, bytes.fromhex(t['target_id']), 'potensic_atom2', 'harness', mapped['parser_version'],
                     'FAILED' if failed else 'SUCCEEDED', t['error']['code'] if failed else None, t['records'], now, now))
        out[t['target_id']] = run.hex()
    con.commit()
    con.close()
    return out


def expected_rows(d, profile, kind):
    """{(table, occurrence): {column: (처리, observation)}} by the row rule of Notion 3-5.

    An array element forms its own row, so does an entry time that is kept apart, and a column that occurs again
    starts the next row; occurrence counts
    the rows of a table inside the record from 0. Written here apart from normalization/rows.py.
    """
    tables, unlisted = {}, []
    for o in d['observations']:
        listed = N.rows_for(profile, kind, o['common_field'])
        if listed is None:
            unlisted.append(o['common_field'])
            continue
        f = o['source_fields'][0]
        element = (canonical(f.get('parent_ref')), f['array_index']) if 'array_index' in f else None
        for table, column, how, arg in listed:
            same = tables.setdefault(table, [])
            group = (element, arg if how == 'entry' else None)
            row = next((r for r in same if r[0] == group and column not in r[1]), None)
            if row is None:
                row = (group, {})
                same.append(row)
            row[1][column] = (how, o)
    return {(t, i): cols for t, rows in tables.items() for i, (_, cols) in enumerate(rows)}, unlisted


def field_refs(observations):
    out = []
    for o in observations:
        for f in o['source_fields']:
            at = {k: f[k] for k in ('field_path', 'locator', 'parent_ref', 'array_index') if k in f}
            if at not in out:
                out.append(at)
    return out


def same_value(db, want):
    if isinstance(want, tuple):                 # JSON column: one serialised JSON value
        return isinstance(db, str) and json.loads(db) == want[1] and db == canonical(want[1])
    return type(db) is type(want) and db == want


class Loaded:
    """Rows of the runs of one load, read back from the COMMON DB."""

    def __init__(self, con, run_ids):
        select_runs(con, run_ids)
        self.runs = {r['common_run_id']: dict(r) for r in rows_of(con, 'common_run')}
        self.records, self.duplicate = {}, 0
        for r in rows_of(con, 'source_record'):
            key = (r['common_run_id'], json.loads(r['record_locator'])['handoff']['record_id'])
            self.duplicate += key in self.records
            self.records[key] = dict(r)
        self.bases = {r['basis_id']: dict(r) for r in rows_of(con, 'value_basis')}
        self.results = {t: {(r['source_record_id'], r['occurrence']): dict(r) for r in rows_of(con, t)}
                        for t in L.RESULT_TABLES}
        self.counts = {t: len(v) for t, v in self.results.items() if v}
        self.counts.update({k: v for k, v in (('source_record', len(self.records)), ('value_basis', len(self.bases)))
                            if v})
        self.analysis = sum(1 for _ in rows_of(con, 'analysis_input'))

    def basis_ref(self, basis_id):
        b = self.bases.get(basis_id)
        return f'{b["basis_kind"]}:{b["basis_key"]}' if b else None


def check_row(row, sr, d, table, occ, want, result, db, file_ref, input_ref, used_bases):
    """Problems of one result row. want: {column: ('normalized', value, quality) | ('direct', value, observation)}."""
    ref, bad, name = d['record_ref'], [], f'{table}.{occ}'
    if row['common_run_id'] != sr['common_run_id'] or bytes(row['evidence_file_id']).hex() != file_ref \
            or bytes(sr['source_file_ref']).hex() != file_ref or row['observation_role'] != kind_of(ref):
        bad.append(f'{name}: run, evidence file or observation role')
    quality = json.loads(row['quality_json'])
    if set(quality) != set(want) or row['quality_json'] != canonical(quality):
        return bad + [f'{name}: quality_json names {sorted(quality)}, expected {sorted(want)}']
    links = {}
    for column, (path, value, source) in want.items():
        q, at = quality[column], f'{name}.{column}'
        if set(q) != L.QUALITY_KEYS:
            bad.append(f'{at}: quality keys')
            continue
        refs = [db.basis_ref(b) for b in q['basis_refs']]
        used_bases.update(q['basis_refs'])
        if path == 'normalized':
            final = ('json', value) if column.endswith('_json') and value is not None else (
                float(value) if L.COLUMN_TYPE[f'{table}.{column}'] == 'REAL' and value is not None else value)
            if not (row[column] is None if final is None else same_value(row[column], final)):
                bad.append(f'{at}: value {row[column]!r}, final JSONL has {value!r}')
            if {**q, 'basis_refs': refs} != source:
                bad.append(f'{at}: quality differs from normalization.records')
        else:
            o, (unit, frame) = source, L.DIRECT_VALID.get(column, (None, None))
            time_basis, basis_name, origin = L.DIRECT_TIME.get(column, (None, None, None))
            status = 'valid' if column in L.DIRECT_VALID else 'preserved'
            if not same_value(row[column], value):
                bad.append(f'{at}: value {row[column]!r}, mapped observation gives {value!r}')
            s = q['source_refs'][0] if len(q['source_refs']) == 1 else {}
            if (q['status'], q['unit'], q['coordinate_frame'], q['time_basis'], q['reason_code']) != (
                    status, unit, frame, time_basis, None) or q['rule_id'] != f'{o["mapping_rule_id"]}.{column}' \
                    or s != {'source_input_ref': input_ref, 'source_file_ref': file_ref, 'run_id': d['run_id'],
                             'record_id': ref['record_id'], 'profile_id': d['profile_id'],
                             'profile_revision': d['profile_revision'], 'snapshot_id': ref['snapshot_id'],
                             'observation_id': o['observation_id'], 'path': None}:
                bad.append(f'{at}: quality of a value loaded as mapped')
            if frame is not None:
                b = db.bases.get(q['basis_refs'][0]) if len(q['basis_refs']) == 1 else None
                definition = json.loads(b['definition_json']) if b else {}
                if b is None or (b['basis_kind'], b['unit'], b['coordinate_frame'], b['time_basis'], b['reference_key'],
                                 b['anchor_record_id']) != ('position', unit, frame, None, None, None) \
                        or b['basis_key'] != f'wgs84.{d["profile_id"]}' or definition.get('crs') != 'EPSG:4326' \
                        or not definition.get('description') or definition['scope'].get('source_input_ref') != input_ref:
                    bad.append(f'{at}: position basis')
                links['pos_basis_id'] = q['basis_refs'][0]
            elif time_basis is not None:
                b = db.bases.get(q['basis_refs'][0]) if len(q['basis_refs']) == 1 else None
                definition = json.loads(b['definition_json']) if b else {}
                if b is None or (b['basis_kind'], b['unit'], b['coordinate_frame'], b['time_basis'], b['reference_key'],
                                 b['anchor_record_id']) != ('time', unit, None, time_basis, f'{origin}.{file_ref}', None)                         or b['basis_key'] != f'{basis_name}.{d["profile_id"]}.{file_ref}'                         or definition.get('origin_kind') != origin or not definition.get('description')                         or definition['scope'].get('source_file_ref') != file_ref:
                    bad.append(f'{at}: time basis')
                links['time_basis_id'] = q['basis_refs'][0]
            elif q['basis_refs']:
                bad.append(f'{at}: basis on a column without one')
    if result is not None:
        for k, v in result['values'].items():
            if k not in result['quality'] and row[k] != v:
                bad.append(f'{name}.{k}: {row[k]!r}, final JSONL has {v!r}')
        for k, v in result['links'].items():
            if v is not None:
                column = L.BASIS_COLUMN[k]
                if db.basis_ref(row[column]) != v or links.setdefault(column, row[column]) != row[column]:
                    bad.append(f'{name}: {column} does not point to {v}')
    if any(row.get(c) != links.get(c) for c in L.BASIS_COLUMN.values() if c in row):
        bad.append(f'{name}: basis columns {[row.get(c) for c in L.BASIS_COLUMN.values()]}')
    used_bases.update(v for v in links.values())
    observations = [src if path == 'direct' else None for path, _, src in want.values()]
    location = json.loads(row['source_location'])
    if location.get('record_locator') != ref['locator'] or not location.get('fields') \
            or any(f not in location['fields'] for f in field_refs([o for o in observations if o is not None])) \
            or (result is not None and any(f not in location['fields'] for f in result['source_location']['fields'])):
        bad.append(f'{name}: source_location')
    aux = set(result['values']) if result is not None else set()
    extra = [c for c, v in row.items() if c not in STRUCTURAL and c not in want and c not in aux and v is not None
             and c not in ('event_role', 'platform')]
    if extra:
        bad.append(f'{name}: columns {extra} hold a value no observation gives')
    if table == 'control':
        roles = {L.EVENT_ROLE[c] for c in want if c in L.EVENT_ROLE}
        if row['event_role'] != (None if not roles else roles.pop() if len(roles) == 1 else 'mixed'):
            bad.append(f'{name}: event_role {row["event_role"]}')
    if table == 'device' and row['platform'] != (d['platform'] if d['platform'] in ('android', 'ios') else None):
        bad.append(f'{name}: device platform {row["platform"]}')
    if table == 'aircraft' and (row['manufacturer'], row['model']) != (None, None):
        bad.append(f'{name}: aircraft manufacturer or model without an observation')
    # 대응표: session_key is record_ref.session_id of the record, NULL where the record has none
    if 'session_key' in row and row['session_key'] != ref.get('session_id') \
            or row.get('aircraft_id') is not None and table != 'aircraft' \
            or row.get('device_id') is not None and table != 'device':
        bad.append(f'{name}: session key differs from record_ref.session_id, or an aircraft or device link '
                   'without a confirmed reference')
    return bad


def check_record_row(sr, d, run_id, file_ref, input_ref):
    ref = d['record_ref']
    want = {'handoff': {'mapped_run_id': d['run_id'], 'record_seq': d['record_seq'], 'record_id': ref['record_id'],
                        'parent_record_id': ref['parent_record_id']},
            'locator_space': ref['locator_space'], 'locator': ref['locator']}
    want.update((k, ref[k]) for k in L.LOCATOR_OPTIONAL if ref.get(k) is not None and (k != 'structure' or ref[k]))
    key = sr['record_identity_key']
    if sr['record_locator'] != canonical(want) or sr['common_run_id'] != run_id \
            or bytes(sr['source_input_ref']).hex() != input_ref or bytes(sr['source_file_ref']).hex() != file_ref \
            or (sr['platform'], sr['record_kind'], sr['source_sequence'], sr['parent_record_id']) != (
                d['platform'], ref['record_kind'], ref['source_sequence'], None) \
            or len(key) != 64 or set(key) - HEX64 or sr['source_record_id'] in (ref['record_id'], d['run_id']):
        return ['source_record columns or record_locator']
    return []


def check_runs(db, report, mapped, final, parse_runs, by_target, evidence, manifest_name):
    """Problems of the common_run rows of one load."""
    bad, input_ref = [], final['input_source_id']
    entries = {e['target_id']: e for e in report['runs']}
    attempted = [t for t in mapped['targets'] if t['status'] != 'skipped']
    if set(entries) != {t['target_id'] for t in attempted} or len(db.runs) != len(attempted):
        return [f'{len(db.runs)} runs for {len(attempted)} attempted targets']
    hashes = set()
    for t in attempted:
        e, seen = entries[t['target_id']], by_target[t['target_id']]
        run = db.runs.get(e['common_run_id'])
        if run is None:
            bad.append(f'run of {t["source_file"]} is not in the DB')
            continue
        m, at = json.loads(run['source_manifest_json']), t['source_file'][-40:]
        problems, stored = seen['no_form'] + seen['open'], seen['rows']
        status = 'FAILED' if t['status'] != 'parsed' else 'SUCCEEDED' if not problems else 'PARTIAL' if stored else 'FAILED'
        hashes.add(run['config_hash'])
        if (bytes(run['case_ref']).hex(), bytes(run['source_input_ref']).hex(), bytes(run['source_parse_run_id']).hex()) \
                != (final['case_id'], input_ref, parse_runs[t['target_id']]) or e['parse_run_id'] != parse_runs[t['target_id']]:
            bad.append(f'{at}: case, input or parse run reference')
        if (run['plugin_id'], run['manufacturer'], run['parser_version'], run['mapping_version'],
                run['normalization_version'], run['schema_version']) != (
                'potensic_atom2', final['manufacturer'], final['parser_version'], final['mapping_version'],
                final['normalization']['version'], str(L.COMMON_VERSION)) \
                or run['schema_version'] == final['schema_version']:
            bad.append(f'{at}: plugin, versions or schema_version')
        if run['run_status'] != status or e['run_status'] != status or run['run_status'] not in L.RUN_STATUS:
            bad.append(f'{at}: run_status {run["run_status"]}, expected {status}')
        if not run['finished_at_utc'] or run['finished_at_utc'] < run['started_at_utc'] \
                or len(run['config_hash']) != 64 or run['config_hash'] == final['normalization']['config_hash'] \
                or hashlib.sha256(canonical(m.get('run_config')).encode('utf-8')).hexdigest() != run['config_hash']:
            bad.append(f'{at}: times or config_hash')
        if run['common_run_id'] in (final['run_id'], final['normalization']['run_id']):
            bad.append(f'{at}: common_run_id repeats a JSONL run id')
        # 대응표: inputs -> platform, handoff_inputs -> mapped run, files -> file id, normalization
        handoff = m.get('handoff_inputs', {}).get(final['run_id'], {})
        first = seen['first']
        want = {k: (first[v] if first else None) for k, v in L.HANDOFF_PATHS.items()} if first else {
            'schema_version': final['schema_version'], 'mapped_run_id': final['run_id'], 'model': None,
            'profile_id': t['profile_id'], 'profile_revision': t['profile_revision'],
            'parser_version': final['parser_version'], 'mapping_version': final['mapping_version']}
        if m.get('inputs', {}).get(input_ref, {}).get('platform') != final['platform'] \
                or any(handoff.get(k) != v for k, v in want.items()) \
                or (handoff.get('target_id'), handoff.get('final_manifest')) != (t['target_id'], manifest_name) \
                or handoff.get('final_file') != final['file'] or handoff.get('mapped_file') != mapped['file'] \
                or (m.get('normalization', {}).get('run_id'), m.get('normalization', {}).get('config_hash')) != (
                    final['normalization']['run_id'], final['normalization']['config_hash']):
            bad.append(f'{at}: source_manifest_json inputs, handoff_inputs or normalization')
        files = m.get('files', {})
        primary = files.get(t['file_entry_id'], {})
        if set(files) != {x['file_entry_id'] for x in t['members']} | {t['file_entry_id']} \
                or (first and any(primary.get(k) != first['record_ref']['source'][v] for k, v in L.FILE_PATHS.items())) \
                or any(files[x['file_entry_id']].get('sha256') not in (x['sha256'], primary.get('sha256'))
                       or files[x['file_entry_id']].get('input') != input_ref for x in t['members']):
            bad.append(f'{at}: source_manifest_json files')
        # 9.4: from the run back to the Evidence DB of this evidence
        attempt = evidence.execute('select target_id, parse_status from parse_run where parse_run_id = ?',
                                   (run['source_parse_run_id'],)).fetchone()
        entry = evidence.execute('select sha256 from file_entry where file_entry_id = ? and input_source_id = ?',
                                 (bytes.fromhex(t['file_entry_id']), run['source_input_ref'])).fetchone()
        member = evidence.execute('select 1 from target_file where target_id = ? and file_entry_id = ?',
                                  (bytes.fromhex(t['target_id']), bytes.fromhex(t['file_entry_id']))).fetchone()
        case = evidence.execute('select case_id from input_source where input_source_id = ?',
                                (run['source_input_ref'],)).fetchone()
        if attempt is None or bytes(attempt[0]).hex() != t['target_id'] or entry is None or member is None \
                or case is None or bytes(case[0]) != bytes(run['case_ref']) \
                or (first and entry[0] is not None and entry[0] != primary.get('sha256')):
            bad.append(f'{at}: run does not lead back to the input, file and parse run of the Evidence DB')
    if len(hashes) > 1:
        bad.append('config_hash differs between the runs of one load')
    return bad


def run_fixture(rep, fixture, platform, fdir, reader, work, common, earlier):
    out, run_id = work / fixture, f'harness-load-{fixture}'
    evidence_path = work / f'{fixture}-evidence.db'
    shutil.copyfile(detected_db(fdir), evidence_path)
    con = sqlite3.connect(f'file:{detected_db(fdir)}?mode=ro', uri=True)
    mapped = parse_and_map(con, reader, out, f'harness-{fixture}')
    con.close()
    final = normalize_file(out / f'harness-{fixture}.mapped.manifest.json', out, run_id)
    manifest_path = out / f'{run_id}.normalized.manifest.json'
    parse_runs = record_parse_runs(evidence_path, mapped)
    db = connect(common)
    before = digest(db, earlier)
    db.close()
    report = load_file(manifest_path, common, parse_runs)
    db = connect(common)
    ids = [e['common_run_id'] for e in report['runs']]
    loaded = Loaded(db, ids)
    attempted = [t for t in mapped['targets'] if t['status'] != 'skipped']
    saved = json.loads((out / f'{run_id}.common_load.json').read_text(encoding='utf-8'))
    ok = report['status'] == 'completed' and len(ids) == len(set(ids)) == len(attempted) \
        and not any(e['reused'] for e in report['runs']) and saved == report and not set(ids) & set(earlier)
    rep.row(fixture, '[run]', 'PASS' if ok else 'FAIL', len(attempted), len(ids),
            f'{report["run_status_counts"]}, rows {report["row_counts"]}')

    foreign = db.execute('pragma foreign_key_check').fetchall()
    intact = db.execute('pragma integrity_check').fetchone()[0]
    ok = not foreign and intact == 'ok' and db.execute('pragma user_version').fetchone()[0] == L.COMMON_VERSION \
        and digest(db, earlier) == before
    rep.row(fixture, '[DB] 제약과 다른 증거', 'PASS' if ok else 'FAIL', 0, len(foreign),
            f'foreign keys and integrity hold; rows of the {len(earlier)} runs loaded earlier are unchanged'
            if ok else f'{foreign[:2]} {intact}')

    # ---- every line against the DB ----
    ranges = sorted((t['record_seq_first'], t['record_seq_last'], t) for t in attempted if t.get('records'))
    by_target = {t['target_id']: {'no_form': 0, 'open': 0, 'rows': 0, 'first': None} for t in attempted}
    entry_of = {e['target_id']: e for e in report['runs']}
    input_ref, at = final['input_source_id'], 0
    row_bad, record_bad, shape_bad, no_form = [], [], [], collections.Counter()
    forms, form_bad = collections.Counter(), []
    counts = collections.Counter()
    used_bases, expected_bases, example = set(), {}, {}
    name, loc, want_example = N.EXAMPLES.get(fixture, (None, None, None))
    samples = collections.defaultdict(list)
    with open(out / final['file']['name'], 'rb') as f:
        for seq, raw in enumerate(f):
            d = load_line(raw)
            while ranges[at][1] < seq:
                at += 1
            t = ranges[at][2]
            seen, run = by_target[t['target_id']], entry_of[t['target_id']]['common_run_id']
            if seen['first'] is None:
                seen['first'] = d
            n, ref = d['normalization'], d['record_ref']
            seen['open'] += sum(1 for i in n['issues'] if i['severity'] != 'info')
            profile, kind = d['profile_id'].replace('potensic.atom2.', ''), kind_of(ref)
            rows, unlisted = expected_rows(d, profile, kind)
            results = {(r['table'], r['occurrence']): r for r in n['records']}
            for b in n['bases']:
                expected_bases[(run, b['basis_ref'])] = b
            sr, stored, bad = loaded.records.get((run, ref['record_id'])), 0, []
            if unlisted:
                bad.append(f'no Notion row for {unlisted[:2]}')
            for (table, occ), cols in rows.items():
                result = results.pop((table, occ), None)
                want = {}
                for column, (how, o) in cols.items():
                    if result is not None and column in result['quality']:
                        want[column] = ('normalized', result['values'][column], result['quality'][column])
                    elif how == 'direct':
                        value = L.stored(table, column, o['raw_value'])
                        form = {bool: 'boolean', dict: 'grouped'}.get(type(o['raw_value']))
                        if form and L.COLUMN_TYPE[f'{table}.{column}'] == 'TEXT':
                            forms[(profile, kind, o['common_field'])] += 1
                            if L.TEXT_FORMS.get((profile, kind, o['common_field'])) != form \
                                    or column not in L.FORM_CHECKED.get(table, ()):
                                form_bad.append(f'{kind}.{o["common_field"]}: {form} in {table}.{column}')
                        if value is L.NoForm:
                            no_form[(profile, kind, o['common_field'])] += 1
                            seen['no_form'] += 1
                        else:
                            want[column] = ('direct', value, o)
                    else:
                        bad.append(f'{table}.{occ}.{column}: no normalization result for a row that is not 그대로 저장')
                if result is not None and set(result['quality']) - set(cols):
                    bad.append(f'{table}.{occ}: normalization result has columns outside the row')
                row = loaded.results[table].pop((sr['source_record_id'], occ), None) if sr else None
                if not want:
                    if row is not None:
                        bad.append(f'{table}.{occ}: row stored although no column of it has a value or a final null')
                    continue
                stored += 1
                if row is None:
                    bad.append(f'{table}.{occ}: row is not in the DB')
                    continue
                bad += check_row(row, sr, d, table, occ, want, result, loaded, t['file_entry_id'], input_ref, used_bases)
                counts.update(f'{p} columns' for p, _, _ in want.values())
                counts[table] += 1
                if name and ref['source']['source_file'].endswith(name) and all(ref['locator'].get(k) == v for k, v in loc.items()):
                    example[table] = (row, {o['common_field']: o['raw_value'] for _, o in cols.values()})
            if profile == CASE_PROFILES.get(fixture) and len(samples[profile]) < SAMPLE and seq - ranges[at][0] >= 40 \
                    and CASE_FIELD[profile] in [o['common_field'] for o in d['observations']] \
                    and not any(q['status'] == 'not_recorded' for r in n['records'] for q in r['quality'].values()):
                samples[profile].append((seq, dump({**d, 'normalization': None})))
            if profile == FORM_PROFILE.get(fixture) and len(samples['form']) < SAMPLE and seq - ranges[at][0] >= 40 \
                    and {FORM_FIELD, FORM_KEPT} <= {o['common_field'] for o in d['observations']} \
                    and all(type(o['raw_value']) is str for o in d['observations']
                            if o['common_field'] in (FORM_FIELD, FORM_KEPT)):
                samples['form'].append((seq, dump({**d, 'normalization': None})))
            if results:
                bad.append(f'normalization results {sorted(results)} belong to no row of the record')
            seen['rows'] += stored
            if stored:
                if sr is None:
                    record_bad.append((seq, 'no source_record'))
                else:
                    sr['seen'] = True
                    problems = check_record_row(sr, d, run, t['file_entry_id'], input_ref)
                    if problems and len(record_bad) < 5:
                        record_bad.append((seq, problems[0]))
            elif sr is not None:
                record_bad.append((seq, 'source_record of a record without a stored row'))
            if bad and len(row_bad) < 6:
                row_bad.append((seq, bad[:2]))
    extra = {t: len(v) for t, v in loaded.results.items() if v}
    unseen = sum(1 for r in loaded.records.values() if not r.get('seen'))
    if extra or unseen or loaded.duplicate or loaded.analysis:
        shape_bad.append(f'rows no line accounts for: {extra}, source_record {unseen}, duplicates {loaded.duplicate}, '
                         f'analysis_input {loaded.analysis}')
    actual = dict(sorted(loaded.counts.items()))
    if actual != report['row_counts'] or report['issue_counts'].get('LOAD_VALUE_NOT_STORABLE', 0) != sum(no_form.values()) \
            or set(report['issue_counts']) - {'LOAD_VALUE_NOT_STORABLE'}:
        shape_bad.append(f'report rows {report["row_counts"]} or issues {report["issue_counts"]} differ from the DB {actual}')

    bad = check_runs(loaded, report, mapped, final, parse_runs, by_target, sqlite3.connect(str(evidence_path)),
                     manifest_path.name)
    rep.row(fixture, '[common_run] 대응표와 Evidence 연결', 'FAIL' if bad else 'PASS', len(attempted), len(loaded.runs),
            f'{bad[:2]}' if bad else 'references, versions, status, config hash and the inputs / files / '
            'handoff_inputs / normalization paths of source_manifest_json; every run leads back to its parse_run, '
            'file_entry and input_source')
    rep.row(fixture, '[source_record] 대응표', 'FAIL' if record_bad else 'PASS', len(loaded.records),
            len(loaded.records) - len(record_bad), f'{record_bad[:2]}' if record_bad else
            'one row per record with a stored result; platform, kind, sequence, file and record_locator '
            '(handoff, locator, structure, snapshot) as in the line')

    basis_bad = []
    for (run, ref), b in expected_bases.items():
        got = next((r for r in loaded.bases.values() if r['common_run_id'] == run
                    and f'{r["basis_kind"]}:{r["basis_key"]}' == ref), None)
        if got is None or (got['unit'], got['time_basis'], got['coordinate_frame'], got['reference_key'],
                           got['anchor_record_id']) != (b['unit'], b['time_basis'], b['coordinate_frame'],
                                                        b['reference_key'], None) \
                or json.loads(got['definition_json']) != {**b['definition'], 'handoff': {'basis_ref': ref}} \
                or json.loads(got['uncertainty_json']) != b['uncertainty'] or got['basis_id'] == ref:
            basis_bad.append(ref)
    unused = set(loaded.bases) - used_bases
    rep.row(fixture, '[value_basis] 기준', 'FAIL' if basis_bad or unused else 'PASS', len(loaded.bases),
            len(loaded.bases) - len(basis_bad) - len(unused), f'{basis_bad[:2]} unused {len(unused)}' if basis_bad or unused
            else f'{len(expected_bases)} bases of normalization.bases and {len(loaded.bases) - len(expected_bases)} of '
            'values loaded as mapped; definition keeps the JSONL basis_ref; every basis is used by a row')

    direct, normalized = counts['direct columns'], counts['normalized columns']
    here = {k: v for k, v in L.TEXT_FORMS.items() if k[0].startswith(platform)}
    ok = not row_bad and not shape_bad and not no_form and direct == final['observation_counts']['direct']
    rep.row(fixture, '[결과 행] 정규화 결과와 그대로 저장', 'PASS' if ok else 'FAIL',
            final['observation_counts']['direct'], direct + sum(no_form.values()),
            f'{(row_bad + shape_bad)[:2]}' if not ok else
            f'{normalized:,} columns equal normalization.records, {direct:,} columns equal the mapped observation in '
            f'the form of its column; rows and occurrences follow 3-5; '
            f'{ {k: counts[k] for k in L.RESULT_TABLES if counts[k]} }')
    # 9.5: the listed rows arrive as a boolean or a grouped value and are stored in the form of the spec (each value
    # is compared in [결과 행]); the DB refuses another text in the checked columns of the rows just stored
    probe, state = [], digest(db, ids)
    db.commit()
    other = sqlite3.connect(str(common), isolation_level=None)
    for table, columns in L.FORM_CHECKED.items():
        key = f'{table}_id'
        for column in columns:
            row = other.execute(f'select t.{key} from {table} t join common_run r using (common_run_id) '
                                f'where t.{column} is not null and r.common_run_id in ({",".join("?" * len(ids))}) '
                                'limit 1', ids).fetchone()
            if row is None:
                continue
            for text in L.OUT_OF_FORM:
                other.execute('begin')
                try:
                    other.execute(f'update {table} set {column} = ? where {key} = ?', (text, row[0]))
                    probe.append(f'{table}.{column} took {text!r}')
                except sqlite3.IntegrityError:
                    pass
                other.execute('rollback')
    other.close()
    ok = not form_bad and not probe and not no_form and set(forms) == set(here) and digest(db, ids) == state
    rep.row(fixture, f'[표현 규칙] 참/거짓과 묶음 값 {len(here)}행', 'PASS' if ok else 'FAIL', len(here), len(forms),
            f'{(form_bad + probe)[:3]} not stored {dict(no_form)}' if not ok else
            f'{sum(forms.values())} values stored as 1/0 or one JSON object: '
            f'{ {f"{k[1]}.{k[2]}": v for k, v in forms.items()} }; the DB refuses {L.OUT_OF_FORM} in '
            f'{[f"{t}.{c}" for t, cs in L.FORM_CHECKED.items() for c in cs]}' if forms else 'no such value in this input')
    if name:
        bad = [f'{t}.{k}' for t, values in want_example.items() for k, v in values.items()
               if t not in example or example[t][0][k] != v]
        if fixture == 'ios-001' and not bad:       # the count loaded as mapped shares the row of the converted values
            row, raws = example['time_position']
            if row['satellite_count'] != raws.get('raw_satellite_count') or row['satellite_count'] is None:
                bad.append('time_position.satellite_count')
        rep.row(fixture, '[Notion 예시]', 'FAIL' if bad else 'PASS', len(want_example), len(example),
                f'{bad}' if bad else f'{name} {loc}')

    state = digest(db, ids)
    db.close()
    again_dir = work / f'{fixture}-again'
    with contextlib.redirect_stdout(io.StringIO()):     # the command line, with the parse runs of the Evidence DB
        code = command_line([str(manifest_path), '--common', str(common), '--evidence', str(evidence_path),
                             '--report-dir', str(again_dir)])
    again = json.loads((again_dir / f'{run_id}.common_load.json').read_text(encoding='utf-8'))
    db = connect(common)
    # a later attempt of a target is the one the Evidence DB names for it
    retried = work / f'{fixture}-retried.db'
    shutil.copyfile(evidence_path, retried)
    con, first, newer = sqlite3.connect(str(retried)), attempted[0]['target_id'], uuid.uuid4().bytes
    con.execute('insert into parse_run (parse_run_id, target_id, attempt_number, plugin_id, plugin_version, '
                "parse_status, started_at) values (?, ?, 2, 'potensic_atom2', 'harness', 'RUNNING', ?)",
                (newer, bytes.fromhex(first), datetime.now(timezone.utc).isoformat(timespec='milliseconds')))
    con.commit()
    latest = parse_runs_from_evidence(con)
    con.close()
    ok = code == 0 and all(e['reused'] for e in again['runs']) and digest(db, ids) == state \
        and again['row_counts'] == report['row_counts'] and [e['common_run_id'] for e in again['runs']] == ids \
        and digest(db, earlier) == before and latest == {**parse_runs, first: newer.hex()}
    rep.row(fixture, '[rerun] 같은 최종 JSONL 다시 적재', 'PASS' if ok else 'FAIL', len(ids),
            sum(e['reused'] for e in again['runs']), 'through the command line with the parse runs of the Evidence DB: '
            'every run is reused and no row changes' if ok else f'exit {code}, rows changed or parse runs differ')
    if fixture == 'aircraft-002':
        renormalized = normalize_file(out / f'harness-{fixture}.mapped.manifest.json', out, f'{run_id}-second')
        db.close()
        second = load_file(out / f'{run_id}-second.normalized.manifest.json', common, parse_runs)
        db = connect(common)
        new = [e['common_run_id'] for e in second['runs']]
        ok = not set(new) & set(ids) and digest(db, ids) == state and second['row_counts'] == report['row_counts'] \
            and second['run_status_counts'] == report['run_status_counts'] and renormalized['file']['record_count'] \
            and not db.execute('pragma foreign_key_check').fetchall()
        rep.row(fixture, '[새 실행] 다시 정규화한 파일 적재', 'PASS' if ok else 'FAIL', len(ids), len(set(new) - set(ids)),
                'new common_run ids with the same row counts; the rows of the first load are unchanged' if ok
                else 'runs or rows of the first load changed')
        ids = ids + new
    db.close()
    run_changed(rep, fixture, mapped, samples, work)
    run_forms(rep, fixture, mapped, samples, work)
    shutil.rmtree(out, ignore_errors=True)
    return ids


# ---- changed inputs ----

CASE_PROFILES = {'aircraft-002': 'aircraft.srt', 'android-001': 'android.app_log'}
CASE_FIELD = {'aircraft.srt': 'raw_latitude', 'android.app_log': 'raw_latitude'}
TARGET_RUN = uuid.UUID(int=7).hex
ID_COLUMNS = ROW_IDS | {'evidence_file_id'}


def view(path):
    """{record_id: {(table, occurrence): row without ids}} of a COMMON DB, bases named by their JSONL reference."""
    con = connect(path)
    basis = {r['basis_id']: f'{r["basis_kind"]}:{r["basis_key"]}' for r in con.execute('select * from value_basis')}
    record = {r['source_record_id']: json.loads(r['record_locator'])['handoff']['record_id']
              for r in con.execute('select * from source_record')}
    out = collections.defaultdict(dict)
    for table in L.RESULT_TABLES:
        for r in con.execute(f'select * from {table}'):
            item = {k: v for k, v in dict(r).items() if k not in ID_COLUMNS}
            quality = json.loads(item['quality_json'])
            for q in quality.values():
                q['basis_refs'] = [basis.get(b, f'not a basis id: {b}') for b in q['basis_refs']]
            item['quality_json'] = quality
            item.update((c, basis.get(item[c])) for c in L.BASIS_COLUMN.values() if c in item)
            out[record[r['source_record_id']]][(table, r['occurrence'])] = item
    status = [r[0] for r in con.execute('select run_status from common_run')]
    con.close()
    return dict(out), status


def result(n, table):
    return next(r for r in n['records'] if r['table'] == table)


def set_value(table, column, value):
    def change(d):
        result(d['normalization'], table)['values'][column] = value
    return change


def no_reason(d):
    result(d['normalization'], 'time_position')['quality']['sample_time_utc_s']['reason_code'] = None


def move_result(d):
    r = result(d['normalization'], 'behavior')
    r['occurrence'], r['result_id'] = 3, r['result_id'].rsplit('.', 1)[0] + '.3'


def drop_result(d):
    d['normalization']['records'].remove(result(d['normalization'], 'behavior'))


def drop_bases(d):
    d['normalization']['bases'] = []


def redefine_basis(d):
    d['normalization']['bases'][0]['definition']['description'] = 'another definition'


def refuse(d):
    n = d['normalization']
    n.update(status='failed', records=[], bases=[], issues=[{
        'issue_id': f'{d["record_ref"]["record_id"]}.n0', 'stage': 'normalization_input',
        'code': 'NORMALIZATION_INPUT_INVALID', 'severity': 'error', 'message': 'changed by the harness',
        'record_id': d['record_ref']['record_id'], 'field_path': None, 'locator': None, 'rule_id': None,
        'cause_issue_ids': []}])


def analysis_result(d):
    d['normalization']['analysis_results'] = [{'result_id': 'x', 'status': 'valid', 'normalized_value': 1}]


def set_raw(common, value, parsed=True):
    def change(d):
        o = next(o for o in d['observations'] if o['common_field'] == common)
        snap = d['parsed_snapshot']
        twins = [x for x in snap['fields'] + snap['captures'] if x in o['source_fields']]
        o['raw_value'] = value
        if parsed:
            for x in twins + o['source_fields']:
                x['value'] = value
    return change


def absent(rows):
    return rows is None


def without(table, column, *kept):
    """The row is stored without one column; the columns named in kept still have their value."""
    def check(rows):
        row = (rows or {}).get((table, 0))
        return row is not None and row[column] is None and column not in row['quality_json'] \
            and all(row[k] is not None for k in kept)
    return check


INCONSISTENT, NOT_STORABLE = 'LOAD_RESULT_INCONSISTENT', 'LOAD_VALUE_NOT_STORABLE'
# (name, fixture, change of the line, load log code, what must hold for the rows of the changed record)
CHANGES = [
    ('valid value of another type', 'aircraft-002', set_value('time_position', 'latitude_deg', '37.2'), INCONSISTENT, absent),
    ('valid column without a value', 'aircraft-002', set_value('time_position', 'height_m', None), INCONSISTENT, absent),
    ('unavailable without a reason', 'aircraft-002', no_reason, INCONSISTENT, absent),
    ('value the DB constraint rejects', 'aircraft-002', set_value('behavior', 'horizontal_speed_m_s', -2.5),
     'STORE_WRITE_FAILED', absent),
    ('result under another occurrence', 'aircraft-002', move_result, INCONSISTENT, absent),
    ('result missing for a converted column', 'aircraft-002', drop_result, INCONSISTENT, absent),
    ('basis missing from the line', 'aircraft-002', drop_bases, INCONSISTENT, absent),
    ('basis defined differently', 'aircraft-002', redefine_basis, INCONSISTENT, absent),
    ('record refused by normalization', 'aircraft-002', refuse, 'LOAD_INPUT_REFUSED', absent),
    ('analysis result without a registered key', 'aircraft-002', analysis_result, INCONSISTENT, absent),
    ('satellite count below zero', 'android-001', set_raw('raw_satellite_count', -3), NOT_STORABLE,
     without('time_position', 'satellite_count', 'latitude_deg', 'longitude_deg')),
    ('satellite count as text', 'android-001', set_raw('raw_satellite_count', '12'), NOT_STORABLE,
     without('time_position', 'satellite_count', 'latitude_deg', 'longitude_deg')),
    ('observation changed after normalization', 'android-001', set_raw('raw_satellite_count', 5, parsed=False),
     'LOAD_OBSERVATION_EXCLUDED', without('time_position', 'satellite_count', 'latitude_deg', 'longitude_deg')),
]


def prepare(folder, mapped, raws, status='parsed'):
    """A final JSONL of its own for the given mapped lines. Returns (final manifest path, manifest, lines, target)."""
    lines = []
    for i, raw in enumerate(raws):
        d = load_line(raw)
        d['record_seq'] = i
        lines.append(dump(d))
    path, small = write_input(folder, mapped, lines, status=status)
    m = normalize_file(path, folder, 'case')
    with open(folder / m['file']['name'], 'rb') as f:
        return folder / 'case.normalized.manifest.json', m, [load_line(x) for x in f], small['targets'][0]


def rewrite(folder, m, lines, raw=None):
    """Writes the lines and a manifest that describes them."""
    data = raw if raw is not None else b''.join(dump(d) for d in lines)
    (folder / m['file']['name']).write_bytes(data)
    described = dict(m, file=dict(m['file'], sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data),
                                  record_count=data.count(b'\n')))
    (folder / 'case.normalized.manifest.json').write_text(json.dumps(described, ensure_ascii=False), encoding='utf-8')


def old_schema(path):
    con = sqlite3.connect(str(path))
    for script in sorted(MIGRATIONS.glob('*.sql'))[:-1]:
        con.executescript(script.read_text(encoding='utf-8'))
    con.close()


def changed(rep, fixture, tag, folder, path, m, clean, parse_runs, base, cases):
    """Loads the sample lines once per case with line AT changed; the other records must stay as they were."""
    rid = clean[AT]['record_ref']['record_id']
    for name, change, code, holds in cases:
        lines = [json.loads(json.dumps(d)) for d in clean]
        change(lines[AT])
        rewrite(folder, m, lines)
        db = folder / 'changed.db'
        db.unlink(missing_ok=True)
        shutil.rmtree(folder / 'changed', ignore_errors=True)
        report = load_file(path, db, parse_runs, report_dir=folder / 'changed')
        got, run_status = view(db)
        others = all(got.get(k) == v for k, v in base.items() if k != rid) and set(got) - {rid} == set(base) - {rid}
        entry = report['runs'][0]
        ok = others and holds(got.get(rid)) and run_status == ['PARTIAL'] and entry['issue_counts'].get(code) == 1 \
            and any(s['code'] == code and s['record_id'] == rid for s in entry['issues'])
        rep.row(fixture, f'{tag} {name}', 'PASS' if ok else 'FAIL', code,
                ','.join(entry['issue_counts']) or '-', f'line {AT} {"not stored" if got.get(rid) is None else "stored without the column"}'
                f'; the other {len(clean) - 1} records as in the clean load; run PARTIAL' if ok
                else f'others same {others}, run {run_status}, issues {entry["issue_counts"]}')


# Spec 9.5 at the loader. A checked column refuses the words true and false and a broken object, so the record is
# not stored (10.3: DB 쓰기 실패는 처리 로그에 남긴다); a list or a fraction has no form in a text column, so the
# value alone is left out. The lines are FlightRevState entries, whose flight_state is a text.
FORM_PROFILE = {'android-001': 'android.app_log'}
FORM_FIELD, FORM_KEPT = 'flight_state', 'flight_mode'


def run_forms(rep, fixture, mapped, samples, work):
    if fixture not in FORM_PROFILE:
        return
    raws = [raw for _, raw in samples['form']]
    if len(raws) < SAMPLE:
        rep.row(fixture, '[형식 밖의 값]', 'TODO', SAMPLE, len(raws), 'no sample lines in this input')
        return
    folder = work / 'forms'
    shutil.rmtree(folder, ignore_errors=True)
    path, m, clean, target = prepare(folder, mapped, raws)
    parse_runs = {target['target_id']: TARGET_RUN}
    load_file(path, folder / 'clean.db', parse_runs)
    base, status = view(folder / 'clean.db')
    texts = [rows.get(('behavior', 0), {}).get(FORM_FIELD) for rows in base.values()]
    ok = len(base) == len(clean) and status in (['SUCCEEDED'], ['PARTIAL']) and all(type(t) is str for t in texts)
    rep.row(fixture, '[형식 밖의 값] 기준 적재', 'PASS' if ok else 'FAIL', len(clean), len(base),
            f'{len(clean)} FlightRevState lines stored with the text of {FORM_FIELD}, run {status}')
    kept = without('behavior', FORM_FIELD, FORM_KEPT)
    changed(rep, fixture, '[형식 밖의 값]', folder, path, m, clean, parse_runs, base, [
        ('the word true in a checked column', set_raw(FORM_FIELD, 'true'), 'STORE_WRITE_FAILED', absent),
        ('the word False in a checked column', set_raw(FORM_FIELD, 'False'), 'STORE_WRITE_FAILED', absent),
        ('a broken object in a checked column', set_raw(FORM_FIELD, '{broken'), 'STORE_WRITE_FAILED', absent),
        ('a list in a text column', set_raw(FORM_FIELD, ['a', 'b']), NOT_STORABLE, kept),
        ('a fraction in a text column', set_raw(FORM_FIELD, 1.5), NOT_STORABLE, kept),
    ])
    shutil.rmtree(folder, ignore_errors=True)


def run_changed(rep, fixture, mapped, samples, work):
    profile = CASE_PROFILES.get(fixture)
    if profile is None:
        return
    raws = [raw for _, raw in samples[profile]]
    if len(raws) < SAMPLE:
        rep.row(fixture, '[changed]', 'TODO', SAMPLE, len(raws), 'no sample lines in this input')
        return
    folder = work / 'case'
    shutil.rmtree(folder, ignore_errors=True)
    path, m, clean, target = prepare(folder, mapped, raws)
    parse_runs = {target['target_id']: TARGET_RUN}
    load_file(path, folder / 'clean.db', parse_runs)
    base, status = view(folder / 'clean.db')
    ok = len(base) == len(clean) and status in (['SUCCEEDED'], ['PARTIAL'])
    rep.row(fixture, '[changed] 기준 적재', 'PASS' if ok else 'FAIL', len(clean), len(base),
            f'{len(clean)} sample lines of {profile} stored, run {status}')
    changed(rep, fixture, '[changed]', folder, path, m, clean, parse_runs, base,
            [(name, change, code, holds) for name, fx, change, code, holds in CHANGES if fx == fixture])
    if fixture != 'aircraft-002':
        shutil.rmtree(folder, ignore_errors=True)
        return
    run_states(rep, fixture, mapped, raws, base, work)

    clean_raw = b''.join(dump(d) for d in clean)
    mapped_manifest = folder / m['input']['manifest']
    kept = mapped_manifest.read_bytes()

    def version(_):
        (folder / 'case.normalized.manifest.json').write_text(json.dumps(dict(m, manifest_version='cerberus.normalized_manifest.v0')), encoding='utf-8')

    def other_rules(_):
        changed = dict(m, normalization=dict(m['normalization'], config_hash='0' * 64))
        (folder / 'case.normalized.manifest.json').write_text(json.dumps(changed), encoding='utf-8')

    def respaced(_):
        (folder / m['file']['name']).write_bytes(b'{ ' + clean_raw[1:])

    def cut(_):
        rewrite(folder, m, None, clean_raw[:-20])

    def gap(_):
        rewrite(folder, m, clean[:AT] + clean[AT + 1:])

    def no_mapped(_):
        mapped_manifest.unlink()

    def no_file(_):
        (folder / m['file']['name']).unlink()

    stops = [('final manifest of another version', version, 'UNSUPPORTED_VERSION', parse_runs, None),
             ('normalized with other rules', other_rules, 'UNSUPPORTED_VERSION', parse_runs, None),
             ('file changed after its manifest', respaced, 'INPUT_READ_FAILED', parse_runs, None),
             ('last line cut short', cut, 'UNSUPPORTED_FORMAT', parse_runs, None),
             ('record_seq skips a number', gap, 'UNSUPPORTED_FORMAT', parse_runs, None),
             ('mapped manifest missing', no_mapped, 'INPUT_NOT_FOUND', parse_runs, None),
             ('final JSONL missing', no_file, 'INPUT_NOT_FOUND', parse_runs, None),
             ('no parse_run for the target', None, 'STORE_WRITE_FAILED', {}, None),
             ('COMMON DB of an older schema', None, 'UNSUPPORTED_VERSION', parse_runs, old_schema)]
    for name, damage, code, runs, make_db in stops:
        rewrite(folder, m, clean)
        mapped_manifest.write_bytes(kept)
        db, reports = folder / 'stop.db', folder / 'stop'
        db.unlink(missing_ok=True)
        shutil.rmtree(reports, ignore_errors=True)
        if make_db:
            make_db(db)
        if damage:
            damage(None)
        try:
            load_file(path, db, runs, report_dir=reports)
            got, error = 'loaded', {}
        except LoadFailed as ex:
            got, error = ex.code, ex.error()
        stored = 0
        if db.exists():
            con = sqlite3.connect(str(db))
            if con.execute("select count(*) from sqlite_master where name = 'common_run'").fetchone()[0]:
                stored = con.execute('select count(*) from common_run').fetchone()[0] \
                    + con.execute('select count(*) from source_record').fetchone()[0]
            con.close()
        ok = got == code and set(error) == L.ERROR_KEYS and error.get('module') == 'potensic_atom2.loading' \
            and not stored and not list(reports.glob('*.json'))
        rep.row(fixture, f'[stopped] {name}', 'PASS' if ok else 'FAIL', code, got,
                'the load stops with the error object; no row and no report are written' if ok
                else f'{stored} rows stored, error {error}')
    shutil.rmtree(folder, ignore_errors=True)


def run_states(rep, fixture, mapped, raws, base, work):
    """Loads that end in a state the fixtures do not produce."""
    folder = work / 'state'
    # a target that was not parsed to its end: the run is kept as FAILED and nothing of the target is stored
    shutil.rmtree(folder, ignore_errors=True)
    path, m, lines, target = prepare(folder, mapped, raws, status='failed')
    (folder / 'parse_runs.json').write_text(json.dumps({target['target_id']: TARGET_RUN}), encoding='utf-8')
    with contextlib.redirect_stdout(io.StringIO()):
        code = command_line([str(path), '--common', str(folder / 'failed.db'), '--parse-runs',
                             str(folder / 'parse_runs.json')])
    report = json.loads((folder / 'case.common_load.json').read_text(encoding='utf-8'))
    stored, status = view(folder / 'failed.db')
    con = connect(folder / 'failed.db')
    run = con.execute('select * from common_run').fetchone()
    con.close()
    entry = report['runs'][0]
    handoff = json.loads(run['source_manifest_json'])['handoff_inputs'][m['run_id']]
    ok = code == 1 and status == ['FAILED'] and not stored and (entry['run_status'], entry['lines'], entry['rows']) == (
        'FAILED', len(lines), {}) and run['finished_at_utc'] and handoff['target_status'] == 'failed' \
        and bytes(run['source_parse_run_id']).hex() == TARGET_RUN
    rep.row(fixture, '[상태] 끝까지 파싱되지 않은 대상', 'PASS' if ok else 'FAIL', 'FAILED', status,
            f'the run keeps its parse run and manifest, {len(lines)} lines counted, no row stored, exit code 1'
            if ok else f'exit {code}, {len(stored)} records stored, report {entry["run_status"]}')

    # a parsed target without records gets a run of its own; a skipped target gets none
    shutil.rmtree(folder, ignore_errors=True)
    path, m, lines, target = prepare(folder, mapped, raws)
    mapped_path = folder / m['input']['manifest']
    small = json.loads(mapped_path.read_text(encoding='utf-8'))
    empty = dict(target, target_id=uuid.UUID(int=11).hex, target_fingerprint='harness-empty',
                 file_entry_id=uuid.UUID(int=12).hex, source_file='harness/empty', records=0, record_seq_first=None,
                 record_seq_last=None, members=[{'role': 'primary', 'file_entry_id': uuid.UUID(int=12).hex,
                                                 'sha256': hashlib.sha256(b'').hexdigest()}])
    skipped = dict(empty, target_id=uuid.UUID(int=13).hex, status='skipped', reason='target_status BLOCKED',
                   profile_id=None, profile_revision=None)
    small['targets'] += [empty, skipped]
    mapped_path.write_text(json.dumps(small, ensure_ascii=False), encoding='utf-8')
    report = load_file(path, folder / 'empty.db', {target['target_id']: TARGET_RUN,
                                                   empty['target_id']: uuid.UUID(int=14).hex})
    stored, status = view(folder / 'empty.db')
    by = {e['target_id']: e for e in report['runs']}
    e = by.get(empty['target_id'], {})
    ok = set(by) == {target['target_id'], empty['target_id']} and (e['run_status'], e['rows'], e['lines']) == (
        'SUCCEEDED', {}, 0) and sorted(status) == ['SUCCEEDED', 'SUCCEEDED'] and stored == base \
        and [s['target_id'] for s in report['skipped_targets']] == [skipped['target_id']]
    rep.row(fixture, '[상태] 기록이 없는 대상과 건너뛴 대상', 'PASS' if ok else 'FAIL', 2, len(by),
            'the target without records has a SUCCEEDED run without rows; the skipped target has no run and is '
            'listed in the load log; the other target is stored as in the clean load' if ok else f'runs {status}')

    # an input whose platform was not confirmed keeps NULL (spec 5.2)
    shutil.rmtree(folder, ignore_errors=True)
    path, m, lines, target = prepare(folder, mapped, raws)
    for d in lines:
        d['platform'] = None
    rewrite(folder, dict(m, platform=None), lines)
    mapped_path = folder / m['input']['manifest']
    mapped_path.write_text(json.dumps(dict(json.loads(mapped_path.read_text(encoding='utf-8')), platform=None),
                                      ensure_ascii=False), encoding='utf-8')
    load_file(path, folder / 'unknown.db', {target['target_id']: TARGET_RUN})
    stored, status = view(folder / 'unknown.db')
    con = connect(folder / 'unknown.db')
    platforms = {r[0] for r in con.execute('select platform from source_record')}
    inputs = json.loads(con.execute('select source_manifest_json from common_run').fetchone()[0])['inputs']
    con.close()
    ok = platforms == {None} and stored == base and status == ['SUCCEEDED'] \
        and inputs[m['input_source_id']]['platform'] is None
    rep.row(fixture, '[상태] 플랫폼이 확인되지 않은 입력', 'PASS' if ok else 'FAIL', 'NULL', sorted(map(str, platforms)),
            'source_record.platform and the input entry of the manifest stay NULL; the rows are those of the clean '
            'load' if ok else f'run {status}')

    # parent records: no Atom2 profile has them, so the 대응표 path is exercised with two changed lines
    shutil.rmtree(folder, ignore_errors=True)
    path, m, lines, target = prepare(folder, mapped, raws)
    parent, child, orphan = (lines[i]['record_ref'] for i in (AT - 1, AT, AT + 1))
    child['parent_record_id'], orphan['parent_record_id'] = parent['record_id'], 'f' * 64
    rewrite(folder, m, lines)
    report = load_file(path, folder / 'parent.db', {target['target_id']: TARGET_RUN})
    stored, status = view(folder / 'parent.db')
    con = connect(folder / 'parent.db')
    rows = {json.loads(r['record_locator'])['handoff']['record_id']: r for r in con.execute('select * from source_record')}
    con.close()
    kept = rows.get(child['record_id'])
    entry = report['runs'][0]
    ok = kept is not None and kept['parent_record_id'] == rows[parent['record_id']]['source_record_id'] \
        and json.loads(kept['record_locator'])['handoff']['parent_record_id'] == parent['record_id'] \
        and orphan['record_id'] not in rows and entry['issue_counts'] == {'LOAD_RESULT_INCONSISTENT': 1} \
        and status == ['PARTIAL'] and stored == {k: v for k, v in base.items() if k != orphan['record_id']} \
        and all(r['parent_record_id'] is None for k, r in rows.items() if k != child['record_id'])
    rep.row(fixture, '[상태] 부모 기록', 'PASS' if ok else 'FAIL', 'PARTIAL', status,
            'a parent stored earlier in the run is linked by its source_record_id and kept in the handoff; a record '
            'whose parent is not in the run is not stored' if ok else f'issues {entry["issue_counts"]}')
    shutil.rmtree(folder, ignore_errors=True)


def write_markdown(rep, path):
    out = ['# Atom2 COMMON load harness', '', f'PASS {rep.ok}, FAIL {rep.fail}, TODO {rep.todo}', '',
           '| fixture | check | result | expected | actual | note |', '|---|---|---|---|---|---|']
    for f, c, s, e, a, note in rep.lines:
        out.append(f'| {f} | {c} | {s} | {e} | {a} | {str(note).replace("|", "/")} |')
    Path(path).write_text('\n'.join(out) + '\n', encoding='utf-8')


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--testset', default=os.environ.get('ATOM2_TESTSET', str(REPO / '.local' / 'testdata' / 'atom2')))
    ap.add_argument('--fixture', nargs='*', choices=list(FIXTURES))
    ap.add_argument('--report', help='write a markdown table to this path')
    ap.add_argument('--keep-db', help='copy the COMMON DB of the run to this path')
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    testset = Path(args.testset)
    if not (testset / 'aircraft-001' / 'manifest.json').exists():
        sys.exit(f'test set not found: {testset}')
    from potensic_atom2.parsing.file_access import DfvfsReader
    reader, rep = DfvfsReader(), Report()
    work = Path(tempfile.mkdtemp(prefix='atom2load_'))
    common, earlier = work / 'common.db', []
    open_common(common).close()     # the shared COMMON DB, created from the migrations
    try:
        for fixture, platform in FIXTURES.items():
            if args.fixture and fixture not in args.fixture:
                continue
            earlier += run_fixture(rep, fixture, platform, testset / fixture, reader, work, common, list(earlier))
        if common.exists():
            con = connect(common)
            cases = con.execute('select count(distinct case_ref), count(distinct source_input_ref), count(*) from common_run').fetchone()
            ids = [r[0] for r in con.execute('select source_record_id from source_record')] \
                + [r[0] for r in con.execute('select basis_id from value_basis')]
            ok = len(ids) == len(set(ids)) and not con.execute('pragma foreign_key_check').fetchall()
            rep.row('all', '[공용 DB] 증거별 실행', 'PASS' if ok else 'FAIL', '-', cases[2],
                    f'{cases[2]} runs of {cases[1]} evidence inputs in {cases[0]} case share one COMMON DB; '
                    f'{len(ids):,} record and basis ids are unique')
            con.close()
            if args.keep_db:
                shutil.copyfile(common, args.keep_db)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(f'\nPASS {rep.ok}, FAIL {rep.fail}, TODO {rep.todo}')
    if args.report:
        write_markdown(rep, args.report)
    return 1 if rep.fail else (2 if rep.todo else 0)


if __name__ == '__main__':
    sys.exit(main())
