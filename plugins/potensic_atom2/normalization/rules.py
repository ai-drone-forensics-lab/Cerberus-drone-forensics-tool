# Stage 3 rules: the COMMON column of every mapped observation and how its value becomes the final one.
# Source: Notion "Atom2 > 3. 정규화 규칙" (conversions of section 1) and "정규화 규칙 정리(플러그인 3번)" (section
# 4-3 gives the table and column of each common field, sections 2-1 to 2-9 the conditions of a conversion).
# The 그대로 저장 rows (identifiers, codes, counts, raw control channels) need no entry: an observation that is
# not listed is loaded as mapped, unless its column carries a unit, which then gets no value (1-3).
#
# Time. The camera of the aircraft keeps a wall clock on UTC+09:00: media_info.time is that clock written as
# epoch ms, and the FAT time of an MP4, capturetime and timeinfo are its calendar time. 32,400 s are subtracted.
# A subtitle cue gets the start of its video (media_info.time of the same MP4) plus its elapsed time. A type1
# frame gets the phone time in the header of its file (UTC ms) plus the tick difference to the first frame.
# An app log entry starts with the calendar time of the phone. The UTC offset of that clock is taken from the
# same log file: on Android the entries in which the app sends its calendar time and timeZone to the remote and
# the camera, on iOS the requests that carry a Unix time next to the calendar time of their entry.
# The lines above the first entry of an Android log carry no time. They get the calendar time in the name of the
# log file, when the first entry of the file starts within the tolerance of it, minus the same UTC offset.
# The values these rest on were measured on the test set; README "Normalization" lists them.
import calendar
import datetime
import math
import re
from dataclasses import dataclass

NORMALIZATION_VERSION = '0.12.0'
PHONE_CLOCK = 'phone'           # uncertainty.clock.id of the wall clock of the phone that holds the input
CLOCK_SETTING_S = 1.0           # the app sets the camera clock to the phone time in whole seconds
CAMERA_CLOCK_PARTS = ('set_line', 'carried_set')    # anchors of a camera clock set by the app (basis key parts)
RECEIPT_NEAR_S = 1.0            # a camera log line this near a logged request of the app takes the bound that the
                                # request and its answer measured (the difference moved by at most 1 s in 9 min)

KST_OFFSET_S = 32400            # the camera clock runs on UTC+09:00
ANCHOR_TOLERANCE_S = 5          # largest accepted |FAT time of the MP4 - (video start + last cue)| and
                                # |first entry of a log file - time in the name of the file|
DAY_WRAP_S = 43200              # a camera log line lies within this of the time its date was given at (the clock
                                # setting or the file name), before or after it, across midnight too

# Lines an Android FlightRevState entry shows while the aircraft is off the ground: flying, taking off, landing.
AIRBORNE_LINES = ('飞行中', '起飞中', '飞行中着陆中-降落中')

# Routes of a target.
DIRECT = 'direct'            # loaded from the mapped observation, no conversion
CONVERT = 'convert'          # final value computed here
UNAVAILABLE = 'unavailable'  # the rule keeps the column empty until a basis is confirmed
MISSING = 'missing'          # no rule for a column that needs a unit

# Reason codes (quality.reason_code and normalization.issues[].code).
ANCHOR = 'NORMALIZATION_TIME_ANCHOR_UNAVAILABLE'
TIME_BASIS = 'NORMALIZATION_TIME_BASIS_UNCONFIRMED'
HEIGHT_ORIGIN = 'NORMALIZATION_HEIGHT_ORIGIN_UNAVAILABLE'
UNIT_UNCONFIRMED = 'NORMALIZATION_UNIT_UNCONFIRMED'
RULE_MISSING = 'NORMALIZATION_RULE_MISSING'
VALUE_INVALID = 'NORMALIZATION_VALUE_INVALID'
OUT_OF_RANGE = 'NORMALIZATION_VALUE_OUT_OF_RANGE'
PAIR_INCOMPLETE = 'NORMALIZATION_PAIR_INCOMPLETE'
INPUT_MISMATCH = 'NORMALIZATION_INPUT_MISMATCH'
INPUT_INVALID = 'NORMALIZATION_INPUT_INVALID'
INPUT_INCOMPLETE = 'NORMALIZATION_INPUT_INCOMPLETE'
UNEXPECTED = 'INTERNAL_UNEXPECTED'

TP, BEHAVIOR, CONTROL, MEDIA = 'time_position', 'behavior', 'control', 'media'

