# Android parsing profiles from Notion "Atom2 > 1. 원본 파싱 규칙", section 3.
import bisect
import re
import struct
from contextlib import closing

from .common import (MAX_RECORD_CHARS, FileRejected, TooDeep, Truncated, blen, leaves, lines, parse_object, span,
                     sqlite_snapshot, table_rows, text_line, typed)
from .record import TRUNCATED, UNSUPPORTED, Problem, RawRecord, missing, ok

# ---- APP_LOG text messages ----

ENTRY = re.compile(r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3} ([VDIWEFA])/(?P<tag>[^:]+): ?(?P<body>.*)$')
HEADER_LABEL = re.compile(r'(?P<label>手机型号|系统版本|App版本号):(?P<value>[^，,]*)')
# the app names a log file after the calendar time at which it opens it: APP_LOG_yyyyMMddHHmmss.log
FILE_CLOCK = re.compile(r'APP_LOG_(?P<clock>[0-9]{14})\.log')

_B = ('isFlight', 'isFollowing', 'isHotCircle', 'isLanding', 'isPointFly', 'isPointFlyFinished', 'isReceiveGps',
      'isReturning', 'isUnLock')
# Selected object paths and their types per class (basic 10 groups / extended 7 classes). ExecuteAIParam and
# CamExecuteType are read only in their CameraKey and AIFollowParamFragment contexts.
CLASSES = {
    'FlightRevGps': {'accuracy': 'int', 'altitude': 'int', 'angleOfPitch': 'float', 'angleOfRoll': 'float',
                     'directToNorth': 'int', 'flightVoltage': 'int', 'gpsUtcTime': 'int',
                     'horizontalDistance': 'float', 'horizontalSpeed': 'float', 'isHighAltitude': 'bool',
                     'lat': 'float', 'lng': 'float', 'nedHeight': 'float', 'nedLat': 'float', 'nedLon': 'float',
                     'remainedBattery': 'int', 'remoterVoltage': 'int', 'reserve1': 'int', 'satellitesNum': 'int',
                     'timeFromAutoGoHome': 'int', 'verticalDistance': 'float', 'verticalSpeed': 'float',
                     'windCount': 'int', 'windDirection': 'float', 'windSpeed': 'float'},
    'FlightRevRecord': {**{k: 'bool' for k in _B}, 'maxElectric': 'int', 'maxFlightDistance': 'int',
                        'maxFlightHeight': 'int', 'maxHorizontalSpeed': 'int', 'maxVerticalSpeed': 'int',
                        'pitch': 'int', 'remainTime': 'int', 'roll': 'int', 'singleFlightDuration': 'int',
                        'singleFlightEndTime': 'int', 'singleFlightStartTime': 'int', 'singleMileageFlown': 'int',
                        'sorties': 'int', 'totalFlightDuration': 'int', 'totalMileageFlown': 'int',
                        'windSpeed': 'float', 'yaw': 'int'},
    'FlightRevRcValue': {k: 'int' for k in ('leftRockerLeftRight', 'leftRockerUpDown', 'leftWheel',
                                            'rightRockerLeftRight', 'rightRockerUpDown', 'rightWheel')},
    'FlightRevHomePoint': {'flightHomePointType': 'str', 'homeLat': 'float', 'homeLng': 'float',
                           'isInitThisFly': 'bool', 'isSyncHomePoint': 'bool', 'takeoffLat': 'float',
                           'takeoffLng': 'float'},
    'FlightRevSetting': {'isBeginnerModeOpen': 'bool', 'isSuccess': 'bool', 'limitDistance': 'int',
                         'limitHeight': 'int', 'lostAction': 'str', 'returnHeight': 'int',
                         'rocker.leftRockerHorizontal': 'str', 'rocker.leftRockerVertical': 'str',
                         'rocker.rightRockerHorizontal': 'str', 'rocker.rightRockerVertical': 'str',
                         'rockerMode': 'str', 'speedMode': 'str'},
    'CamRevVisionTarget': {'isSuccess': 'bool', 'trackTarget.bboxes': 'list', 'trackTarget.selected_id': 'int',
                           **{f'trackTarget.bboxes[].{k}': 'int' for k in ('class_id', 'height', 'target_status',
                                                                          'width', 'x', 'y')},
                           **{f'trackTarget.bboxes[].{k}': 'null' for k in ('clickDeleteRect', 'clickMiddleRect',
                                                                           'clickSelectRect', 'deleteRect',
                                                                           'drawRect', 'middleRect',
                                                                           'targetTypeRect')}},
    'CamRevExecuteAIParam': {'isSuccess': 'bool', 'shortVideoParam.executeType.code': 'int',
                             'shortVideoParam.executeType.param': 'int', 'shortVideoParam.param1': 'int',
                             'shortVideoParam.param2': 'int'},
    'FlightRevFlyCtrl': {'ctrl': 'str'},
    'CamRevRecord': {'isStart': 'bool'},
    'CamRevFileInfo': {f'videoInfo.{k}': t for k, t in (('createtime', 'str'), ('filesize', 'int'),
                                                         ('filetime', 'int'), ('format', 'str'), ('fps', 'float'),
                                                         ('height', 'int'), ('lrv_filesize', 'int'),
                                                         ('makermodel', 'null'), ('venctype', 'str'),
                                                         ('width', 'int'))},
    'CamRevSearchFile': {'fileItems': 'int', 'requestID': 'int', 'total': 'int'},
    'CamRevCommonResult': {'isSuccess': 'bool', 'result': 'str'},
    'CamRevFunctionEnable': {'isRidEnable': 'int'},
    'CamRevSetTarget': {'isSelect': 'bool', 'isSuccess': 'bool'},
    'CamRevVisionError': {'Error': 'str', 'isSuccess': 'bool'},
    # the app sends the calendar time of the phone and its zone to the remote and to the camera
    'RemoterSyncBean': {k: 'int' for k in ('timeZone', 'year', 'month', 'day', 'week', 'hour', 'minute',
                                           'second')},
    'CameraDateTime': {k: 'int' for k in ('year', 'month', 'day', 'hour', 'min', 'second', 'timeZone1',
                                          'timeZone')},
}
CLASS_RE = re.compile(r'(?<![\w$])(' + '|'.join(CLASSES) + r')\(')
EXECUTE_AI = {'ExecuteAIParam.executeType.code': 'int', 'ExecuteAIParam.executeType.param': 'int',
              'ExecuteAIParam.param1': 'int', 'ExecuteAIParam.param2': 'int'}
