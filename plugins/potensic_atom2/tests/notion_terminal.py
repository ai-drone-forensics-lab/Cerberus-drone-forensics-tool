# Expected values copied from Notion "Atom2 > 1. 원본 파싱 규칙" sections 3 (Android) and 4 (iOS) and
# "Atom2 > 2. 공통 항목 매핑 규칙" sections 3 and 4. Kept apart from the parser code on purpose.

HEADER = {'fn': 'int', 't': 'int', 'dt': 'int', 'dsn': 'str', 'rsn': 'str', 'an': 'str', 'at': 'int', 'av': 'str',
          'adt': 'str', 'adv': 'str', 'fv': 'str', 'rct': 'int', 'rv': 'str', 'bv': 'str', 'lv': 'int', 'batsn': 'str'}

ANDROID_FRAMES = {
    'lv': 2, 'raw_lengths': {2: 28, 4: 68, 5: 24}, 'type1_length': 52, 'type3_length': 34,
    'type1': {'FlightRevGps.flightVoltage': (0, 'uint16 LE'), 'FlightRevGps.remoterVoltage': (2, 'uint16 LE'),
              'FlightRevGps.lng': (4, 'int32 LE'), 'FlightRevGps.lat': (8, 'int32 LE'),
              'FlightRevGps.satellitesNum': (12, 'uint8'), 'FlightRevGps.directToNorth': (13, 'uint16 LE'),
              'FlightRevGps.horizontalDistance': (15, 'uint32 LE'), 'FlightRevGps.verticalDistance': (19, 'int16 LE'),
              'FlightRevGps.horizontalSpeed': (21, 'uint16 LE'), 'FlightRevGps.verticalSpeed': (23, 'int16 LE'),
              'FlightRevGps.remainedBattery': (25, 'uint8'), 'FlightRevGps.reserve1': (26, 'int8'),
              'FlightRevGps.angleOfPitch': (27, 'int16 LE'), 'FlightRevGps.angleOfRoll': (29, 'int16 LE'),
              'FlightRevGps.windCount': (31, 'uint16 LE'), 'FlightRevGps.windSpeed': (33, 'uint16 LE'),
              'FlightRevGps.windDirection': (35, 'int16 LE'), 'tick_raw': (37, 'uint64 LE'),
              'FlightRevGps.timeFromAutoGoHome': (45, 'uint16 LE'), 'FlightRevGps.accuracy': (47, 'uint8'),
              'FlightRevGps.altitude': (48, 'int32 LE')},
    'type3': {'FlightRevRcValue.leftRockerUpDown': (14, 'int16 LE'),
              'FlightRevRcValue.leftRockerLeftRight': (16, 'int16 LE'),
              'FlightRevRcValue.rightRockerUpDown': (18, 'int16 LE'),
              'FlightRevRcValue.rightRockerLeftRight': (20, 'int16 LE'),
              'FlightRevRcValue.leftWheel': (22, 'int16 LE'), 'FlightRevRcValue.rightWheel': (24, 'int16 LE')},
    # "명명된 APP 로그와 1,185개 전부 대응", "현재 인접 tick 중복 1개를 별개 프레임으로 유지"
    'facts': {'1791960103092.txt': {'type3': 1185, 'tick_duplicates': 1}},
    'tick': 'tick_raw',
}

IOS_TYPE1 = {'longitude_raw': (4, 'int32 LE'), 'latitude_raw': (8, 'int32 LE'), 'satellites_raw': (12, 'uint8'),
             'heading_raw': (13, 'uint16 LE'), 'relative_height_raw': (19, 'int16 LE'),
             'horizontal_speed_raw': (21, 'uint16 LE'), 'vertical_speed_raw': (23, 'int16 LE'),
             'pitch_raw': (27, 'int16 LE'), 'roll_raw': (29, 'int16 LE'), 'sample_tick_us': (37, 'int64 LE'),
             'altitude_raw': (48, 'int32 LE')}
IOS_FRAMES = {
    'lv': 0, 'raw_lengths': {2: 28, 4: 71, 5: 24}, 'type1_length': 52, 'type3_length': 34, 'type1': IOS_TYPE1,
    'type3': {f'raw_channel_slot_{i}': (14 + 2 * i, 'int16 LE') for i in range(6)},
    # "RAW type1 1,241개", "현재 인접 tick 중복 215개도 유지한다"
    'facts': {'10.txt': {'type1': 1241, 'tick_duplicates': 215}},
    'tick': 'sample_tick_us',
}