# 4-3: common field -> (table, column).
COLUMNS = {
    'aircraft_sn': ('aircraft', 'serial_number'), 'aircraft_model': ('aircraft', 'model'),
    'device_model': ('device', 'model'),
    'raw_sample_time': (TP, 'sample_time_utc_s'), 'raw_boot_elapsed': (TP, 'boot_elapsed_s'),
    'raw_flight_elapsed': (TP, 'flight_elapsed_s'), 'raw_log_elapsed': (TP, 'log_elapsed_s'),
    'raw_latitude': (TP, 'latitude_deg'), 'raw_longitude': (TP, 'longitude_deg'), 'raw_altitude': (TP, 'height_m'),
    'raw_position_x': (TP, 'position_x_m'), 'raw_position_y': (TP, 'position_y_m'),
    'raw_position_z': (TP, 'position_z_m'), 'raw_position_status': (TP, 'position_status'),
    'raw_satellite_count': (TP, 'satellite_count'),
    'flight_mode': (BEHAVIOR, 'flight_mode'), 'flight_state': (BEHAVIOR, 'flight_state'),
    'flight_substate': (BEHAVIOR, 'flight_substate'), 'flight_task': (BEHAVIOR, 'flight_task'),
    'motor_state': (BEHAVIOR, 'motor_state'), 'on_ground': (BEHAVIOR, 'on_ground'),
    'roll': (BEHAVIOR, 'roll_deg'), 'pitch': (BEHAVIOR, 'pitch_deg'), 'yaw': (BEHAVIOR, 'yaw_deg'),
    'heading': (BEHAVIOR, 'heading_deg'), 'horizontal_speed': (BEHAVIOR, 'horizontal_speed_m_s'),
    'vertical_speed': (BEHAVIOR, 'vertical_speed_m_s'), 'velocity_x': (BEHAVIOR, 'velocity_x_m_s'),
    'velocity_y': (BEHAVIOR, 'velocity_y_m_s'), 'velocity_z': (BEHAVIOR, 'velocity_z_m_s'),
    'motor_rpm': (BEHAVIOR, 'motor_rpm_json'), 'tracking_state': (BEHAVIOR, 'tracking_state'),
    'target_detection_state': (BEHAVIOR, 'target_detection_state'), 'target_bbox': (BEHAVIOR, 'target_bbox_json'),
    'warning_event': (BEHAVIOR, 'warning_events_json'),
    'request_command': (CONTROL, 'request_command'), 'request_parameters': (CONTROL, 'request_parameters_json'),
    'request_result': (CONTROL, 'request_result'), 'command_state': (CONTROL, 'command_state'),
    'flight_action': (CONTROL, 'flight_action'), 'control_source': (CONTROL, 'control_source'),
    'control_aileron': (CONTROL, 'control_aileron'), 'control_elevator': (CONTROL, 'control_elevator'),
    'control_throttle': (CONTROL, 'control_throttle'), 'control_rudder': (CONTROL, 'control_rudder'),
    'manual_control_enabled': (CONTROL, 'manual_control_enabled'),
    'gesture_control_available': (CONTROL, 'gesture_control_available'),
    'media_id': (MEDIA, 'media_id'), 'file_name': (MEDIA, 'file_name'), 'file_path': (MEDIA, 'file_path'),
    'media_type': (MEDIA, 'media_type'), 'media_starttime': (MEDIA, 'media_start_utc_s'),
    'media_endtime': (MEDIA, 'media_end_utc_s'),
    'app_id': ('app_info', 'app_id'), 'app_version': ('app_info', 'app_version'),
    'account_email': ('app_info', 'account_email'),
}
UNIT_SUFFIXES = ('_utc_s', '_elapsed_s', '_deg', '_m', '_m_s')

# links allowed per result table ("JSONL 필드" 7-1).
_OWNERS = ('aircraft_result_ref', 'device_result_ref', 'session_key')
LINKS = {
    'aircraft': (), 'device': (), 'app_info': ('device_result_ref',),
    TP: _OWNERS + ('time_basis_ref', 'pos_basis_ref', 'height_basis_ref'),
    BEHAVIOR: _OWNERS + ('time_basis_ref',), CONTROL: _OWNERS + ('time_basis_ref',),
    MEDIA: _OWNERS + ('time_basis_ref',),
}
BASIS_LINK = {'time': 'time_basis_ref', 'position': 'pos_basis_ref', 'height': 'height_basis_ref'}


@dataclass(frozen=True)
class Basis:
    name: str
    kind: str                       # time / position / height
    unit: str
    description: str
    time_basis: str | None = None
    frame: str | None = None
    origin: str | None = None       # origin kind of a basis that is valid for one source file only
    extra: tuple = ()               # further definition entries
    clock: tuple = ()               # uncertainty.clock (spec 4.3): the clock a time basis reads, or the clock it
                                    # follows and the bounds of its offset to it
    clock_part: str | tuple | None = None   # the clock entry holds only for anchors whose part starts with this
                                            # (or one of these), and that keep their bound