CAM_EXECUTE = {'CamExecuteType.code': 'int', 'CamExecuteType.param': 'int'}
STATE_TEXT = (('position_text', 'GPS位置有效'), ('mode_text', 'gps模式'), ('flight_text', '飞行中'),
              ('unlock_text', '解锁'), ('ai_text', 'AI 执行中'))
WARNING = re.compile(r'(?P<action>添加告警|移除告警)\s+(?P<code>[A-Z][A-Z0-9_]*)')
CLOCK_CHARS = len('YYYY-MM-DD hh:mm:ss.mmm')    # the calendar time an entry starts with
AI_STATE = re.compile(r'当前AI状态:\((?P<ai_state_0>[^,)]*),\s*(?P<ai_state_1>[^)]*)\)')
# Commands the app sends to the aircraft: '<Key>:<function>,<value> 发送链路:<link>'. Only the flight control and
# the video recording commands are read; the message kind names the key, and the function for the camera.
KEY_COMMANDS = {('FlightKey', '飞行控制'): 'FlightKey', ('CameraKey', '录像'): 'CameraKey_录像'}
KEY_COMMAND = re.compile(r'(?P<key>FlightKey|CameraKey):(?P<function>[^,]+),(?P<key_value>[^ ]*)')
# the camera answers a recording command with its state and a result word: 'CamRevRecord(isStart=true) SUCCESS'
RECORD_RESULT = re.compile(r'CamRevRecord\([^)]*\)[ ]+(?P<record_result>[A-Z_]+)')
# a heartbeat of the camera names its state on a line of its own while it records: '相机状态:RECORDING'. Heartbeats
# without that line are not read. Its first line names the current mode of the camera: 'cur模式:录像'.
CAMERA_STATE = re.compile(r'相机状态:(?P<camera_state>[A-Z_]+)')
CAMERA_MODE = re.compile(r'CamRevHeartbeatNotify:cur模式:(?P<mode>[^ ,]+)')


