# Expected normalization: the conversions of Notion "Atom2 > 3. 정규화 규칙" section 1 (KST - 9 h, Unix ms / 1000,
# anchor + elapsed, same-device clock offset, mm / 1000 minus the takeoff height), the column table of 4-3 and the
# states of 3-1 / 3-2 of "정규화 규칙 정리(플러그인 3번)" and the object layout of Notion "JSONL 필드" 7-1.
# Kept apart from normalization/rules.py on purpose.
import collections
import datetime
from fractions import Fraction

NORMALIZATION_KEYS = ['run_id', 'version', 'config_hash', 'status', 'bases', 'records', 'analysis_results', 'issues']
BASIS_KEYS = {'basis_ref', 'kind', 'key', 'unit', 'time_basis', 'coordinate_frame', 'reference_key',
              'anchor_record_ref', 'definition', 'uncertainty'}
# uncertainty.clock of a time basis (spec 4.3), by basis name: (clock entry, parts of the key one of which it needs,
# or None). Every app log entry reads the phone clock; the camera log after a setting reads it cut to whole seconds,
# and so does the first run of a log that carries on the setting of the log before it in the same folder. A camera
# run whose logged requests of the app (anchor.receipt_check) fall outside the bound has none; a line within 1 s of
# such a request (anchor.near_receipt) has the narrower bound that request measured.
BASIS_CLOCK = {
    'entry_clock': ({'id': 'phone'}, None),
    'camera_log_clock': ({'follows': 'phone', 'offset_min_s': -1.0, 'offset_max_s': 0.0}, ('set_line', 'carried_set')),
}
RECORD_KEYS = {'result_id', 'table', 'occurrence', 'observation_role', 'values', 'quality', 'links',
               'source_location'}
QUALITY_KEYS = {'status', 'unit', 'time_basis', 'coordinate_frame', 'basis_refs', 'rule_id', 'source_refs',
                'context', 'reason_code'}
SOURCE_REF_KEYS = {'source_input_ref', 'source_file_ref', 'run_id', 'record_id', 'profile_id', 'profile_revision',
                   'snapshot_id', 'observation_id', 'path'}
STATUS = {'completed', 'partial', 'failed'}
QUALITY_STATUS = {'valid', 'preserved', 'source_null', 'unavailable', 'not_recorded'}
ISSUE_STAGES = {'normalization_input', 'normalization'}

_OWNER = ['aircraft_result_ref', 'device_result_ref', 'session_key']
LINKS = {'aircraft': [], 'device': [], 'app_info': ['device_result_ref'],
         'time_position': _OWNER + ['time_basis_ref', 'pos_basis_ref', 'height_basis_ref'],
         'behavior': _OWNER + ['time_basis_ref'], 'control': _OWNER + ['time_basis_ref'],
         'media': _OWNER + ['time_basis_ref']}
# columns of values that describe another column and carry no quality entry of their own
AUXILIARY = {'height_ref', 'local_origin_key', 'event_role', 'link_key'}

# 4-3 공통 항목 55개의 최종 저장 위치: common field -> table.column
FINAL = dict(line.split() for line in '''
aircraft_sn aircraft.serial_number
aircraft_model aircraft.model
device_model device.model
raw_sample_time time_position.sample_time_utc_s
raw_boot_elapsed time_position.boot_elapsed_s
raw_flight_elapsed time_position.flight_elapsed_s
raw_log_elapsed time_position.log_elapsed_s
raw_latitude time_position.latitude_deg
raw_longitude time_position.longitude_deg
raw_altitude time_position.height_m
raw_position_x time_position.position_x_m
raw_position_y time_position.position_y_m
raw_position_z time_position.position_z_m
raw_position_status time_position.position_status
raw_satellite_count time_position.satellite_count
flight_mode behavior.flight_mode
flight_state behavior.flight_state
flight_substate behavior.flight_substate
flight_task behavior.flight_task
motor_state behavior.motor_state
on_ground behavior.on_ground
roll behavior.roll_deg
pitch behavior.pitch_deg
yaw behavior.yaw_deg
heading behavior.heading_deg
horizontal_speed behavior.horizontal_speed_m_s
vertical_speed behavior.vertical_speed_m_s
velocity_x behavior.velocity_x_m_s
velocity_y behavior.velocity_y_m_s
velocity_z behavior.velocity_z_m_s
motor_rpm behavior.motor_rpm_json
tracking_state behavior.tracking_state
target_detection_state behavior.target_detection_state
target_bbox behavior.target_bbox_json
warning_event behavior.warning_events_json
request_command control.request_command
request_parameters control.request_parameters_json
request_result control.request_result
command_state control.command_state
flight_action control.flight_action
control_source control.control_source
control_aileron control.control_aileron
control_elevator control.control_elevator
control_throttle control.control_throttle
control_rudder control.control_rudder
manual_control_enabled control.manual_control_enabled
gesture_control_available control.gesture_control_available
media_id media.media_id
file_name media.file_name
file_path media.file_path
media_type media.media_type
media_starttime media.media_start_utc_s
media_endtime media.media_end_utc_s
app_id app_info.app_id
app_version app_info.app_version
account_email app_info.account_email
'''.strip().splitlines())