_B = ('isFlight', 'isFollowing', 'isHotCircle', 'isLanding', 'isPointFly', 'isPointFlyFinished', 'isReceiveGps',
      'isReturning', 'isUnLock')
APP_LOG_CLASSES = {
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
    'CamRevVisionTarget': {'isSuccess': 'bool', 'trackTarget.bboxes': 'list',
                           **{f'trackTarget.bboxes[].{k}': 'int' for k in ('class_id', 'height', 'target_status',
                                                                          'width', 'x', 'y')},
                           **{f'trackTarget.bboxes[].{k}': 'null' for k in ('clickDeleteRect', 'clickMiddleRect',
                                                                           'clickSelectRect', 'deleteRect',
                                                                           'drawRect', 'middleRect',
                                                                           'targetTypeRect')},
                           'trackTarget.selected_id': 'int'},
    'CamRevExecuteAIParam': {'isSuccess': 'bool', 'shortVideoParam.executeType.code': 'int',
                             'shortVideoParam.executeType.param': 'int', 'shortVideoParam.param1': 'int',
                             'shortVideoParam.param2': 'int'},
    'FlightRevFlyCtrl': {'ctrl': 'str'},
    'ExecuteAIParam': {'executeType.code': 'int', 'executeType.param': 'int', 'param1': 'int', 'param2': 'int'},
    'CamExecuteType': {'code': 'int', 'param': 'int'},
    # extended 7 classes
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
    'RemoterSyncBean': {k: 'int' for k in ('timeZone', 'year', 'month', 'day', 'week', 'hour', 'minute',
                                           'second')},
    'CameraDateTime': {k: 'int' for k in ('year', 'month', 'day', 'hour', 'min', 'second', 'timeZone1',
                                          'timeZone')},
}
CLOCK_CLASSES = ('RemoterSyncBean', 'CameraDateTime')    # 시각 기준 2개 클래스
BASIC_GROUPS = ('FlightRevGps', 'FlightRevRecord', 'FlightRevRcValue', 'FlightRevHomePoint', 'FlightRevSetting',
                'CamRevVisionTarget', 'CamRevExecuteAIParam', 'FlightRevFlyCtrl', 'ExecuteAIParam', 'CamExecuteType')
NOTION_PATH_COUNTS = (104, 21, 16)   # "기본 10개 메시지 그룹 104경로와 확장 7개 클래스 21경로", 시각 기준 2개 클래스 16경로
LOG_CLOCK = 'log_clock'           # 항목 첫 줄 앞의 YYYY-MM-DD hh:mm:ss.mmm
# 첫 항목 위 줄(머리말)에는 시각이 없다: 로그 파일 이름 APP_LOG_yyyyMMddHHmmss.log의 14자리와 첫 항목의 시각을 같이 읽는다
HEADER_TIME = ('file_name_clock', 'first_entry_clock')
LOG_FILE_NAME = ('APP_LOG_', 14, '.log')
APP_LOG_SPECIAL = {'display_lines': 'list[str]', 'position_text': 'str', 'mode_text': 'str', 'flight_text': 'str',
                   'unlock_text': 'str', 'ai_text': 'str', 'action': 'str', 'code': 'str', 'ai_state_0': 'str',
                   'ai_state_1': 'str', 'event_text': 'str', 'deleteBox': 'str', 'CameraKey': 'str', '发送链路': 'str',
                   'FlightKey': 'str', 'key_value': 'str', 'record_result': 'str', 'camera_state': 'str', 'cur模式': 'str',
                   '手机型号': 'str', '系统版本': 'str', 'App版本号': 'str', 'log_clock': 'str',
                   'file_name_clock': 'str', 'first_entry_clock': 'str'}
# 앱이 기체로 보내는 명령 줄 '<Key>:<기능>,<값> 发送链路:<경로>' 가운데 읽는 것: 비행 제어와 녹화 -> 메시지 종류
KEY_COMMANDS = {('FlightKey', '飞行控制'): 'FlightKey', ('CameraKey', '录像'): 'CameraKey_录像'}
STATE_TEXT = {'position_text': 'GPS位置有效', 'mode_text': 'gps模式', 'flight_text': '飞行中', 'unlock_text': '解锁',
              'ai_text': 'AI 执行中'}