class Entry:
    """One timestamped entry and its continuation lines, with char -> file byte mapping."""

    def __init__(self, first, tag, body_col, rest):
        n, start, text = first
        self.line_start, self.tag, self.clock = n, tag, text[:CLOCK_CHARS]
        self.line_end = (rest[-1] if rest else first)[0]
        body = text[body_col:]
        self.body = body
        self._segs, self._chars = [], []
        parts, ch = [], 0
        for seg_text, seg_byte in [(body, start + blen(text[:body_col]))] + [(t, b) for _, b, t in rest]:
            if parts:
                parts.append('\n')
                ch += 1
            self._chars.append(ch)
            self._segs.append((seg_byte, seg_text))
            parts.append(seg_text)
            ch += len(seg_text)
        self.text = ''.join(parts)
        self.byte_start = start
        last_b, last_t = self._segs[-1]
        self.byte_end = last_b + blen(last_t)
        self.rest = rest

    def byte(self, ci):
        k = bisect.bisect_right(self._chars, ci) - 1
        base_b, seg = self._segs[k]
        return base_b + blen(seg[:ci - self._chars[k]])

    def loc(self, **extra):
        return {'line_start': self.line_start, 'line_end': self.line_end, 'file_byte_start': self.byte_start,
                'file_byte_end': self.byte_end, **extra}


def _entries(data):
    """Yields ('header', (n, byte, text)) for lines before the first entry and ('entry', Entry)."""
    pending, size = None, 0
    for n, start, raw in lines(data):
        text = text_line(raw)
        m = ENTRY.match(text)
        if m:
            if pending:
                yield 'entry', Entry(*pending)
            pending, size = ((n, start, text), m['tag'], m.start('body'), []), len(text)
        elif pending:
            if text:
                pending[3].append((n, start, text))
                size += len(text)
                if size > MAX_RECORD_CHARS:
                    raise FileRejected(UNSUPPORTED, f'entry at line {pending[0][0]} is longer than '
                                                    f'{MAX_RECORD_CHARS} characters', line=pending[0][0])
        else:
            yield 'header', (n, start, text)
    if pending:
        yield 'entry', Entry(*pending)


def _object_fields(rec, e, items, prefix, selected, cls=None):
    seen = set()
    for path, token, s, t_end, parent, idx in leaves(items, prefix):
        if path not in selected:
            continue
        seen.add(path)
        if token is None:
            rec.add('captures', path, 'list', [], {'key_path': path}, parent, idx)
            continue
        if cls == 'FlightRevGps' and path.endswith('.isHighAltitude') and token.endswith('}'):
            token, t_end = token[:-1], t_end - 1      # the one extra '}' this output prints after the value
        vtype, value = typed(token)
        rec.add('captures', path, vtype, value, {'file_byte_start': e.byte(s), 'file_byte_end': e.byte(t_end)},
                parent, idx)
    for path, vtype in selected.items():
        if path not in seen and '[]' not in path and not path.endswith('.bboxes'):
            rec.captures.append(missing(path, vtype, {'key_path': path}))


