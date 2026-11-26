# iOS parsing profiles from Notion "Atom2 > 1. 원본 파싱 규칙", section 4.
import json
import plistlib
import re
import struct
from functools import reduce

from .android import db_rows
from .common import MAX_RECORD_CHARS, FileRejected, blen, lines, span, text_line, typed
from .framelog import IOS_TYPE1, unpack
from .record import TRUNCATED, UNSUPPORTED, Problem, RawRecord, missing, null, ok

# ---- iOS_APP_LOG ----

ENTRY = re.compile(r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}:')
ADD_HEADER = re.compile(r'^add header (?P<label>appVersion|phoneType|clientType|phoneSystems|timesZone|languageType) '
                        r'(?P<value>.*)$')
WIRE = re.compile(r'^\[(?P<dir>Send|Receive)_(?P<chan>camera|flight)\] msgID:\((?P<msgID>[^)]+)\)'
                  r'(?: subMsgID:(?P<subMsgID>\S+))? data:(?P<hex>\S+)')
WIRE_SELECTED = {('Send', 'cam_msg_0x68'), ('Receive', 'cam_msg_0x68'), ('Receive', 'cam_msg_0xCC'),
                 ('Receive', 'flight_msg_0x0200'), ('Receive', 'flight_msg_0x020A'), ('Receive', 'flight_msg_0x020D')}
FLIGHT_STATE = re.compile(r'飞机飞行状态变化：(?P<raw_state_bool>true|false)')
WARNING = re.compile(r'告警刷新\s+(?P<change>增加|减少)(?P<marker>\d+)\s+(?P<text>.*?)\s+(?P<flag>true|false)\s+'
                     r'(?P<trailing_number>\d+)\s*$')
GALLERY_NAME = re.compile(r'GalleryData 文件名 = (?P<filename>\S+) 文件类型 type = (?P<type>\d+) '
                          r'albumMediaType_(?P<albumMediaType>0x[0-9A-Fa-f]+) mediaAllType = (?P<mediaAllType>\d+) '
                          r'timeinfo = (?P<timeinfo>\d{14}) createtime = (?P<createtime>.+)$')
# a request of the app, printed with the Unix time the app put into it
JSON_EXTRA = re.compile(r'^jsonExtra Optional\(".*?\\"timestamp\\" : (?P<timestamp>\d+)')
CALIBRATION = re.compile(r'点击飞机校准 = (?P<calib_state>true|false) = (?P<fly_mode_item>[^=\s]+) = '
                         r'(?P<calib_lat>-?\d+(?:\.\d+)?) = (?P<calib_lng>-?\d+(?:\.\d+)?)')
FILE_INFO_KEYS = ('createtime', 'filesize', 'filetime', 'format', 'fps', 'height', 'lrv_filesize', 'venctype', 'width')
FILE_LIST_KEYS = ('filepath', 'mediatype', 'result', 'star', 'timeinfo')
BBOX_KEYS = ('bbox_id', 'class_id', 'height', 'mode', 'width', 'x', 'y')
INT_TYPES = {'mediaAllType': 'int', 'type': 'int'}


class Entry:
    def __init__(self, n, start, text, rest):
        self.n, self.start, self.text, self.rest = n, start, text, rest
        self.prefix_end = ENTRY.match(text).end()
        self.body_col = self.prefix_end + (1 if text[self.prefix_end:self.prefix_end + 1] == ' ' else 0)
        self.body = text[self.body_col:]
        last = rest[-1] if rest else (n, start, text)
        self.line_end, self.byte_end = last[0], last[1] + blen(last[2])

    def loc(self, **extra):
        return {'line_start': self.n, 'line_end': self.line_end, 'file_byte_start': self.start,
                'file_byte_end': self.byte_end, **extra}

    def span(self, s, e):
        return span(self.text, self.start, self.body_col + s, self.body_col + e)


def _entries(data):
    pending, size = None, 0
    for n, start, raw in lines(data):
        text = text_line(raw)
        if ENTRY.match(text):
            if pending:
                yield Entry(*pending)
            pending, size = (n, start, text, []), len(text)
        elif pending and text:
            pending[3].append((n, start, text))
            size += len(text)
            if size > MAX_RECORD_CHARS:
                raise FileRejected(UNSUPPORTED, f'entry at line {pending[0]} is longer than {MAX_RECORD_CHARS} '
                                                f'characters', line=pending[0])
    if pending:
        yield Entry(*pending)