MAP_DB = {
    'flightitemheader': {'id': 'INTEGER', 'date': 'INTEGER', 'maxdistance': 'INTEGER', 'uploadtag': 'INTEGER',
                         'takeoffimg': 'TEXT', 'batterysn': 'TEXT', 'flightsn': 'TEXT', 'lostimg': 'TEXT',
                         'flightlogfile': 'TEXT', 'maxwind': 'REAL', 'userid': 'INTEGER', 'miles': 'INTEGER',
                         'duration': 'INTEGER', 'maxheight': 'INTEGER', 'flightno': 'INTEGER', 'firdir': 'TEXT',
                         'rcsn': 'TEXT', 'dronetype': 'INTEGER'},
    'localfileitem': {'id': 'INTEGER', 'altitude': 'REAL', 'wb_cct': 'INTEGER', 'isedit': 'INTEGER', 'iso': 'INTEGER',
                      'wbmode': 'INTEGER', 'latitude': 'REAL', 'makermodel': 'TEXT', 'isvideo': 'INTEGER',
                      'filesize': 'INTEGER', 'isstar': 'INTEGER', 'longitude_min': 'REAL', 'longitude_sec': 'REAL',
                      'lrv_filesize': 'TEXT', 'capturetime': 'TEXT', 'fnum_den': 'INTEGER', 'fnum_num': 'INTEGER',
                      'height': 'INTEGER', 'longitude': 'REAL', 'maincode': 'INTEGER', 'venctype': 'TEXT',
                      'isselect': 'INTEGER', 'oldname': 'TEXT', 'createtime': 'TEXT', 'localabspath': 'TEXT',
                      'fps': 'REAL', 'latitude_sec': 'REAL', 'latitude_min': 'REAL', 'latituderef': 'TEXT',
                      'exptime_den': 'INTEGER', 'expmode': 'INTEGER', 'width': 'INTEGER', 'isdatehead': 'INTEGER',
                      'exptime_num': 'INTEGER', 'ev_den': 'INTEGER', 'longituderef': 'TEXT', 'ev_num': 'INTEGER',
                      'mediatype': 'INTEGER', 'filetime': 'INTEGER', 'ratio': 'TEXT'},
}
MAP_DB_CAPTURETIME = '20261014154840'      # PTSC_0014 capturetime
CACHE_DB = {
    'cfurl_cache_response': ('entry_ID', 'version', 'hash_value', 'storage_policy', 'request_key', 'time_stamp',
                             'partition'),
    'cfurl_cache_blob_data': ('entry_ID', 'response_object', 'request_object', 'proto_props', 'user_info'),
    'cfurl_cache_receiver_data': ('entry_ID', 'isDataOnFS', 'receiver_data'),
}
MMKV = {'valid_length': 22035, 'records': 249, 'key': 'key_login_account'}
PACKAGE = 'com.ipotensic.atom'

IOS_LABELS = ('appVersion', 'phoneType', 'clientType', 'phoneSystems', 'timesZone', 'languageType')
IOS_REQUEST = ('jsonExtra', 'timestamp')     # jsonExtra 항목의 timestamp(유닉스 초)
IOS_WIRE = {
    ('Send', 'cam_msg_0x68'): {'mode_code': 7, 'parameter0': 8, 'parameter1': 9},
    ('Receive', 'cam_msg_0x68'): {'result_code': 7, 'mode_code': 8},
    ('Receive', 'cam_msg_0xCC'): {'status': 7},
    ('Receive', 'flight_msg_0x0200'): {},
    ('Receive', 'flight_msg_0x020A'): {},
    ('Receive', 'flight_msg_0x020D'): {},
}
IOS_FACTS = {
    'GalleryData_file_name': {'filename': '/app/sd/ATOM_001/DCIM/PTSC_0005.MP4', 'type': 32, 'albumMediaType': '0x21',
                              'mediaAllType': 33, 'timeinfo': '20261014135322', 'createtime': '2026/10/14 13:53:22'},
    '点击飞机校准': {'calib_state': 'true', 'fly_mode_item': 'Fly_GPS_Mode', 'calib_lat': '37.2206148',
               'calib_lng': '127.1875122'},
    '告警刷新': {'change': '增加', 'marker': '1', 'text': 'IMU 준비 중, 비행체를 안정되게 놓아야 합니다.', 'flag': 'true',
             'trailing_number': '1'},
    '飞机飞行状态变化': {'raw_state_bool': True},
}
IOS_FILE_LIST = ('/app/sd/ATOM_001/DCIM/PTSC_0005.MP4', '20261014135322')
IOS_FILE_INFO_FILETIME = 302