def _parse_at(rec, e, pos, prefix, selected, cls=None):
    """Parses the object starting at e.text[pos] ('Name(') into captures. False when the object is cut off."""
    try:
        items, end = parse_object(e.text, pos)
    except Truncated:
        rec.problems.append(Problem(TRUNCATED, f'{prefix}( is not closed in this entry',
                                    locator={'file_byte_start': e.byte(pos)}))
        return False
    except TooDeep as ex:
        raise FileRejected(UNSUPPORTED, f'{prefix} at line {e.line_start}: {ex}', line=e.line_start) from None
    rec.locator.update(object_byte_start=e.byte(pos - len(cls or prefix)), object_byte_end=e.byte(end))
    _object_fields(rec, e, items, prefix, selected, cls)
    return True


def _message(e, kind, index):
    rec = RawRecord('app_log_message', e.loc(match_index=index), structure={'message_kind': kind})
    rec.add('captures', 'log_clock', 'str', e.clock,
            {'file_byte_start': e.byte_start, 'file_byte_end': e.byte_start + CLOCK_CHARS})
    return rec


def _text(rec, e, path, start, end):
    rec.add('captures', path, 'str', e.text[start:end], {'file_byte_start': e.byte(start), 'file_byte_end': e.byte(end)})


def _entry_records(e):
    found = []
    for m in CLASS_RE.finditer(e.text):
        found.append((m.start(), 'class', m))
    body = e.body
    if e.tag == 'Atom' and body.rstrip().endswith('FlightRevState:'):
        found.append((0, 'state', None))
    if e.tag == 'WarningFragment':
        m = WARNING.fullmatch(body)
        if m:
            found.append((0, 'warning', m))
    if e.tag == 'CameraAiControl':
        m = AI_STATE.search(body)
        if m:
            found.append((m.start(), 'ai_state', m))
    if e.tag == 'VisualEffectView' and '退出目标点击事件' in body:
        found.append((body.index('退出目标点击事件'), 'visual', None))
    if body.startswith('CameraKey:') and 'ExecuteAIParam(' in body:
        found.append((0, 'camera_key', None))
    m = KEY_COMMAND.match(body)
    if m and (m['key'], m['function']) in KEY_COMMANDS:
        found.append((0, 'key_command', m))
    if 'CamRevHeartbeatNotify' in body:
        # every heartbeat names the mode; a line naming the camera state comes only while the camera records
        hit = next(((n, b, t, s) for n, b, t in e.rest if (s := CAMERA_STATE.search(t))), None)
        found.append((0, 'camera_state', hit))
    if e.tag == 'AIFollowParamFragment' and body.startswith('ExecuteType:') and 'CamExecuteType(' in body:
        found.append((0, 'ui_execute', None))
    for index, (pos, what, m) in enumerate(sorted(found, key=lambda x: x[0])):
        if what == 'class':
            cls = m.group(1)
            rec = _message(e, cls, index)
            _parse_at(rec, e, m.end() - 1, cls, {f'{cls}.{p}': t for p, t in CLASSES[cls].items()}, cls)
            if cls == 'CamRevRecord':
                r = RECORD_RESULT.match(e.text, m.start())
                if r is None:
                    rec.captures.append(missing('record_result', 'str', None))
                else:
                    _text(rec, e, 'record_result', r.start('record_result'), r.end('record_result'))
        elif what == 'camera_state':
            rec = _message(e, 'CamRevHeartbeatNotify', index)
            if m is not None:
                n, b, t, s = m
                start, end = span(t, b, s.start('camera_state'), s.end('camera_state'))
                rec.add('captures', 'camera_state', 'str', s['camera_state'],
                        {'line': n, 'file_byte_start': start, 'file_byte_end': end})
            mode = CAMERA_MODE.search(body)
            if mode is None:
                rec.captures.append(missing('cur模式', 'str', None))
            else:
                _text(rec, e, 'cur模式', mode.start('mode'), mode.end('mode'))
        elif what == 'key_command':
            rec = _message(e, KEY_COMMANDS[(m['key'], m['function'])], index)
            _text(rec, e, m['key'], m.start('function'), m.end('function'))
            _text(rec, e, 'key_value', m.start('key_value'), m.end('key_value'))
            p = body.find('发送链路:')
            if p < 0:
                rec.captures.append(missing('发送链路', 'str', None))
            else:
                _text(rec, e, '发送链路', p + len('发送链路:'), len(body))
        elif what == 'state':
            rec = _message(e, 'FlightRevState', index)
            shown = [(n, b, t) for n, b, t in e.rest if t.strip()]
            rec.add('captures', 'display_lines', 'list[str]', [t for _, _, t in shown],
                    {'line_start': shown[0][0] if shown else None, 'line_end': shown[-1][0] if shown else None})
            for path, text in STATE_TEXT:
                hit = next(((n, b, t) for n, b, t in shown if t.strip() == text), None)
                if hit is None:
                    rec.captures.append(missing(path, 'str', None))
                else:
                    n, b, t = hit
                    s, t_end = span(t, b, t.index(text), t.index(text) + len(text))
                    rec.add('captures', path, 'str', text, {'line': n, 'file_byte_start': s, 'file_byte_end': t_end})
        elif what in ('warning', 'ai_state'):
            rec = _message(e, 'WarningFragment' if what == 'warning' else 'CameraAiControl', index)
            for name in m.re.groupindex:
                rec.add('captures', name, 'str', m[name], {'capture_name': name, 'file_byte_start': e.byte(m.start(name)),
                                                           'file_byte_end': e.byte(m.end(name))})
        elif what == 'visual':
            rec = _message(e, 'VisualEffectView', index)
            cut = body.find(' deleteBox:')
            _text(rec, e, 'event_text', 0, len(body) if cut < 0 else cut)
            if cut < 0:
                rec.captures.append(missing('deleteBox', 'str', None))
            else:
                _text(rec, e, 'deleteBox', cut + len(' deleteBox:'), len(body))
        elif what == 'camera_key':
            rec = _message(e, 'CameraKey', index)
            s = len('CameraKey:')
            comma = body.find(',', s)
            _text(rec, e, 'CameraKey', s, comma if comma >= 0 else len(body))
            p = body.find('发送链路:')
            if p < 0:
                rec.captures.append(missing('发送链路', 'str', None))
            else:
                _text(rec, e, '发送链路', p + len('发送链路:'), len(body))
            k = body.index('ExecuteAIParam(')
            _parse_at(rec, e, k + len('ExecuteAIParam'), 'ExecuteAIParam', EXECUTE_AI)
        else:
            rec = _message(e, 'CamExecuteType_UI', index)
            k = body.index('CamExecuteType(')
            _parse_at(rec, e, k + len('CamExecuteType'), 'CamExecuteType', CAM_EXECUTE)
        yield rec


