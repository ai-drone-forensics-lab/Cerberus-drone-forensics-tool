# Stage 3: the normalization object of one mapped line (Notion "JSONL 필드" 7-1). Only the columns that need a
# conversion or lack a confirmed basis are written here; observations loaded as mapped stay in observations.
import hashlib
import json

from ..mapping.mapper import record_kind
from ..mapping.rules import RULES as MAPPING_RULES
from .facts import Facts
from .rows import compose
from .rules import (BASIS_LINK, COLUMNS, DIRECT, INPUT_INCOMPLETE, INPUT_INVALID, INPUT_MISMATCH, LINKS,
                    NORMALIZATION_VERSION, ORIGIN_KEY, RULE_MISSING, UNAVAILABLE, UNEXPECTED, config, rule_id)

_MAPPED = {r.rule_id: r.common_field for r in MAPPING_RULES}


class Run:
    """One normalization run over one mapped JSONL."""

    def __init__(self, run_id, source_input_ref, facts=None):
        self.run_id, self.source_input_ref = run_id, source_input_ref
        # what the records of the input say about each other; empty when the lines are normalized one by one
        self.facts = facts if facts is not None else Facts(source_input_ref)
        self.config = config()
        self.config_hash = hashlib.sha256(json.dumps(self.config, sort_keys=True, ensure_ascii=False,
                                                     separators=(',', ':')).encode('utf-8')).hexdigest()
        self.bases = {}     # basis_ref -> basis, every basis the run has used


def record_problem(line):
    """Why a mapped line cannot be used by either load path, or None."""
    ref, snap = line.get('record_ref'), line.get('parsed_snapshot')
    if not isinstance(ref, dict) or not isinstance(ref.get('record_id'), str) or not ref['record_id'] \
            or not isinstance(ref.get('locator'), dict) or not ref['locator']:
        return 'record_ref has no record_id or locator'
    if not isinstance(snap, dict) or not all(isinstance(snap.get(k), list) for k in ('fields', 'captures')):
        return 'parsed_snapshot has no fields or captures'
    if not all(isinstance(line.get(k), list) for k in ('observations', 'analysis_observations')):
        return 'observations or analysis_observations is not a list'
    if not all(isinstance(line.get(k), str) and line[k] for k in ('run_id', 'profile_id', 'profile_revision')):
        return 'run_id, profile_id or profile_revision is missing'
    return None


def mismatch(o, values, seen):
    """Why an observation does not agree with the parsed record, or None."""
    if not isinstance(o, dict) or not isinstance(o.get('observation_id'), str) or o['observation_id'] in seen:
        return 'observation has no id of its own'
    sf = o.get('source_fields')
    if o.get('common_field') not in COLUMNS or _MAPPED.get(o.get('mapping_rule_id')) != o['common_field']:
        return 'observation does not belong to a row of the mapping table'
    if o.get('presence') not in ('present', 'explicit_null') or not isinstance(sf, list) or not sf \
            or any(f not in values for f in sf):
        return 'source fields of the observation are not fields of the parsed record'
    if len(sf) == 1 and o.get('raw_value_encoding') != 'component_object':    # one field, not a grouped row
        f = sf[0]
        same = type(o.get('raw_value')) is type(f.get('value')) and (
            o.get('raw_value'), o.get('raw_type'), o.get('raw_value_encoding')) == (
            f.get('value'), f.get('value_type'), f.get('value_encoding'))
    else:
        raw = o.get('raw_value')
        same = isinstance(raw, dict) and list(raw.values()) == [f.get('value') for f in sf]
    return None if same else 'raw value of the observation differs from the parsed field'


def _sorted_out(line):
    snap = line['parsed_snapshot']
    values, seen, usable, rejected = snap['fields'] + snap['captures'], set(), [], []
    for o in line['observations']:
        why = mismatch(o, values, seen)
        if why is None:
            seen.add(o['observation_id'])
            usable.append(o)
        else:
            rejected.append((o, why))
    return usable, rejected


def usable(line):
    """Observations of a line that agree with its parsed record; none when the line itself cannot be used."""
    return _sorted_out(line)[0] if record_problem(line) is None else []