def _cap(rec, e, m, names, types=None):
    for name in names:
        s, t = e.span(m.start(name), m.end(name))
        vtype, value = (types or {}).get(name, 'str'), m[name]
        if vtype == 'int':
            value = int(value)
        elif vtype == 'bool':
            value = value == 'true'
        rec.add('captures', name, vtype, value, {'capture_name': name, 'file_byte_start': s, 'file_byte_end': t})


def _clock(rec, e):
    """Adds the calendar time the entry starts with."""
    rec.add('captures', 'log_clock', 'str', e.text[:e.prefix_end - 1],
            {'file_byte_start': e.start, 'file_byte_end': e.start + e.prefix_end - 1})
    return rec


def _message(e, kind):
    return _clock(RawRecord('app_log_message', e.loc(), structure={'message_kind': kind}), e)


def _xor(frame):
    return reduce(lambda a, b: a ^ b, frame[2:-1], 0)


def _wire(e, m):
    direction, msg = m['dir'], m['msgID']
    rec = _message(e, f'{msg}_{"tx" if direction == "Send" else "rx"}')
    hs, he = e.span(m.start('hex'), m.end('hex'))
    rec.locator.update(hex_byte_start=hs, hex_byte_end=he)
    _cap(rec, e, m, ['msgID'] + (['subMsgID'] if m['subMsgID'] is not None else []))
    hx = m['hex']
    if '*' in hx:
        rec.status = 'unsupported'
        rec.problems.append(Problem(UNSUPPORTED, 'data is masked with *', severity='warning'))
        return rec
    try:
        frame = bytes.fromhex(hx)
    except ValueError:
        rec.problems.append(Problem(UNSUPPORTED, 'data is not hex'))
        return rec
    prefix = b'\xff\xfd' if direction == 'Send' else b'\xff\xfe'
    if len(frame) < 7 or frame[:2] != prefix or struct.unpack_from('<H', frame, 2)[0] + 4 != len(frame):
        rec.problems.append(Problem('PARSE_INVALID_HEADER', 'prefix or declared length does not match the frame'))
        return rec
    if _xor(frame) != frame[-1]:
        rec.problems.append(Problem('PARSE_CHECKSUM_MISMATCH', f'xor {_xor(frame):02x} != {frame[-1]:02x}'))
        return rec

    def u8(name, off):
        rec.fields.append(ok(name, 'uint8', frame[off], {'wire_offset': off, 'length': 1}))

    if msg == 'cam_msg_0x68':
        body = frame[7:-1]
        want = 3 if direction == 'Send' else 2
        if struct.unpack_from('<H', frame, 4)[0] != 0x1200 or frame[6] != 0x68 or len(body) != want:
            rec.problems.append(Problem(UNSUPPORTED, f'camera header or body length {len(body)} differs'))
        elif direction == 'Send':
            u8('mode_code', 7), u8('parameter0', 8), u8('parameter1', 9)
        else:
            u8('result_code', 7), u8('mode_code', 8)
    elif msg == 'cam_msg_0xCC':
        if struct.unpack_from('<H', frame, 4)[0] != 0x1200 or frame[6] != 0xCC or len(frame) < 11:
            rec.problems.append(Problem(UNSUPPORTED, 'camera header differs'))
            return rec
        n = struct.unpack_from('<H', frame, 8)[0]
        u8('status', 7)
        rec.fields.append(ok('json_byte_length', 'uint16 LE', n, {'wire_offset': 8, 'length': 2}))
        if 10 + n != len(frame) - 1:
            rec.problems.append(Problem(TRUNCATED, f'JSON length {n} does not end at the checksum'))
            return rec
        try:
            obj = json.loads(frame[10:10 + n].decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError) as ex:
            rec.problems.append(Problem(UNSUPPORTED, f'JSON at +10 is not readable: {ex}'))
            return rec
        jl = {'wire_offset': 10, 'length': n}
        boxes = obj.get('bboxes')
        if isinstance(boxes, list):
            if not boxes:
                rec.fields.append(ok('bboxes', 'list', [], {**jl, 'json_pointer': '/bboxes'}))
            for i, box in enumerate(boxes):
                for k in BBOX_KEYS:
                    loc = {**jl, 'json_pointer': f'/bboxes/{i}/{k}'}
                    if not isinstance(box, dict) or k not in box:
                        rec.fields.append(missing(f'bboxes[].{k}', 'int', loc))
                    else:
                        rec.fields.append(_json_field(f'bboxes[].{k}', box[k], loc, 'bboxes', i))
        else:
            rec.fields.append(missing('bboxes', 'list', {**jl, 'json_pointer': '/bboxes'}))
        loc = {**jl, 'json_pointer': '/selected_id'}
        rec.fields.append(_json_field('selected_id', obj['selected_id'], loc) if 'selected_id' in obj
                          else missing('selected_id', 'int', loc))
    else:
        code = struct.unpack_from('<H', frame, 4)[0]
        if code != int(msg.rsplit('_', 1)[-1], 16):
            rec.problems.append(Problem(UNSUPPORTED, f'message code 0x{code:04X} differs from msgID'))
            return rec
        body = frame[6:-1]
        if msg == 'flight_msg_0x0200':
            if len(body) != 52:
                rec.problems.append(Problem(UNSUPPORTED, f'body is {len(body)} B, the profile reads 52 B'))
            else:
                unpack(rec, 'fields', body, IOS_TYPE1)
        elif msg == 'flight_msg_0x020D' and len(body) != 12:
            rec.problems.append(Problem(UNSUPPORTED, f'body is {len(body)} B, the profile reads 12 B'))
        else:
            rec.fields.append(ok('body', 'bytes', body, {'wire_offset': 6, 'length': len(body)}))
    return rec


