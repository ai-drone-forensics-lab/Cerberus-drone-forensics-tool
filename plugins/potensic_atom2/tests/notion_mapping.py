# Expected mapping, copied row by row from Notion "Atom2 > 2. 공통 항목 매핑 규칙" (2. 기체, 3. Android, 4. iOS),
# and the JSONL contract values of Notion "JSONL 필드". Kept apart from mapping/rules.py on purpose.
#
# Row: (profile, kind of the "행" column, "필드" column, common field, 처리). 처리 is None for 넣음, otherwise the
# 보류 text. Several fields in one row form one value; the names after '=' are the component names.

COMMON_FIELDS = (
    'aircraft_sn aircraft_model device_model raw_sample_time raw_boot_elapsed raw_flight_elapsed raw_log_elapsed raw_latitude '
    'raw_longitude raw_altitude raw_position_x raw_position_y raw_position_z raw_position_status '
    'raw_satellite_count flight_mode flight_state flight_substate flight_task motor_state on_ground roll pitch yaw '
    'heading horizontal_speed vertical_speed velocity_x velocity_y velocity_z motor_rpm tracking_state '
    'target_detection_state target_bbox warning_event request_command request_parameters request_result '
    'command_state flight_action control_source control_aileron control_elevator control_throttle control_rudder '
    'manual_control_enabled gesture_control_available media_id file_name file_path media_type media_starttime '
    'media_endtime app_id app_version account_email').split()

TOP_KEYS = ['schema_version', 'run_id', 'record_seq', 'manufacturer', 'model', 'platform', 'profile_id',
            'profile_revision', 'parser_version', 'mapping_version', 'record_ref', 'parsed_snapshot', 'observations',
            'analysis_observations', 'mapping_status', 'issues', 'normalization']
OBSERVATION_KEYS = {'observation_id', 'common_field', 'role', 'mapping_rule_id', 'mapping_condition_id',
                    'mapping_status', 'presence', 'raw_type', 'raw_value_encoding', 'raw_value', 'source_fields',
                    'source_semantics', 'context_refs'}
ISSUE_KEYS = {'issue_id', 'stage', 'code', 'severity', 'message', 'record_id', 'field_path', 'locator', 'rule_id',
              'cause_issue_ids'}
ISSUE_OPTIONAL = {'parent_ref', 'array_index', 'observation_id'}
RECORD_STATUS = {'mapped', 'partial', 'unmapped', 'error', 'upstream_error'}
SCHEMA_VERSION = 'cerberus.mapped.v4'

