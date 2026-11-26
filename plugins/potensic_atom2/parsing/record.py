# ParsedRecord: record_ref + parsed_snapshot of the JSONL contract ("JSONL 필드", cerberus.mapped.v4).
import base64
import hashlib
import json
import math
import re
import struct
from dataclasses import dataclass, field

MAX_SAFE_INT = 2 ** 53

# Spec 10.2 initial codes used for parsing problems.
TRUNCATED = 'PARSE_TRUNCATED_RECORD'
UNSUPPORTED = 'UNSUPPORTED_FORMAT'
READ_FAILED = 'INPUT_READ_FAILED'
INVALID_HEADER = 'PARSE_INVALID_HEADER'

_SURROGATE = re.compile('[\udc80-\udcff]')


def bad_text(value):
    """True when a str decoded with surrogateescape kept bytes that are not UTF-8."""
    return isinstance(value, str) and _SURROGATE.search(value) is not None


def canonical(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def encode(value):
    """Returns (value_encoding, json value) without losing precision."""
    if value is None or isinstance(value, (bool, str)):
        return 'native', value
    if isinstance(value, int):
        return ('int_decimal', str(value)) if abs(value) > MAX_SAFE_INT else ('native', value)
    if isinstance(value, float):
        if math.isfinite(value):
            return 'native', value
        return 'ieee754_bits', struct.pack('>d', value).hex()
    if isinstance(value, (bytes, bytearray)):
        return 'binary_base64', base64.b64encode(bytes(value)).decode('ascii')
    if isinstance(value, list):
        if all(encode(v) == ('native', v) for v in value):
            return 'native', list(value)
    raise TypeError(f'no lossless JSON encoding for {type(value).__name__}')


def _place(f, parent_ref, array_index):
    if parent_ref is not None:
        f['parent_ref'] = parent_ref
    if array_index is not None:
        f['array_index'] = array_index
    return f


def ok(path, value_type, value, locator, semantics=None, parent_ref=None, array_index=None):
    enc, val = encode(value)
    if value is None:
        raise ValueError('use null() for an explicit null')
    return _place({'field_path': path, 'value_type': value_type, 'field_status': 'ok', 'presence': 'present',
                   'value_encoding': enc, 'value': val, 'locator': locator, 'source_semantics': semantics or {}},
                  parent_ref, array_index)


def null(path, value_type, locator, parent_ref=None, array_index=None):
    return _place({'field_path': path, 'value_type': value_type, 'field_status': 'ok', 'presence': 'explicit_null',
                   'value_encoding': 'native', 'value': None, 'locator': locator, 'source_semantics': {}},
                  parent_ref, array_index)


def missing(path, value_type, locator):
    return {'field_path': path, 'value_type': value_type, 'field_status': 'ok', 'presence': 'missing',
            'locator': locator, 'source_semantics': {}}


@dataclass
class Problem:
    code: str
    message: str
    field_path: str | None = None
    locator: dict | None = None
    severity: str = 'error'


@dataclass
class RawRecord:
    """What a profile parser yields; the runner adds identity, order and source."""
    kind: str
    locator: dict
    fields: list = field(default_factory=list)
    captures: list = field(default_factory=list)
    auxiliary: list = field(default_factory=list)
    problems: list = field(default_factory=list)
    structure: dict = field(default_factory=dict)
    status: str | None = None    # set to 'unsupported' when no reading rule applies
    decoder: dict | None = None  # how the bytes were decoded before reading (record_ref.decoder); None: as stored

    def fail(self, area, path, value_type, locator, code, message, parent_ref=None, array_index=None):
        """Adds a field that could not be read, linked to a new parsing problem."""
        self.problems.append(Problem(code, message, path, locator))
        getattr(self, area).append(_place({'field_path': path, 'value_type': value_type, 'field_status': 'error',
                                           'locator': locator, 'source_semantics': {},
                                           'error_refs': [f'#{len(self.problems) - 1}']}, parent_ref, array_index))

    def add(self, area, path, value_type, value, locator, parent_ref=None, array_index=None):
        """Adds a read value; None becomes an explicit null, text with non-UTF-8 bytes a read error."""
        if bad_text(value) or (isinstance(value, list) and any(bad_text(v) for v in value)):
            self.fail(area, path, value_type, locator, UNSUPPORTED, 'value contains bytes that are not UTF-8',
                      parent_ref, array_index)
        elif value is None:
            getattr(self, area).append(null(path, value_type, locator, parent_ref, array_index))
        else:
            getattr(self, area).append(ok(path, value_type, value, locator, parent_ref=parent_ref,
                                          array_index=array_index))


# Key of the record context in which a record of the engine's common parser carries the parser's own record.
RECORD_KEY = 'atom2_record'


def raw_to_json(raw):
    """A RawRecord as text. raw_from_json gives back a record that finish() turns into the same ParsedRecord."""
    return canonical({'kind': raw.kind, 'locator': raw.locator, 'fields': raw.fields, 'captures': raw.captures,
                      'auxiliary': raw.auxiliary, 'structure': raw.structure, 'status': raw.status,
                      'decoder': raw.decoder,
                      'problems': [[p.code, p.message, p.field_path, p.locator, p.severity] for p in raw.problems]})


def raw_from_json(text):
    d = json.loads(text)
    return RawRecord(d['kind'], d['locator'], d['fields'], d['captures'], d['auxiliary'],
                     [Problem(*p) for p in d['problems']], d['structure'], d['status'], d.get('decoder'))


@dataclass(frozen=True)
class ParsedRecord:
    """Read-only record handed to the mapper. Each access returns a fresh copy."""
    profile_id: str
    profile_revision: str
    _payload: str

    @property
    def record_ref(self):
        return json.loads(self._payload)['record_ref']

    @property
    def parsed_snapshot(self):
        return json.loads(self._payload)['parsed_snapshot']

    def to_dict(self):
        return {'profile_id': self.profile_id, 'profile_revision': self.profile_revision, **json.loads(self._payload)}


def record_id(file_entry_id, content_id, locator_space, locator):
    """Content and position based record id; the file id keeps identical copies apart."""
    body = canonical({'file_entry_id': file_entry_id, 'content': content_id, 'locator_space': locator_space,
                      'locator': locator})
    return hashlib.sha256(body.encode('utf-8')).hexdigest()


def finish(raw, *, profile_id, profile_revision, sequence, source, file_entry_id, content_id,
           snapshot_id=None, snapshot=None, session_id=None):
    rid = record_id(file_entry_id, content_id, 'source', raw.locator)
    ids = {f'#{i}': f'{rid}.e{i}' for i in range(len(raw.problems))}
    for area in (raw.fields, raw.captures, raw.auxiliary):
        for f in area:
            if 'error_refs' in f:
                f['error_refs'] = [ids[x] for x in f['error_refs']]
    errors = [{'issue_id': ids[f'#{i}'], 'stage': 'parsing', 'code': p.code, 'severity': p.severity,
               'message': p.message, 'record_id': rid, 'field_path': p.field_path, 'locator': p.locator,
               'rule_id': None, 'cause_issue_ids': []} for i, p in enumerate(raw.problems)]
    values = raw.fields + raw.captures + raw.auxiliary
    good = any(f['field_status'] == 'ok' for f in values)
    bad = any(f['field_status'] == 'error' for f in values) or errors
    status = raw.status or ('ok' if not bad else ('partial' if good else 'error'))
    payload = {
        'record_ref': {
            'record_id': rid, 'source_sequence': sequence, 'parent_record_id': None, 'record_kind': raw.kind,
            'structure': raw.structure, 'source': source, 'decoded': None, 'decoder': raw.decoder,
            'locator_space': 'source', 'locator': raw.locator, 'session_id': session_id, 'boot_id': None,
            'schema_hash': None, 'snapshot_id': snapshot_id, 'snapshot': snapshot,
        },
        'parsed_snapshot': {'fields': raw.fields, 'captures': raw.captures, 'auxiliary': raw.auxiliary,
                            'context_inputs': [], 'parse_status': status, 'errors': errors},
    }
    return ParsedRecord(profile_id, profile_revision, canonical(payload))