def _json_field(path, value, loc, parent=None, index=None):
    if value is None:
        return null(path, 'null', loc, parent_ref=parent, array_index=index)
    vtype = {bool: 'bool', int: 'int', float: 'float', str: 'str'}.get(type(value), type(value).__name__)
    return ok(path, vtype, value, loc, parent_ref=parent, array_index=index)


OBJC_PAIR = re.compile(r'^\s*(?P<key>[A-Za-z_]\w*) = (?P<value>.*);\s*$')


def _objc_value(raw):
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        return raw[1:-1].replace('\\"', '"').replace('\\\\', '\\'), True
    return raw, False


def _file_list(e):
    rec = _message(e, 'file_list')
    index, elem = -1, None
    for n, start, text in e.rest:
        t = text.strip()
        if t.startswith('{'):
            index += 1
            elem = set()
            continue
        if t.startswith('}'):
            for k in FILE_LIST_KEYS:
                if elem is not None and k not in elem:
                    rec.captures.append(missing(f'file_list[].{k}', 'str', None))
            elem = None
            continue
        m = OBJC_PAIR.match(text)
        if m and elem is not None and m['key'] in FILE_LIST_KEYS:
            value, quoted = _objc_value(m['value'])
            q = 1 if quoted else 0      # byte range of the string inside the quotes
            s, t_end = span(text, start, m.start('value') + q, m.end('value') - q)
            elem.add(m['key'])
            rec.add('captures', f'file_list[].{m["key"]}', 'str', value,
                    {'line': n, 'file_byte_start': s, 'file_byte_end': t_end, 'quoted': quoted}, 'file_list', index)
    if index < 0:
        rec.problems.append(Problem(TRUNCATED, 'file_list has no dictionary element'))
    return rec


SWIFT_PAIR = re.compile(r'"(?P<key>[^"]+)": (?P<value>[^,\]]*)')


def _file_info(e):
    rec = _message(e, 'GalleryData_file_info')
    body = e.body
    b = body.find('[')
    found = set()
    for m in SWIFT_PAIR.finditer(body, b):
        if m['key'] not in FILE_INFO_KEYS:
            continue
        vtype, value = typed(m['value'].strip())
        s, t = e.span(m.start('value'), m.start('value') + len(m['value'].strip()))
        found.add(m['key'])
        loc = {'quoted_key': m['key'], 'file_byte_start': s, 'file_byte_end': t}
        rec.add('captures', m['key'], vtype, value, loc)
    for k in FILE_INFO_KEYS:
        if k not in found:
            rec.captures.append(missing(k, 'unknown', None))
    return rec


