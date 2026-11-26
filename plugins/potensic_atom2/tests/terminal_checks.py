# Android / iOS checks of the parsing harness: every value is compared with Notion (notion_terminal.py) and
# re-read from the original bytes with code that does not use potensic_atom2.parsing.
import base64
import collections
import json
import os
import plistlib
import re
import shutil
import sqlite3
import struct
import tempfile

import notion_terminal as N

FMT = {'uint8': '<B', 'int8': '<b', 'uint16 LE': '<H', 'int16 LE': '<h', 'uint32 LE': '<I', 'int32 LE': '<i',
       'uint64 LE': '<Q', 'int64 LE': '<q'}


def values(d, areas=('fields', 'captures')):
    return [f for a in areas for f in d['parsed_snapshot'][a]]


def kind(d):
    return d['record_ref']['structure'].get('message_kind') or d['record_ref']['record_kind']


def plain(f):
    v = f.get('value')
    if f.get('value_encoding') == 'int_decimal':
        return int(v)
    if f.get('value_encoding') == 'binary_base64':
        return base64.b64decode(v)
    return v


def token_ok(raw, f):
    """The bytes at the field's file range spell the value."""
    loc = f.get('locator') or {}
    if 'file_byte_start' not in loc or f.get('presence') not in ('present', 'explicit_null'):
        return True
    tok = raw[loc['file_byte_start']:loc['file_byte_end']].decode('utf-8')
    v, t = plain(f), f['value_type']
    if f['presence'] == 'explicit_null':
        return tok == 'null'
    if t == 'bool':
        return tok == ('true' if v else 'false')
    if t == 'int':
        return re.fullmatch(r'-?\d+', tok) is not None and int(tok) == v
    if t == 'float':
        return float(tok) == v
    return tok == v


def walk_frames(raw):
    out, pos = [], 0
    while pos + 3 <= len(raw):
        t, n = raw[pos], struct.unpack_from('<H', raw, pos + 1)[0]
        if pos + 3 + n > len(raw):
            break
        out.append((pos, t, n))
        pos += 3 + n
    return out, pos


def check_frames(spec, name, recs, raw):
    bad, frames, end = [], *walk_frames(raw)
    if end != len(raw) or len(frames) != len(recs):
        bad.append(f'{len(frames)} frames to byte {end}/{len(raw)}, {len(recs)} records')
    counts, ticks, unsupported = collections.Counter(), [], collections.Counter()
    for d, (pos, t, n) in zip(recs, frames):
        ref, status = d['record_ref'], d['parsed_snapshot']['parse_status']
        counts[t] += 1
        if ref['locator']['file_byte_offset'] != pos or ref['structure'] != {'record_type': t, 'payload_length_bytes': n}:
            bad.append(f'frame {ref["locator"]["frame_index"]} position or structure')
            break
        got = {f['field_path']: f for f in values(d)}
        p = pos + 3
        if t == 0:
            hdr = json.loads(raw[p:p + n])
            if {k: f['value_type'] for k, f in got.items()} != N.HEADER or any(got[k]['value'] != hdr[k] for k in got):
                bad.append('type0 header keys, types or values')
            if hdr.get('lv') != spec['lv']:
                bad.append(f'lv {hdr.get("lv")} != Notion {spec["lv"]}')
        elif t in (1, 3):
            layout = spec['type1' if t == 1 else 'type3']
            if n != spec['type1_length' if t == 1 else 'type3_length']:
                bad.append(f'type{t} payload {n} B')
            for path, (off, vtype) in layout.items():
                f = got.get(path)
                want = struct.unpack_from(FMT[vtype], raw, p + off)[0]
                if not f or f['value_type'] != vtype or plain(f) != want or f['locator'].get('payload_offset') != off:
                    bad.append(f'type{t} {path} at P+{off}')
                    break
            if set(got) != set(layout):
                bad.append(f'type{t} fields differ from Notion')
            if t == 1:
                ticks.append(plain(got[spec['tick']]))
        elif spec['raw_lengths'].get(t) == n:
            if plain(got.get('payload', {})) != raw[p:p + n]:
                bad.append(f'type{t} payload bytes')
        else:
            unsupported[(t, n)] += 1
            if status != 'unsupported' or base64.b64decode(values(d, ('auxiliary',))[0]['value']) != raw[p:p + n]:
                bad.append(f'type {t} / {n} B must be unsupported with the payload kept')
    for fact, want in spec['facts'].get(name, {}).items():
        got = {'type1': counts[1], 'type3': counts[3],
               'tick_duplicates': sum(1 for a, b in zip(ticks, ticks[1:]) if a == b)}[fact]
        if got != want:
            bad.append(f'Notion {fact} {want}, parsed {got}')
    return bad, unsupported