WGS84 = Basis('wgs84', 'position', 'deg', 'WGS84 latitude and longitude in decimal degrees', frame='WGS84',
              extra=(('crs', 'EPSG:4326'),))
TAKEOFF = Basis('takeoff', 'height', 'm', 'height above the takeoff point of the flight recorded in this file, '
                'metres, up positive', origin='takeoff', extra=(('positive', 'up'),))
MEDIA_ELAPSED = Basis('media_elapsed', 'time', 's', 'seconds since the start of the video this subtitle file '
                      'belongs to', time_basis='relative', origin='media_start')
_CAMERA = (('clock', 'wall clock of the aircraft camera'), ('utc_offset_s', KST_OFFSET_S))
CAMERA_UTC = Basis('camera_clock', 'time', 's', 'UTC seconds of a calendar time of the aircraft camera, whose wall '
                   'clock runs on UTC+09:00', time_basis='UTC', extra=_CAMERA)
VIDEO_UTC = Basis('video_clock', 'time', 's', 'UTC seconds of a subtitle cue: start of the video this subtitle file '
                  'belongs to, taken from the media DB, plus the seconds since that start', time_basis='UTC',
                  origin='media_start', extra=_CAMERA)
FRAME_UTC = Basis('frame_clock', 'time', 's', 'UTC seconds of a frame: phone time in the header of this flight file '
                  'plus the tick difference to the first frame of the file', time_basis='UTC', origin='file_header',
                  extra=(('clock', 'phone clock at the file header, aircraft tick between frames'),))
FLIGHT_ELAPSED = Basis('flight_elapsed', 'time', 's', 'seconds since the start of the flight the entry reports '
                       '(singleFlightStartTime of the same entry)', time_basis='relative', origin='flight_start')
TAKEOFF_ENTRY = Basis('takeoff_entry', 'height', 'm', 'height above the takeoff point of the flight the entry '
                      'belongs to, metres, up positive', origin='takeoff', extra=(('positive', 'up'),))
PHONE_UTC = Basis('phone_clock', 'time', 's', 'UTC seconds of the phone clock, which the app writes as epoch ms '
                  'into the header of this flight file', time_basis='UTC', origin='file_header',
                  extra=(('clock', 'phone clock at the file header'),))
ENTRY_UTC = Basis('entry_clock', 'time', 's', 'UTC seconds of an app log entry: the calendar time the entry '
                  'starts with, minus the UTC offset an entry of the same log file gives for the phone clock',
                  time_basis='UTC', origin='zone_entry',
                  extra=(('clock', 'wall clock of the phone that wrote the log'),),
                  clock=(('id', PHONE_CLOCK),))
FILE_NAME_UTC = Basis('file_name_clock', 'time', 's', 'UTC seconds of the lines above the first entry of an app '
                      'log: the calendar time in the name of the log file, minus the UTC offset an entry of the '
                      'same log file gives for the phone clock', time_basis='UTC', origin='zone_entry',
                      extra=(('clock', 'wall clock of the phone that wrote the log'),))
BOOT_ELAPSED = Basis('boot_elapsed', 'time', 's', 'seconds since the aircraft was powered on, for the power cycle '
                     'the entry reports; the counter starts again at each power-on', time_basis='relative',
                     origin='power_on', extra=(('clock', 'millisecond counter of the aircraft'),))
CAMERA_LOG_UTC = Basis('camera_log_clock', 'time', 's', 'UTC seconds of a line of the camera log: the time of day the '
                       'line starts with, on the date of the setting of the camera clock it follows, minus the UTC '
                       'offset of the camera clock. The app sets that clock to the calendar time of the phone in '
                       'whole seconds (set system time); lines before the first setting in a file count when the first '
                       'line of the file starts within the tolerance of the time in the file name. Such a first run '
                       'carries the setting on when the log before it in the same folder ends on a setting or on '
                       'such a run (the camera starts from its own power-on time until the app sets it)',
                       time_basis='UTC', origin='clock_set', extra=_CAMERA + (('setting_resolution_s', 1),),
                       # after a setting the camera reads the phone time cut to the second it was set to: up to
                       # CLOCK_SETTING_S behind the phone, never ahead. So does a first run that carries a setting
                       # on. Other first runs have no bound, and neither has a run whose own logged requests of the
                       # app put camera - phone outside the bound (facts.Facts._checked). A line within
                       # RECEIPT_NEAR_S of such a request takes the narrower bound that request measured, in a basis
                       # of its own (part <run>_receipt<line>, definition.anchor.near_receipt).
                       clock=(('follows', PHONE_CLOCK), ('offset_min_s', -CLOCK_SETTING_S), ('offset_max_s', 0.0)),
                       clock_part=CAMERA_CLOCK_PARTS)
