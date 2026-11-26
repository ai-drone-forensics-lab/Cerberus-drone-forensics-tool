# Expected COMMON storage, copied from Notion "JSONL과 COMMON DB 대응표" (JSON path of each column and the
# 공통항목별 실제 최종값 저장 위치 table), "COMMON DB" (column meaning), "정규화 규칙 정리(플러그인 3번)" 2-8, 3-1,
# 3-5, 3-6, 4-2 and 6-7, and the integrated spec 9.5 (문자열 컬럼에 저장하는 참/거짓과 묶음 값). Kept apart from
# loading/rules.py on purpose.

# 공통항목별 실제 최종값 저장 위치: final type of each value column. JSON columns hold one serialised JSON value.
COLUMN_TYPE = dict(line.split() for line in '''
aircraft.serial_number TEXT
aircraft.model TEXT
device.model TEXT
time_position.sample_time_utc_s REAL
time_position.boot_elapsed_s REAL
time_position.flight_elapsed_s REAL
time_position.log_elapsed_s REAL
time_position.latitude_deg REAL
time_position.longitude_deg REAL
time_position.height_m REAL
time_position.height_ref TEXT
time_position.position_x_m REAL
time_position.position_y_m REAL
time_position.position_z_m REAL
time_position.position_status TEXT
time_position.satellite_count INTEGER
behavior.flight_mode TEXT
behavior.flight_state TEXT
behavior.flight_substate TEXT
behavior.flight_task TEXT
behavior.motor_state TEXT
behavior.on_ground INTEGER
behavior.roll_deg REAL
behavior.pitch_deg REAL
behavior.yaw_deg REAL
behavior.heading_deg REAL
behavior.horizontal_speed_m_s REAL
behavior.vertical_speed_m_s REAL
behavior.velocity_x_m_s REAL
behavior.velocity_y_m_s REAL
behavior.velocity_z_m_s REAL
behavior.motor_rpm_json JSON
behavior.tracking_state TEXT
behavior.target_detection_state TEXT
behavior.target_bbox_json JSON
behavior.warning_events_json JSON
control.request_command TEXT
control.request_parameters_json JSON
control.request_result TEXT
control.command_state TEXT
control.flight_action TEXT
control.control_source TEXT
control.control_aileron REAL
control.control_elevator REAL
control.control_throttle REAL
control.control_rudder REAL
control.manual_control_enabled INTEGER
control.gesture_control_available INTEGER
media.media_id TEXT
media.file_name TEXT
media.file_path TEXT
media.media_type TEXT
media.media_start_utc_s REAL
media.media_end_utc_s REAL
app_info.app_id TEXT
app_info.app_version TEXT
app_info.account_email TEXT
'''.strip().splitlines())

RESULT_TABLES = ['aircraft', 'device', 'time_position', 'behavior', 'control', 'media', 'app_info']
# 3-6: 결과 테이블이 허용하는 links 항목 -> DB column.
BASIS_COLUMN = {'time_basis_ref': 'time_basis_id', 'pos_basis_ref': 'pos_basis_id',
                'height_basis_ref': 'height_basis_id'}
QUALITY_KEYS = {'status', 'unit', 'time_basis', 'coordinate_frame', 'basis_refs', 'rule_id', 'source_refs',
                'context', 'reason_code'}

# 3-1: a value loaded as mapped is valid when the column is a final quantity (6-7: 십진도 위경도, 정수 개수) and
# preserved when it keeps an identifier, code or composition of the source.
# The values of the type1 frame the app decoded (degrees, m/s) and the flight seconds of FlightRevRecord are
# final quantities as well (Atom2 3번: 원래 값이 공통 기준과 같은 형식이면 변환하지 않고 직접 적재한다).
DIRECT_VALID = {'latitude_deg': ('deg', 'WGS84'), 'longitude_deg': ('deg', 'WGS84'), 'satellite_count': (None, None),
                'roll_deg': ('deg', None), 'pitch_deg': ('deg', None), 'heading_deg': ('deg', None),
                'horizontal_speed_m_s': ('m/s', None), 'vertical_speed_m_s': ('m/s', None),
                'flight_elapsed_s': ('s', None)}
# 3-6: an elapsed time loaded as mapped needs its time basis: column -> (time basis, basis name, origin kind).
DIRECT_TIME = {'flight_elapsed_s': ('relative', 'flight_elapsed', 'flight_start')}
# 6-7: satellite counts are integers of 0 or more.
MINIMUM = {'satellite_count': 0}