def _header_records(headers, name, first):
    """Records of the labels in the lines above the first entry.

    Those lines carry no time. Each record gets the two values that tell when they were written: the calendar
    time in the name of the log file (a part of the file name, so it has no byte range) and the calendar time
    the first entry of the file starts with.
    """
    named = FILE_CLOCK.fullmatch(name)
    for n, start, text in headers:
        for m in HEADER_LABEL.finditer(text):
            s, t_end = span(text, start, m.start('value'), m.end('value'))
            ls, _ = span(text, start, m.start('label'), m.end('label'))
            rec = RawRecord('log_header_label', {'line': n, 'file_byte_start': ls, 'file_byte_end': t_end},
                            structure={'message_kind': m['label']})
            rec.add('captures', m['label'], 'str', m['value'], {'line': n, 'file_byte_start': s, 'file_byte_end': t_end})
            if named is None:
                rec.captures.append(missing('file_name_clock', 'str', {'entry_attribute': 'name'}))
            else:
                rec.add('captures', 'file_name_clock', 'str', named['clock'],
                        {'entry_attribute': 'name', 'char_start': named.start('clock'), 'char_end': named.end('clock')})
            if first is None:
                rec.captures.append(missing('first_entry_clock', 'str', None))
            else:
                rec.add('captures', 'first_entry_clock', 'str', first.clock,
                        {'line': first.line_start, 'file_byte_start': first.byte_start,
                         'file_byte_end': first.byte_start + CLOCK_CHARS})
            yield rec