# Columns whose value needs a confirmed unit or reference (2-1 공통 기준과 검증).
UNIT_OF = {'_utc_s': 's', '_elapsed_s': 's', '_deg': 'deg', '_m_s': 'm/s', '_m': 'm'}

ANCHOR = 'NORMALIZATION_TIME_ANCHOR_UNAVAILABLE'
TIME_BASIS = 'NORMALIZATION_TIME_BASIS_UNCONFIRMED'
HEIGHT_ORIGIN = 'NORMALIZATION_HEIGHT_ORIGIN_UNAVAILABLE'
UNIT = 'NORMALIZATION_UNIT_UNCONFIRMED'

# ATOM2 rows of the page: (profile, record kind, common field) -> [(column, 처리, argument)].
#   convert: 변환 필요, from the raw value alone
#   video:   경과 시간(SRT): UTC start of the same video + elapsed time
#   frame:   다중 시계: phone time in the header of the same file + tick difference to its first frame
#   entry:   앱 로그 항목 시각: calendar time the entry starts with - UTC offset an entry of the same log gives
#   named:   앱 로그 머리말 시각: calendar time in the name of the log file - the same UTC offset, when the first
#            entry of the file starts within the tolerance of the time in the name
#   direct:  그대로 저장
# 지상 여부(on_ground)는 1 지상, 0 공중이다. Android는 상태 entry가 보여 주는 문구에 비행 중, 이륙 중, 착륙 중 표시가
# 하나라도 있으면 0이고 없으면 1이다. iOS는 비행 상태 변화 entry의 값이 true면 0, false면 1이다.
AIRBORNE = ('飞行中', '起飞中', '飞行中着陆中-降落中')
INTEGER_COLUMNS = {'on_ground'}      # 값이 실수가 아니라 정수 0, 1인 컬럼
# 3-5: an entry time stands on a row of its own where the record already has a time on another basis.
OWN_ROW = {'FlightRevRecord': 'entry'}
# A FlightRevRecord entry gives the aircraft counter from power-on next to the flight seconds, on another origin:
# that time forms a row of its own too. 0 there means no flight since power-on (저장 대상 아님).
SEPARATE = {('android.app_log', 'FlightRevRecord', 'raw_boot_elapsed'): 'boot'}
ZERO_NOT_RECORDED = {'boot_elapsed_s'}
NAMED_KINDS = ('手机型号', 'App版本号')      # labels in the lines above the first entry of an Android log
ROWS = {
    # 2-2 시각과 경과시간
    ('aircraft.srt', 'state_sample', 'raw_log_elapsed'): [('log_elapsed_s', 'convert', 'timecode'),
                                                          ('sample_time_utc_s', 'video', None)],
    ('android.flight_replay', 'state_sample', 'raw_sample_time'): [('sample_time_utc_s', 'frame', None)],
    ('ios.flight_log', 'state_sample', 'raw_sample_time'): [('sample_time_utc_s', 'frame', None)],
    ('android.flight_replay', 'flight_log_header', 'raw_sample_time'): [('sample_time_utc_s', 'convert', 'ms')],
    ('ios.flight_log', 'flight_log_header', 'raw_sample_time'): [('sample_time_utc_s', 'convert', 'ms')],
    ('android.app_log', 'FlightRevRecord', 'raw_flight_elapsed'): [('flight_elapsed_s', 'direct', None)],
    ('android.app_log', 'FlightRevRecord', 'raw_boot_elapsed'): [('boot_elapsed_s', 'convert', 'ms')],
    **{(profile, kind, 'raw_sample_time'): [('sample_time_utc_s', 'entry', OWN_ROW.get(kind))]
       for profile, kinds in (
        ('android.app_log', ('FlightRevGps', 'FlightRevRcValue', 'FlightRevRecord', 'FlightRevState',
                             'CamRevVisionTarget', 'CameraKey', 'CamRevExecuteAIParam', 'CameraAiControl',
                             'FlightRevFlyCtrl', 'WarningFragment', 'FlightKey', 'CameraKey_录像', 'CamRevRecord',
                             'CamRevHeartbeatNotify')),
        ('ios.app_log', ('phoneType', '飞机飞行状态变化', '告警刷新', 'cam_msg_0x68_tx', 'cam_msg_0x68_rx',
                         'cam_msg_0xCC_rx', 'file_list', 'GalleryData_file_name')),
    ) for kind in kinds},
    **{('android.app_log', kind, 'raw_sample_time'): [('sample_time_utc_s', 'named', None)] for kind in NAMED_KINDS},
    # 2-3 위도와 경도
    ('aircraft.srt', 'state_sample', 'raw_latitude'): [('latitude_deg', 'convert', 'decimal')],
    ('aircraft.srt', 'state_sample', 'raw_longitude'): [('longitude_deg', 'convert', 'decimal')],
    ('ios.flight_log', 'state_sample', 'raw_latitude'): [('latitude_deg', 'convert', 'e7')],
    ('ios.flight_log', 'state_sample', 'raw_longitude'): [('longitude_deg', 'convert', 'e7')],
    ('android.app_log', 'FlightRevGps', 'raw_latitude'): [('latitude_deg', 'direct', None)],
    ('android.app_log', 'FlightRevGps', 'raw_longitude'): [('longitude_deg', 'direct', None)],
    # 2-5 높이
    ('aircraft.srt', 'state_sample', 'raw_altitude'): [('height_m', 'convert', 'metres')],
    ('android.app_log', 'FlightRevGps', 'raw_altitude'): [('height_m', 'convert', 'number')],
    ('ios.flight_log', 'state_sample', 'raw_altitude'): [('height_m', 'convert', 'dm')],
    # 2-6 자세와 속도
    ('aircraft.srt', 'state_sample', 'horizontal_speed'): [('horizontal_speed_m_s', 'convert', 'speed')],
    ('aircraft.srt', 'state_sample', 'vertical_speed'): [('vertical_speed_m_s', 'convert', 'speed')],
    # the type1 frame: the app log holds the values the app decoded (degrees, m/s), the iOS file the raw frame
    ('android.app_log', 'FlightRevGps', 'roll'): [('roll_deg', 'direct', None)],
    ('android.app_log', 'FlightRevGps', 'pitch'): [('pitch_deg', 'direct', None)],
    ('android.app_log', 'FlightRevGps', 'heading'): [('heading_deg', 'direct', None)],
    ('android.app_log', 'FlightRevGps', 'horizontal_speed'): [('horizontal_speed_m_s', 'direct', None)],
    ('android.app_log', 'FlightRevGps', 'vertical_speed'): [('vertical_speed_m_s', 'direct', None)],
    ('android.app_log', 'FlightRevRecord', 'yaw'): [('yaw_deg', 'convert', 'centi')],
    ('ios.flight_log', 'state_sample', 'roll'): [('roll_deg', 'direct', None)],
    ('ios.flight_log', 'state_sample', 'pitch'): [('pitch_deg', 'direct', None)],
    ('ios.flight_log', 'state_sample', 'heading'): [('heading_deg', 'direct', None)],
    ('ios.flight_log', 'state_sample', 'horizontal_speed'): [('horizontal_speed_m_s', 'convert', 'dm')],
    ('ios.flight_log', 'state_sample', 'vertical_speed'): [('vertical_speed_m_s', 'convert', 'dm')],
    # 2-7 지상 여부
    ('android.app_log', 'FlightRevState', 'on_ground'): [('on_ground', 'convert', 'ground_lines')],
    ('ios.app_log', '飞机飞行状态变化', 'on_ground'): [('on_ground', 'convert', 'ground_flag')],
    # CAMLinux 카메라 로그: 줄 앞 시각에 시계 맞춤 줄의 날짜를 붙이고 9시간을 뺀다. pos는 북·동·아래 m라서 z의
    # 부호를 바꿔 북·동·위(NEU)로 저장한다.
    **{(profile, kind, 'raw_sample_time'): [('sample_time_utc_s', 'camera', None)]
       for profile in ('android.camlinux', 'ios.camlinux')
       for kind in ('uav_mode', 'shot_state', 'sync_state', 'mode_change', 'app_request')},
    **{(profile, 'shot_state', common): [(column, 'convert', how)]
       for profile in ('android.camlinux', 'ios.camlinux')
       for common, column, how in (('raw_position_x', 'position_x_m', 'number'),
                                   ('raw_position_y', 'position_y_m', 'number'),
                                   ('raw_position_z', 'position_z_m', 'negated'))},
    # 2-9 촬영물: the camera clock runs on UTC+09:00
    ('aircraft.media_db', 'media_info_row', 'media_starttime'): [('media_start_utc_s', 'convert', 'kst_ms')],
    ('aircraft.dcim_mp4', 'dcim_entry', 'media_endtime'): [('media_end_utc_s', 'convert', 'kst_calendar')],
    ('android.map_db', 'localfileitem_row', 'media_endtime'): [('media_end_utc_s', 'convert', 'kst_compact')],
    ('ios.app_log', 'file_list', 'media_endtime'): [('media_end_utc_s', 'convert', 'kst_compact')],
}
# 그대로 저장 rows of 2-7, 2-8 and 2-9: "profile kind: common fields".
DIRECT = '''
android.flight_replay flight_log_header: aircraft_sn
ios.flight_log flight_log_header: aircraft_sn app_version
android.app_log 手机型号: device_model
ios.app_log phoneType: device_model
android.dumpsys_package package_block: app_id
ios.container_metadata container_metadata: app_id
android.app_log App版本号: app_version
android.mmkv mmkv_entry: account_email
ios.preferences preference_property: account_email
android.app_log FlightRevState: raw_position_status flight_mode flight_state motor_state tracking_state
aircraft.probe_result remoteid_process: aircraft_sn
ios.app_log 点击飞机校准: flight_mode
ios.app_log flight_msg_0x020A_rx: flight_action
android.app_log FlightRevGps: raw_satellite_count
ios.flight_log state_sample: raw_satellite_count
ios.app_log 飞机飞行状态变化: flight_state
android.app_log CamRevVisionTarget: target_bbox
ios.app_log cam_msg_0xCC_rx: target_bbox
android.app_log WarningFragment: warning_event
ios.app_log 告警刷新: warning_event
android.app_log CameraKey: request_command request_parameters
ios.app_log cam_msg_0x68_tx: request_command request_parameters
android.app_log CamRevExecuteAIParam: request_result flight_task
ios.app_log cam_msg_0x68_rx: request_result
android.app_log CameraAiControl: command_state
android.app_log FlightRevFlyCtrl: flight_action
android.app_log FlightKey: request_command request_parameters
android.app_log CameraKey_录像: request_command request_parameters
android.app_log CamRevRecord: request_result
android.app_log CamRevHeartbeatNotify: command_state
android.app_log FlightRevRcValue: control_aileron control_elevator control_throttle control_rudder
aircraft.media_db media_info_row: media_id file_path media_type
aircraft.dcim_mp4 dcim_entry: file_name
android.map_db localfileitem_row: media_id file_name file_path media_type aircraft_model
ios.identifer_model media_record: media_id aircraft_model
ios.app_log GalleryData_file_name: file_name
ios.app_log file_list: file_path media_type
android.camlinux uav_mode: flight_substate
android.camlinux shot_state: target_detection_state
android.camlinux sync_state: tracking_state
android.camlinux mode_change: command_state
android.camlinux app_request: control_source
ios.camlinux uav_mode: flight_substate
ios.camlinux shot_state: target_detection_state
ios.camlinux sync_state: tracking_state
ios.camlinux mode_change: command_state
ios.camlinux app_request: control_source
'''
for _line in DIRECT.strip().splitlines():
    _head, _fields = _line.split(': ')
    _profile, _kind = _head.split(' ')
    for _common in _fields.split():
        ROWS[(_profile, _kind, _common)] = [(FINAL[_common].split('.')[1], 'direct', None)]

