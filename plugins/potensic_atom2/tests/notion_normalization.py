# Expected normalization, copied from Notion "정규화 규칙 정리(플러그인 3번)" (ATOM2 rows of 2-2 to 2-9,
# the column table of 4-3, the states of 3-1 / 3-2) and the object layout of Notion "JSONL 필드" 7-1.
# Kept apart from normalization/rules.py on purpose.
from fractions import Fraction

NORMALIZATION_KEYS = ['run_id', 'version', 'config_hash', 'status', 'bases', 'records', 'analysis_results', 'issues']
BASIS_KEYS = {'basis_ref', 'kind', 'key', 'unit', 'time_basis', 'coordinate_frame', 'reference_key',
              'anchor_record_ref', 'definition', 'uncertainty'}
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
#   convert: 변환 필요
#   hold:    기준 미확정 or 단위 미확정, or 변환 필요 whose required reference is not recorded
#   direct:  그대로 저장
ROWS = {
    # 2-2 시각과 경과시간
    ('aircraft.srt', 'state_sample', 'raw_log_elapsed'): [('log_elapsed_s', 'convert', 'timecode'),
                                                          ('sample_time_utc_s', 'hold', ANCHOR)],
    ('android.flight_replay', 'state_sample', 'raw_sample_time'): [('sample_time_utc_s', 'hold', ANCHOR)],
    ('ios.flight_log', 'state_sample', 'raw_sample_time'): [('sample_time_utc_s', 'hold', ANCHOR)],
    ('android.app_log', 'FlightRevRecord', 'raw_flight_elapsed'): [('flight_elapsed_s', 'hold', UNIT)],
    # 2-3 위도와 경도
    ('aircraft.srt', 'state_sample', 'raw_latitude'): [('latitude_deg', 'convert', 'decimal')],
    ('aircraft.srt', 'state_sample', 'raw_longitude'): [('longitude_deg', 'convert', 'decimal')],
    ('ios.flight_log', 'state_sample', 'raw_latitude'): [('latitude_deg', 'convert', 'e7')],
    ('ios.flight_log', 'state_sample', 'raw_longitude'): [('longitude_deg', 'convert', 'e7')],
    ('android.app_log', 'FlightRevGps', 'raw_latitude'): [('latitude_deg', 'direct', None)],
    ('android.app_log', 'FlightRevGps', 'raw_longitude'): [('longitude_deg', 'direct', None)],
    # 2-5 높이
    ('aircraft.srt', 'state_sample', 'raw_altitude'): [('height_m', 'convert', 'metres')],
    ('android.app_log', 'FlightRevGps', 'raw_altitude'): [('height_m', 'hold', HEIGHT_ORIGIN)],
    ('ios.flight_log', 'state_sample', 'raw_altitude'): [('height_m', 'convert', 'dm')],
    # 2-6 자세와 속도
    ('aircraft.srt', 'state_sample', 'horizontal_speed'): [('horizontal_speed_m_s', 'convert', 'speed')],
    ('aircraft.srt', 'state_sample', 'vertical_speed'): [('vertical_speed_m_s', 'convert', 'speed')],
    ('android.app_log', 'FlightRevGps', 'roll'): [('roll_deg', 'hold', UNIT)],
    ('android.app_log', 'FlightRevGps', 'pitch'): [('pitch_deg', 'hold', UNIT)],
    ('android.app_log', 'FlightRevGps', 'heading'): [('heading_deg', 'hold', UNIT)],
    ('android.app_log', 'FlightRevGps', 'horizontal_speed'): [('horizontal_speed_m_s', 'hold', UNIT)],
    ('android.app_log', 'FlightRevGps', 'vertical_speed'): [('vertical_speed_m_s', 'hold', UNIT)],
    ('android.app_log', 'FlightRevRecord', 'yaw'): [('yaw_deg', 'hold', UNIT)],
    ('ios.flight_log', 'state_sample', 'roll'): [('roll_deg', 'hold', UNIT)],
    ('ios.flight_log', 'state_sample', 'pitch'): [('pitch_deg', 'hold', UNIT)],
    ('ios.flight_log', 'state_sample', 'heading'): [('heading_deg', 'hold', UNIT)],
    ('ios.flight_log', 'state_sample', 'horizontal_speed'): [('horizontal_speed_m_s', 'hold', UNIT)],
    ('ios.flight_log', 'state_sample', 'vertical_speed'): [('vertical_speed_m_s', 'hold', UNIT)],
    # 2-9 촬영물
    ('aircraft.media_db', 'media_info_row', 'media_starttime'): [('media_start_utc_s', 'hold', TIME_BASIS)],
    ('aircraft.dcim_mp4', 'dcim_entry', 'media_endtime'): [('media_end_utc_s', 'hold', TIME_BASIS)],
    ('android.map_db', 'localfileitem_row', 'media_endtime'): [('media_end_utc_s', 'hold', TIME_BASIS)],
    ('ios.app_log', 'file_list', 'media_endtime'): [('media_end_utc_s', 'hold', TIME_BASIS)],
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
android.app_log FlightRevState: raw_position_status flight_mode flight_state
android.app_log FlightRevGps: raw_satellite_count
ios.flight_log state_sample: raw_satellite_count
ios.app_log 飞机飞行状态变化: flight_state
android.app_log CamRevVisionTarget: target_bbox
ios.app_log cam_msg_0xCC_rx: target_bbox
android.app_log WarningFragment: warning_event
ios.app_log 告警刷新: warning_event
android.app_log CameraKey: request_command request_parameters
ios.app_log cam_msg_0x68_tx: request_command request_parameters
android.app_log CamRevExecuteAIParam: request_result
ios.app_log cam_msg_0x68_rx: request_result
android.app_log CameraAiControl: command_state
android.app_log FlightRevFlyCtrl: flight_action
android.app_log FlightRevRcValue: control_aileron control_elevator control_throttle control_rudder
aircraft.media_db media_info_row: media_id file_path media_type
aircraft.dcim_mp4 dcim_entry: file_name
android.map_db localfileitem_row: media_id file_name file_path media_type
ios.identifer_model media_record: media_id
ios.app_log GalleryData_file_name: file_name
ios.app_log file_list: file_path media_type
'''
for _line in DIRECT.strip().splitlines():
    _head, _fields = _line.split(': ')
    _profile, _kind = _head.split(' ')
    for _common in _fields.split():
        ROWS[(_profile, _kind, _common)] = [(FINAL[_common].split('.')[1], 'direct', None)]

RANGE = {'latitude_deg': (-90, 90), 'longitude_deg': (-180, 180), 'log_elapsed_s': (0, None),
         'horizontal_speed_m_s': (0, None)}
# 2-3 저장 대상 아님: both coordinates 0 means the source recorded no position.
ZERO_PAIR = {('aircraft.srt', 'state_sample'), ('android.app_log', 'FlightRevGps')}
# Basis of each converted column: (kind, unit, time basis, coordinate frame, bound to one source file).
BASIS = {'latitude_deg': ('position', 'deg', None, 'WGS84', False),
         'longitude_deg': ('position', 'deg', None, 'WGS84', False),
         'height_m': ('height', 'm', None, None, True), 'log_elapsed_s': ('time', 's', 'relative', None, True)}
BASIS_LINK = {'time': 'time_basis_ref', 'position': 'pos_basis_ref', 'height': 'height_basis_ref'}
HEIGHT_REF = 'takeoff_relative'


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


# Values of the two records the Notion Atom2 pages show as examples, computed by hand from their raw values.
EXAMPLES = {
    'aircraft-002': ('PTSC_0014.SRT', {'line_start': 677, 'line_end': 679}, {
        'time_position': {'log_elapsed_s': 84.515, 'sample_time_utc_s': None, 'latitude_deg': 37.220631,
                          'longitude_deg': 127.187675, 'height_m': 4.1, 'height_ref': 'takeoff_relative'},
        'behavior': {'horizontal_speed_m_s': 1.5, 'vertical_speed_m_s': 0.1}}),
    'ios-001': ('FlightLogFiles/1910F141510ETNHC4LRL/10.txt', {'frame_index': 2261, 'file_byte_offset': 95951}, {
        'time_position': {'sample_time_utc_s': None, 'latitude_deg': 37.2206719, 'longitude_deg': 127.1875875,
                          'height_m': 2.6, 'height_ref': 'takeoff_relative'},
        'behavior': {'roll_deg': None, 'pitch_deg': None, 'heading_deg': None, 'horizontal_speed_m_s': None,
                     'vertical_speed_m_s': None}}),
}