def row_plan(line, here=None):
    """(rows of one mapped line, [(observation, reason)] left out).

    The rows are the ones both load paths share: the direct load stores their DIRECT cells and normalization
    writes the others, under the same table and occurrence. An observation that does not agree with the parsed
    record is left out of both. here (facts.Here) is what the other records of the input give this one; the
    direct load does not need it.
    """
    kept, rejected = _sorted_out(line)
    return compose(record_kind(line['record_ref']), kept, here), rejected


def source_ref(line, observation, file_ref, source_input_ref):
    return {'source_input_ref': source_input_ref, 'source_file_ref': file_ref, 'run_id': line['run_id'],
            'record_id': line['record_ref']['record_id'], 'profile_id': line['profile_id'],
            'profile_revision': line['profile_revision'], 'snapshot_id': line['record_ref'].get('snapshot_id'),
            'observation_id': observation['observation_id'], 'path': None}


def field_refs(cells):
    """Positions of the source fields of the given cells, each once, in cell order."""
    fields = []
    for c in cells:
        for f in c.observation['source_fields']:
            at = {k: f[k] for k in ('field_path', 'locator', 'parent_ref', 'array_index') if k in f}
            if at not in fields:
                fields.append(at)
    return fields


def time_basis(column, basis):
    """Time basis of a column: an elapsed time stays relative also on a row whose basis gives UTC."""
    if basis is None or basis.kind != 'time':
        return None
    return 'relative' if column.endswith('_elapsed_s') else basis.time_basis


def basis_of(target, line, file_ref, source_input_ref, cell=None):
    """The basis a value of this target rests on, in the form of normalization.bases[].

    cell: the settled cell when the value came from normalization; it names the basis the facts of the input
    selected and the reference they gave.
    """
    b = cell.basis if cell is not None else target.basis
    anchor = cell.anchor if cell is not None else None
    part = anchor.part if anchor is not None else None      # one of several references in the same file
    key = f'{b.name}.{line["profile_id"]}' + (f'.{part}' if part else '') + (f'.{file_ref}' if b.origin else '')
    reference = (f'{b.origin}.{part}.{file_ref}' if part else f'{b.origin}.{file_ref}') if b.origin else None
    scope = {'source_input_ref': source_input_ref, 'profile_id': line['profile_id'],
             'profile_revision': line['profile_revision']}
    definition = {'description': b.description, **dict(b.extra)}
    if b.origin:
        definition['origin_kind'] = b.origin
        scope['source_file_ref'] = file_ref
    definition.update(conversion=dict(target.context), scope=scope,
                      evidence_refs=list(anchor.evidence) if anchor is not None else [])
    if anchor is not None:
        definition['anchor'] = anchor.detail
    clock = b.clock and (b.clock_part is None or (part or '').startswith(b.clock_part)) and (
        anchor is None or anchor.bounded)
    own = anchor.clock if anchor is not None and anchor.clock else None     # a bound measured for this reference
    return {'basis_ref': f'{b.kind}:{key}', 'kind': b.kind, 'key': key, 'unit': b.unit, 'time_basis': b.time_basis,
            'coordinate_frame': b.frame, 'reference_key': reference,
            'anchor_record_ref': None, 'definition': definition,
            'uncertainty': {'clock': dict(own or b.clock)} if clock else {}}


