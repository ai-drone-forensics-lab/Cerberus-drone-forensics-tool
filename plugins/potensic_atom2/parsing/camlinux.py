# CAMLinux camera log, Notion "Atom2 > 1. 원본 파싱 규칙": "외부 평문 메시지 읽기: CAMLinux" of the Android
# (files/FlightLog/{날짜}/*-CAMLinux.bin) and the iOS (Documents/FCFPVLogsFiles/{날짜}-Atom-Drone/*-CAMLinux.bin)
# sections.
#
# The file is the Linux log of the aircraft camera that the app stores next to its flight logs, with every byte
# XOR 0x55. The reader reverses the XOR byte by byte, so a byte offset in the text is the same offset in the .bin
# file. A file that is already plain text (a copy decoded outside) is read as it is. A line starts with NUL, or
# with ESC [ m and NUL, and then with the camera clock [hh:mm:ss:mmm]: ; a line without that prefix continues the
# line before it.
#
# One record per match of a message structure of the Notion table. Two kinds of records more carry what the
# normalization of the time needs: clock_set, a line in which the camera clock is set to the time the app sends
# (set system time: YYYY-MM-DD hh:mm:ss), and clock_run, the first line of the file and every line whose clock
# lies more than CLOCK_BACK_MS before the line above it (the camera started again or its clock was set back).
import re

from .common import FileRejected, lines, span, text_line
from .record import UNSUPPORTED, RawRecord, missing

KEY = 0x55
_XOR = bytes(b ^ KEY for b in range(256))
XOR_DECODER = {'method': 'xor', 'key': '0x55', 'positions': 'byte offsets of the source file'}
CLOCK_BACK_MS = 2000            # a step back of the clock up to this is the order of the camera threads

PREFIX = re.compile(r'^(?:\x1b\[m)?\x00?\[(?P<clock>(?P<h>[0-9]{2}):(?P<m>[0-9]{2}):(?P<s>[0-9]{2}):(?P<ms>[0-9]{3}))\]:')
FILE_CLOCK = re.compile(r'(?P<clock>[0-9]{14})-')
SET_TIME = re.compile(r'set system time: (?P<set_time>[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2})')
_F = r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?'


def _g(name, kind):
    return rf'(?P<{name}>{_F})' if kind == 'float' else rf'(?P<{name}>-?\d+)'


# message structure -> (pattern, {group: value type}); the patterns are the ones of the Notion table.
MESSAGES = {
    'uav_mode': (r'transition to uav mode\((?P<mode>[A-Za-z0-9_]+)\)', {'mode': 'str'}),
    'app_request': (r'\[Quick Shot\] Receive (?P<sender>APP) mode:(?P<mode>\d+), parameters:(?P<p0>-?\d+), '
                    r'(?P<p1>-?\d+)', {'sender': 'str', 'mode': 'int', 'p0': 'int', 'p1': 'int'}),
    'mode_change': (r'\[Quick Shot\] Change mode (?P<before>\d+) to: (?P<after>\d+)', {'before': 'int', 'after': 'int'}),
    'sync_state': (r'\[Quick Shot\] Flight control status synchronized: (?P<mode>\d+)', {'mode': 'int'}),
    'shot_state': (rf'\[Quick Shot\] gbl\({_g("g0", "float")},{_g("g1", "float")},{_g("g2", "float")}\),'
                   rf'pos\({_g("x", "float")},{_g("y", "float")},{_g("z", "float")}\),'
                   rf'box\(x:{_g("bx", "int")},y:{_g("by", "int")},w:{_g("bw", "int")},h:{_g("bh", "int")}\),'
                   rf'trk:{_g("trk", "int")}',
                   dict.fromkeys(('g0', 'g1', 'g2', 'x', 'y', 'z'), 'float') | dict.fromkeys(('bx', 'by', 'bw', 'bh',
                                                                                          'trk'), 'int')),
    'ned': (rf'\[Quick Shot\] R={_g("r", "float")}, NED\({_g("n", "float")},{_g("e", "float")},{_g("d", "float")}\)',
            dict.fromkeys(('r', 'n', 'e', 'd'), 'float')),
    'stop_signal': (r'(?P<stop_signal_message>\[Quick Shot\] Receive APP stop signal!)', {'stop_signal_message': 'str'}),
    'ekf_ready': (r'(?P<ekf_ready_message>\[Quick Shot\] EKF is ready!)', {'ekf_ready_message': 'str'}),
}
_COMPILED = {k: (re.compile(p), types) for k, (p, types) in MESSAGES.items()}