PREFERENCES = {
    **{f'accountUserInfo.{k}': t for k, t in (('clientType', 'int'), ('firstLoginWithCode', 'bool'),
                                              ('hasSetPwd', 'bool'), ('languageType', 'int'), ('loginTime', 'int'),
                                              ('mail', 'str'), ('userExtendInfo.countryCode', 'str'),
                                              ('userExtendInfo.countryName', 'str'), ('userId', 'int'))},
    'preAcount': 'str', 'preAccountWay': 'int', 'cityName': 'str', 'countryCode': 'str', 'detailCountryCode': 'str',
    'connectDeviceID': 'list[int]',
    **{f'ATUserDafaultManageKey.{k}': t for k, t in (('LastGeoLocation.lat', 'float'), ('LastGeoLocation.long', 'float'),
                                                     ('lastDroneLat', 'float'), ('lastDroneLon', 'float'),
                                                     ('lastHomeLat', 'float'), ('lastHomeLon', 'float'),
                                                     ('lastIsSel120Return', 'bool'), ('lastLossMode', 'int'),
                                                     ('lastTakeOffLat', 'float'), ('lastTakeOffLon', 'float'))},
}
IDENTIFER = {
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
MCM_IDENTIFIER = 'com.ipotensic.potensiceve'

# Fields that "Atom2 > 2. 공통 항목 매핑 규칙" maps (including rows on hold), by profile.
MAPPING_FIELDS = {
    'android.flight_replay': {'dsn', 'tick_raw'},
    'android.app_log': {'手机型号', 'App版本号', 'FlightRevGps.lat', 'FlightRevGps.lng', 'FlightRevGps.altitude',
                        'FlightRevGps.satellitesNum', 'FlightRevGps.angleOfRoll', 'FlightRevGps.angleOfPitch',
                        'FlightRevGps.directToNorth', 'FlightRevGps.horizontalSpeed', 'FlightRevGps.verticalSpeed',
                        'FlightRevRcValue.rightRockerLeftRight', 'FlightRevRcValue.rightRockerUpDown',
                        'FlightRevRcValue.leftRockerUpDown', 'FlightRevRcValue.leftRockerLeftRight',
                        'FlightRevRecord.singleFlightDuration', 'FlightRevRecord.yaw',
                        'FlightRevRecord.singleFlightEndTime', 'position_text', 'mode_text', 'flight_text',
                        'unlock_text', 'ai_text', 'CamRevVisionTarget.trackTarget.bboxes[].x',
                        'CamRevVisionTarget.trackTarget.bboxes[].y', 'CamRevVisionTarget.trackTarget.bboxes[].width',
                        'CamRevVisionTarget.trackTarget.bboxes[].height', 'code', 'CameraKey',
                        'ExecuteAIParam.executeType.code', 'ExecuteAIParam.executeType.param',
                        'ExecuteAIParam.param1', 'ExecuteAIParam.param2', 'CamRevExecuteAIParam.isSuccess',
                        'ai_state_0', 'ai_state_1', 'FlightRevFlyCtrl.ctrl', 'display_lines', 'log_clock',
                        'CamRevExecuteAIParam.shortVideoParam.executeType.code',
                        'CamRevExecuteAIParam.shortVideoParam.executeType.param', 'FlightKey', 'key_value',
                        'CamRevRecord.isStart', 'record_result', 'camera_state', 'cur模式'},
    'android.map_db': {'localfileitem.id', 'localfileitem.oldname', 'localfileitem.localabspath',
                       'localfileitem.mediatype', 'localfileitem.capturetime', 'localfileitem.makermodel'},
    'android.mmkv': {'key_login_account'},
    'android.dumpsys_package': {'Package'},
    'ios.flight_log': {'dsn', 'av', 'sample_tick_us', 'latitude_raw', 'longitude_raw', 'relative_height_raw',
                       'satellites_raw', 'roll_raw', 'pitch_raw', 'heading_raw', 'horizontal_speed_raw',
                       'vertical_speed_raw'},
    'ios.app_log': {'phoneType', 'raw_state_bool', 'text', 'msgID', 'mode_code', 'parameter0', 'parameter1',
                    'result_code', 'bboxes[].x', 'bboxes[].y', 'bboxes[].width', 'bboxes[].height',
                    'file_list[].filepath', 'file_list[].mediatype', 'file_list[].timeinfo', 'file_basename',
                    'fly_mode_item', 'subMsgID', 'body'},
    'ios.preferences': {'accountUserInfo.mail'},
    'ios.container_metadata': {'MCMMetadataIdentifier'},
    'ios.identifer_model': {'identifer', 'makermodel'},
    'android.camlinux': {'mode', 'x', 'y', 'z', 'trk', 'before', 'after', 'sender', 'time_prefix'},
    'ios.camlinux': {'mode', 'x', 'y', 'z', 'trk', 'before', 'after', 'sender', 'time_prefix'},
}

# "Atom2 > 1. 원본 파싱 규칙", 외부 평문 메시지 읽기: CAMLinux (Android and iOS tables). Patterns as written there;
# F stands for the float pattern of the page. Value types from the paragraph under the table: uav_mode.mode is
# str, the counts and modes int, gbl / pos / R / NED float; the two Android trace messages are kept as text.
_F = r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?'
CAMERA_LOG_MESSAGES = {
    'uav_mode': r'transition to uav mode\((?P<mode>[A-Za-z0-9_]+)\)',
    'app_request': r'\[Quick Shot\] Receive (?P<sender>APP) mode:(?P<mode>\d+), parameters:(?P<p0>-?\d+), (?P<p1>-?\d+)',
    'mode_change': r'\[Quick Shot\] Change mode (?P<before>\d+) to: (?P<after>\d+)',
    'sync_state': r'\[Quick Shot\] Flight control status synchronized: (?P<mode>\d+)',
    'shot_state': (r'\[Quick Shot\] gbl\((?P<g0>F),(?P<g1>F),(?P<g2>F)\),pos\((?P<x>F),(?P<y>F),(?P<z>F)\),'
                   r'box\(x:(?P<bx>-?\d+),y:(?P<by>-?\d+),w:(?P<bw>-?\d+),h:(?P<bh>-?\d+)\),trk:(?P<trk>-?\d+)'
                   ).replace('F)', _F + ')'),
    'ned': r'\[Quick Shot\] R=(?P<r>F), NED\((?P<n>F),(?P<e>F),(?P<d>F)\)'.replace('F)', _F + ')'),
    'stop_signal': r'(?P<stop_signal_message>\[Quick Shot\] Receive APP stop signal!)',
    'ekf_ready': r'(?P<ekf_ready_message>\[Quick Shot\] EKF is ready!)',
}
CAMERA_LOG_TYPES = {'mode': 'int', 'p0': 'int', 'p1': 'int', 'before': 'int', 'after': 'int', 'bx': 'int', 'by': 'int',
                    'bw': 'int', 'bh': 'int', 'trk': 'int', 'g0': 'float', 'g1': 'float', 'g2': 'float', 'x': 'float',
                    'y': 'float', 'z': 'float', 'r': 'float', 'n': 'float', 'e': 'float', 'd': 'float',
                    'sender': 'str', 'stop_signal_message': 'str', 'ekf_ready_message': 'str'}
CAMERA_LOG_STR_MODE = 'uav_mode'        # uav_mode.mode는 manual_flying 같은 str다
CAMERA_LOG_PREFIX = 'time_prefix'       # 시각 접두 time_prefix를 함께 읽는다
# Not in the page: the file is the original .bin with every byte XOR 0x55 (measured: all 25 files decode to the
# [hh:mm:ss:mmm] lines), the clock records and the step back that starts a run.
CAMERA_LOG_KEY = 0x55
CAMERA_LOG_CLOCK_BACK_MS = 2000
CAMERA_LOG_SET = r'set system time: (?P<set_time>[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2})'
