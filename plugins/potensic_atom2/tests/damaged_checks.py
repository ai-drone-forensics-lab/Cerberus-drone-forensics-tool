# Damaged inputs for the parsing harness. A real target's bytes are changed in memory only, the profile is run on
# them, and the result must follow the rules: the damaged record carries the problem (or the input stops when its
# records cannot be found or a limit is passed), every other record stays as in the clean run, and all records still
# satisfy the JSONL contract.
#
# The [engine DB] checks at the end give a real target the shape it has in an Evidence DB written by the engine.
import json
import re
import tempfile
from dataclasses import replace

from dfvfs.path import factory as path_spec_factory
from dfvfs.serializer.json_serializer import JsonPathSpecSerializer

from potensic_atom2.parsing import ParseFailed, parse_target
from potensic_atom2.parsing.file_access import EngineReader, path_spec_from_json


class PatchedReader:
    def __init__(self, base, spec, data):
        self.base, self.spec, self.data = base, spec, data

    def sample(self, vfs_path_spec, size):
        s = self.base.sample(vfs_path_spec, size)
        if vfs_path_spec != self.spec or size == 0:
            return s
        return replace(s, data=self.data if size is None else self.data[:size])

    def __getattr__(self, name):
        return getattr(self.base, name)


def _sub_at(data, offset, new):
    return data[:offset] + new + data[offset + len(new):]


def cut_tail(n):
    return lambda d: d[:-n]


def first_value_byte(class_name, key):
    def mutate(d):
        start = d.index(class_name.encode() + b'(')
        p = d.index(key.encode() + b'=', start) + len(key) + 1
        return _sub_at(d, p, b'\xff')
    return mutate


def unclose_second(class_name, last_key):
    def mutate(d):
        first = d.index(class_name.encode() + b'(')
        start = d.index(class_name.encode() + b'(', first + 1)
        p = d.index(b')', d.index(last_key.encode() + b'=', start))
        return _sub_at(d, p, b' ')
    return mutate


def flip_hex(msg):
    def mutate(d):
        p = d.index(b'msgID:(' + msg.encode() + b') data:') + len(msg) + 13 + 20
        return _sub_at(d, p, b'0' if d[p:p + 1] != b'0' else b'1')
    return mutate


def mask_hex(msg, direction):
    def mutate(d):
        m = re.search(rb'\[' + direction.encode() + rb'_camera\] msgID:\(' + msg.encode() + rb'\) data:([0-9a-f]+)', d)
        return _sub_at(d, m.start(1), b'*' * (m.end(1) - m.start(1)))
    return mutate


def drop_line(n):
    return lambda d: b'\n'.join(x for i, x in enumerate(d.split(b'\n'), 1) if i != n)


def replace_once(old, new):
    assert len(old) == len(new)
    return lambda d: _sub_at(d, d.index(old), new)


def mmkv_inner_length(d):
    p = d.index(b'key_login_account') + len(b'key_login_account') + 1   # value length varint, then inner length
    return _sub_at(d, p, bytes([d[p] + 1]))


def first_type(t, new_t):
    def mutate(d):
        pos = 0
        while pos + 3 <= len(d):
            n = int.from_bytes(d[pos + 1:pos + 3], 'little')
            if d[pos] == t:
                return _sub_at(d, pos, bytes([new_t]))
            pos += 3 + n
        raise ValueError('frame type not found')
    return mutate


def header_byte(d):
    return _sub_at(d, 3, b'x')


def append(text):
    return lambda d: d + text.encode('utf-8')


DEEP = '\n2026-10-14 23:59:59.000 E/Atom: FlightRevGps(lat=' + 'A(' * 80 + '1' + ')' * 80 + ')\n'
LONG = '\n2026-10-14 23:59:59.000 E/Atom: FlightRevState:\n' + (' ' + 'x' * 1000 + '\n') * 1100