RANGE = {'latitude_deg': (-90, 90), 'longitude_deg': (-180, 180), 'log_elapsed_s': (0, None),
         'horizontal_speed_m_s': (0, None), 'yaw_deg': (-180, 180), 'media_start_utc_s': (0, None),
         'media_end_utc_s': (0, None)}
# 2-3 저장 대상 아님: both coordinates 0 means the source recorded no position.
ZERO_PAIR = {('aircraft.srt', 'state_sample'), ('android.app_log', 'FlightRevGps')}
# Basis of each converted column: (kind, unit, time basis of the column, coordinate frame, bound to one source
# file). A row has one time basis: where a UTC time stands next to an elapsed time the basis is the UTC one.
BASIS = {'latitude_deg': ('position', 'deg', None, 'WGS84', False),
         'longitude_deg': ('position', 'deg', None, 'WGS84', False),
         'height_m': ('height', 'm', None, None, True), 'log_elapsed_s': ('time', 's', 'relative', None, True),
         'boot_elapsed_s': ('time', 's', 'relative', None, True),
         'sample_time_utc_s': ('time', 's', 'UTC', None, True),
         'media_start_utc_s': ('time', 's', 'UTC', None, False), 'media_end_utc_s': ('time', 's', 'UTC', None, False),
         **{c: ('position', 'm', None, 'NEU', True) for c in ('position_x_m', 'position_y_m', 'position_z_m')}}
