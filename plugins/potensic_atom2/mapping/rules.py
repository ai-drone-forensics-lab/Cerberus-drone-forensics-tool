# Atom2 mapping table: Notion "Atom2 > 2. 공통 항목 매핑 규칙" sections 2 (aircraft), 3 (Android), 4 (iOS).
# One MapRule per table row. The CAMLinux camera log is read from its .bin file (parsing/camlinux.py).
# rule_id / condition_id are built from the row position in the table because the table itself carries no ids.
from dataclasses import dataclass

MAPPING_VERSION = '0.10.0'


@dataclass(frozen=True)
class MapRule:
    profile: str                # parsing profile key
    kind: str                   # record kind, or message kind for app log records (the "행" column)
    common_field: str
    fields: tuple               # source field paths of the "필드" column
    keys: tuple = ()            # component names when several fields form one value
    hold: str | None = None     # reason of a 보류 row; such rows create no observation
    when: tuple | None = None   # (field_path, value) the row requires on the record
    optional: tuple = ()        # components the source writes only at times; the value then leaves them out

    @property
    def condition_id(self):
        return f'atom2.{self.profile}.{self.kind}'

    @property
    def rule_id(self):
        return f'{self.condition_id}.{self.common_field}'


def _r(profile, kind, common_field, *fields, **kw):
    return MapRule(profile, kind, common_field, tuple(fields), **kw)


_GPS, _RC, _REC = 'FlightRevGps.', 'FlightRevRcValue.', 'FlightRevRecord.'
_BOX_A = 'CamRevVisionTarget.trackTarget.bboxes[].'
_BOX_KEYS = ('x', 'y', 'width', 'height')