# (name, fixture, profile, file name, mutate, expectation)
#   ('record', index from the end or 'first_changed', status, code): one record changes, the rest stay
#   ('stop', code): parse_target raises ParseFailed with that code
SCENARIOS = [
    ('frame cut short', 'android-001', 'android.flight_replay', '1791959915087.txt', cut_tail(10),
     ('record', -1, 'error', 'PARSE_TRUNCATED_RECORD')),
    ('header lv 2 -> 3', 'android-001', 'android.flight_replay', '1791959915087.txt',
     replace_once(b'"lv":2', b'"lv":3'), ('stop', 'UNSUPPORTED_VERSION')),
    ('header JSON broken', 'android-001', 'android.flight_replay', '1791959915087.txt', header_byte,
     ('record', 0, 'error', 'UNSUPPORTED_FORMAT')),
    ('unknown frame type', 'ios-001', 'ios.flight_log', '12.txt', first_type(2, 9),
     ('record', 'first_changed', 'unsupported', 'UNSUPPORTED_FORMAT')),
    ('invalid UTF-8 in a log value', 'android-001', 'android.app_log', 'APP_LOG_20261014141210.log',
     first_value_byte('FlightRevGps', 'lat'), ('record', 'first_changed', 'partial', 'UNSUPPORTED_FORMAT')),
    ('log object not closed', 'android-001', 'android.app_log', 'APP_LOG_20261014141210.log',
     unclose_second('FlightRevGps', 'nedHeight'), ('record', 'first_changed', 'partial', 'PARSE_TRUNCATED_RECORD')),
    ('object nested too deep', 'android-001', 'android.app_log', 'APP_LOG_20261014165518.log', append(DEEP),
     ('stop', 'UNSUPPORTED_FORMAT')),
    ('entry over the size limit', 'android-001', 'android.app_log', 'APP_LOG_20261014165518.log', append(LONG),
     ('stop', 'UNSUPPORTED_FORMAT')),
    ('wire checksum', 'ios-001', 'ios.app_log', 'iOS_APP_LOG_20261014133938.log', flip_hex('flight_msg_0x0200'),
     ('record', 'first_changed', 'partial', 'PARSE_CHECKSUM_MISMATCH')),
    ('wire data masked', 'ios-001', 'ios.app_log', 'iOS_APP_LOG_20261014133938.log', mask_hex('cam_msg_0x68', 'Send'),
     ('record', 'first_changed', 'unsupported', 'UNSUPPORTED_FORMAT')),
    ('SRT cue without body', 'aircraft-002', 'aircraft.srt', 'PTSC_0007.SRT', drop_line(3),
     ('record', 0, 'partial', 'PARSE_TRUNCATED_RECORD')),
    ('invalid UTF-8 in a setting', 'aircraft-001', 'aircraft.hostapd_conf', 'hostapd_2.4G.conf',
     replace_once(b'channel=6', b'channel=\xff'), ('record', 'first_changed', 'error', 'UNSUPPORTED_FORMAT')),
    ('unknown XML type', 'aircraft-001', 'aircraft.tracking_config_xml', 'tracking_config_quick_shot.xml',
     replace_once(b'type="int"', b'type="dbl"'), ('record', 'first_changed', 'partial', 'UNSUPPORTED_FORMAT')),
    ('MMKV inner length', 'android-001', 'android.mmkv', 'mmkv.default', mmkv_inner_length,
     ('record', 0, 'error', 'UNSUPPORTED_FORMAT')),
]


def _changed(clean, damaged):
    return [i for i, (a, b) in enumerate(zip(clean, damaged)) if a != b]


def run(rep, fixture, ready, by_target, reader, con, check_record):
    for name, fx, key, file_name, mutate, expect in SCENARIOS:
        if fx != fixture:
            continue
        t = next((t for t in ready if t.profile and t.profile.key == key
                  and t.primary.logical_path.endswith(file_name)), None)
        if t is None:
            rep.row(fixture, f'[damaged] {name}', 'FAIL', '-', '-', f'target {file_name} not found')
            continue
        data = mutate(reader.sample(t.primary.vfs_path_spec, None).data)
        patched = PatchedReader(reader, t.primary.vfs_path_spec, data)
        clean = by_target[t.target_id]
        try:
            got = [r.to_dict() for r in parse_target(con, t, patched, {})]
            error = None
        except ParseFailed as ex:
            got, error = None, ex.error()
        problems = []
        if expect[0] == 'stop':
            if error is None or error['code'] != expect[1]:
                problems.append(f'expected the input to stop with {expect[1]}, got {error or "records"}')
            note = f'input stopped: {error["code"]}: {error["message"][:70]}' if error else ''
        else:
            _, where, status, code = expect
            if error is not None:
                problems.append(f'input stopped: {error}')
                note = ''
            else:
                bad = [b for d in got for b in check_record(d)]
                if bad:
                    problems.append(f'contract: {bad[:2]}')
                changed = _changed(clean, got)
                if len(got) != len(clean):
                    problems.append(f'{len(got)} records, clean run {len(clean)}')
                idx = changed[0] if where == 'first_changed' and changed else (
                    (len(got) + where) % len(got) if isinstance(where, int) and got else None)
                if len(changed) != 1 or idx is None or changed[0] != idx:
                    problems.append(f'changed records {changed[:5]}, expected exactly one')
                if idx is not None and idx < len(got):
                    d = got[idx]
                    codes = [e['code'] for e in d['parsed_snapshot']['errors']]
                    if d['parsed_snapshot']['parse_status'] != status or code not in codes:
                        problems.append(f'record {idx}: {d["parsed_snapshot"]["parse_status"]} {codes}, '
                                        f'expected {status} {code}')
                note = f'record {idx}: {status}, {code}; other {len(got) - 1} records unchanged'
        rep.row(fixture, f'[damaged] {name}', 'FAIL' if problems else 'PASS', '-', '-',
                f'{problems[:2]}' if problems else note)
    engine_layout(rep, fixture, ready, by_target, reader, con)


