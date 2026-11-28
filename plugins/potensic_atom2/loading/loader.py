# Stage 4: one final JSONL is stored in the COMMON DB.
# Every parsing target of the file gets its own common_run (spec 8.6). A record contributes rows from two paths
# that share the row composition of normalization.row_plan: values that need no conversion are read from the
# mapped observations, the others from normalization.records (spec 9.2). The whole file is one transaction, so a
# run that stops leaves the DB as it was; a record the DB rejects is rolled back alone and the run is PARTIAL.
import hashlib
import sqlite3
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from ..mapping.jsonl import SCHEMA_VERSION, StageFailed, read_json, read_lines, target_ranges, write_json_atomic
from ..normalization.normalizer import Run, basis_of, field_refs, record_problem, row_plan, source_ref
from ..normalization.rules import BASIS_LINK, DIRECT, rule_id
from . import rules as R
from .rules import canonical

MODULE = 'potensic_atom2.loading'
FINAL_MANIFEST = 'cerberus.normalized_manifest.v1'
MAPPED_MANIFEST = 'cerberus.mapped_manifest.v1'
REPORT_VERSION = 'cerberus.common_load.v1'
MIGRATIONS = Path(__file__).resolve().parents[3] / 'database' / 'common' / 'migrations'
NAMESPACE = uuid.UUID('6f0c3f0a-1d57-5c0e-9a44-0e2f6b1c7a31')    # ids of COMMON rows are UUIDv5 names under it
SAMPLES = 20                                                       # load log entries kept per code and run


class LoadFailed(StageFailed):
    """An input that cannot be loaded as a whole; nothing of it is stored."""
    MODULE = MODULE


class _Refused(Exception):
    """One record that is not stored."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def _id(*parts):
    return str(uuid.uuid5(NAMESPACE, '\x1f'.join(parts)))


def _now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'


def open_common(path):
    """Opens the COMMON DB; an empty file gets the schema of this repository's migrations."""
    con = sqlite3.connect(str(path), isolation_level=None)
    version = con.execute('pragma user_version').fetchone()[0]
    if version == 0 and not con.execute('select count(*) from sqlite_master').fetchone()[0]:
        for script in sorted(MIGRATIONS.glob('*.sql')):
            con.executescript(script.read_text(encoding='utf-8'))
        version = con.execute('pragma user_version').fetchone()[0]
    if version != R.COMMON_SCHEMA:
        con.close()
        raise LoadFailed('UNSUPPORTED_VERSION', 'COMMON DB schema version is not the one this loader writes',
                         path=str(path), user_version=version, expected=R.COMMON_SCHEMA)
    con.execute('pragma foreign_keys = on')
    return con


def parse_runs_from_evidence(con):
    """{target_id hex: parse_run_id hex}: the latest attempt of each target in an Evidence DB."""
    rows = con.execute('select target_id, parse_run_id from parse_run order by target_id, attempt_number')
    return {bytes(t).hex(): bytes(p).hex() for t, p in rows}


class _Context:
    """What all runs of one final JSONL share."""

    def __init__(self, con, final, mapped, manifest_name):
        self.con, self.final, self.mapped, self.manifest_name = con, final, mapped, manifest_name
        self.input, self.case = final['input_source_id'], final['case_id']
        self.norm = final['normalization']
        self.config = R.config(final)
        self.config_hash = hashlib.sha256(canonical(self.config).encode('utf-8')).hexdigest()
        self.columns = {t: {name: kind for _, name, kind, _, _, _ in con.execute(f'pragma table_info({t})')}
                        for t in R.RESULT_TABLES}