CAMERA_LOCAL = Basis('camera_local', 'position', 'm', 'position of the aircraft the camera logs while a Quick Shot '
                     'runs: metres north (x), east (y) and up (z) of the local origin of that estimate. The camera '
                     'writes x north, y east, z down; z is negated', frame='NEU', origin='local_origin',
                     extra=(('axes', 'x north, y east, z up'), ('source_axes', 'x north, y east, z down')))
BASES = (WGS84, TAKEOFF, MEDIA_ELAPSED, CAMERA_UTC, VIDEO_UTC, FRAME_UTC, FLIGHT_ELAPSED, TAKEOFF_ENTRY,
         ENTRY_UTC, PHONE_UTC, FILE_NAME_UTC, BOOT_ELAPSED, CAMERA_LOG_UTC, CAMERA_LOCAL)
# aux value that stands for the reference_key of the position basis of the cell (time_position.local_origin_key)
ORIGIN_KEY = '<reference_key of the position basis>'


@dataclass(frozen=True)
class Target:
    table: str
    column: str
    route: str
    read: str | None = None         # reader of the raw value (READERS)
    offset: int | None = None       # added to the read value, in its own unit
    divisor: int | None = None      # final value = (read value + offset) / divisor
    derive: str | None = None       # value that needs another record of the input (rows.DERIVED)
    unit: str | None = None
    basis: Basis | None = None
    limits: tuple | None = None     # inclusive (low, high); None leaves a side open
    reason: str | None = None       # reason code of an UNAVAILABLE target
    needs: str | None = None        # what the rule requires before a value may be stored
    apart: str | None = None        # name of a row of its own: only targets with the same name share it
    aux: tuple = ()                 # auxiliary columns set together with a valid value
    context: tuple = ()             # quality.context of a valid value
    blank: float | None = None      # value both coordinates carry when the source recorded no position