# ---- Android APP_LOG ----

ENTRY_A = re.compile(r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3} [VDIWEFA]/(?P<tag>[^:]+): ?(?P<body>.*)$', re.M)


def expected_type(k, path):
    if k in ('CameraKey', 'CamExecuteType_UI') and path.split('.')[0] in ('ExecuteAIParam', 'CamExecuteType'):
        cls, rest = path.split('.', 1)
        return N.APP_LOG_CLASSES[cls].get(rest)
    if k in N.APP_LOG_CLASSES and path.startswith(k + '.'):
        return N.APP_LOG_CLASSES[k].get(path[len(k) + 1:])
    return N.APP_LOG_SPECIAL.get(path)


CLOCK = re.compile(r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}')


def clock_problem(d):
    """Why the log_clock of an entry record is not the calendar time its entry starts with; None when it is."""
    clock = [f for f in values(d, ('captures',)) if f['field_path'] == N.LOG_CLOCK]
    if len(clock) != 1 or clock[0]['presence'] != 'present' or not CLOCK.fullmatch(clock[0]['value']):
        return f'{kind(d)}: log_clock is not read once as YYYY-MM-DD hh:mm:ss.mmm'
    start = d['record_ref']['locator']['file_byte_start']
    at = clock[0]['locator']
    if (at['file_byte_start'], at['file_byte_end']) != (start, start + len(clock[0]['value'])):
        return f'{kind(d)}: log_clock does not lie at the start of its entry'
    return None


def header_time_problem(d, name, text):
    """Why a header label record does not carry the time in the name of its log file and the time of the first
    entry of the file; None when it does. Both are read again here."""
    caps = {f['field_path']: f for f in values(d, ('captures',))}
    named, first = (caps.get(path) for path in N.HEADER_TIME)
    if named is None or first is None:
        return f'{kind(d)}: header label without {" and ".join(N.HEADER_TIME)}'
    prefix, digits, suffix = N.LOG_FILE_NAME
    stem = name[len(prefix):len(name) - len(suffix)]
    in_name = name.startswith(prefix) and name.endswith(suffix) and len(stem) == digits and stem.isascii() \
        and stem.isdigit()
    at = {'entry_attribute': 'name', 'char_start': len(prefix), 'char_end': len(prefix) + digits}
    if (named['presence'], named.get('value'), named['locator']) != (
            ('present', stem, at) if in_name else ('missing', None, {'entry_attribute': 'name'})):
        return f'{kind(d)}: {N.HEADER_TIME[0]} is not the {digits} digits in the name of the log file'
    entry = ENTRY_A.search(text)
    if entry is None:
        return None if first['presence'] == 'missing' else f'{kind(d)}: {N.HEADER_TIME[1]} in a file without entries'
    clock = CLOCK.match(text, entry.start()).group(0)
    start = len(text[:entry.start()].encode('utf-8'))
    where = {'line': text.count('\n', 0, entry.start()) + 1, 'file_byte_start': start,
             'file_byte_end': start + len(clock)}
    if (first['presence'], first.get('value'), first['locator']) != ('present', clock, where):
        return f'{kind(d)}: {N.HEADER_TIME[1]} is not the calendar time the first entry of the file starts with'
    return None