class _Run:
    """The common_run of one parsing target."""

    def __init__(self, ctx, target, parse_run_id):
        self.ctx, self.target, self.parse_run_id = ctx, target, parse_run_id
        self.file_ref = target['file_entry_id']
        self.run_id = _id('common_run', ctx.norm['run_id'], ctx.final['file']['sha256'], target['target_id'],
                          parse_run_id)
        self.records, self.bases = {}, {}       # record_id -> source_record_id; basis_ref -> (basis_id, basis)
        self.new_bases, self.new_record, self.pending = [], None, Counter()     # written by the current record
        self.rows, self.cells, self.issues, self.samples = Counter(), Counter(), Counter(), []
        self.lines = self.open = 0
        self.source = self.model = None
        row = ctx.con.execute('select run_status from common_run where common_run_id = ?', (self.run_id,)).fetchone()
        self.reused = row is not None
        if self.reused:
            self.status = row[0]
            return
        self.status = 'RUNNING'
        self.insert('common_run', {
            'common_run_id': self.run_id, 'case_ref': bytes.fromhex(ctx.case), 'plugin_id': R.PLUGIN_ID,
            'manufacturer': ctx.final.get('manufacturer'), 'parser_version': ctx.final.get('parser_version'),
            'mapping_version': ctx.final['mapping_version'], 'normalization_version': ctx.norm['version'],
            'schema_version': str(R.COMMON_SCHEMA), 'config_hash': ctx.config_hash, 'run_status': 'RUNNING',
            'started_at_utc': _now(), 'source_manifest_json': canonical(self.manifest()),
            'source_input_ref': bytes.fromhex(ctx.input), 'source_parse_run_id': bytes.fromhex(parse_run_id)})

    def insert(self, table, row):
        self.ctx.con.execute(f'insert into {table} ({",".join(row)}) values ({",".join("?" * len(row))})',
                             list(row.values()))

    def issue(self, code, message, line, **at):
        self.issues[code] += 1
        if sum(1 for s in self.samples if s['code'] == code) < SAMPLES:
            self.samples.append({'code': code, 'message': message, 'record_seq': line.get('record_seq'),
                                 'record_id': (line.get('record_ref') or {}).get('record_id'), **at})

    # ---- one line ----

    def add(self, line):
        self.lines += 1
        if self.source is None and isinstance(line.get('record_ref'), dict):
            self.source, self.model = line['record_ref'].get('source'), line.get('model')
        n = line.get('normalization')
        if isinstance(n, dict):         # failures normalization recorded; a column the rule keeps empty is none
            self.open += sum(1 for i in n.get('issues', ()) if i.get('severity') != 'info')
        con, self.new_bases, self.new_record = self.ctx.con, [], None
        self.pending = Counter()
        con.execute('savepoint record')
        try:
            self.store(line, n)
            for (kind, name), count in self.pending.items():
                (self.rows if kind == 'row' else self.cells)[name] += count
        except Exception as ex:
            con.execute('rollback to record')
            for ref in self.new_bases:
                del self.bases[ref]
            if self.new_record is not None:
                del self.records[self.new_record]
            if isinstance(ex, _Refused):
                self.issue(ex.code, ex.message, line)
            elif isinstance(ex, sqlite3.Error):
                self.issue(R.STORE_FAILED, f'{type(ex).__name__}: {ex}', line)
            else:
                self.issue(R.UNEXPECTED, f'{type(ex).__name__}: {ex}', line)
        con.execute('release record')

    def store(self, line, n):
        ctx = self.ctx
        why = record_problem(line)
        if why is not None:
            raise _Refused(R.INPUT_REFUSED, why)
        if not isinstance(n, dict) or n.get('run_id') != ctx.norm['run_id'] \
                or n.get('config_hash') != ctx.norm['config_hash'] or n.get('status') not in ('completed', 'partial', 'failed'):
            raise _Refused(R.RESULT_INCONSISTENT, 'normalization of the line is not the one of this run')
        if n['status'] == 'failed' and any(i['code'] == R.UNEXPECTED or (i['stage'] == 'normalization_input'
                                                                       and 'observation_id' not in i)
                                           for i in n['issues']):
            raise _Refused(R.INPUT_REFUSED, 'normalization refused the record: '
                           + ', '.join(sorted({i['code'] for i in n['issues']})))
        if n['analysis_results']:
            raise _Refused(R.RESULT_INCONSISTENT, 'analysis results are present although no analysis key is '
                                                  'registered for this plugin')
        ref, rid = line['record_ref'], line['record_ref']['record_id']
        rows, rejected = row_plan(line)
        for o, why in rejected:
            self.issue(R.OBSERVATION_EXCLUDED, why, line,
                       observation_id=o.get('observation_id') if isinstance(o, dict) else None)
        results = {r.get('result_id'): r for r in n['records']}
        bases = {b.get('basis_ref'): b for b in n['bases']}
        if len(results) != len(n['records']) or len(bases) != len(n['bases']):
            raise _Refused(R.RESULT_INCONSISTENT, 'result_id or basis_ref repeats in the line')
        built = []
        for row in rows:
            name = f'{rid}.{row.table}.{row.occurrence}'
            normalized = [c for c in row.cells if c.state != DIRECT]
            result = results.pop(name, None)
            if (result is None) != (not normalized) or (result is not None and (
                    (result.get('table'), result.get('occurrence'), result.get('observation_role'))
                    != (row.table, row.occurrence, row.role)
                    or set(result['quality']) != {c.target.column for c in normalized}
                    or result['source_location'].get('record_locator') != ref['locator'])):
                raise _Refused(R.RESULT_INCONSISTENT, f'{name}: normalization result does not match the row '
                                                      'composition of the record')
            db_row = self.compose(line, row, result, bases)
            if db_row is not None:
                built.append((row.table, db_row))
        if results:
            raise _Refused(R.RESULT_INCONSISTENT, f'normalization results without a row: {sorted(results)[:3]}')
        if not built:
            return
        sid = self.source_record(line)
        for table, db_row in built:
            self.result_row(line, sid, table, db_row)

    def compose(self, line, row, result, bases):
        """Value columns, quality and bases of one row from both paths; None when nothing of it is stored."""
        ctx, kinds = self.ctx, self.ctx.columns[row.table]
        values, quality, links, stored_cells = {}, {}, {}, []

        def link(basis):
            ref, name = basis['basis_ref'], BASIS_LINK.get(basis.get('kind'))
            if name is None or R.BASIS_COLUMN[name] not in kinds or links.setdefault(name, ref) != ref:
                raise _Refused(R.RESULT_INCONSISTENT, f'{row.table} row {row.occurrence}: basis {ref} cannot be '
                                                      'linked to the row')
            return self.basis_id(basis)

        if result is not None:
            given = result['values']
            unknown = [c for c in given if c not in kinds or c in R.STRUCTURAL]
            if unknown:
                raise _Refused(R.RESULT_INCONSISTENT, f'{result["result_id"]}: {unknown} are not value columns of '
                                                      f'{row.table}')
            if any(v is not None for k, v in result['links'].items() if k in R.OWNER_LINKS + ('session_key',)):
                raise _Refused(R.RESULT_INCONSISTENT, f'{result["result_id"]}: links to an aircraft, a device or a '
                                                      'session are not resolved by this loader')
            used = {}
            for name, ref in result['links'].items():
                if ref is not None:
                    if name not in R.BASIS_COLUMN or ref not in bases or BASIS_LINK.get(bases[ref].get('kind')) != name:
                        raise _Refused(R.RESULT_INCONSISTENT, f'{result["result_id"]}: {name} does not name a '
                                                              'basis of the line')
                    used[ref] = link(bases[ref])
            for column, q in result['quality'].items():
                value, status = given.get(column), q.get('status')
                if column not in given or (status in R.WITH_VALUE) == (value is None) \
                        or status not in R.WITH_VALUE + R.WITHOUT_VALUE \
                        or (status == 'unavailable') != bool(q.get('reason_code')) \
                        or any(b not in used for b in q.get('basis_refs', ())):
                    raise _Refused(R.RESULT_INCONSISTENT, f'{result["result_id"]} {column}: value, status, reason '
                                                          'and basis do not agree')
                if value is not None:
                    value = R.final(column, kinds[column], value)
                    if value is None:
                        raise _Refused(R.RESULT_INCONSISTENT, f'{result["result_id"]} {column}: value is not of '
                                                              f'the type of the column ({kinds[column]})')
                values[column] = value
                quality[column] = dict(q, basis_refs=[used[b] for b in q['basis_refs']])
                self.pending['column', 'normalized'] += 1
            values.update((k, v) for k, v in given.items() if k not in result['quality'])    # height_ref and the like
        for c in row.cells:
            t, o = c.target, c.observation
            if c.state != DIRECT:
                stored_cells.append(c)
                continue
            if o['presence'] == 'explicit_null':
                value, status = None, 'source_null'
            else:
                try:
                    value = R.stored(t.column, kinds[t.column], o['raw_value'], o['raw_value_encoding'])
                except R.NotStorable as ex:
                    self.issue(R.VALUE_NOT_STORABLE, str(ex), line, observation_id=o['observation_id'],
                               rule_id=rule_id(o, t))
                    continue
                status = R.direct_status(t.column)
            given, refs = value is not None, []
            if given and t.basis is not None:
                refs = [link(basis_of(t, line, self.file_ref, ctx.input))]
            values[t.column] = value
            quality[t.column] = {
                'status': status, 'unit': t.unit if given else None,
                'time_basis': t.basis.time_basis if given and t.basis else None,
                'coordinate_frame': t.basis.frame if given and t.basis else None, 'basis_refs': refs,
                'rule_id': rule_id(o, t), 'source_refs': [source_ref(line, o, self.file_ref, ctx.input)],
                'context': dict(t.context) if given else {}, 'reason_code': None}
            stored_cells.append(c)
            self.pending['column', 'direct'] += 1
        if not quality:
            return None
        db_row = {'occurrence': row.occurrence, 'observation_role': row.role,
                  'source_location': canonical({'record_locator': line['record_ref']['locator'],
                                                'fields': field_refs(stored_cells)}),
                  'quality_json': canonical(quality), **values}
        db_row.update((R.BASIS_COLUMN[name], self.bases[ref][0]) for name, ref in links.items())
        if row.table == 'control' and db_row.get('event_role') is None:
            db_row['event_role'] = R.event_role(quality)
        return db_row

    def basis_id(self, basis):
        """DB id of a basis; its value_basis row is written when the run meets it first."""
        ref = basis['basis_ref']
        known = self.bases.get(ref)
        if known is not None:
            if known[1] != basis:
                raise _Refused(R.RESULT_INCONSISTENT, f'basis {ref} has another definition earlier in the run')
            return known[0]
        anchor = basis.get('anchor_record_ref')
        if anchor is not None and anchor.get('record_id') not in self.records:
            raise _Refused(R.RESULT_INCONSISTENT, f'basis {ref}: its anchor record is not stored in this run')
        if not isinstance(basis.get('definition'), dict) or not basis['definition'].get('description'):
            raise _Refused(R.RESULT_INCONSISTENT, f'basis {ref} has no description')
        bid = _id(self.run_id, 'basis', ref)
        self.insert('value_basis', {
            'basis_id': bid, 'common_run_id': self.run_id, 'basis_kind': basis['kind'], 'basis_key': basis['key'],
            'unit': basis['unit'], 'time_basis': basis['time_basis'], 'coordinate_frame': basis['coordinate_frame'],
            'reference_key': basis['reference_key'],
            'anchor_record_id': self.records[anchor['record_id']] if anchor is not None else None,
            'definition_json': canonical({**basis['definition'], 'handoff': {'basis_ref': ref}}),
            'uncertainty_json': canonical(basis['uncertainty']) if basis.get('uncertainty') is not None else None})
        self.bases[ref] = (bid, basis)
        self.new_bases.append(ref)
        return bid

    def source_record(self, line):
        ctx, ref = self.ctx, line['record_ref']
        rid, parent = ref['record_id'], ref.get('parent_record_id')
        if parent is not None and parent not in self.records:
            raise _Refused(R.RESULT_INCONSISTENT, 'the parent record is not stored in this run')
        locator = {'handoff': {'mapped_run_id': line['run_id'], 'record_seq': line['record_seq'], 'record_id': rid,
                               'parent_record_id': parent},
                   'locator_space': ref.get('locator_space'), 'locator': ref['locator']}
        if ref.get('structure'):
            locator['structure'] = ref['structure']
        if ref.get('decoded') and ref['decoded'].get('locator') is not None:
            locator['decoded_locator'] = ref['decoded']['locator']
        locator.update((k, ref[k]) for k in ('session_id', 'boot_id', 'schema_hash', 'snapshot_id', 'snapshot')
                       if ref.get(k) is not None)
        identity = hashlib.sha256(canonical({
            'mapped_run_id': line['run_id'], 'source_input_ref': ctx.input, 'source_file_ref': self.file_ref,
            'profile_id': line['profile_id'], 'profile_revision': line['profile_revision'], 'record_id': rid,
            'locator_space': ref.get('locator_space'), 'locator': ref['locator'],
            'snapshot_id': ref.get('snapshot_id')}).encode('utf-8')).hexdigest()
        sid = _id(self.run_id, 'record', identity)
        self.insert('source_record', {
            'source_record_id': sid, 'common_run_id': self.run_id, 'source_input_ref': bytes.fromhex(ctx.input),
            'source_file_ref': bytes.fromhex(self.file_ref),
            'parent_record_id': self.records[parent] if parent is not None else None, 'platform': line.get('platform'),
            'record_kind': ref['record_kind'], 'record_locator': canonical(locator),
            'source_sequence': ref.get('source_sequence'), 'record_identity_key': identity})
        self.records[rid] = sid
        self.new_record = rid
        return sid

    def result_row(self, line, sid, table, db_row):
        kinds = self.ctx.columns[table]
        row = {'common_run_id': self.run_id, 'source_record_id': sid,
               'evidence_file_id': bytes.fromhex(self.file_ref), **db_row}
        if table in ('aircraft', 'device'):
            row[f'{table}_id'] = _id(sid, table, str(db_row['occurrence']))
        if table == 'device' and line.get('platform') in ('android', 'ios'):
            row['platform'] = line['platform']      # the device the acquisition was taken from
        if 'session_key' in kinds and line['record_ref'].get('session_id') is not None:
            row['session_key'] = line['record_ref']['session_id']
        self.insert(table, row)
        self.pending['row', table] += 1

    # ---- the run as a whole ----

    def manifest(self):
        """source_manifest_json: inputs, files and handoff of this run (paths of the Notion 대응표)."""
        ctx, t = self.ctx, self.target
        files = {m['file_entry_id']: {'input': ctx.input, 'role': m['role'], 'sha256': m['sha256']}
                 for m in t['members']}
        primary = files.setdefault(t['file_entry_id'], {'input': ctx.input})
        primary['source_file'] = t['source_file']
        if self.source:
            s = self.source
            primary.update(source_file=s.get('source_file'), sha256=s.get('source_sha256'),
                           container_path=s.get('container_path'), container_sha256=s.get('container_sha256'),
                           original_internal_path=s.get('member_path'), member_sha256=s.get('member_sha256'))
        final, mapped = ctx.final, ctx.mapped
        return {
            'inputs': {ctx.input: {'case_id': ctx.case, 'platform': final.get('platform')}},
            'files': files,
            'handoff_inputs': {final['run_id']: {
                'schema_version': final['schema_version'], 'mapped_run_id': final['run_id'], 'model': self.model,
                'profile_id': t['profile_id'], 'profile_revision': t['profile_revision'],
                'parser_version': final.get('parser_version'), 'mapping_version': final.get('mapping_version'),
                'target_id': t['target_id'], 'target_fingerprint': t['target_fingerprint'], 'target_status': t['status'],
                'records': t['records'], 'record_seq_first': t.get('record_seq_first'),
                'record_seq_last': t.get('record_seq_last'),
                'mapped_manifest': final['input']['manifest'], 'mapped_file': mapped['file'],
                'final_manifest': ctx.manifest_name, 'final_file': final['file']}},
            'normalization': {'run_id': ctx.norm['run_id'], 'version': ctx.norm['version'],
                              'config_hash': ctx.norm['config_hash']},
            'run_config': ctx.config,
        }

    def finish(self):
        if self.reused:
            return
        problems, stored = sum(self.issues.values()) + self.open, sum(self.rows.values())
        if self.target['status'] != 'parsed':
            self.status = 'FAILED'
        elif not problems:
            self.status = 'SUCCEEDED'
        else:
            self.status = 'PARTIAL' if stored else 'FAILED'
        self.ctx.con.execute('update common_run set run_status = ?, finished_at_utc = ?, source_manifest_json = ? '
                             'where common_run_id = ?', (self.status, _now(), canonical(self.manifest()), self.run_id))

    def report(self):
        t, con = self.target, self.ctx.con
        out = {'target_id': t['target_id'], 'profile_id': t['profile_id'], 'source_file': t['source_file'],
               'file_entry_id': t['file_entry_id'], 'parse_run_id': self.parse_run_id, 'common_run_id': self.run_id,
               'run_status': self.status, 'reused': self.reused, 'lines': self.lines}
        if self.reused:
            out['rows'] = {table: n for table in ('source_record', 'value_basis') + R.RESULT_TABLES
                           if (n := con.execute(f'select count(*) from {table} where common_run_id = ?',
                                                (self.run_id,)).fetchone()[0])}
            return out
        out.update(rows={'source_record': len(self.records), 'value_basis': len(self.bases), **self.rows},
                   columns={'direct': self.cells['direct'], 'normalized': self.cells['normalized']},
                   normalization_failures=self.open, issue_counts=dict(sorted(self.issues.items())),
                   issues=self.samples)
        out['rows'] = {k: v for k, v in out['rows'].items() if v}
        return out