class Unusable(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def _number(raw):
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
        raise Unusable(VALUE_INVALID, 'value is not a finite number')
    return raw


def _integer(raw):
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise Unusable(VALUE_INVALID, 'value is not an integer')
    return raw


def _text(pattern, what):
    rx = re.compile(pattern)

    def read(raw):
        m = rx.fullmatch(raw) if isinstance(raw, str) else None
        if m is None:
            raise Unusable(VALUE_INVALID, f'value is not {what}')
        return m
    return read


_decimal = _text(r'-?\d+(?:\.\d+)?', 'a decimal number')
_metres = _text(r'(-?\d+(?:\.\d+)?)m', 'a number followed by m')
_speed = _text(r'(-?\d+(?:\.\d+)?)m/s', 'a number followed by m/s')
_timecode = _text(r'(\d{2}):(\d{2}):(\d{2}),(\d{3})', 'an HH:MM:SS,mmm time code')
_calendar = _text(r'([0-9]{4})-([0-9]{2})-([0-9]{2}) ([0-9]{2}):([0-9]{2}):([0-9]{2})',
                  'a YYYY-MM-DD hh:mm:ss calendar time')
_compact = _text(r'([0-9]{4})([0-9]{2})([0-9]{2})([0-9]{2})([0-9]{2})([0-9]{2})', 'a yyyyMMddHHmmss calendar time')
_calendar_ms = _text(r'([0-9]{4})-([0-9]{2})-([0-9]{2}) ([0-9]{2}):([0-9]{2}):([0-9]{2})\.([0-9]{3})',
                     'a YYYY-MM-DD hh:mm:ss.mmm calendar time')


def _srt_ms(raw):
    h, m, s, ms = (int(x) for x in _timecode(raw).groups())
    if m > 59 or s > 59:
        raise Unusable(VALUE_INVALID, 'minutes or seconds of the time code are above 59')
    return ((h * 60 + m) * 60 + s) * 1000 + ms


def wall_seconds(match):
    """Seconds of a calendar time counted as if it were UTC; the zone of the clock is subtracted by the rule."""
    parts = tuple(int(x) for x in match.groups())
    try:
        datetime.datetime(*parts)
    except ValueError:
        raise Unusable(VALUE_INVALID, 'value is not a date and time of the calendar') from None
    return calendar.timegm(parts)


def wall_ms(match):
    """Milliseconds of a calendar time with a fraction, counted as if it were UTC."""
    parts = tuple(int(x) for x in match.groups())
    try:
        datetime.datetime(*parts[:6])
    except ValueError:
        raise Unusable(VALUE_INVALID, 'value is not a date and time of the calendar') from None
    return calendar.timegm(parts[:6]) * 1000 + parts[6]


def _ground_from_lines(raw):
    """on_ground of the display lines of a state entry: 0 when one of the airborne lines is shown, else 1."""
    if not isinstance(raw, list) or not raw or not all(isinstance(x, str) for x in raw):
        raise Unusable(VALUE_INVALID, 'value is not a list of display lines')
    return 0 if any(x.strip() in AIRBORNE_LINES for x in raw) else 1


def _ground_from_flag(raw):
    """on_ground of a flying flag: 0 for true, 1 for false."""
    if not isinstance(raw, bool):
        raise Unusable(VALUE_INVALID, 'value is not a boolean')
    return 0 if raw else 1


_day_clock = _text(r'([0-9]{2}):([0-9]{2}):([0-9]{2}):([0-9]{3})', 'an hh:mm:ss:mmm time of day')


def day_ms(raw):
    """Milliseconds since midnight of an hh:mm:ss:mmm time of day (camera log prefix)."""
    h, m, s, ms = (int(x) for x in _day_clock(raw).groups())
    if h > 23 or m > 59 or s > 59:
        raise Unusable(VALUE_INVALID, 'value is not a time of day')
    return ((h * 60 + m) * 60 + s) * 1000 + ms


READERS = {
    'day_ms': day_ms,
    'negated_number': lambda raw: -_number(raw),
    'ground_from_lines': _ground_from_lines,
    'ground_from_flag': _ground_from_flag,
    'number': _number,
    'integer': _integer,
    'decimal_text': lambda raw: float(_decimal(raw).group(0)),
    'metres_text': lambda raw: float(_metres(raw).group(1)),
    'speed_text': lambda raw: float(_speed(raw).group(1)),
    'srt_timecode': lambda raw: _srt_ms(raw) / 1000,
    'srt_ms': _srt_ms,
    'calendar': lambda raw: wall_seconds(_calendar(raw)),
    'compact_calendar': lambda raw: wall_seconds(_compact(raw)),
    'calendar_ms': lambda raw: wall_ms(_calendar_ms(raw)),
}


def final_value(target, raw):
    """Final value of a DIRECT (check only) or CONVERT target. Raises Unusable."""
    value = READERS[target.read](raw)
    if target.offset is not None:
        value = value + target.offset
    if target.divisor is not None:
        value = value / target.divisor
    return within(target, value)


def within(target, value):
    """The value when it is finite and inside the limits of the target. Raises Unusable."""
    if isinstance(value, float) and not math.isfinite(value):
        raise Unusable(VALUE_INVALID, 'result is not a finite number')
    low, high = target.limits or (None, None)
    if (low is not None and value < low) or (high is not None and value > high):
        raise Unusable(OUT_OF_RANGE, f'{target.column} is outside {low}..{high}')
    if target.unit is not None and isinstance(value, int) and not isinstance(value, bool):
        return float(value)         # a column with a unit holds a real number
    return value


def _lat(route, read, **kw):
    return Target(TP, 'latitude_deg', route, read, unit='deg', basis=WGS84, limits=(-90, 90), **kw)


def _lng(route, read, **kw):
    return Target(TP, 'longitude_deg', route, read, unit='deg', basis=WGS84, limits=(-180, 180), **kw)


def _height(read, **kw):
    return Target(TP, 'height_m', CONVERT, read, unit='m', basis=TAKEOFF, aux=(('height_ref', 'takeoff_relative'),),
                  **kw)


def _media_end(read, form):
    return Target(MEDIA, 'media_end_utc_s', CONVERT, read, offset=-KST_OFFSET_S, unit='s', basis=CAMERA_UTC,
                  limits=(0, None), context=(('source_form', form), ('utc_offset_s', KST_OFFSET_S)))


def _frame_time():
    return Target(TP, 'sample_time_utc_s', CONVERT, unit='s', basis=FRAME_UTC, derive='frame_utc', reason=ANCHOR,
                  needs='the phone time in the header of the same file and ticks that only increase',
                  context=(('source_form', 'integer, us tick of the aircraft'), ('ticks_per_second', 1_000_000)))


def _angle(column, route, read, low, high, *context, **kw):
    return Target(BEHAVIOR, column, route, read, unit='deg', limits=(low, high), context=tuple(context), **kw)


def _rate(column, route, read, *context, **kw):
    return Target(BEHAVIOR, column, route, read, unit='m/s', context=tuple(context), **kw)


_SRT, _IOS = 'atom2.aircraft.srt.state_sample.', 'atom2.ios.flight_log.state_sample.'
_AGPS, _AREC = 'atom2.android.app_log.FlightRevGps.', 'atom2.android.app_log.FlightRevRecord.'
_E7 = (('source_form', 'integer'), ('divisor', 10_000_000))
_CUE = (('source_form', 'HH:MM:SS,mmm'), ('origin', 'media_start'))
_ROLL, _PITCH, _NORTH = ('positive', 'right side down'), ('positive', 'nose up'), ('direction', 'clockwise from north')
def _header_time():
    return Target(TP, 'sample_time_utc_s', CONVERT, 'integer', divisor=1000, unit='s', basis=PHONE_UTC,
                  limits=(0, None), context=(('source_form', 'integer, epoch ms of the phone clock'),
                                             ('divisor', 1000)))


def _entry_time(apart=None):
    return Target(TP, 'sample_time_utc_s', CONVERT, 'calendar_ms', unit='s', basis=ENTRY_UTC, derive='entry_utc',
                  reason=ANCHOR, needs='an entry of the same log file that gives the UTC offset of the phone clock',
                  apart=apart,
                  context=(('source_form', 'YYYY-MM-DD hh:mm:ss.mmm, calendar time of the phone'),))


def _file_name_time():
    return Target(TP, 'sample_time_utc_s', CONVERT, 'compact_calendar', unit='s', basis=FILE_NAME_UTC,
                  derive='file_name_utc', reason=ANCHOR,
                  needs='an entry of the same log file that gives the UTC offset of the phone clock, and a first '
                        'entry that starts within the tolerance of the time in the file name',
                  context=(('source_form', 'yyyyMMddHHmmss in the name of the log file, calendar time of the phone'),))


_UP = ('positive', 'up')
_DM_S = (('source_form', 'integer, 0.1 m/s'), ('divisor', 10))

# mapping_rule_id -> targets. Comments name the section of the Notion page the row is in.
RULES = {
    # 2-2: the cue time is the elapsed time of the video; its UTC is the start of the same video plus that time.
    # Both columns share the row and its one time basis, so the elapsed seconds rest on the cue's UTC basis when
    # the start is known and on the elapsed basis otherwise.
    _SRT + 'raw_log_elapsed': (
        Target(TP, 'log_elapsed_s', CONVERT, 'srt_timecode', unit='s', basis=MEDIA_ELAPSED, limits=(0, None),
               derive='video_elapsed', context=_CUE),
        Target(TP, 'sample_time_utc_s', CONVERT, 'srt_ms', unit='s', basis=VIDEO_UTC, derive='video_utc',
               reason=ANCHOR, needs='the start of the same video in the media DB of this input', context=_CUE),
    ),
    # 2-3: a cue whose two coordinates are both 0 recorded no position.
    _SRT + 'raw_latitude': (_lat(CONVERT, 'decimal_text', context=(('source_form', 'decimal text'),), blank=0),),
    _SRT + 'raw_longitude': (_lng(CONVERT, 'decimal_text', context=(('source_form', 'decimal text'),), blank=0),),
    # 2-5
    _SRT + 'raw_altitude': (_height('metres_text', context=(('source_form', 'metres text'),)),),
    # 2-6: the text carries its unit; the sign of HS follows the change of H (up positive).
    _SRT + 'horizontal_speed': (
        Target(BEHAVIOR, 'horizontal_speed_m_s', CONVERT, 'speed_text', unit='m/s', limits=(0, None),
               context=(('source_form', 'm/s text'),)),),
    _SRT + 'vertical_speed': (
        Target(BEHAVIOR, 'vertical_speed_m_s', CONVERT, 'speed_text', unit='m/s',
               context=(('source_form', 'm/s text'), ('positive', 'up'))),),
    # 2-9: start of the recording as epoch ms of the camera clock; end as its calendar time (FAT time of the MP4,
    # which the phone lists again as capturetime and timeinfo).
    'atom2.aircraft.media_db.media_info_row.media_starttime': (
        Target(MEDIA, 'media_start_utc_s', CONVERT, 'integer', offset=-KST_OFFSET_S * 1000, divisor=1000, unit='s',
               basis=CAMERA_UTC, limits=(0, None),
               context=(('source_form', 'integer, epoch ms of the camera clock'), ('divisor', 1000),
                        ('utc_offset_s', KST_OFFSET_S))),),
    'atom2.aircraft.dcim_mp4.dcim_entry.media_endtime': (_media_end('calendar', 'YYYY-MM-DD hh:mm:ss'),),
    'atom2.android.map_db.localfileitem_row.media_endtime': (_media_end('compact_calendar', 'yyyyMMddHHmmss'),),
    'atom2.ios.app_log.file_list.media_endtime': (_media_end('compact_calendar', 'yyyyMMddHHmmss'),),
    # 2-2: the header of a flight file holds the phone time as epoch ms in UTC.
    'atom2.android.flight_replay.flight_log_header.raw_sample_time': (_header_time(),),
    'atom2.ios.flight_log.flight_log_header.raw_sample_time': (_header_time(),),
    # 2-2: the tick is the clock of the aircraft; the header of the same file gives the phone time in UTC.
    'atom2.android.flight_replay.state_sample.raw_sample_time': (_frame_time(),),
    _IOS + 'raw_sample_time': (_frame_time(),),
    # 2-3: decimal degrees already, loaded as mapped after the range check; 0 and 0 is no position here too.
    _AGPS + 'raw_latitude': (_lat(DIRECT, 'number', blank=0),),
    _AGPS + 'raw_longitude': (_lng(DIRECT, 'number', blank=0),),
    _IOS + 'raw_latitude': (_lat(CONVERT, 'integer', divisor=10_000_000, context=_E7),),
    _IOS + 'raw_longitude': (_lng(CONVERT, 'integer', divisor=10_000_000, context=_E7),),
    # 2-5: verticalDistance, the metres above the takeoff point as the app decoded them. The log holds several
    # flights, so the basis names the takeoff point of the flight the entry belongs to.
    _AGPS + 'raw_altitude': (
        Target(TP, 'height_m', CONVERT, 'number', unit='m', basis=TAKEOFF_ENTRY,
               aux=(('height_ref', 'takeoff_relative'),), context=(('source_form', 'number, m'),)),),
    _IOS + 'raw_altitude': (_height('integer', divisor=10, context=(('source_form', 'integer, dm'), ('divisor', 10))),),
    # 2-6: the type1 frame. The app writes the same frame decoded into its log: speeds are raw / 10 in m/s, angles
    # and the heading are whole degrees. The Android log holds the decoded values, the iOS file the raw ones.
    _AGPS + 'roll': (_angle('roll_deg', DIRECT, 'number', -180, 180, _ROLL),),
    _AGPS + 'pitch': (_angle('pitch_deg', DIRECT, 'number', -90, 90, _PITCH),),
    _AGPS + 'heading': (_angle('heading_deg', DIRECT, 'number', 0, 360, _NORTH),),
    _AGPS + 'horizontal_speed': (_rate('horizontal_speed_m_s', DIRECT, 'number', limits=(0, None)),),
    _AGPS + 'vertical_speed': (_rate('vertical_speed_m_s', DIRECT, 'number', _UP),),
    _IOS + 'roll': (_angle('roll_deg', DIRECT, 'integer', -180, 180, _ROLL),),
    _IOS + 'pitch': (_angle('pitch_deg', DIRECT, 'integer', -90, 90, _PITCH),),
    _IOS + 'heading': (_angle('heading_deg', DIRECT, 'integer', 0, 360, _NORTH),),
    _IOS + 'horizontal_speed': (_rate('horizontal_speed_m_s', CONVERT, 'integer', *_DM_S, divisor=10,
                                      limits=(0, None)),),
    _IOS + 'vertical_speed': (_rate('vertical_speed_m_s', CONVERT, 'integer', *_DM_S, _UP, divisor=10),),
    # 2-6, 2-2: FlightRevRecord. yaw is in 0.01 deg and follows the heading of the frame; singleFlightDuration
    # is the whole seconds between singleFlightStartTime and singleFlightEndTime of the same entry.
    _AREC + 'yaw': (_angle('yaw_deg', CONVERT, 'integer', -180, 180, ('source_form', 'integer, 0.01 deg'),
                           ('divisor', 100), _NORTH, divisor=100),),
    # 2-7: on_ground. Android shows its state as text lines: the aircraft is off the ground while one of the
    # airborne lines is shown. iOS logs a flying flag when the state changes.
    'atom2.android.app_log.FlightRevState.on_ground': (
        Target(BEHAVIOR, 'on_ground', CONVERT, 'ground_from_lines', limits=(0, 1),
               context=(('source_form', 'display lines of the state entry'), ('airborne_lines', AIRBORNE_LINES))),),
    'atom2.ios.app_log.飞机飞行状态变化.on_ground': (
        Target(BEHAVIOR, 'on_ground', CONVERT, 'ground_from_flag', limits=(0, 1),
               context=(('source_form', 'boolean, true while the aircraft flies'),)),),
    _AREC + 'raw_flight_elapsed': (
        Target(TP, 'flight_elapsed_s', DIRECT, 'integer', unit='s', basis=FLIGHT_ELAPSED, limits=(0, None),
               context=(('origin', 'flight_start'),)),),
    # 2-2: singleFlightEndTime is the aircraft counter in ms from power-on at the end of the flight the entry
    # reports (the counter now, while it flies). 0 means no flight since power-on. Its origin is another one than
    # the one of flight_elapsed_s, so it forms a row of its own.
    _AREC + 'raw_boot_elapsed': (
        Target(TP, 'boot_elapsed_s', CONVERT, 'integer', divisor=1000, unit='s', basis=BOOT_ELAPSED,
               limits=(0, None), apart='boot', blank=0,
               context=(('source_form', 'integer, ms of the aircraft counter'), ('divisor', 1000),
                        ('origin', 'power_on'))),),
}

# 2-2: the calendar time an app log entry starts with. A FlightRevRecord entry already gives the seconds since
# the start of its flight, which rest on another basis, so its entry time forms a row of its own.
_ENTRY_KINDS = {
    'android.app_log': ('FlightRevGps', 'FlightRevRcValue', 'FlightRevRecord', 'FlightRevState',
                        'CamRevVisionTarget', 'CameraKey', 'CamRevExecuteAIParam', 'CameraAiControl',
                        'FlightRevFlyCtrl', 'WarningFragment', 'FlightKey', 'CameraKey_录像', 'CamRevRecord',
                        'CamRevHeartbeatNotify'),
    'ios.app_log': ('phoneType', '飞机飞行状态变化', '告警刷新', 'cam_msg_0x68_tx', 'cam_msg_0x68_rx',
                    'cam_msg_0xCC_rx', 'file_list', 'GalleryData_file_name'),
}
RULES.update((f'atom2.{profile}.{kind}.raw_sample_time',
              (_entry_time('entry' if kind == 'FlightRevRecord' else None),))
             for profile, kinds in _ENTRY_KINDS.items() for kind in kinds)

# 2-2: the labels in the lines above the first entry of an Android log (phone model, app version).
RULES.update((f'atom2.android.app_log.{kind}.raw_sample_time', (_file_name_time(),))
             for kind in ('手机型号', 'App版本号'))


# CAMLinux camera log. A line starts with the time of day of the camera clock. The app sets that clock to the
# calendar time of the phone; the date and the validity come from the setting the line follows (facts.py).
def _camera_time():
    return Target(TP, 'sample_time_utc_s', CONVERT, 'day_ms', unit='s', basis=CAMERA_LOG_UTC, derive='camera_log_utc',
                  reason=ANCHOR, needs='a setting of the camera clock earlier in the same file, or a first line of '
                                       'the file within the tolerance of the time in its name, with no restart of '
                                       'the clock in between',
                  context=(('source_form', 'hh:mm:ss:mmm, time of day of the camera clock'),
                           ('utc_offset_s', KST_OFFSET_S)))


def _local(column, read, form):
    return Target(TP, column, CONVERT, read, unit='m', basis=CAMERA_LOCAL, aux=(('local_origin_key', ORIGIN_KEY),),
                  context=(('source_form', form),))


for _profile in ('android.camlinux', 'ios.camlinux'):
    _at = f'atom2.{_profile}.'
    RULES.update((f'{_at}{kind}.raw_sample_time', (_camera_time(),))
                 for kind in ('uav_mode', 'shot_state', 'sync_state', 'mode_change', 'app_request'))
    RULES[_at + 'shot_state.raw_position_x'] = (_local('position_x_m', 'number', 'number, m north'),)
    RULES[_at + 'shot_state.raw_position_y'] = (_local('position_y_m', 'number', 'number, m east'),)
    RULES[_at + 'shot_state.raw_position_z'] = (_local('position_z_m', 'negated_number', 'number, m down; negated'),)

_DEFAULTS = {}


def targets(observation):
    """Targets of one mapped observation. KeyError when the common field is not one of the 55."""
    rule = RULES.get(observation['mapping_rule_id'])
    if rule is not None:
        return rule
    common = observation['common_field']
    if common not in _DEFAULTS:
        table, column = COLUMNS[common]
        if column.endswith(UNIT_SUFFIXES):
            _DEFAULTS[common] = (Target(table, column, MISSING, reason=RULE_MISSING,
                                        needs='a rule that defines the unit and basis of this source field'),)
        else:
            _DEFAULTS[common] = (Target(table, column, DIRECT),)
    return _DEFAULTS[common]


def rule_id(observation, target):
    return f'{observation["mapping_rule_id"]}.{target.column}'


def config():
    """The settings a run applies, in a form that serialises the same way every time (config_hash)."""
    def one(t):
        return {'table': t.table, 'column': t.column, 'route': t.route, 'read': t.read, 'divisor': t.divisor,
                'offset': t.offset, 'derive': t.derive, 'unit': t.unit, 'basis': t.basis.name if t.basis else None,
                'limits': t.limits, 'reason': t.reason, 'apart': t.apart, 'aux': dict(t.aux), 'blank': t.blank}
    return {'version': NORMALIZATION_VERSION,
            'kst_offset_s': KST_OFFSET_S, 'anchor_tolerance_s': ANCHOR_TOLERANCE_S,
            'day_wrap_s': DAY_WRAP_S,
            'airborne_lines': list(AIRBORNE_LINES),
            'rules': {k: [one(t) for t in v] for k, v in sorted(RULES.items())},
            'columns': {k: list(v) for k, v in sorted(COLUMNS.items())},
            'unit_suffixes': list(UNIT_SUFFIXES),
            'bases': {b.name: {'kind': b.kind, 'unit': b.unit, 'time_basis': b.time_basis, 'frame': b.frame,
                               'origin': b.origin, 'extra': dict(b.extra)} for b in BASES}}