def app_log(src):
    for e in _entries(src.data()):
        body = e.body
        m = ADD_HEADER.match(body)
        if m:
            rec = _clock(RawRecord('log_header_label', e.loc(), structure={'message_kind': m['label']}), e)
            s, t = e.span(m.start('value'), m.end('value'))
            rec.add('captures', m['label'], 'str', m['value'],
                    {'capture_name': m['label'], 'file_byte_start': s, 'file_byte_end': t})
            yield rec
            continue
        m = WIRE.match(body)
        if m:
            if (m['dir'], m['msgID']) in WIRE_SELECTED:
                yield _wire(e, m)
            continue
        m = FLIGHT_STATE.search(body)
        if m:
            rec = _message(e, '飞机飞行状态变化')
            _cap(rec, e, m, ['raw_state_bool'], {'raw_state_bool': 'bool'})
            yield rec
            continue
        m = WARNING.search(body)
        if m:
            rec = _message(e, '告警刷新')
            _cap(rec, e, m, ['change', 'marker', 'text', 'flag', 'trailing_number'])
            yield rec
            continue
        if body.startswith('文件列表json = ') and 'file_list' in body:
            yield _file_list(e)
            continue
        if body.startswith('GalleryData 文件信息json = ['):
            yield _file_info(e)
            continue
        m = GALLERY_NAME.search(body)
        if m:
            rec = _message(e, 'GalleryData_file_name')
            _cap(rec, e, m, ['filename'])
            base = m['filename'].rsplit('/', 1)[-1]
            s, t = e.span(m.end('filename') - len(base), m.end('filename'))
            rec.add('captures', 'file_basename', 'str', base, {'file_byte_start': s, 'file_byte_end': t})
            _cap(rec, e, m, ['type', 'albumMediaType', 'mediaAllType', 'timeinfo', 'createtime'], INT_TYPES)
            yield rec
            continue
        m = CALIBRATION.search(body)
        if m:
            rec = _message(e, '点击飞机校准')
            _cap(rec, e, m, ['calib_state', 'fly_mode_item', 'calib_lat', 'calib_lng'])
            yield rec
            continue
        m = JSON_EXTRA.match(body)
        if m:
            rec = _message(e, 'jsonExtra')
            _cap(rec, e, m, ['timestamp'], {'timestamp': 'int'})
            yield rec


# ---- plist files ----

PREF_ACCOUNT = {'clientType': 'int', 'firstLoginWithCode': 'bool', 'hasSetPwd': 'bool', 'languageType': 'int',
                'loginTime': 'int', 'mail': 'str', 'userExtendInfo.countryCode': 'str',
                'userExtendInfo.countryName': 'str', 'userId': 'int'}
PREF_TOP = {'preAcount': 'str', 'preAccountWay': 'int', 'cityName': 'str', 'countryCode': 'str',
            'detailCountryCode': 'str', 'connectDeviceID': 'list[int]'}
PREF_MANAGE = {'LastGeoLocation.lat': 'float', 'LastGeoLocation.long': 'float', 'lastDroneLat': 'float',
               'lastDroneLon': 'float', 'lastHomeLat': 'float', 'lastHomeLon': 'float', 'lastIsSel120Return': 'bool',
               'lastLossMode': 'int', 'lastTakeOffLat': 'float', 'lastTakeOffLon': 'float'}
PLIST_TYPES = {bool: 'bool', int: 'int', float: 'float', str: 'str', bytes: 'bytes'}


def _load_plist(data):
    try:
        return plistlib.loads(data)
    except Exception as ex:
        raise FileRejected(UNSUPPORTED, f'not a property list: {ex}') from None


def _dig(obj, path):
    for k in path.split('.'):
        if not isinstance(obj, dict) or k not in obj:
            raise KeyError(path)
        obj = obj[k]
    return obj


def _plist_field(path, value, loc):
    if isinstance(value, list):
        if all(type(v) is int for v in value):
            return ok(path, 'list[int]', value, loc)
        return ok(path, 'list', value, loc)
    vtype = PLIST_TYPES.get(type(value))
    if vtype is None:
        raise TypeError(type(value).__name__)
    return ok(path, vtype, value, loc)