def check_android_log(recs, raw, union, name):
    bad, text = [], raw.decode('utf-8')
    by_kind = collections.Counter(kind(d) for d in recs)
    for cls in N.APP_LOG_CLASSES:
        if cls in ('ExecuteAIParam', 'CamExecuteType'):
            continue
        n = len(re.findall(rf'(?<![\w$]){cls}\(', text))
        if n != by_kind[cls]:
            bad.append(f'{cls}: {n} in the file, {by_kind[cls]} records')
    entries = list(ENTRY_A.finditer(text))
    states = sum(1 for m in entries if m['tag'] == 'Atom' and m['body'].rstrip().endswith('FlightRevState:'))
    if states != by_kind['FlightRevState']:
        bad.append(f'FlightRevState: {states} entries, {by_kind["FlightRevState"]} records')
    warnings = sum(1 for m in entries if m['tag'] == 'WarningFragment'
                   and re.fullmatch(r'(添加告警|移除告警)\s+[A-Z][A-Z0-9_]*', m['body']))
    if warnings != by_kind['WarningFragment']:
        bad.append(f'WarningFragment: {warnings} entries, {by_kind["WarningFragment"]} records')
    commands = collections.Counter()
    for m in entries:
        km = re.match(r'(FlightKey|CameraKey):([^,]+),', m['body'])
        if km and (km[1], km[2]) in N.KEY_COMMANDS:
            commands[N.KEY_COMMANDS[(km[1], km[2])]] += 1
    for command in N.KEY_COMMANDS.values():
        if commands[command] != by_kind[command]:
            bad.append(f'{command}: {commands[command]} entries, {by_kind[command]} records')
    answered = len(re.findall(r'CamRevRecord\([^)]*\)[ ]+[A-Z_]+', text))
    read = sum(1 for d in recs if kind(d) == 'CamRevRecord'
               and any(f['field_path'] == 'record_result' and f['presence'] == 'present' for f in values(d)))
    if answered != read:
        bad.append(f'CamRevRecord result word: {answered} in the file, {read} records')
    # every heartbeat entry gives one record; one with a line '相机状态:<STATE>' among its continuation lines
    # carries camera_state
    heartbeats = [(m, after) for m, after in zip(entries, entries[1:] + [None]) if 'CamRevHeartbeatNotify' in m['body']]
    stated = sum(1 for m, after in heartbeats
                 if re.search(r'^相机状态:[A-Z_]+', text[m.end():after.start() if after else len(text)], re.M))
    if len(heartbeats) != by_kind['CamRevHeartbeatNotify']:
        bad.append(f'CamRevHeartbeatNotify: {len(heartbeats)} entries, {by_kind["CamRevHeartbeatNotify"]} records')
    with_state = sum(1 for d in recs if kind(d) == 'CamRevHeartbeatNotify'
                     and any(f['field_path'] == 'camera_state' and f['presence'] == 'present' for f in values(d)))
    if stated != with_state:
        bad.append(f'CamRevHeartbeatNotify with a camera state: {stated} entries, {with_state} records')
    if by_kind['手机型号'] != 1 or by_kind['系统版本'] != 1 or by_kind['App版本号'] != 1:
        bad.append('header labels 手机型号 / 系统版本 / App版本号 not read once each')
    for d in recs:
        k = kind(d)
        if d['record_ref']['record_kind'] == 'app_log_message' and clock_problem(d):
            bad.append(clock_problem(d))
            return bad
        if d['record_ref']['record_kind'] == 'log_header_label' and header_time_problem(d, name, text):
            bad.append(header_time_problem(d, name, text))
            return bad
        for f in values(d):
            if f['presence'] == 'missing':
                continue
            want = expected_type(k, f['field_path'])
            got = 'null' if f['presence'] == 'explicit_null' else f['value_type']
            if want is None or got != want:
                bad.append(f'{k} {f["field_path"]}: type {got}, Notion {want}')
                return bad
            if not token_ok(raw, f):
                bad.append(f'{k} {f["field_path"]}: value differs from the bytes at its range')
                return bad
            head = f['field_path'].split('.')[0]
            if '.' in f['field_path'] and head in N.APP_LOG_CLASSES:
                union.add(f['field_path'])
        if k == 'FlightRevState':
            caps = {f['field_path']: f for f in values(d)}
            lines = [x.strip() for x in caps['display_lines']['value']]
            for path, txt in N.STATE_TEXT.items():
                if (caps[path]['presence'] == 'present') != (txt in lines):
                    bad.append(f'FlightRevState {path} disagrees with display_lines')
                    return bad
    return bad