def app_log(src):
    headers, first = [], None
    for what, item in _entries(src.data()):
        if what == 'header':        # only the lines above the first entry come as header lines
            headers.append(item)
            continue
        if first is None:
            first = item
            yield from _header_records(headers, src.name, first)
        yield from _entry_records(item)
    if first is None:
        yield from _header_records(headers, src.name, None)


# ---- SQLite rows (map.db here, Cache.db in ios.py) ----

MAP_TABLES = {
    'flightitemheader': {'id': 'INTEGER', 'date': 'INTEGER', 'maxdistance': 'INTEGER', 'uploadtag': 'INTEGER',
                         'takeoffimg': 'TEXT', 'batterysn': 'TEXT', 'flightsn': 'TEXT', 'lostimg': 'TEXT',
                         'flightlogfile': 'TEXT', 'maxwind': 'REAL', 'userid': 'INTEGER', 'miles': 'INTEGER',
                         'duration': 'INTEGER', 'maxheight': 'INTEGER', 'flightno': 'INTEGER', 'firdir': 'TEXT',
                         'rcsn': 'TEXT', 'dronetype': 'INTEGER'},
    'localfileitem': {'id': 'INTEGER', 'altitude': 'REAL', 'wb_cct': 'INTEGER', 'isedit': 'INTEGER',
                      'iso': 'INTEGER', 'wbmode': 'INTEGER', 'latitude': 'REAL', 'makermodel': 'TEXT',
                      'isvideo': 'INTEGER', 'filesize': 'INTEGER', 'isstar': 'INTEGER', 'longitude_min': 'REAL',
                      'longitude_sec': 'REAL', 'lrv_filesize': 'TEXT', 'capturetime': 'TEXT', 'fnum_den': 'INTEGER',
                      'fnum_num': 'INTEGER', 'height': 'INTEGER', 'longitude': 'REAL', 'maincode': 'INTEGER',
                      'venctype': 'TEXT', 'isselect': 'INTEGER', 'oldname': 'TEXT', 'createtime': 'TEXT',
                      'localabspath': 'TEXT', 'fps': 'REAL', 'latitude_sec': 'REAL', 'latitude_min': 'REAL',
                      'latituderef': 'TEXT', 'exptime_den': 'INTEGER', 'expmode': 'INTEGER', 'width': 'INTEGER',
                      'isdatehead': 'INTEGER', 'exptime_num': 'INTEGER', 'ev_den': 'INTEGER', 'longituderef': 'TEXT',
                      'ev_num': 'INTEGER', 'mediatype': 'INTEGER', 'filetime': 'INTEGER', 'ratio': 'TEXT'},
}
STORAGE_CLASS = {int: 'INTEGER', float: 'REAL', str: 'TEXT', bytes: 'BLOB'}