# 2-8: event_role of the control columns (request, response, command_state, control_input); flight_action is the
# action role of the COMMON trigger list.
EVENT_ROLE = {'request_command': 'request', 'request_parameters_json': 'request', 'request_result': 'response',
              'command_state': 'command_state', 'flight_action': 'action', 'control_aileron': 'control_input',
              'control_elevator': 'control_input', 'control_throttle': 'control_input',
              'control_rudder': 'control_input'}

# 통합 명세 9.5: 문자열 하나를 받는 컬럼에 가는 참/거짓은 1과 0, 묶음 값은 원천 필드 이름을 키로 하는 JSON 객체
# 하나(키 이름순, 공백 없음). 그대로 저장 rows of the Atom2 mapping table whose value takes one of the two forms.
TEXT_FORMS = {
    ('android.app_log', 'CamRevExecuteAIParam', 'request_result'): 'boolean',
    ('android.app_log', 'CameraAiControl', 'command_state'): 'grouped',
    ('ios.app_log', '飞机飞行状态变化', 'flight_state'): 'boolean',
    ('ios.app_log', 'cam_msg_0x68_rx', 'request_result'): 'grouped',
    ('android.app_log', 'CamRevExecuteAIParam', 'flight_task'): 'grouped',
    ('android.app_log', 'CamRevRecord', 'request_result'): 'grouped',
    ('android.app_log', 'CamRevHeartbeatNotify', 'command_state'): 'grouped',
    ('ios.app_log', 'flight_msg_0x020A_rx', 'flight_action'): 'grouped',
    ('android.camlinux', 'mode_change', 'command_state'): 'grouped',
    ('ios.camlinux', 'mode_change', 'command_state'): 'grouped',
}
# 통합 명세 9.5와 COMMON 0004: columns whose form the DB checks, and texts it must reject there. behavior.flight_task
# and control.flight_action take the forms too (rows above) but are not checked by the DB.
FORM_CHECKED = {'behavior': ['flight_state'], 'control': ['request_result', 'command_state']}
OUT_OF_FORM = ['true', 'false', 'True', '{broken', '{a=1}']
COMMON_VERSION = 5          # COMMON 0005 (좌표계 GNSS_NATIVE, SOURCE_LOCAL 추가)까지 적용한 DB

# 대응표: JSON path inside common_run.source_manifest_json -> where the value comes from.
FILE_PATHS = {'source_file': 'source_file', 'sha256': 'source_sha256', 'container_path': 'container_path',
              'container_sha256': 'container_sha256', 'original_internal_path': 'member_path',
              'member_sha256': 'member_sha256'}                      # files.<file id>.<key>: record_ref.source.<value>
HANDOFF_PATHS = {'schema_version': 'schema_version', 'mapped_run_id': 'run_id', 'model': 'model',
                 'profile_id': 'profile_id', 'profile_revision': 'profile_revision',
                 'parser_version': 'parser_version', 'mapping_version': 'mapping_version'}     # top-level fields
# 대응표: keys of source_record.record_locator taken from record_ref when they are known.
LOCATOR_OPTIONAL = ['structure', 'session_id', 'boot_id', 'schema_hash', 'snapshot_id', 'snapshot']

RUN_STATUS = {'RUNNING', 'SUCCEEDED', 'PARTIAL', 'FAILED', 'CANCELLED', 'INTERRUPTED'}
ERROR_KEYS = {'code', 'message', 'module', 'occurred_at', 'details'}


class NoForm:
    """Marks a value the rules give no storage form for."""


def stored(table, column, raw):
    """Storage form of a value loaded as mapped: the DB value, or NoForm."""
    kind = COLUMN_TYPE[f'{table}.{column}']
    number = type(raw) in (int, float)
    if kind == 'JSON':
        return ('json', raw)
    if kind == 'TEXT':
        if type(raw) is str:
            return raw
        if type(raw) is bool:
            return '1' if raw else '0'                          # 9.5: 참은 1, 거짓은 0
        if type(raw) is dict and raw:
            return ('json', raw)                                # 9.5: JSON 객체 하나, JSON 컬럼과 같은 직렬화
        return str(raw) if type(raw) is int else NoForm        # COMMON DB media_id: 숫자 식별자는 정확한 십진 문자열
    if kind == 'REAL':
        return float(raw) if number else NoForm
    if kind == 'INTEGER':
        return raw if type(raw) is int and raw >= MINIMUM.get(column, raw) else NoForm
    return NoForm