def _handoff(manifest_path, parse_runs):
    """The final and the mapped manifest of a final JSONL, checked against this loader, and the targets to load."""
    final = read_json(manifest_path, 'final manifest', LoadFailed)
    if final.get('manifest_version') != FINAL_MANIFEST or final.get('schema_version') != SCHEMA_VERSION:
        raise LoadFailed('UNSUPPORTED_VERSION', 'final manifest or JSONL version is not supported',
                         manifest_version=final.get('manifest_version'), schema_version=final.get('schema_version'))
    norm = final['normalization']
    if norm.get('config_hash') != Run(None, None).config_hash:
        raise LoadFailed('UNSUPPORTED_VERSION', 'the file was normalized with other rules than the ones this loader '
                         'composes rows with', normalization_version=norm.get('version'),
                         config_hash=norm.get('config_hash'))
    mapped = read_json(manifest_path.with_name(final['input']['manifest']), 'mapped manifest', LoadFailed)
    if mapped.get('manifest_version') != MAPPED_MANIFEST or mapped.get('run_id') != final['run_id'] \
            or any(mapped['file'].get(k) != final['input'].get(k) for k in ('name', 'sha256', 'size_bytes', 'record_count')):
        raise LoadFailed('UNSUPPORTED_FORMAT', 'mapped manifest is not the one the final manifest was written from',
                         manifest=final['input']['manifest'])
    attempted = [t for t in mapped['targets'] if t['status'] in ('parsed', 'failed')]
    missing = [t['target_id'] for t in attempted if t['target_id'] not in parse_runs]
    if missing:
        raise LoadFailed('STORE_WRITE_FAILED', 'no parse_run is given for a parsing target; common_run needs the '
                         'parsing attempt it was loaded from', target_ids=missing[:10], missing=len(missing))
    return final, mapped, attempted