def db_rows(tables, extra=None):
    """tables: {table: {column: type in the rule}}. value_type is the declared column type, or the SQLite storage
    class of the value when the column has none."""
    def parse(src):
        wal = src.member_data('WAL')
        with src.snapshot_space() as folder, sqlite_snapshot(src.data(), wal, folder) as con:
            for table, columns in tables.items():
                declared, present, rows = table_rows(con, table, tuple(columns))
                if not declared:
                    raise FileRejected(UNSUPPORTED, f'table {table} not found')
                # A cursor stopped mid-table (a cancel, an error of the consumer) keeps the copy open after the
                # connection is closed, and the folder of the copy could not be removed (issue #127).
                with closing(rows):
                    for row in rows:
                        rec = RawRecord(f'{table}_row', {'table': table, 'rowid': row[0]})
                        values = dict(zip(present, row[1:]))
                        for c, rule_type in columns.items():
                            path = f'{table}.{c}'
                            if c not in declared:
                                rec.fields.append(missing(path, rule_type, {'column': c}))
                                continue
                            v, decl = values[c], declared[c]
                            loc = {'column': c} if decl else {'column': c, 'declared_type': ''}
                            vtype = decl or ('null' if v is None else STORAGE_CLASS[type(v)])
                            rec.add('fields', path, vtype, v, loc)
                        if extra:
                            extra(rec, table, values)
                        yield rec
    return parse


def _flightlogfile(rec, table, values):
    v = values.get('flightlogfile')
    if table == 'flightitemheader' and isinstance(v, str):
        rec.auxiliary.append(ok('flightitemheader.flightlogfile[]', 'list[str]', [x for x in v.split(',') if x],
                                {'column': 'flightlogfile', 'separator': ','}))


map_db = db_rows(MAP_TABLES, _flightlogfile)


# ---- MMKV, dumpsys, APK manifest ----

def _varint(data, pos):
    value = shift = 0
    while True:
        if pos >= len(data):
            raise IndexError('varint runs past the end')
        b = data[pos]
        pos += 1
        value |= (b & 0x7F) << shift
        if not b & 0x80:
            return value, pos
        shift += 7


MMKV_KEYS = ('key_login_account',)


def mmkv(src):
    data = src.data()
    if len(data) < 4:
        raise FileRejected(TRUNCATED, 'MMKV file shorter than its length field')
    end = 4 + struct.unpack_from('<I', data, 0)[0]
    if end > len(data):
        raise FileRejected(TRUNCATED, f'declared length runs past the file ({end} > {len(data)})')
    try:
        _, pos = _varint(data, 4)
        while pos < end:
            rec_start = pos
            klen, pos = _varint(data, pos)
            key = data[pos:pos + klen]
            pos += klen
            vlen, pos = _varint(data, pos)
            vstart, pos = pos, pos + vlen
            if pos > end:
                raise IndexError(f'record at {rec_start} runs past the valid end')
            try:
                key = key.decode('utf-8')
            except UnicodeDecodeError:
                continue
            if key not in MMKV_KEYS:
                continue
            rec = RawRecord('mmkv_entry', {'record_byte_start': rec_start, 'value_byte_start': vstart,
                                           'value_byte_end': pos})
            value = data[vstart:pos]
            try:
                slen, sstart = _varint(value, 0)
                if sstart + slen != len(value):
                    raise IndexError('inner string length does not fill the value')
                text = value[sstart:].decode('utf-8')
                rec.fields.append(ok(key, 'str', text, {'file_byte_start': vstart + sstart, 'file_byte_end': pos,
                                                        'string_length_offset': vstart}))
            except (IndexError, UnicodeDecodeError) as ex:
                rec.fail('fields', key, 'str', {'value_byte_start': vstart}, UNSUPPORTED, str(ex))
            yield rec
    except IndexError as ex:
        raise FileRejected(TRUNCATED, str(ex)) from None


PACKAGE_BLOCK = re.compile(r'^\s*Package \[(?P<Package>com\.ipotensic\.atom)\] \(')


def dumpsys_package(src):
    for n, start, raw in lines(src.data()):
        text = text_line(raw)
        m = PACKAGE_BLOCK.match(text)
        if m:
            s, e = span(text, start, m.start('Package'), m.end('Package'))
            rec = RawRecord('package_block', {'line': n, 'file_byte_start': start, 'file_byte_end': start + len(raw)})
            rec.add('captures', 'Package', 'str', m['Package'], {'line': n, 'file_byte_start': s, 'file_byte_end': e})
            yield rec