BASIS_LINK = {'time': 'time_basis_ref', 'position': 'pos_basis_ref', 'height': 'height_basis_ref'}
HEIGHT_REF = 'takeoff_relative'
KST_S = 9 * 3600            # the camera clock of the aircraft: UTC+09:00
TOLERANCE_S = 5             # FAT time of the MP4 against video start + last cue; first entry of a log file
                            # against the time in the name of the file
_KST = datetime.timezone(datetime.timedelta(hours=9))
# 앱 로그 항목 시각: entries of the same log file that tell the UTC offset of the phone clock.
#   Android: the app sends its calendar time and timeZone (hours) to the remote and the camera
#   iOS:     a request printed with the Unix time the app put into it
ZONE_ENTRIES = {'RemoterSyncBean': ('year', 'month', 'day', 'hour', 'minute', 'second'),
                'CameraDateTime': ('year', 'month', 'day', 'hour', 'min', 'second')}
ZONE_REQUEST = ('jsonExtra', 'timestamp')
QUARTER_S = 900             # UTC offsets are whole quarters of an hour
# CAMLinux 줄 시각: 맞춤 줄(clock_set)의 날짜를 붙인다. 맞춤 줄 전에는 파일 첫 줄이 파일 이름 시각과 5초 안일 때만
# 파일 이름의 날짜를 쓴다. 시계가 거꾸로 가서 새로 시작하면(clock_run) 다음 맞춤 줄까지 비운다. 맞춤 줄 바로 다음의
# 되돌아감이 맞춘 시각과 5초 안이면 그 맞춤 때문이다. 줄 시각은 날짜를 준 시각의 앞뒤 12시간 안에 있다고 보고, 자정을
# 넘으면 전날이나 다음 날이 된다.
CAMERA_CLOCK_RECORDS = ('clock_run', 'clock_set')
HALF_DAY_S = 12 * 3600