def check_app_log_union(union):
    basic = {f'{c}.{p}' for c in N.BASIC_GROUPS for p in N.APP_LOG_CLASSES[c]}
    clock = {f'{c}.{p}' for c in N.CLOCK_CLASSES for p in N.APP_LOG_CLASSES[c]}
    ext = {f'{c}.{p}' for c in N.APP_LOG_CLASSES if c not in N.BASIC_GROUPS + N.CLOCK_CLASSES
           for p in N.APP_LOG_CLASSES[c]}
    bad, every = [], basic | ext | clock
    if (len(basic), len(ext), len(clock)) != N.NOTION_PATH_COUNTS:
        bad.append(f'harness copy has {len(basic)} / {len(ext)} / {len(clock)} paths, Notion says '
                   f'{N.NOTION_PATH_COUNTS}')
    if union != every:
        bad.append(f'paths read {len(union)}, Notion {len(every)}: missing {sorted(every - union)[:3]}, '
                   f'extra {sorted(union - every)[:3]}')
    return bad


# ---- iOS app log ----

ENTRY_I = r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}: '


def check_ios_log(recs, raw, kept):
    bad, text = [], raw.decode('utf-8')
    by_kind = collections.Counter(kind(d) for d in recs)
    for label in N.IOS_LABELS:
        n = len(re.findall(ENTRY_I + rf'add header {label} ', text, re.M))
        if n != by_kind[label]:
            bad.append(f'add header {label}: {n} lines, {by_kind[label]} records')
    for (direction, msg), fields in N.IOS_WIRE.items():
        k = f'{msg}_{"tx" if direction == "Send" else "rx"}'
        n = len(re.findall(ENTRY_I + rf'\[{direction}_(?:camera|flight)\] msgID:\({msg}\)', text, re.M))
        if n != by_kind[k]:
            bad.append(f'{k}: {n} lines, {by_kind[k]} records')
    kind_name, stamp = N.IOS_REQUEST
    n = len(re.findall(ENTRY_I + r'jsonExtra Optional\(".*?\\"timestamp\\" : \d+', text, re.M))
    if n != by_kind[kind_name]:
        bad.append(f'{kind_name} with a {stamp}: {n} lines, {by_kind[kind_name]} records')
    for d in recs:
        k, loc = kind(d), d['record_ref']['locator']
        got = {f['field_path']: f for f in values(d)}
        if clock_problem(d):                    # every record of this log is a timestamped entry
            bad.append(clock_problem(d))
            return bad
        if k == kind_name and (got[stamp]['value_type'] != 'int' or not isinstance(plain(got[stamp]), int)):
            bad.append(f'{k} {stamp} is not read as an integer')
            return bad
        for f in values(d, ('captures',)):
            if not token_ok(raw, f):
                bad.append(f'{k} {f["field_path"]}: value differs from the bytes at its range')
                return bad
        if 'hex_byte_start' not in loc:
            continue
        frame = bytes.fromhex(raw[loc['hex_byte_start']:loc['hex_byte_end']].decode())
        xor = 0
        for b in frame[2:-1]:
            xor ^= b
        if struct.unpack_from('<H', frame, 2)[0] + 4 != len(frame) or xor != frame[-1]:
            bad.append(f'{k} at line {loc["line_start"]}: frame length or checksum')
            return bad
        direction = 'Send' if k.endswith('_tx') else 'Receive'
        for name, off in N.IOS_WIRE[(direction, k[:-3])].items():
            if name not in got or plain(got[name]) != frame[off]:
                bad.append(f'{k} {name} != wire +{off}')
                return bad
        if k == 'flight_msg_0x0200_rx':
            body = frame[6:-1]
            for path, (off, vtype) in N.IOS_TYPE1.items():
                if plain(got[path]) != struct.unpack_from(FMT[vtype], body, off)[0] or got[path]['value_type'] != vtype:
                    bad.append(f'{k} {path} != body P+{off}')
                    return bad
        elif k in ('flight_msg_0x020A_rx', 'flight_msg_0x020D_rx'):
            if plain(got['body']) != frame[6:-1]:
                bad.append(f'{k} body bytes')
                return bad
        elif k == 'cam_msg_0xCC_rx':
            obj = json.loads(frame[10:-1])
            boxes = [f for f in values(d) if f.get('parent_ref') == 'bboxes']
            want = [(f'bboxes[].{key}', i, v) for i, b in enumerate(obj['bboxes']) for key, v in b.items()]
            if sorted((f['field_path'], f['array_index'], f['value']) for f in boxes) != sorted(want) \
                    or got['selected_id']['value'] != obj['selected_id']:
                bad.append(f'{k} JSON values at line {loc["line_start"]}')
                return bad
    kept.extend(d for d in recs if kind(d) in N.IOS_FACTS or kind(d) in ('file_list', 'GalleryData_file_info'))
    return bad