RULES = (
    # ---- 2. 기체 ----
    # the RemoteID argument is the serial number in the headers of the phone flight files of the same aircraft
    _r('aircraft.probe_result', 'remoteid_process', 'aircraft_sn', 'remoteid_arg'),
    _r('aircraft.srt', 'state_sample', 'raw_log_elapsed', 'cue_start'),
    _r('aircraft.srt', 'state_sample', 'raw_latitude', 'gps_lat'),
    _r('aircraft.srt', 'state_sample', 'raw_longitude', 'gps_lng'),
    _r('aircraft.srt', 'state_sample', 'raw_altitude', 'H'),
    _r('aircraft.srt', 'state_sample', 'horizontal_speed', 'DS'),
    _r('aircraft.srt', 'state_sample', 'vertical_speed', 'HS'),
    _r('aircraft.media_db', 'media_info_row', 'media_id', 'key'),
    _r('aircraft.media_db', 'media_info_row', 'file_path', 'path'),
    _r('aircraft.media_db', 'media_info_row', 'media_type', 'mtype'),
    _r('aircraft.media_db', 'media_info_row', 'media_starttime', 'time'),
    _r('aircraft.dcim_mp4', 'dcim_entry', 'file_name', 'file_name'),
    _r('aircraft.dcim_mp4', 'dcim_entry', 'media_endtime', 'mtime'),

    # ---- 3. Android ----
    _r('android.flight_replay', 'flight_log_header', 'aircraft_sn', 'dsn'),
    _r('android.flight_replay', 'flight_log_header', 'raw_sample_time', 't'),
    _r('android.flight_replay', 'state_sample', 'raw_sample_time', 'tick_raw'),
    _r('android.app_log', '手机型号', 'device_model', '手机型号'),
    _r('android.app_log', 'App版本号', 'app_version', 'App版本号'),
    _r('android.app_log', 'FlightRevGps', 'raw_latitude', _GPS + 'lat'),
    _r('android.app_log', 'FlightRevGps', 'raw_longitude', _GPS + 'lng'),
    # the height above the takeoff point; altitude (mm above mean sea level) is left unmapped
    _r('android.app_log', 'FlightRevGps', 'raw_altitude', _GPS + 'verticalDistance'),
    _r('android.app_log', 'FlightRevGps', 'raw_satellite_count', _GPS + 'satellitesNum'),
    _r('android.app_log', 'FlightRevGps', 'roll', _GPS + 'angleOfRoll'),
    _r('android.app_log', 'FlightRevGps', 'pitch', _GPS + 'angleOfPitch'),
    _r('android.app_log', 'FlightRevGps', 'heading', _GPS + 'directToNorth'),
    _r('android.app_log', 'FlightRevGps', 'horizontal_speed', _GPS + 'horizontalSpeed'),
    _r('android.app_log', 'FlightRevGps', 'vertical_speed', _GPS + 'verticalSpeed'),
    _r('android.app_log', 'FlightRevRcValue', 'control_aileron', _RC + 'rightRockerLeftRight'),
    _r('android.app_log', 'FlightRevRcValue', 'control_elevator', _RC + 'rightRockerUpDown'),
    _r('android.app_log', 'FlightRevRcValue', 'control_throttle', _RC + 'leftRockerUpDown'),
    _r('android.app_log', 'FlightRevRcValue', 'control_rudder', _RC + 'leftRockerLeftRight'),
    _r('android.app_log', 'FlightRevRecord', 'raw_flight_elapsed', _REC + 'singleFlightDuration'),
    _r('android.app_log', 'FlightRevRecord', 'yaw', _REC + 'yaw'),
    # ms counter of the aircraft from power-on: the end of the flight the entry reports (now, while it flies)
    _r('android.app_log', 'FlightRevRecord', 'raw_boot_elapsed', _REC + 'singleFlightEndTime'),
    _r('android.app_log', 'FlightRevState', 'raw_position_status', 'position_text'),
    _r('android.app_log', 'FlightRevState', 'flight_mode', 'mode_text'),
    _r('android.app_log', 'FlightRevState', 'flight_state', 'flight_text'),
    # the lines the entry shows tell whether the aircraft is off the ground; normalization reads them
    _r('android.app_log', 'FlightRevState', 'on_ground', 'display_lines'),
    _r('android.app_log', 'FlightRevState', 'motor_state', 'unlock_text'),
    _r('android.app_log', 'FlightRevState', 'tracking_state', 'ai_text'),
    _r('android.app_log', 'CamRevVisionTarget', 'target_bbox', *(_BOX_A + k for k in _BOX_KEYS), keys=_BOX_KEYS),
    _r('android.app_log', 'WarningFragment', 'warning_event', 'code', when=('action', '添加告警')),
    _r('android.app_log', 'CameraKey', 'request_command', 'CameraKey'),
    _r('android.app_log', 'CameraKey', 'request_parameters', 'ExecuteAIParam.executeType.code',
       'ExecuteAIParam.executeType.param', 'ExecuteAIParam.param1', 'ExecuteAIParam.param2',
       keys=('executeType.code', 'executeType.param', 'param1', 'param2')),
    _r('android.app_log', 'CamRevExecuteAIParam', 'request_result', 'CamRevExecuteAIParam.isSuccess'),
    _r('android.app_log', 'CameraAiControl', 'command_state', 'ai_state_0', 'ai_state_1',
       keys=('ai_state_0', 'ai_state_1')),
    _r('android.app_log', 'FlightRevFlyCtrl', 'flight_action', 'FlightRevFlyCtrl.ctrl'),
    # the flight control command the app sends (TAKEOFF, LAND, ...); FlightRevFlyCtrl reports the same control back
    _r('android.app_log', 'FlightKey', 'request_command', 'FlightKey'),
    _r('android.app_log', 'FlightKey', 'request_parameters', 'key_value'),
    # the video recording command the app sends (1 start, 0 stop) and the answer of the camera
    _r('android.app_log', 'CameraKey_录像', 'request_command', 'CameraKey'),
    _r('android.app_log', 'CameraKey_录像', 'request_parameters', 'key_value'),
    _r('android.app_log', 'CamRevRecord', 'request_result', 'CamRevRecord.isStart', 'record_result',
       keys=('isStart', 'result')),
    # the mode of every heartbeat of the camera (录像) and the state it names only while it records (RECORDING):
    # the runs start after a start command, and the first heartbeat without the state follows a stop command
    _r('android.app_log', 'CamRevHeartbeatNotify', 'command_state', 'cur模式', 'camera_state',
       keys=('cur模式', '相机状态'), optional=('camera_state',)),
    # the AI task the camera answered as started; a selection in the UI is not always sent
    _r('android.app_log', 'CamRevExecuteAIParam', 'flight_task', 'CamRevExecuteAIParam.shortVideoParam.executeType.code',
       'CamRevExecuteAIParam.shortVideoParam.executeType.param', keys=('executeType.code', 'executeType.param'),
       when=('CamRevExecuteAIParam.isSuccess', True)),
    # the calendar time an entry starts with, on the rows of timestamped entries
    *(_r('android.app_log', kind, 'raw_sample_time', 'log_clock') for kind in (
        'FlightRevGps', 'FlightRevRcValue', 'FlightRevRecord', 'FlightRevState', 'CamRevVisionTarget',
        'CameraKey', 'CamRevExecuteAIParam', 'CameraAiControl', 'FlightRevFlyCtrl', 'FlightKey', 'CameraKey_录像',
        'CamRevRecord', 'CamRevHeartbeatNotify')),
    _r('android.app_log', 'WarningFragment', 'raw_sample_time', 'log_clock', when=('action', '添加告警')),
    # the lines above the first entry carry no time: the calendar time in the name of the log file
    *(_r('android.app_log', kind, 'raw_sample_time', 'file_name_clock') for kind in ('手机型号', 'App版本号')),
    _r('android.map_db', 'localfileitem_row', 'media_id', 'localfileitem.id'),
    _r('android.map_db', 'localfileitem_row', 'file_name', 'localfileitem.oldname'),
    _r('android.map_db', 'localfileitem_row', 'file_path', 'localfileitem.localabspath'),
    _r('android.map_db', 'localfileitem_row', 'media_type', 'localfileitem.mediatype'),
    _r('android.map_db', 'localfileitem_row', 'media_endtime', 'localfileitem.capturetime'),
    _r('android.map_db', 'localfileitem_row', 'aircraft_model', 'localfileitem.makermodel'),
    _r('android.mmkv', 'mmkv_entry', 'account_email', 'key_login_account'),
    _r('android.dumpsys_package', 'package_block', 'app_id', 'Package'),

    # ---- 4. iOS ----
    _r('ios.flight_log', 'flight_log_header', 'aircraft_sn', 'dsn'),
    _r('ios.flight_log', 'flight_log_header', 'app_version', 'av'),
    _r('ios.flight_log', 'flight_log_header', 'raw_sample_time', 't'),
    _r('ios.flight_log', 'state_sample', 'raw_sample_time', 'sample_tick_us'),
    _r('ios.flight_log', 'state_sample', 'raw_latitude', 'latitude_raw'),
    _r('ios.flight_log', 'state_sample', 'raw_longitude', 'longitude_raw'),
    _r('ios.flight_log', 'state_sample', 'raw_altitude', 'relative_height_raw'),
    _r('ios.flight_log', 'state_sample', 'raw_satellite_count', 'satellites_raw'),
    _r('ios.flight_log', 'state_sample', 'roll', 'roll_raw'),
    _r('ios.flight_log', 'state_sample', 'pitch', 'pitch_raw'),
    _r('ios.flight_log', 'state_sample', 'heading', 'heading_raw'),
    _r('ios.flight_log', 'state_sample', 'horizontal_speed', 'horizontal_speed_raw'),
    _r('ios.flight_log', 'state_sample', 'vertical_speed', 'vertical_speed_raw'),
    _r('ios.app_log', 'phoneType', 'device_model', 'phoneType'),
    _r('ios.app_log', '飞机飞行状态变化', 'flight_state', 'raw_state_bool'),
    _r('ios.app_log', '飞机飞行状态变化', 'on_ground', 'raw_state_bool'),
    _r('ios.app_log', '告警刷新', 'warning_event', 'text'),
    _r('ios.app_log', 'cam_msg_0x68_tx', 'request_command', 'msgID'),
    _r('ios.app_log', 'cam_msg_0x68_tx', 'request_parameters', 'mode_code', 'parameter0', 'parameter1',
       keys=('mode_code', 'parameter0', 'parameter1')),
    _r('ios.app_log', 'cam_msg_0x68_rx', 'request_result', 'result_code', 'mode_code',
       keys=('result_code', 'mode_code')),
    _r('ios.app_log', 'cam_msg_0xCC_rx', 'target_bbox', *('bboxes[].' + k for k in _BOX_KEYS), keys=_BOX_KEYS),
    *(_r('ios.app_log', kind, 'raw_sample_time', 'log_clock') for kind in (
        'phoneType', '飞机飞行状态变化', '告警刷新', 'cam_msg_0x68_tx', 'cam_msg_0x68_rx', 'cam_msg_0xCC_rx',
        'file_list', 'GalleryData_file_name')),
    _r('ios.app_log', 'file_list', 'file_path', 'file_list[].filepath'),
    _r('ios.app_log', 'file_list', 'media_type', 'file_list[].mediatype'),
    _r('ios.app_log', 'file_list', 'media_endtime', 'file_list[].timeinfo'),
    _r('ios.app_log', 'GalleryData_file_name', 'file_name', 'file_basename'),
    _r('ios.app_log', '点击飞机校准', 'flight_mode', 'fly_mode_item'),
    # subMsgID 4 carries the takeoff (fifth body byte 1) and landing (3) commands sent before the flight state changes
    _r('ios.app_log', 'flight_msg_0x020A_rx', 'flight_action', 'subMsgID', 'body', keys=('subMsgID', 'body'),
       when=('subMsgID', '4')),
    _r('ios.preferences', 'preference_property', 'account_email', 'accountUserInfo.mail'),
    _r('ios.container_metadata', 'container_metadata', 'app_id', 'MCMMetadataIdentifier'),
    _r('ios.identifer_model', 'media_record', 'media_id', 'identifer'),
    # the maker and model the camera of the aircraft writes into its media
    _r('ios.identifer_model', 'media_record', 'aircraft_model', 'makermodel'),
)