def _calendar(parts):
    if len(parts) == 6 and all(p.isdigit() and p.isascii() for p in parts):
        try:
            return Fraction(int(datetime.datetime(*map(int, parts), tzinfo=_KST).timestamp()))
        except ValueError:
            return None
    return None


def convert(how, raw):
    """Exact value of a 변환 row as a fraction, or None when the raw value is not in the form the row allows."""
    if how == 'decimal' and isinstance(raw, str):
        whole, dot, frac = raw.removeprefix('-').partition('.')
        if whole.isdigit() and whole.isascii() and (not dot or (frac.isdigit() and frac.isascii())):
            return Fraction(raw)
    elif how == 'metres' and isinstance(raw, str) and raw.endswith('m'):
        return convert('decimal', raw[:-1])
    elif how == 'speed' and isinstance(raw, str) and raw.endswith('m/s'):
        return convert('decimal', raw[:-3])
    elif how == 'e7' and type(raw) is int:
        return Fraction(raw, 10 ** 7)
    elif how == 'dm' and type(raw) is int:
        return Fraction(raw, 10)
    elif how == 'centi' and type(raw) is int:
        return Fraction(raw, 100)
    elif how == 'number' and type(raw) in (int, float) and raw == raw and abs(raw) != float('inf'):
        return Fraction(str(raw))
    elif how == 'negated' and type(raw) in (int, float) and raw == raw and abs(raw) != float('inf'):
        return -Fraction(str(raw))
    elif how == 'ms' and type(raw) is int:
        return Fraction(raw, 1000)
    elif how == 'kst_ms' and type(raw) is int:
        return Fraction(raw, 1000) - KST_S
    elif how == 'kst_calendar' and isinstance(raw, str) and len(raw) == 19 and (raw[4], raw[7], raw[10], raw[13],
                                                                              raw[16]) == ('-', '-', ' ', ':', ':'):
        return _calendar([raw[0:4], raw[5:7], raw[8:10], raw[11:13], raw[14:16], raw[17:19]])
    elif how == 'kst_compact' and isinstance(raw, str) and len(raw) == 14:
        return _calendar([raw[0:4], raw[4:6], raw[6:8], raw[8:10], raw[10:12], raw[12:14]])
    elif how == 'ground_lines' and isinstance(raw, list) and raw and all(isinstance(x, str) for x in raw):
        return Fraction(0 if any(x.strip() in AIRBORNE for x in raw) else 1)
    elif how == 'ground_flag' and type(raw) is bool:
        return Fraction(0 if raw else 1)
    elif how == 'wall_compact' and isinstance(raw, str) and len(raw) == 14 and raw.isdigit() and raw.isascii():
        try:
            return Fraction(int(datetime.datetime(int(raw[0:4]), *(int(raw[i:i + 2]) for i in range(4, 14, 2)),
                                                  tzinfo=datetime.timezone.utc).timestamp()))
        except ValueError:
            return None
    elif how == 'wall_ms' and isinstance(raw, str) and len(raw) == 23 and (
            raw[4], raw[7], raw[10], raw[13], raw[16], raw[19]) == ('-', '-', ' ', ':', ':', '.'):
        parts = [raw[0:4], raw[5:7], raw[8:10], raw[11:13], raw[14:16], raw[17:19], raw[20:23]]
        if all(p.isdigit() and p.isascii() for p in parts):
            try:
                whole = datetime.datetime(*map(int, parts[:6]), tzinfo=datetime.timezone.utc).timestamp()
            except ValueError:
                return None
            return Fraction(int(whole)) + Fraction(int(parts[6]), 1000)
    elif how == 'timecode' and isinstance(raw, str) and len(raw) == 12 and raw[2] == raw[5] == ':' and raw[8] == ',':
        parts = [raw[0:2], raw[3:5], raw[6:8], raw[9:12]]
        if all(p.isdigit() and p.isascii() for p in parts):
            h, m, s, ms = map(int, parts)
            if m < 60 and s < 60:
                return Fraction(h * 3600 + m * 60 + s) + Fraction(ms, 1000)
    return None