# ---- Evidence DB written by the engine ----
# The engine writes companion roles in lower case (wal), names a file read from a disk image by an identifier and
# keeps its path inside the volume in the locator, and serves content from working copies. Each check gives a real
# target that shape in memory and runs the profile on it.

class _VolumeFromLocator:
    """Reader whose volume() goes through EngineReader with an engine locator of the same file."""

    def __init__(self, base, locator):
        self.base, self.locator, self.engine = base, locator, EngineReader('.')

    def volume(self, vfs_path_spec):
        return self.engine.volume(self.locator)

    def __getattr__(self, name):
        return getattr(self.base, name)


def _engine_locator(vfs_path_spec, with_path):
    spec = path_spec_from_json(vfs_path_spec)
    by_identifier = path_spec_factory.Factory.NewPathSpec(spec.type_indicator, inode=1, parent=spec.parent)
    metadata = {'path_spec': json.loads(JsonPathSpecSerializer.WriteSerialized(by_identifier))}
    if with_path:
        metadata['internal_path'] = spec.location.replace('/', '\\')
    return json.dumps({'link_target': None, 'work_relative_path': None, 'metadata': metadata})


def _attempt(con, target, reader):
    try:
        return [r.to_dict() for r in parse_target(con, target, reader, {})], None
    except ParseFailed as ex:
        return None, ex.error()


def _first(ready, key):
    return next((t for t in ready if t.profile and t.profile.key == key), None)


def engine_layout(rep, fixture, ready, by_target, reader, con):
    def row(name, problems, note):
        rep.row(fixture, f'[engine DB] {name}', 'FAIL' if problems else 'PASS', '-', '-',
                f'{problems[:2]}' if problems else note)

    if fixture == 'ios-001':
        t, problems, note = _first(ready, 'ios.cache_db'), [], ''
        if t is None or not any(m.role == 'WAL' for m in t.members):
            problems.append('no Cache.db target with a WAL member')
        else:
            clean = [d['parsed_snapshot'] for d in by_target[t.target_id]]
            lower, error = _attempt(con, replace(t, members=[replace(m, role=m.role.lower()) for m in t.members]), reader)
            alone, _ = _attempt(con, replace(t, members=[m for m in t.members if m.role == 'primary']), reader)
            if error or [d['parsed_snapshot'] for d in lower] != clean:
                problems.append(f'records differ from the run with role WAL: {error or ""}')
            elif 'wal' not in lower[0]['record_ref']['snapshot']['read_roles']:
                problems.append(f'read_roles {lower[0]["record_ref"]["snapshot"]["read_roles"]}')
            differs = sum(a['parsed_snapshot'] != c for a, c in zip(alone or [], clean))
            if not differs:
                problems.append('the main file alone gives the same records, so the WAL is not shown to be read')
            note = f'{len(clean)} records as with role WAL; the main file alone differs in {differs}'
        row('companion role wal', problems, note)
    if fixture == 'aircraft-001':
        t, problems, note = _first(ready, 'aircraft.single_value'), [], ''
        if t is None:
            problems.append('no single value target')
        else:
            locator = json.dumps({'link_target': None, 'work_relative_path': 'missing/' + t.primary.logical_path[-12:],
                                  'metadata': {}})
            moved = replace(t, members=[replace(m, vfs_path_spec=locator) for m in t.members])
            with tempfile.TemporaryDirectory() as empty:
                got, error = _attempt(con, moved, EngineReader(empty))
            if error is None or error['code'] != 'INPUT_READ_FAILED':
                problems.append(f'expected the input to stop with INPUT_READ_FAILED, got {error or f"{len(got)} records"}')
            note = f'input stopped: {error["code"]}: {error["message"][:70]}' if error else ''
        row('working copy missing', problems, note)
    if fixture == 'aircraft-002':
        t = _first(ready, 'aircraft.dcim_mp4')
        problems, note = ([], '') if t else (['no MP4 target'], '')
        if t:
            got, error = _attempt(con, t, _VolumeFromLocator(reader, _engine_locator(t.primary.vfs_path_spec, True)))
            if error or got != by_target[t.target_id]:
                problems.append(f'records differ from the clean run: {error or ""}')
            note = 'directory entry found by metadata.internal_path, record as in the clean run'
        row('path in the volume from the locator', problems, note)
        problems, note = ([], '') if t else (['no MP4 target'], '')
        if t:
            got, error = _attempt(con, t, _VolumeFromLocator(reader, _engine_locator(t.primary.vfs_path_spec, False)))
            if error is None or error['code'] != 'UNSUPPORTED_FORMAT':
                problems.append(f'expected the input to stop with UNSUPPORTED_FORMAT, got {error or "records"}')
            note = f'input stopped: {error["code"]}: {error["message"][:70]}' if error else ''
        row('no path in the volume', problems, note)