class _Line:
    def __init__(self, line, run, file_ref):
        self.line, self.run, self.file_ref = line, run, file_ref
        ref = line.get('record_ref') if isinstance(line, dict) else None
        self.rid = ref.get('record_id') if isinstance(ref, dict) and isinstance(ref.get('record_id'), str) else None
        self.bases, self.records, self.issues = {}, [], []
        self.open = 0           # observations and columns left without a final value
        self.failed = False

    def issue(self, code, severity, message, stage='normalization', observation=None, target=None, result_id=None):
        f = observation['source_fields'][0] if observation is not None and observation.get('source_fields') else None
        d = {'issue_id': f'{self.rid}.n{len(self.issues)}', 'stage': stage, 'code': code, 'severity': severity,
             'message': message, 'record_id': self.rid, 'field_path': f['field_path'] if f else None,
             'locator': f.get('locator') if f else None,
             'rule_id': rule_id(observation, target) if target is not None else None, 'cause_issue_ids': []}
        for k in ('parent_ref', 'array_index'):
            if f and k in f:
                d[k] = f[k]
        if observation is not None and isinstance(observation.get('observation_id'), str):
            d['observation_id'] = observation['observation_id']
        if result_id is not None:
            d['result_id'] = result_id
        self.issues.append(d)

    def fail(self, code, message, stage='normalization'):
        self.failed = True
        self.issue(code, 'error', message, stage)

    def basis(self, target, cell):
        basis = basis_of(target, self.line, self.file_ref, self.run.source_input_ref, cell)
        ref = basis['basis_ref']
        if ref not in self.bases:
            if self.run.bases.setdefault(ref, basis) != basis:
                raise RuntimeError(f'basis {ref} is defined twice with different content')
            self.bases[ref] = basis
        return ref

    def record(self, row, cells):
        result_id = f'{self.rid}.{row.table}.{row.occurrence}'
        values, quality, links = {}, {}, dict.fromkeys(LINKS[row.table])
        for c in cells:
            t, o = c.target, c.observation
            valid = c.state == 'valid'
            values[t.column] = c.value if valid else None
            refs, b = [], c.basis if valid else None
            origin = None
            if b is not None:
                refs, link = [self.basis(t, c)], BASIS_LINK[b.kind]
                origin = self.run.bases[refs[0]]['reference_key']
                if links[link] not in (None, refs[0]):
                    raise RuntimeError(f'{result_id} would need two {b.kind} bases')
                links[link] = refs[0]
            values.update((k, (origin if v == ORIGIN_KEY else v) if valid else None) for k, v in t.aux)
            quality[t.column] = {
                'status': c.state, 'unit': t.unit if valid else None, 'time_basis': time_basis(t.column, b),
                'coordinate_frame': b.frame if b is not None else None, 'basis_refs': refs,
                'rule_id': rule_id(o, t),
                'source_refs': [source_ref(self.line, o, self.file_ref, self.run.source_input_ref)],
                'context': dict(t.context) if valid else {}, 'reason_code': c.code}
            if c.state == 'unavailable':
                self.open += 1
                # the rule itself keeps it empty, or the reference it needs is not part of the input
                by_rule = (t.route == UNAVAILABLE and c.code == t.reason) or c.expected
                self.issue(c.code, 'info' if by_rule else 'warning', c.message, observation=o, target=t,
                           result_id=result_id)
        self.records.append({'result_id': result_id, 'table': row.table, 'occurrence': row.occurrence,
                             'observation_role': row.role, 'values': values, 'quality': quality, 'links': links,
                             'source_location': {'record_locator': self.line['record_ref']['locator'],
                                                 'fields': field_refs(cells)}})

    def build(self, complete):
        why = record_problem(self.line)
        if why is not None:
            return self.fail(INPUT_INVALID, why, 'normalization_input')
        if not complete:
            return self.fail(INPUT_INCOMPLETE, 'the parsing target of this record did not finish',
                             'normalization_input')
        for o in self.line['analysis_observations']:
            self.open += 1
            self.issue(RULE_MISSING, 'warning', 'no analysis key is registered for this plugin',
                       observation=o if isinstance(o, dict) else None)
        rows, rejected = row_plan(self.line, self.run.facts.at(self.line, self.file_ref))
        for o, why in rejected:
            self.open += 1
            self.issue(INPUT_MISMATCH, 'error', why, 'normalization_input',
                       observation=o if isinstance(o, dict) else None)
        for row in rows:
            cells = [c for c in row.cells if c.state != DIRECT]
            if cells:
                self.record(row, cells)

    def result(self):
        if self.failed or (self.open and not self.records):
            status, self.bases, self.records = 'failed', {}, []
        else:
            status = 'partial' if self.open else 'completed'
        return {'run_id': self.run.run_id, 'version': NORMALIZATION_VERSION, 'config_hash': self.run.config_hash,
                'status': status, 'bases': list(self.bases.values()), 'records': self.records,
                'analysis_results': [], 'issues': self.issues}


def normalize_line(line, run, source_file_ref, complete=True):
    """normalization object for one mapped line. complete=False: the record belongs to a target that failed."""
    n = _Line(line, run, source_file_ref)
    try:
        n.build(complete)
    except Exception as ex:     # the line is kept with its parsed and mapped parts
        n.records, n.bases = [], {}
        n.fail(UNEXPECTED, f'{type(ex).__name__}: {ex}')
    return n.result()