def rows_for(profile, kind, common):
    """[(table, column, 처리, argument)] of one mapped observation; None when the page has no row for it."""
    listed = ROWS.get((profile, kind, common))
    if listed is None:
        return None
    table = FINAL[common].split('.')[0]
    return [(table, c, how, arg) for c, how, arg in listed]


def _video(path, suffix):
    parts = [p for p in str(path).replace(chr(92), '/').split('/') if p]
    if len(parts) < 3 or not parts[-1].lower().endswith(suffix):
        return None
    return parts[-3].lower(), parts[-2].lower(), parts[-1][:-len(suffix)].lower()


def _present(d, path):
    for area in ('fields', 'captures'):
        for f in d['parsed_snapshot'][area]:
            if f['field_path'] == path and f['presence'] == 'present':
                return f['value']
    return None


def zone_of(d, kind):
    """UTC offset in seconds an entry tells for the clock of its log; None when it tells none."""
    wall = convert('wall_ms', _present(d, 'log_clock'))
    if wall is None:
        return None
    if kind == ZONE_REQUEST[0]:
        stamp = _present(d, ZONE_REQUEST[1])
        if type(stamp) is not int:
            return None
        offset = QUARTER_S * round((wall - stamp) / QUARTER_S)
        sent = stamp + offset
    else:
        parts = [_present(d, f'{kind}.{p}') for p in ZONE_ENTRIES[kind]]
        hours = _present(d, f'{kind}.timeZone')
        if any(type(p) is not int for p in parts + [hours]) \
                or (kind == 'CameraDateTime' and _present(d, 'CameraDateTime.timeZone1') != 0):
            return None
        try:
            sent = int(datetime.datetime(*parts, tzinfo=datetime.timezone.utc).timestamp())
        except ValueError:
            return None
        offset = hours * 3600
    if abs(wall - sent) > TOLERANCE_S or not -12 * 3600 <= offset <= 14 * 3600:
        return None
    return offset