def check_ios_facts(recs):
    """Notion examples, looked up over all iOS app logs of the input."""
    bad = []
    for k, want in N.IOS_FACTS.items():
        rows = [{f['field_path']: f.get('value') for f in values(d)} for d in recs if kind(d) == k]
        if not any(all(r.get(a) == b for a, b in want.items()) for r in rows):
            bad.append(f'Notion example {k} not found')
    lists = [{f['field_path']: f['value'] for f in values(d) if f.get('array_index') == i}
             for d in recs if kind(d) == 'file_list' for i in range(20)]
    if not any(r.get('file_list[].filepath') == N.IOS_FILE_LIST[0] and r.get('file_list[].timeinfo') == N.IOS_FILE_LIST[1]
               for r in lists):
        bad.append('Notion file_list PTSC_0005 timeinfo not found')
    if not any(f['field_path'] == 'filetime' and f['value'] == N.IOS_FILE_INFO_FILETIME
               for d in recs if kind(d) == 'GalleryData_file_info' for f in values(d)):
        bad.append('Notion filetime 302 not found')
    return bad


# ---- SQLite, plist, MMKV, manifest, dumpsys ----

def read_db(main, wal, tables):
    tmp = tempfile.mkdtemp()
    try:
        path = os.path.join(tmp, 'x.db')
        with open(path, 'wb') as f:
            f.write(main if wal else main[:18] + b'\x01\x01' + main[20:] if main[18:20] == b'\x02\x02' else main)
        if wal:
            with open(path + '-wal', 'wb') as f:
                f.write(wal)
        con = sqlite3.connect(path)
        out = {}
        for t, cols in tables.items():
            declared = {r[1]: r[2] for r in con.execute(f'pragma table_info("{t}")')}
            rows = con.execute('select rowid, ' + ', '.join(f'"{c}"' for c in cols) + f' from "{t}" order by rowid')
            out[t] = (declared, rows.fetchall())
        con.close()
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def check_db(recs, main, wal, tables, notion_types=None):
    bad, data = [], read_db(main, wal, {t: tuple(c) for t, c in tables.items()})
    by_table = collections.defaultdict(list)
    for d in recs:
        by_table[d['record_ref']['locator']['table']].append(d)
    for t, cols in tables.items():
        declared, rows = data[t]
        if notion_types and {c: declared[c] for c in cols} != notion_types[t]:
            bad.append(f'{t} declared types differ from Notion')
        if len(rows) != len(by_table[t]):
            bad.append(f'{t}: {len(rows)} rows, {len(by_table[t])} records')
            continue
        for d, row in zip(by_table[t], rows):
            got = {f['field_path']: f for f in values(d)}
            if d['record_ref']['locator'] != {'table': t, 'rowid': row[0]}:
                bad.append(f'{t} rowid {row[0]} locator')
                return bad
            for c, v in zip(cols, row[1:]):
                f = got[f'{t}.{c}']
                if (v is None) != (f['presence'] == 'explicit_null') or (v is not None and plain(f) != v):
                    bad.append(f'{t}.{c} rowid {row[0]} differs')
                    return bad
    return bad