def load_into(con, manifest_path, parse_runs):
    """Stores the final JSONL described by manifest_path in the COMMON DB of con, inside the write transaction the
    caller has begun, and returns the load report. Nothing is committed and no file is written here: a caller that
    commits more in the same transaction, as the engine's processing jobs do (issue #106), uses this, and
    load_file wraps it for a load on its own."""
    manifest_path = Path(manifest_path)
    final, mapped, attempted = _handoff(manifest_path, parse_runs)
    norm, name = final['normalization'], final['file']['name']
    ctx = _Context(con, final, mapped, manifest_path.name)
    runs = {t['target_id']: _Run(ctx, t, parse_runs[t['target_id']]) for t in attempted}
    ranges, at = target_ranges(mapped), 0
    digest, size, seq = hashlib.sha256(), 0, 0
    for number, raw, line in read_lines(manifest_path.with_name(name), name, LoadFailed):
        digest.update(raw)
        size += len(raw)
        if line.get('schema_version') != SCHEMA_VERSION:
            raise LoadFailed('UNSUPPORTED_VERSION', f'{name} line {number}: schema_version '
                             f'{line.get("schema_version")!r}', line=number)
        while at < len(ranges) and ranges[at][1] < seq:
            at += 1
        if line.get('run_id') != final['run_id'] or line.get('record_seq') != seq or at == len(ranges) \
                or ranges[at][0] > seq:
            raise LoadFailed('UNSUPPORTED_FORMAT', f'{name} line {number}: run_id or record_seq does not follow '
                             'the manifest', line=number)
        run = runs[ranges[at][2]['target_id']]
        if run.reused or run.target['status'] != 'parsed':
            run.lines += 1          # a target that did not finish is not loaded (its run is FAILED)
        else:
            run.add(line)
        seq += 1
    read = {'sha256': digest.hexdigest(), 'size_bytes': size, 'record_count': seq}
    if any(final['file'].get(k) != v for k, v in read.items()):
        raise LoadFailed('INPUT_READ_FAILED', f'{name} is not the file its manifest describes',
                         expected={k: final['file'].get(k) for k in read}, actual=read)
    for run in runs.values():
        run.finish()
    entries = [run.report() for run in runs.values()]
    rows, issues, statuses = Counter(), Counter(), Counter()
    for e in entries:
        rows.update(e['rows'])
        issues.update(e.get('issue_counts', {}))
        statuses[e['run_status']] += 1
    common_db = next(row[2] for row in con.execute('pragma database_list') if row[1] == 'main')
    return {
        'report_version': REPORT_VERSION, 'status': 'completed', 'load_version': R.LOAD_VERSION,
        'common_db': {'name': Path(common_db).name, 'schema_version': str(R.COMMON_SCHEMA)},
        'config_hash': ctx.config_hash, 'run_id': final['run_id'],
        'normalization': {'run_id': norm['run_id'], 'version': norm['version'], 'config_hash': norm['config_hash']},
        'case_id': final['case_id'], 'input_source_id': final['input_source_id'],
        'input': {'manifest': manifest_path.name, **final['file']},
        'run_status_counts': dict(sorted(statuses.items())), 'row_counts': dict(sorted(rows.items())),
        'issue_counts': dict(sorted(issues.items())),
        'skipped_targets': [{'target_id': t['target_id'], 'source_file': t['source_file'], 'reason': t.get('reason')}
                            for t in mapped['targets'] if t['status'] == 'skipped'],
        'runs': entries,
    }