class Anchors:
    """What a value takes from other records of the same input (section 1: 경과 시간(SRT) and 다중 시계).

    read() is given every line of the input once; video() and frame() then answer for one source file.
    """

    def __init__(self):
        self.start, self.end, self.cue = {}, {}, {}          # video -> ms / FAT text; subtitle file -> (video, last ms)
        self.header, self.first, self.last = {}, {}, {}      # flight file -> header ms, first tick, last tick
        self.headers, self.back = collections.Counter(), collections.Counter()
        self.zone = collections.defaultdict(set)             # app log file -> UTC offsets its entries tell
        self.name = collections.defaultdict(set)             # app log file -> (time in its name, first entry time)
        self.clock = collections.defaultdict(list)           # camera log file -> [(byte offset, kind, captures)]

    def read(self, d, file_ref, profile, kind):
        raw = {o['common_field']: o['raw_value'] for o in d['observations']}
        path = d['record_ref']['source']['member_path']
        if (profile, kind) == ('aircraft.media_db', 'media_info_row') and type(raw.get('media_starttime')) is int:
            video = _video(raw.get('file_path'), '.mp4')
            if video is not None:
                known = self.start.setdefault(video, raw['media_starttime'])
                if known is None or known != raw['media_starttime']:
                    self.start[video] = None
        elif (profile, kind) == ('aircraft.dcim_mp4', 'dcim_entry') and 'media_endtime' in raw:
            video = _video(path, '.mp4')
            if video is not None and self.end.setdefault(video, raw['media_endtime']) != raw['media_endtime']:
                self.end[video] = None
        elif (profile, kind) == ('aircraft.srt', 'state_sample'):
            video, ms = _video(path, '.srt'), convert('timecode', raw.get('raw_log_elapsed'))
            if video is not None and ms is not None:
                self.cue[file_ref] = (video, max(int(ms * 1000), self.cue.get(file_ref, (None, 0))[1]))
        elif profile in ('android.app_log', 'ios.app_log'):
            if d['record_ref']['record_kind'] == 'log_header_label' and _present(d, 'file_name_clock') is not None:
                self.name[file_ref].add((_present(d, 'file_name_clock'), _present(d, 'first_entry_clock')))
            if kind in ZONE_ENTRIES or kind == ZONE_REQUEST[0]:
                offset = zone_of(d, kind)
                if offset is not None:
                    self.zone[file_ref].add(offset)
        elif profile in ('android.camlinux', 'ios.camlinux'):
            if kind in CAMERA_CLOCK_RECORDS:
                caps = {p: _present(d, p) for p in ('time_prefix', 'file_name_clock', 'previous_time_prefix',
                                                    'set_time')}
                self.clock[file_ref].append((d['record_ref']['locator']['file_byte_start'], kind, caps))
        elif profile in ('android.flight_replay', 'ios.flight_log'):
            if kind == 'flight_log_header':
                self.headers[file_ref] += 1
                t = next((f['value'] for f in d['parsed_snapshot']['fields']
                          if f['field_path'] == 't' and f['presence'] == 'present'), None)
                if type(t) is int:
                    self.header.setdefault(file_ref, t)
            tick = raw.get('raw_sample_time') if kind == 'state_sample' else None
            if type(tick) is int:
                if file_ref in self.first and tick < self.last[file_ref]:
                    self.back[file_ref] += 1
                self.first.setdefault(file_ref, tick)
                self.last[file_ref] = tick

    def video(self, file_ref):
        """Start of the video of a subtitle file in ms of the camera clock; None when there is no usable one."""
        video, last = self.cue.get(file_ref, (None, None))
        start = self.start.get(video)
        if start is None:
            return None
        if video in self.end:
            fat = convert('kst_calendar', self.end[video])
            if fat is None or abs(fat + KST_S - Fraction(start + last, 1000)) > TOLERANCE_S:
                return None
        return start

    def entry(self, file_ref):
        """UTC offset in seconds of the clock of an app log file; None when its entries tell none or several."""
        offsets = self.zone.get(file_ref, ())
        return next(iter(offsets)) if len(offsets) == 1 else None

    def named(self, file_ref):
        """UTC offset in seconds for the time in the name of an app log file; None when the log tells no single
        offset or its first entry does not start within the tolerance of the time in the name."""
        offset, pairs = self.entry(file_ref), self.name.get(file_ref, ())
        if offset is None or len(pairs) != 1:
            return None
        (name, first), = pairs
        opened, started = convert('wall_compact', name), convert('wall_ms', first)
        if opened is None or started is None or abs(started - opened) > TOLERANCE_S:
            return None
        return offset

    def camera(self, file_ref, position, raw):
        """UTC seconds of a camera log line at this byte offset whose prefix is raw; None when the clock of that
        line has no date, False when raw is no time of day."""
        def day_s(text):
            if not isinstance(text, str) or len(text) != 12 or (text[2], text[5], text[8]) != (':', ':', ':'):
                return None
            h, m, s, ms = text[0:2], text[3:5], text[6:8], text[9:12]
            if not all(p.isdigit() and p.isascii() for p in (h, m, s, ms)) or int(h) > 23 or int(m) > 59 \
                    or int(s) > 59:
                return None
            return Fraction(int(h) * 3600 + int(m) * 60 + int(s)) + Fraction(int(ms), 1000)

        def fold(x):
            return (x + HALF_DAY_S) % (2 * HALF_DAY_S) - HALF_DAY_S

        line = day_s(raw)
        if line is None:
            return False
        date = set_at = None        # (start of the date as UTC-like seconds, time of day it was given at)
        for at, kind, caps in sorted(self.clock.get(file_ref, ()), key=lambda e: e[0]):
            if at > position:
                break
            now = day_s(caps['time_prefix'])
            if kind == 'clock_set':
                full = convert('wall_ms', (caps['set_time'] or '') + '.000')
                date = None if full is None else (full - full % 86400, full % 86400)
                set_at = date[1] if date is not None else None
            elif caps['previous_time_prefix'] is None:
                name = convert('wall_compact', caps['file_name_clock'])
                date = None if name is None or now is None or abs(fold(now - name % 86400)) > TOLERANCE_S \
                    else (name - name % 86400, name % 86400)
                set_at = None
            else:
                if set_at is None or now is None or abs(fold(now - set_at)) > TOLERANCE_S:
                    date = None
                set_at = None
        if date is None:
            return None
        start, given = date
        return start + given + fold(line - given) - KST_S

    def frame(self, file_ref):
        """(header time in ms, first tick) of a flight file; None when the file gives no usable pair."""
        if self.headers[file_ref] != 1 or file_ref not in self.header or file_ref not in self.first \
                or self.back[file_ref]:
            return None
        return self.header[file_ref], self.first[file_ref]