def check_plist(key, recs, raw):
    bad = []
    if key == 'ios.preferences':
        root = plistlib.loads(raw)
        acc = json.loads(root['accountUserInfo'])
        got = {f['field_path']: f for d in recs for f in values(d)}
        if {p: f['value_type'] for p, f in got.items()} != N.PREFERENCES:
            bad.append('preference fields or types differ from Notion')
        for p, f in got.items():
            group, _, rest = p.partition('.')
            src = acc if group == 'accountUserInfo' else root.get('ATUserDafaultManageKey') \
                if group == 'ATUserDafaultManageKey' else root
            keys = rest.split('.') if group in ('accountUserInfo', 'ATUserDafaultManageKey') else [p]
            v = src
            for k in keys:
                v = v[k]
            if plain(f) != v:
                bad.append(f'{p} differs from the plist')
        if 'accountUserInfo.userToken' in got:
            bad.append('userToken must not be read')
    elif key == 'ios.identifer_model':
        root = plistlib.loads(raw)
        if len(recs) != len(root):
            bad.append(f'{len(root)} array elements, {len(recs)} records')
        for d, item in zip(recs, root):
            got = {f['field_path']: f for f in values(d)}
            if {p: f['value_type'] for p, f in got.items()} != N.IDENTIFER or any(got[k]['value'] != item[k] for k in got):
                bad.append('identiferModel fields, types or values differ')
    elif key == 'ios.container_metadata':
        f = values(recs[0])[0] if len(recs) == 1 else {}
        if f.get('value') != N.MCM_IDENTIFIER or plistlib.loads(raw)['MCMMetadataIdentifier'] != f.get('value'):
            bad.append('MCMMetadataIdentifier differs')
    return bad


def check_mmkv(recs, raw):
    bad = []

    def varint(p):
        v = s = 0
        while True:
            b = raw[p]
            p += 1
            v |= (b & 0x7F) << s
            if not b & 0x80:
                return v, p
            s += 7

    length = struct.unpack_from('<I', raw, 0)[0]
    _, p = varint(4)
    count, values_ = 0, []
    while p < 4 + length:
        kl, p = varint(p)
        k = raw[p:p + kl]
        p += kl
        vl, p = varint(p)
        if k == N.MMKV['key'].encode():
            sl, sp = varint(p)
            values_.append(raw[sp:sp + sl].decode())
        p += vl
        count += 1
    if length != N.MMKV['valid_length'] or count != N.MMKV['records']:
        bad.append(f'valid length {length} / records {count}, Notion {N.MMKV["valid_length"]} / {N.MMKV["records"]}')
    got = [values(d)[0] for d in recs]
    if [f['value'] for f in got] != values_ or not all(
            raw[f['locator']['file_byte_start']:f['locator']['file_byte_end']].decode() == f['value'] for f in got):
        bad.append(f'{N.MMKV["key"]} differs from the file')
    return bad


def expected_camera_log(raw, name):
    """Records the CAMLinux page asks for, read again from the .bin: (kind, locator, {capture: (type, value)})."""
    text = bytes(b ^ N.CAMERA_LOG_KEY for b in raw)
    prefix = re.compile(r'^(?:\x1b\[m)?\x00?\[(\d{2}):(\d{2}):(\d{2}):(\d{3})\]:')
    messages = [(k, re.compile(p)) for k, p in N.CAMERA_LOG_MESSAGES.items()] + [('clock_set',
                                                                                  re.compile(N.CAMERA_LOG_SET))]
    out, previous, pos = [], None, 0
    named = re.match(r'([0-9]{14})-', name)
    for n, line in enumerate(text.split(b'\n'), 1):
        start, pos = pos, pos + len(line) + 1
        s = line.decode('ascii', 'replace')
        m = prefix.match(s)
        if not m:
            continue
        h, mi, se, ms = (int(x) for x in m.groups())
        now = ((h * 60 + mi) * 60 + se) * 1000 + ms
        clock = {N.CAMERA_LOG_PREFIX: ('str', s[m.start(1):m.end(4)])}
        clock_loc = (start + m.start(1), start + m.end(4))
        if previous is None or now < previous[0] - N.CAMERA_LOG_CLOCK_BACK_MS:
            more = ({'file_name_clock': ('str', named[1])} if named else {}) if previous is None else \
                {'previous_time_prefix': ('str', previous[1])}
            out.append(('clock_run', {'line': n, 'file_byte_start': start, 'file_byte_end': start + len(line)},
                        {**clock, **more}, clock_loc))
        previous = (now, clock[N.CAMERA_LOG_PREFIX][1])
        found = sorted(((f.start(), k, f) for k, rx in messages for f in rx.finditer(s, m.end())),
                       key=lambda x: (x[0], x[1]))
        for i, (_, k, f) in enumerate(found):
            caps = dict(clock)
            for g, v in f.groupdict().items():
                t = 'str' if g == 'set_time' or (k == N.CAMERA_LOG_STR_MODE and g == 'mode') else N.CAMERA_LOG_TYPES[g]
                caps[g] = (t, int(v) if t == 'int' else float(v) if t == 'float' else v)
            out.append((k, {'line': n, 'file_byte_start': start + f.start(), 'file_byte_end': start + f.end(),
                            'match_index': i}, caps, clock_loc))
    return text, out