def _camera_rows(profile):
    """Rows of the CAMLinux camera log, the same on both phones. The camera writes these structures while a
    Quick Shot runs; the evidence of each row is in the README (mapping section)."""
    rows = []
    for kind, pairs in (
        ('uav_mode', (('flight_substate', ('mode',)),)),
        # pos is the aircraft in metres north, east and down of a local origin
        ('shot_state', (('raw_position_x', ('x',)), ('raw_position_y', ('y',)), ('raw_position_z', ('z',)),
                        # trk is 1 exactly when the box has a size, 0 when it is 0 x 0 (target lost)
                        ('target_detection_state', ('trk',)))),
        # the Quick Shot mode the flight controller confirms: 9 tracking the selected target, 6 the shot running
        ('sync_state', (('tracking_state', ('mode',)),)),
        # the camera switches its Quick Shot mode on a request of the app
        ('mode_change', (('command_state', ('before', 'after')),)),
        # the camera names the app as the sender of the request it received
        ('app_request', (('control_source', ('sender',)),)),
    ):
        for common, fields in pairs:
            rows.append(_r(profile, kind, common, *fields, keys=fields if len(fields) > 1 else ()))
        rows.append(_r(profile, kind, 'raw_sample_time', 'time_prefix'))
    return tuple(rows)


# ---- 3·4. CAMLinux (Android files/FlightLog, iOS Documents/FCFPVLogsFiles) ----
RULES += _camera_rows('android.camlinux') + _camera_rows('ios.camlinux')

BY_KIND = {}
for _rule in RULES:
    BY_KIND.setdefault((_rule.profile, _rule.kind), []).append(_rule)