# Values of the two records the Notion Atom2 pages show as examples, computed by hand from their raw values.
#   PTSC_0014: media_info.time 1791992819124 ms -> 1791992819.124 - 32400 + 84.515
#   10.txt:    header t 1791953290518 ms, first tick 1791924490200097, tick of the frame 1791924651700224
EXAMPLES = {
    'aircraft-002': ('PTSC_0014.SRT', {'line_start': 677, 'line_end': 679}, {
        'time_position': {'log_elapsed_s': 84.515, 'sample_time_utc_s': 1791960503.639, 'latitude_deg': 37.220631,
                          'longitude_deg': 127.187675, 'height_m': 4.1, 'height_ref': 'takeoff_relative'},
        'behavior': {'horizontal_speed_m_s': 1.5, 'vertical_speed_m_s': 0.1}}),
    'ios-001': ('FlightLogFiles/1910F141510ETNHC4LRL/10.txt', {'frame_index': 2261, 'file_byte_offset': 95951}, {
        'time_position': {'sample_time_utc_s': 1791953452.018127, 'latitude_deg': 37.2206719,
                          'longitude_deg': 127.1875875, 'height_m': 2.6, 'height_ref': 'takeoff_relative'},
        'behavior': {'horizontal_speed_m_s': 0.1, 'vertical_speed_m_s': 0.0}}),
}