def preferences(src):
    root = _load_plist(src.data())
    if not isinstance(root, dict):
        raise FileRejected(UNSUPPORTED, 'preferences plist is not a dictionary')
    account = None
    raw = root.get('accountUserInfo')
    if isinstance(raw, bytes):
        try:
            account = json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError):
            account = None
    groups = [('accountUserInfo', PREF_ACCOUNT, account), (None, PREF_TOP, root),
              ('ATUserDafaultManageKey', PREF_MANAGE, root.get('ATUserDafaultManageKey'))]
    for group, keys, obj in groups:
        for key, rule_type in keys.items():
            path = f'{group}.{key}' if group else key
            loc = ({'plist_key': group, 'json_pointer': '/' + key.replace('.', '/')} if group == 'accountUserInfo'
                   else {'plist_key_path': path})
            rec = RawRecord('preference_property', loc)
            try:
                if obj is None:
                    raise KeyError(path)
                rec.fields.append(_plist_field(path, _dig(obj, key), loc))
            except KeyError:
                rec.fields.append(missing(path, rule_type, loc))
            except TypeError as ex:
                rec.fail('fields', path, str(ex), loc, UNSUPPORTED, f'unsupported plist type {ex}')
            yield rec


IDENTIFER_KEYS = {
    'altitude': 'float', 'createtime': 'str', 'createtimeDate': 'str', 'createtimeFormat': 'str',
    'createtimeTamp': 'str', 'ev_den': 'float', 'ev_num': 'float', 'expmode': 'int', 'exptime_den': 'float',
    'exptime_num': 'float', 'file': 'str', 'filePanosize': 'str', 'filesize': 'str', 'filetime': 'str',
    'fnum_den': 'float', 'fnum_num': 'float', 'format': 'str', 'fps': 'str', 'height': 'str', 'heightPano': 'str',
    'identifer': 'str', 'isChecked': 'bool', 'isEdite': 'str', 'isPlaceholder': 'bool', 'isSelected': 'bool',
    'iso': 'int', 'latitude': 'float', 'latitudeRef': 'str', 'latitude_min': 'float', 'latitude_sec': 'float',
    'len': 'str', 'longitude': 'float', 'longitudeRef': 'str', 'longitude_min': 'float', 'longitude_sec': 'float',
    'lrv_filesize': 'str', 'lrv_len': 'str', 'makermodel': 'str', 'mediaAllType': 'int', 'mediaTypeInt': 'int',
    'mediatype': 'str', 'result': 'str', 'star': 'str', 'startAddress': 'int', 'timeinfo': 'str', 'venctype': 'str',
    'wb_cct': 'int', 'wbmode': 'int', 'width': 'str', 'widthPano': 'str'}


def identifer_model(src):
    root = _load_plist(src.data())
    if not isinstance(root, list):
        raise FileRejected(UNSUPPORTED, 'identiferModel.data is not a top-level array')
    for i, item in enumerate(root):
        rec = RawRecord('media_record', {'array_index': i})
        for k, rule_type in IDENTIFER_KEYS.items():
            loc = {'array_index': i, 'key': k}
            if not isinstance(item, dict) or k not in item:
                rec.fields.append(missing(k, rule_type, loc))
                continue
            try:
                rec.fields.append(_plist_field(k, item[k], loc))
            except TypeError as ex:
                rec.fail('fields', k, str(ex), loc, UNSUPPORTED, f'unsupported plist type {ex}')
        yield rec


def container_metadata(src):
    root = _load_plist(src.data())
    loc = {'plist_key_path': 'MCMMetadataIdentifier'}
    rec = RawRecord('container_metadata', loc)
    value = root.get('MCMMetadataIdentifier') if isinstance(root, dict) else None
    rec.fields.append(ok('MCMMetadataIdentifier', 'str', value, loc) if isinstance(value, str)
                      else missing('MCMMetadataIdentifier', 'str', loc))
    yield rec


# ---- Cache.db with its WAL ----

CACHE_TABLES = {
    'cfurl_cache_response': {'entry_ID': 'int', 'version': 'int', 'hash_value': 'int', 'storage_policy': 'int',
                             'request_key': 'str', 'time_stamp': 'SQLite 원시값', 'partition': 'str'},
    'cfurl_cache_blob_data': {'entry_ID': 'int', 'response_object': 'bytes', 'request_object': 'bytes',
                              'proto_props': 'bytes', 'user_info': 'bytes'},
    'cfurl_cache_receiver_data': {'entry_ID': 'int', 'isDataOnFS': 'int', 'receiver_data': 'bytes'},
}
cache_db = db_rows(CACHE_TABLES)