def plain_text(data):
    """(text bytes, decoder) of a camera log: the bytes XOR 0x55, or the bytes as they are when the file is
    already plain text. FileRejected when neither starts with the clock prefix."""
    if data[:1] == b'[' and PREFIX.match(text_line(data[:32])):
        return data, None
    decoded = data.translate(_XOR)
    if not PREFIX.match(text_line(decoded[:32])):
        raise FileRejected(UNSUPPORTED, 'the file does not start with a [hh:mm:ss:mmm] line of the camera log, '
                                        'neither as it is nor XOR 0x55')
    return decoded, XOR_DECODER


def _ms(m):
    return ((int(m['h']) * 60 + int(m['m'])) * 60 + int(m['s'])) * 1000 + int(m['ms'])


def _value(kind, text):
    return int(text) if kind == 'int' else float(text) if kind == 'float' else text


def camera_log(src):
    text_bytes, decoder = plain_text(src.data())
    named = FILE_CLOCK.match(src.name)
    previous = None             # (clock text, ms of the day, locator of the clock) of the line above
    for n, start, raw in lines(text_bytes):
        text = text_line(raw)
        m = PREFIX.match(text)
        if m is None:
            continue
        clock_at = span(text, start, m.start('clock'), m.end('clock'))
        line_end = start + len(raw)

        def record(kind, locator):
            rec = RawRecord('camera_log_message', locator, structure={'message_kind': kind})
            rec.decoder = decoder
            rec.add('captures', 'time_prefix', 'str', m['clock'],
                    {'line': n, 'file_byte_start': clock_at[0], 'file_byte_end': clock_at[1]})
            return rec

        ms = _ms(m)
        if previous is None or ms < previous[1] - CLOCK_BACK_MS:
            rec = record('clock_run', {'line': n, 'file_byte_start': start, 'file_byte_end': line_end})
            if previous is None:
                if named is None:
                    rec.captures.append(missing('file_name_clock', 'str', {'entry_attribute': 'name'}))
                else:
                    rec.add('captures', 'file_name_clock', 'str', named['clock'],
                            {'entry_attribute': 'name', 'char_start': named.start('clock'),
                             'char_end': named.end('clock')})
            else:
                rec.add('captures', 'previous_time_prefix', 'str', previous[0], previous[2])
            yield rec
        previous = (m['clock'], ms, {'line': n, 'file_byte_start': clock_at[0], 'file_byte_end': clock_at[1]})

        body_at = m.end()
        found = [(s.start(), 'clock_set', s, {'set_time': 'str'}) for s in SET_TIME.finditer(text, body_at)]
        for kind, (rx, types) in _COMPILED.items():
            found += [(f.start(), kind, f, types) for f in rx.finditer(text, body_at)]
        for index, (_, kind, f, types) in enumerate(sorted(found, key=lambda x: (x[0], x[1]))):
            s, e = span(text, start, f.start(), f.end())
            rec = record(kind, {'line': n, 'file_byte_start': s, 'file_byte_end': e, 'match_index': index})
            for name, vtype in types.items():
                gs, ge = span(text, start, f.start(name), f.end(name))
                rec.add('captures', name, vtype, _value(vtype, f[name]),
                        {'line': n, 'file_byte_start': gs, 'file_byte_end': ge})
            yield rec
