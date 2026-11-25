# Binary flight logs with type / uint16 LE length / payload frames: Android FlightReplay/*.txt (lv=2) and
# iOS FlightLogFiles/{aircraft}/*.txt (lv=0). Notion "Atom2 > 1. 원본 파싱 규칙" 3절 and 4절.
import json
import struct
from dataclasses import dataclass

from .common import STRUCT, FileRejected, frames
from .record import TRUNCATED, UNSUPPORTED, Problem, RawRecord, missing, ok

HEADER_KEYS = {'fn': 'int', 't': 'int', 'dt': 'int', 'dsn': 'str', 'rsn': 'str', 'an': 'str', 'at': 'int',
               'av': 'str', 'adt': 'str', 'adv': 'str', 'fv': 'str', 'rct': 'int', 'rv': 'str', 'bv': 'str',
               'lv': 'int', 'batsn': 'str'}
KINDS = {0: 'flight_log_header', 1: 'state_sample', 3: 'rc_channel_sample'}


@dataclass(frozen=True)
class Layout:
    lv: int
    lengths: dict      # frame type -> payload length of this profile
    type1: tuple       # (field_path, payload offset, value type)
    type3: tuple


ANDROID = Layout(
    lv=2, lengths={1: 52, 2: 28, 3: 34, 4: 68, 5: 24},
    type1=(('FlightRevGps.flightVoltage', 0, 'uint16 LE'), ('FlightRevGps.remoterVoltage', 2, 'uint16 LE'),
           ('FlightRevGps.lng', 4, 'int32 LE'), ('FlightRevGps.lat', 8, 'int32 LE'),
           ('FlightRevGps.satellitesNum', 12, 'uint8'), ('FlightRevGps.directToNorth', 13, 'uint16 LE'),
           ('FlightRevGps.horizontalDistance', 15, 'uint32 LE'), ('FlightRevGps.verticalDistance', 19, 'int16 LE'),
           ('FlightRevGps.horizontalSpeed', 21, 'uint16 LE'), ('FlightRevGps.verticalSpeed', 23, 'int16 LE'),
           ('FlightRevGps.remainedBattery', 25, 'uint8'), ('FlightRevGps.reserve1', 26, 'int8'),
           ('FlightRevGps.angleOfPitch', 27, 'int16 LE'), ('FlightRevGps.angleOfRoll', 29, 'int16 LE'),
           ('FlightRevGps.windCount', 31, 'uint16 LE'), ('FlightRevGps.windSpeed', 33, 'uint16 LE'),
           ('FlightRevGps.windDirection', 35, 'int16 LE'), ('tick_raw', 37, 'uint64 LE'),
           ('FlightRevGps.timeFromAutoGoHome', 45, 'uint16 LE'), ('FlightRevGps.accuracy', 47, 'uint8'),
           ('FlightRevGps.altitude', 48, 'int32 LE')),
    type3=tuple((f'FlightRevRcValue.{n}', 14 + 2 * i, 'int16 LE') for i, n in enumerate(
        ('leftRockerUpDown', 'leftRockerLeftRight', 'rightRockerUpDown', 'rightRockerLeftRight', 'leftWheel',
         'rightWheel'))),
)

IOS_TYPE1 = (('longitude_raw', 4, 'int32 LE'), ('latitude_raw', 8, 'int32 LE'), ('satellites_raw', 12, 'uint8'),
             ('heading_raw', 13, 'uint16 LE'), ('relative_height_raw', 19, 'int16 LE'),
             ('horizontal_speed_raw', 21, 'uint16 LE'), ('vertical_speed_raw', 23, 'int16 LE'),
             ('pitch_raw', 27, 'int16 LE'), ('roll_raw', 29, 'int16 LE'), ('sample_tick_us', 37, 'int64 LE'),
             ('altitude_raw', 48, 'int32 LE'))

IOS = Layout(
    lv=0, lengths={1: 52, 2: 28, 3: 34, 4: 71, 5: 24}, type1=IOS_TYPE1,
    type3=tuple((f'raw_channel_slot_{i}', 14 + 2 * i, 'int16 LE') for i in range(6)),
)


def unpack(rec, area, payload, layout_fields):
    for path, off, vtype in layout_fields:
        fmt = STRUCT[vtype]
        size = struct.calcsize(fmt)
        loc = {'payload_offset': off, 'length': size}
        if off + size > len(payload):
            rec.fail(area, path, vtype, loc, TRUNCATED, f'payload ends before P+{off}')
            continue
        getattr(rec, area).append(ok(path, vtype, struct.unpack_from(fmt, payload, off)[0], loc))


def _header(rec, payload, layout):
    try:
        obj = json.loads(payload.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError) as ex:
        rec.problems.append(Problem(UNSUPPORTED, f'type0 payload is not a UTF-8 JSON object: {ex}'))
        return
    if not isinstance(obj, dict):
        rec.problems.append(Problem(UNSUPPORTED, 'type0 payload is not a JSON object'))
        return
    if obj.get('lv') != layout.lv:
        raise FileRejected('UNSUPPORTED_VERSION', f'lv={obj.get("lv")!r}, this profile reads lv={layout.lv}')
    for k, rule_type in HEADER_KEYS.items():
        loc = {'json_key': k}
        if k not in obj:
            rec.fields.append(missing(k, rule_type, loc))
        elif isinstance(obj[k], bool) or not isinstance(obj[k], (int, str)):
            rec.fail('fields', k, type(obj[k]).__name__, loc, UNSUPPORTED, f'unexpected JSON type for {k}')
        else:
            rec.fields.append(ok(k, 'int' if isinstance(obj[k], int) else 'str', obj[k], loc))


def frame_parser(layout):
    def parse(src):
        data = src.data()
        for idx, pos, t, payload, truncated in frames(data):
            if truncated:
                rec = RawRecord('flight_log_frame', {'frame_index': idx, 'file_byte_offset': pos,
                                                     'length': len(data) - pos},
                                structure={} if t is None else {'record_type': t})
                rec.problems.append(Problem(TRUNCATED, f'frame at {pos} runs past the end of the file',
                                            locator={'file_byte_offset': pos}))
                yield rec
                return
            n = len(payload)
            rec = RawRecord(KINDS.get(t, 'flight_log_frame'),
                            {'frame_index': idx, 'file_byte_offset': pos, 'length': 3 + n},
                            structure={'record_type': t, 'payload_length_bytes': n})
            expected = layout.lengths.get(t)
            if t == 0:
                _header(rec, payload, layout)
            elif expected is None or n != expected:
                rec.status = 'unsupported'
                rec.problems.append(Problem(UNSUPPORTED, f'type {t} with {n} B payload is outside this profile',
                                            severity='warning'))
                rec.auxiliary.append(ok('payload', 'bytes', payload, {'payload_offset': 0, 'length': n}))
            elif t == 1:
                unpack(rec, 'fields', payload, layout.type1)
            elif t == 3:
                unpack(rec, 'fields', payload, layout.type3)
            else:
                rec.fields.append(ok('payload', 'bytes', payload, {'payload_offset': 0, 'length': n}))
            yield rec
    return parse


flight_replay = frame_parser(ANDROID)
flight_log_files = frame_parser(IOS)