def write_report(report, manifest_path, report_dir=None):
    """Writes the load report to <normalization run id>.common_load.json in report_dir (default: the folder of the
    manifest); returns its path."""
    out = Path(report_dir) if report_dir is not None else Path(manifest_path).parent
    out.mkdir(parents=True, exist_ok=True)
    path = out / f'{report["normalization"]["run_id"]}.common_load.json'
    write_json_atomic(path, report)
    return path


def load_file(manifest_path, common_db, parse_runs, *, report_dir=None):
    """Stores the final JSONL described by manifest_path in the COMMON DB at common_db; returns the load report.

    manifest_path: manifest of a final JSONL, next to the file and to the mapped manifest it names.
    parse_runs: {target_id hex: parse_run_id hex}, the parsing attempt of each target the executor recorded in the
    Evidence DB. Loading the same final JSONL for the same attempts again changes nothing: the runs are reused.
    The report is also written to <normalization run id>.common_load.json in report_dir (default: the folder of
    the manifest).
    """
    manifest_path = Path(manifest_path)
    _handoff(manifest_path, parse_runs)         # a handoff this loader refuses leaves the COMMON DB unopened
    con = open_common(common_db)
    try:
        con.execute('begin immediate')
        report = load_into(con, manifest_path, parse_runs)
        con.execute('commit')
    except BaseException as ex:
        if con.in_transaction:
            con.execute('rollback')
        con.close()
        if isinstance(ex, sqlite3.Error):
            raise LoadFailed('STORE_WRITE_FAILED', f'COMMON DB: {type(ex).__name__}: {ex}', path=str(common_db)) from ex
        raise
    con.close()
    write_report(report, manifest_path, report_dir)
    return report