def check_camera_log(recs, raw, name):
    text, want = expected_camera_log(raw, name)
    bad = []
    if len(recs) != len(want):
        return [f'{name}: {len(recs)} records, the page gives {len(want)}']
    for d, (k, loc, caps, clock_loc) in zip(recs, want):
        ref = d['record_ref']
        got = {f['field_path']: (f['value_type'], plain(f)) for f in values(d) if f.get('presence') == 'present'}
        if kind(d) != k or ref['locator'] != loc or got != caps:
            bad.append(f'{name} line {loc["line"]}: {kind(d)} {ref["locator"]} {got} != {k} {loc} {caps}')
        elif ref['decoder'] != {'method': 'xor', 'key': hex(N.CAMERA_LOG_KEY), 'positions':
                                'byte offsets of the source file'}:
            bad.append(f'{name}: decoder {ref["decoder"]}')
        elif not all(token_ok(text, f) for f in values(d)):
            bad.append(f'{name} line {loc["line"]}: a value differs from the bytes at its range')
        if len(bad) >= 5:
            break
    return bad


def check_terminal(key, target, recs, raw, reader, acc, notes):
    name = target.primary.logical_path.rsplit('/', 1)[-1].rsplit('!', 1)[-1]
    if key in ('android.camlinux', 'ios.camlinux'):
        return check_camera_log(recs, raw, name)
    if key in ('android.flight_replay', 'ios.flight_log'):
        bad, unsupported = check_frames(N.ANDROID_FRAMES if key.startswith('android') else N.IOS_FRAMES, name, recs,
                                        raw)
        for (t, n), c in unsupported.items():
            notes.append(f'{name}: {c} frames of type {t} / {n} B kept as unsupported')
        return bad
    if key == 'android.app_log':
        return check_android_log(recs, raw, acc.setdefault('union', set()), name)
    if key == 'ios.app_log':
        return check_ios_log(recs, raw, acc.setdefault('ios_facts', []))
    if key == 'android.map_db':
        bad = check_db(recs, raw, None, {t: tuple(c) for t, c in N.MAP_DB.items()}, N.MAP_DB)
        aux = [f for d in recs for f in values(d, ('auxiliary',))]
        for d in recs:
            row = {f['field_path']: f.get('value') for f in values(d)}
            if d['record_ref']['locator']['table'] == 'flightitemheader':
                split = [x for x in row['flightitemheader.flightlogfile'].split(',') if x]
                if [f['value'] for f in values(d, ('auxiliary',))] != [split]:
                    bad.append('flightlogfile list differs')
        if not any(f['field_path'] == 'localfileitem.capturetime' and f.get('value') == N.MAP_DB_CAPTURETIME
                   for d in recs for f in values(d)):
            bad.append(f'Notion capturetime {N.MAP_DB_CAPTURETIME} not found')
        return bad if aux or not recs else bad + ['no flightlogfile list']
    if key == 'ios.cache_db':
        wal = next(m for m in target.members if m.role == 'WAL')
        return check_db(recs, raw, reader.sample(wal.vfs_path_spec, None).data, N.CACHE_DB)
    if key in ('ios.preferences', 'ios.identifer_model', 'ios.container_metadata'):
        return check_plist(key, recs, raw)
    if key == 'android.mmkv':
        return check_mmkv(recs, raw)
    if key == 'android.dumpsys_package':
        f = values(recs[0])[0] if len(recs) == 1 else {}
        ok = f.get('value') == N.PACKAGE and token_ok(raw, f)
        return [] if ok else [f'package value differs from {N.PACKAGE}']
    return [f'no harness check for profile {key}']