A = 'aircraft'
ROWS = {
    'aircraft': [
        ('aircraft.probe_result', 'remoteid_process', 'remoteid_arg', 'aircraft_sn', None),
        ('aircraft.srt', 'state_sample', 'cue_start', 'raw_log_elapsed', None),
        ('aircraft.srt', 'state_sample', 'gps_lat', 'raw_latitude', None),
        ('aircraft.srt', 'state_sample', 'gps_lng', 'raw_longitude', None),
        ('aircraft.srt', 'state_sample', 'H', 'raw_altitude', None),
        ('aircraft.srt', 'state_sample', 'DS', 'horizontal_speed', None),
        ('aircraft.srt', 'state_sample', 'HS', 'vertical_speed', None),
        ('aircraft.media_db', 'media_info_row', 'key', 'media_id', None),
        ('aircraft.media_db', 'media_info_row', 'path', 'file_path', None),
        ('aircraft.media_db', 'media_info_row', 'mtype', 'media_type', None),
        ('aircraft.media_db', 'media_info_row', 'time', 'media_starttime', None),
        ('aircraft.dcim_mp4', 'dcim_entry', 'file_name', 'file_name', None),
        ('aircraft.dcim_mp4', 'dcim_entry', 'mtime', 'media_endtime', None),
    ],
    'android': [
        ('android.flight_replay', 'flight_log_header', 'dsn', 'aircraft_sn', None),
        ('android.flight_replay', 'flight_log_header', 't', 'raw_sample_time', None),
        ('android.flight_replay', 'state_sample', 'tick_raw', 'raw_sample_time', None),
        ('android.app_log', '手机型号', '手机型号', 'device_model', None),
        ('android.app_log', 'App版本号', 'App版本号', 'app_version', None),
        ('android.app_log', 'FlightRevGps', 'FlightRevGps.lat', 'raw_latitude', None),
        ('android.app_log', 'FlightRevGps', 'FlightRevGps.lng', 'raw_longitude', None),
        ('android.app_log', 'FlightRevGps', 'FlightRevGps.verticalDistance', 'raw_altitude', None),
        ('android.app_log', 'FlightRevGps', 'FlightRevGps.satellitesNum', 'raw_satellite_count', None),
        ('android.app_log', 'FlightRevGps', 'FlightRevGps.angleOfRoll', 'roll', None),
        ('android.app_log', 'FlightRevGps', 'FlightRevGps.angleOfPitch', 'pitch', None),
        ('android.app_log', 'FlightRevGps', 'FlightRevGps.directToNorth', 'heading', None),
        ('android.app_log', 'FlightRevGps', 'FlightRevGps.horizontalSpeed', 'horizontal_speed', None),
        ('android.app_log', 'FlightRevGps', 'FlightRevGps.verticalSpeed', 'vertical_speed', None),
        ('android.app_log', 'FlightRevRcValue', 'FlightRevRcValue.rightRockerLeftRight', 'control_aileron', None),
        ('android.app_log', 'FlightRevRcValue', 'FlightRevRcValue.rightRockerUpDown', 'control_elevator', None),
        ('android.app_log', 'FlightRevRcValue', 'FlightRevRcValue.leftRockerUpDown', 'control_throttle', None),
        ('android.app_log', 'FlightRevRcValue', 'FlightRevRcValue.leftRockerLeftRight', 'control_rudder', None),
        ('android.app_log', 'FlightRevRecord', 'FlightRevRecord.singleFlightDuration', 'raw_flight_elapsed', None),
        ('android.app_log', 'FlightRevRecord', 'FlightRevRecord.yaw', 'yaw', None),
        ('android.app_log', 'FlightRevRecord', 'FlightRevRecord.singleFlightEndTime', 'raw_boot_elapsed', None),
        ('android.app_log', 'FlightRevState', 'position_text', 'raw_position_status', None),
        ('android.app_log', 'FlightRevState', 'mode_text', 'flight_mode', None),
        ('android.app_log', 'FlightRevState', 'flight_text', 'flight_state', None),
        ('android.app_log', 'FlightRevState', 'display_lines', 'on_ground', None),
        ('android.app_log', 'FlightRevState', 'unlock_text', 'motor_state', None),
        ('android.app_log', 'FlightRevState', 'ai_text', 'tracking_state', None),
        ('android.app_log', 'CamRevVisionTarget',
         'CamRevVisionTarget.trackTarget.bboxes[].x=x, CamRevVisionTarget.trackTarget.bboxes[].y=y, '
         'CamRevVisionTarget.trackTarget.bboxes[].width=width, CamRevVisionTarget.trackTarget.bboxes[].height=height',
         'target_bbox', None),
        ('android.app_log', 'WarningFragment', 'code', 'warning_event', None),
        ('android.app_log', 'CameraKey', 'CameraKey', 'request_command', None),
        ('android.app_log', 'CameraKey',
         'ExecuteAIParam.executeType.code=executeType.code, ExecuteAIParam.executeType.param=executeType.param, '
         'ExecuteAIParam.param1=param1, ExecuteAIParam.param2=param2', 'request_parameters', None),
        ('android.app_log', 'CamRevExecuteAIParam', 'CamRevExecuteAIParam.isSuccess', 'request_result', None),
        ('android.app_log', 'CameraAiControl', 'ai_state_0=ai_state_0, ai_state_1=ai_state_1', 'command_state', None),
        ('android.app_log', 'FlightRevFlyCtrl', 'FlightRevFlyCtrl.ctrl', 'flight_action', None),
        ('android.app_log', 'FlightKey', 'FlightKey', 'request_command', None),
        ('android.app_log', 'FlightKey', 'key_value', 'request_parameters', None),
        ('android.app_log', 'CameraKey_录像', 'CameraKey', 'request_command', None),
        ('android.app_log', 'CameraKey_录像', 'key_value', 'request_parameters', None),
        ('android.app_log', 'CamRevRecord', 'CamRevRecord.isStart=isStart, record_result=result', 'request_result',
         None),
        ('android.app_log', 'CamRevHeartbeatNotify', 'cur模式=cur模式, camera_state=相机状态(있을 때만)', 'command_state', None),
        ('android.app_log', 'CamRevExecuteAIParam',
         'CamRevExecuteAIParam.shortVideoParam.executeType.code=executeType.code, '
         'CamRevExecuteAIParam.shortVideoParam.executeType.param=executeType.param', 'flight_task', None),
        # 항목 첫 줄 앞의 시각(log_clock)
        ('android.app_log', 'FlightRevGps', 'log_clock', 'raw_sample_time', None),
        ('android.app_log', 'FlightRevRcValue', 'log_clock', 'raw_sample_time', None),
        ('android.app_log', 'FlightRevRecord', 'log_clock', 'raw_sample_time', None),
        ('android.app_log', 'FlightRevState', 'log_clock', 'raw_sample_time', None),
        ('android.app_log', 'CamRevVisionTarget', 'log_clock', 'raw_sample_time', None),
        ('android.app_log', 'CameraKey', 'log_clock', 'raw_sample_time', None),
        ('android.app_log', 'CamRevExecuteAIParam', 'log_clock', 'raw_sample_time', None),
        ('android.app_log', 'CameraAiControl', 'log_clock', 'raw_sample_time', None),
        ('android.app_log', 'FlightRevFlyCtrl', 'log_clock', 'raw_sample_time', None),
        ('android.app_log', 'FlightKey', 'log_clock', 'raw_sample_time', None),
        ('android.app_log', 'CameraKey_录像', 'log_clock', 'raw_sample_time', None),
        ('android.app_log', 'CamRevRecord', 'log_clock', 'raw_sample_time', None),
        ('android.app_log', 'CamRevHeartbeatNotify', 'log_clock', 'raw_sample_time', None),
        ('android.app_log', 'WarningFragment', 'log_clock', 'raw_sample_time', None),
        # 첫 항목 위 줄: 로그 파일 이름의 시각(file_name_clock)
        ('android.app_log', '手机型号', 'file_name_clock', 'raw_sample_time', None),
        ('android.app_log', 'App版本号', 'file_name_clock', 'raw_sample_time', None),
        ('android.map_db', 'localfileitem_row', 'localfileitem.id', 'media_id', None),
        ('android.map_db', 'localfileitem_row', 'localfileitem.oldname', 'file_name', None),
        ('android.map_db', 'localfileitem_row', 'localfileitem.localabspath', 'file_path', None),
        ('android.map_db', 'localfileitem_row', 'localfileitem.mediatype', 'media_type', None),
        ('android.map_db', 'localfileitem_row', 'localfileitem.capturetime', 'media_endtime', None),
        ('android.map_db', 'localfileitem_row', 'localfileitem.makermodel', 'aircraft_model', None),
        ('android.mmkv', 'mmkv_entry', 'key_login_account', 'account_email', None),
        ('android.dumpsys_package', 'package_block', 'Package', 'app_id', None),
        # 외부 files/FlightLog/{날짜}/*-CAMLinux.bin (XOR 0x55)
        ('android.camlinux', 'uav_mode', 'mode', 'flight_substate', None),
        ('android.camlinux', 'uav_mode', 'time_prefix', 'raw_sample_time', None),
        ('android.camlinux', 'shot_state', 'x', 'raw_position_x', None),
        ('android.camlinux', 'shot_state', 'y', 'raw_position_y', None),
        ('android.camlinux', 'shot_state', 'z', 'raw_position_z', None),
        ('android.camlinux', 'shot_state', 'trk', 'target_detection_state', None),
        ('android.camlinux', 'shot_state', 'time_prefix', 'raw_sample_time', None),
        ('android.camlinux', 'sync_state', 'mode', 'tracking_state', None),
        ('android.camlinux', 'sync_state', 'time_prefix', 'raw_sample_time', None),
        ('android.camlinux', 'mode_change', 'before=before, after=after', 'command_state', None),
        ('android.camlinux', 'mode_change', 'time_prefix', 'raw_sample_time', None),
        ('android.camlinux', 'app_request', 'sender', 'control_source', None),
        ('android.camlinux', 'app_request', 'time_prefix', 'raw_sample_time', None),
    ],
    'ios': [
        ('ios.flight_log', 'flight_log_header', 'dsn', 'aircraft_sn', None),
        ('ios.flight_log', 'flight_log_header', 'av', 'app_version', None),
        ('ios.flight_log', 'flight_log_header', 't', 'raw_sample_time', None),
        ('ios.flight_log', 'state_sample', 'sample_tick_us', 'raw_sample_time', None),
        ('ios.flight_log', 'state_sample', 'latitude_raw', 'raw_latitude', None),
        ('ios.flight_log', 'state_sample', 'longitude_raw', 'raw_longitude', None),
        ('ios.flight_log', 'state_sample', 'relative_height_raw', 'raw_altitude', None),
        ('ios.flight_log', 'state_sample', 'satellites_raw', 'raw_satellite_count', None),
        ('ios.flight_log', 'state_sample', 'roll_raw', 'roll', None),
        ('ios.flight_log', 'state_sample', 'pitch_raw', 'pitch', None),
        ('ios.flight_log', 'state_sample', 'heading_raw', 'heading', None),
        ('ios.flight_log', 'state_sample', 'horizontal_speed_raw', 'horizontal_speed', None),
        ('ios.flight_log', 'state_sample', 'vertical_speed_raw', 'vertical_speed', None),
        ('ios.app_log', 'phoneType', 'phoneType', 'device_model', None),
        ('ios.app_log', '飞机飞行状态变化', 'raw_state_bool', 'flight_state', None),
        ('ios.app_log', '飞机飞行状态变化', 'raw_state_bool', 'on_ground', None),
        ('ios.app_log', '告警刷新', 'text', 'warning_event', None),
        ('ios.app_log', 'cam_msg_0x68_tx', 'msgID', 'request_command', None),
        ('ios.app_log', 'cam_msg_0x68_tx', 'mode_code=mode_code, parameter0=parameter0, parameter1=parameter1',
         'request_parameters', None),
        ('ios.app_log', 'cam_msg_0x68_rx', 'result_code=result_code, mode_code=mode_code', 'request_result', None),
        ('ios.app_log', 'cam_msg_0xCC_rx',
         'bboxes[].x=x, bboxes[].y=y, bboxes[].width=width, bboxes[].height=height', 'target_bbox', None),
        # 항목 첫 줄 앞의 시각(log_clock)
        ('ios.app_log', 'phoneType', 'log_clock', 'raw_sample_time', None),
        ('ios.app_log', '飞机飞行状态变化', 'log_clock', 'raw_sample_time', None),
        ('ios.app_log', '告警刷新', 'log_clock', 'raw_sample_time', None),
        ('ios.app_log', 'cam_msg_0x68_tx', 'log_clock', 'raw_sample_time', None),
        ('ios.app_log', 'cam_msg_0x68_rx', 'log_clock', 'raw_sample_time', None),
        ('ios.app_log', 'cam_msg_0xCC_rx', 'log_clock', 'raw_sample_time', None),
        ('ios.app_log', 'file_list', 'log_clock', 'raw_sample_time', None),
        ('ios.app_log', 'GalleryData_file_name', 'log_clock', 'raw_sample_time', None),
        ('ios.app_log', 'file_list', 'file_list[].filepath', 'file_path', None),
        ('ios.app_log', 'file_list', 'file_list[].mediatype', 'media_type', None),
        ('ios.app_log', 'file_list', 'file_list[].timeinfo', 'media_endtime', None),
        ('ios.app_log', 'GalleryData_file_name', 'file_basename', 'file_name', None),
        ('ios.app_log', '点击飞机校准', 'fly_mode_item', 'flight_mode', None),
        ('ios.app_log', 'flight_msg_0x020A_rx', 'subMsgID=subMsgID, body=body', 'flight_action', None),
        ('ios.preferences', 'preference_property', 'accountUserInfo.mail', 'account_email', None),
        ('ios.container_metadata', 'container_metadata', 'MCMMetadataIdentifier', 'app_id', None),
        ('ios.identifer_model', 'media_record', 'identifer', 'media_id', None),
        ('ios.identifer_model', 'media_record', 'makermodel', 'aircraft_model', None),
        # Documents/FCFPVLogsFiles/{날짜}-Atom-Drone/*-CAMLinux.bin (XOR 0x55)
        ('ios.camlinux', 'uav_mode', 'mode', 'flight_substate', None),
        ('ios.camlinux', 'uav_mode', 'time_prefix', 'raw_sample_time', None),
        ('ios.camlinux', 'shot_state', 'x', 'raw_position_x', None),
        ('ios.camlinux', 'shot_state', 'y', 'raw_position_y', None),
        ('ios.camlinux', 'shot_state', 'z', 'raw_position_z', None),
        ('ios.camlinux', 'shot_state', 'trk', 'target_detection_state', None),
        ('ios.camlinux', 'shot_state', 'time_prefix', 'raw_sample_time', None),
        ('ios.camlinux', 'sync_state', 'mode', 'tracking_state', None),
        ('ios.camlinux', 'sync_state', 'time_prefix', 'raw_sample_time', None),
        ('ios.camlinux', 'mode_change', 'before=before, after=after', 'command_state', None),
        ('ios.camlinux', 'mode_change', 'time_prefix', 'raw_sample_time', None),
        ('ios.camlinux', 'app_request', 'sender', 'control_source', None),
        ('ios.camlinux', 'app_request', 'time_prefix', 'raw_sample_time', None),
    ],
}
# Row conditions of the "행" column that the record kind alone does not express.
ROW_CONDITIONS = {
    ('android.app_log', 'WarningFragment', 'warning_event'): ('action', '添加告警'),
    ('android.app_log', 'WarningFragment', 'raw_sample_time'): ('action', '添加告警'),
    ('ios.app_log', 'flight_msg_0x020A_rx', 'flight_action'): ('subMsgID', '4'),
    ('android.app_log', 'CamRevExecuteAIParam', 'flight_task'): ('CamRevExecuteAIParam.isSuccess', True),
}
NOTION_ROW_COUNTS = {'aircraft': 13, 'android': 78, 'ios': 52}   # rows above (rows marked 넣지 않음 are not
                                                                 # listed)

# Examples written in the Notion page (5. JSONL 전달 구조): locator -> {common field: raw value}.
EXAMPLES = {
    'aircraft-002': ('PTSC_0014.SRT', {'line_start': 677, 'line_end': 679},
                     {'raw_log_elapsed': '00:01:24,515', 'raw_latitude': '37.220631', 'raw_longitude': '127.187675',
                      'raw_altitude': '4.1m', 'horizontal_speed': '1.5m/s', 'vertical_speed': '0.1m/s'}),
    'ios-001': ('FlightLogFiles/1910F141510ETNHC4LRL/10.txt', {'frame_index': 2261, 'file_byte_offset': 95951},
                {'raw_sample_time': 1791924651700224, 'raw_latitude': 372206719, 'raw_longitude': 1271875875,
                 'raw_altitude': 26, 'raw_satellite_count': 30, 'roll': 2, 'pitch': 0, 'heading': 158,
                 'horizontal_speed': 1, 'vertical_speed': 0}),
}
