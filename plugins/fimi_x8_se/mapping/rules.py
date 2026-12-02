"""FIMI mapping rules from fimi_2.md, grouped by parser profile."""

from dataclasses import dataclass

from plugins.fimi_x8_se.profile_ids import PROFILE_PREFIX
from plugins.fimi_x8_se.parsing.record_layouts import INSTALL_CACHE
from plugins.fimi_x8_se.parsing.app_metadata import BACKUP_LAYOUT, ACCOUNT_LAYOUT


LEGACY_MAPPING_VERSION = "fimi.mapping.v1"
PREVIOUS_MAPPING_VERSION = "fimi.mapping.v2"
V3_MAPPING_VERSION = "fimi.mapping.v3"
V4_MAPPING_VERSION = "fimi.mapping.v4"
MAPPING_VERSION = "fimi.mapping.v5"
MAPPING_VERSIONS = frozenset((LEGACY_MAPPING_VERSION, PREVIOUS_MAPPING_VERSION,
                            V3_MAPPING_VERSION, V4_MAPPING_VERSION, MAPPING_VERSION))
APP_SAMPLE_TIME_MAPPING_VERSIONS = MAPPING_VERSIONS - {LEGACY_MAPPING_VERSION}
HOME_INFO = "playback / 0C:06 / HomeInfo"
FC_POSITION = "playback / 0C:02 / FcSportState"


@dataclass(frozen=True)
class Rule:
    common_field: str
    inputs: tuple[tuple[str, str], ...]
    condition: str | None = None
    role: str | None = None


def _field(source, kind, common, *, condition=None, role=None):
    return Rule(common, ((source, kind),), condition, role)


def _group(common, *inputs, condition=None, role=None):
    return Rule(common, inputs, condition, role)


_BOX_TIME = (
    _field("ts", "uint32", "raw_boot_elapsed"),
    _field("ts", "uint32", "raw_sample_time"),
)
_HOME_POSITION = (
    _field("home_lat", "float64", "raw_latitude", role="home_point.raw_latitude"),
    _field("home_lon", "float64", "raw_longitude", role="home_point.raw_longitude"),
)
_APP_SAMPLE_TIME = _field("경과시간", "int32", "raw_sample_time", role="state_sample.raw_sample_time")
_BOX = {
    "BOX / 0x0A / 431B": (
        *_BOX_TIME,
        _field("lat", "float64", "raw_latitude"),
        _field("lon", "float64", "raw_longitude"),
        _field("numsv", "uint8", "raw_satellite_count"),
        _field("task_mode", "uint8", "flight_mode"),
        _field("flight_phase", "uint8", "flight_state"),
        _field("task_step", "uint8", "flight_substate"),
        _field("auto_task", "uint8", "flight_task"),
        _field("motor_on", "uint8", "motor_state"),
        _field("in_air", "uint8", "on_ground"),
        _field("vel_n", "float32", "velocity_x"),
        _field("vel_e", "float32", "velocity_y"),
        _field("vel_d", "float32", "velocity_z"),
        _field("ctrl_type", "uint8", "raw_position_status"),
        _field("ai_vision_on", "uint8", "tracking_state"),
        _field("trk_status", "uint8", "target_detection_state"),
        _group("target_bbox", ("tgt_x", "float32"), ("tgt_y", "float32")),
        _field("navi_state", "uint8", "command_state"),
        _field("takeoff_phase_bits", "uint8", "flight_action"),
        _field("ctrl_src", "uint8", "control_source"),
        _group("motor_rpm", *((f"motor{index}_rpm", "uint16") for index in range(1, 5))),
        _group("warning_event", *((f"FCS-{letter}", "uint32") for letter in "ABCD")),
        *_HOME_POSITION,
    ),
    "BOX / 0x32 / 519B": (
        *_BOX_TIME,
        _field("lat", "float64", "raw_latitude"),
        _field("lon", "float64", "raw_longitude"),
        _field("lat_alt", "float64", "raw_latitude", role="secondary_control_frame_position.raw_latitude"),
        _field("lon_alt", "float64", "raw_longitude", role="secondary_control_frame_position.raw_longitude"),
        _field("vel_n", "float32", "velocity_x"),
        _field("vel_e", "float32", "velocity_y"),
        _field("rel_alt", "float32", "raw_altitude"),
        _field("roll", "float32", "roll"),
        _field("pitch", "float32", "pitch"),
        _field("heading_mag", "float32", "heading"),
        _field("yaw_true", "float32", "yaw"),
        _field("climb_rate", "float32", "vertical_speed"),
        _field("stick_roll", "float32", "control_aileron"),
        _field("stick_pitch", "float32", "control_elevator"),
        _field("stick_throttle", "float32", "control_throttle"),
        _field("stick_yaw", "float32", "control_rudder"),
    ),
    "BOX / 0x64 / 66B": _BOX_TIME,
    "BOX / 0x0A / 533B": _BOX_TIME,
}
BOX_TIME_ROWS = frozenset(_BOX)
BOX_LAYOUTS = {
    "BOX / 0x0A / 431B": (0x0A, 431),
    "BOX / 0x32 / 519B": (0x32, 519),
    "BOX / 0x64 / 66B": (0x64, 66),
    "BOX / 0x0A / 533B": (0x0A, 533),
}

_MEDIA = (
    _field("basename", "string", "file_name"),
    _field("논리 경로", "string", "file_path"),
    _field("확장자", "string", "media_type"),
)
_SD_MEDIA = {
    "촬영물 / 파일": (
        *_MEDIA,
        _field("Exif.DateTimeOriginal", "string", "media_starttime",
               condition="original_still_jpeg", role="media.still_capture_time"),
        _group("raw_latitude", ("GPS.GPSLatitude", "rational_array"), ("GPS.GPSLatitudeRef", "string"),
               condition="jpeg", role="capture_location.raw_latitude"),
        _group("raw_longitude", ("GPS.GPSLongitude", "rational_array"), ("GPS.GPSLongitudeRef", "string"),
               condition="jpeg", role="capture_location.raw_longitude"),
        _group("raw_altitude", ("GPS.GPSAltitude", "rational"), ("GPS.GPSAltitudeRef", "uint8"),
               condition="jpeg", role="capture_location.raw_altitude"),
    ),
}


def _playback(platform):
    elapsed = _field("경과시간", "int32", "raw_log_elapsed")
    android = platform == "android"
    short_type = "int16" if android else "uint16"
    byte_type = "int8" if android else "uint8"
    startup_time = "startUpTime" if android else "startupTime"
    task_mode = "ctrlModel" if android else "taskMode"
    horizontal_speed = "groupSpeed" if android else "groundSpeed"
    satellite_count = "gpsNum" if android else "satelliteNumber"
    return {
        "playback / 0C:01 / FcHeart": (
            elapsed,
            _field("flightTime", short_type, "raw_flight_elapsed"),
            _field(startup_time, short_type, "raw_boot_elapsed"),
            _field(startup_time, short_type, "raw_sample_time"),
            _field("flightPhase", byte_type, "flight_state"),
            _field(task_mode, byte_type, "flight_mode"),
            _field("ctrlType", byte_type, "raw_position_status"),
        ),
        FC_POSITION: (
            elapsed,
            _APP_SAMPLE_TIME,
            _field("latitude", "float64", "raw_latitude"),
            _field("longitude", "float64", "raw_longitude"),
            _field("height", "float32", "raw_altitude"),
            _field(horizontal_speed, "int16", "horizontal_speed"),
            _field("downVelocity", "int16", "vertical_speed"),
            _field("rollAngle", "int16", "roll"),
            _field("pitchAngle", "int16", "pitch"),
            _field("headingAngle", "int16", "heading"),
        ),
        "playback / 0C:03 / FcSignalState": (
            elapsed,
            _field(satellite_count, byte_type, "raw_satellite_count"),
        ),
        "playback / 0C:04 / FcErrCode": (
            elapsed,
            _group("warning_event", *((f"code{letter}", "uint32") for letter in "ABCD")),
        ),
        HOME_INFO: (
            _field("경과시간", "int32", "raw_log_elapsed", role="home_point.raw_log_elapsed"),
            *_HOME_POSITION,
        ),
        "playback / 0B:02 / RC": (
            elapsed,
            _field("rc0", short_type, "control_aileron", condition="mode1"),
            _field("rc1", short_type, "control_elevator", condition="mode1"),
            _field("rc2", short_type, "control_throttle", condition="mode1"),
            _field("rc3", short_type, "control_rudder", condition="mode1"),
        ),
        "playback / 0B:12 / RC 모드": (elapsed,),
        "playback / 0E:05 / Relay": (elapsed,),
    }


_FC_FLIGHT_TIME = _field("fc_flight_time", "uint16", "raw_flight_elapsed")
FC_YAW = "fc / 0A:30 / 77B"
FC_BAROMETRIC = "fc / 0A:31 / 64B"
FC_VELOCITY = "fc / 0A:32 / 104B"
_FC_LOG = {
    FC_YAW: (
        _FC_FLIGHT_TIME,
        _field("auto_task", "uint8", "flight_task"),
        _field("ctrl_src", "uint8", "control_source"),
        _field("yaw_true", "int16", "yaw"),
        _field("lat", "float32", "raw_latitude", role="control_frame_position.raw_latitude"),
        _field("lon", "float32", "raw_longitude", role="control_frame_position.raw_longitude"),
        _field("lat_alt", "float32", "raw_latitude", role="secondary_control_frame_position.raw_latitude"),
        _field("lon_alt", "float32", "raw_longitude", role="secondary_control_frame_position.raw_longitude"),
    ),
    FC_BAROMETRIC: (_FC_FLIGHT_TIME, _field("baro_alt", "float32", "raw_altitude")),
    FC_VELOCITY: (
        _FC_FLIGHT_TIME,
        _field("lat", "float32", "raw_latitude"),
        _field("lon", "float32", "raw_longitude"),
        _field("gnss_alt", "float32", "raw_altitude"),
        _field("vel_n", "int16", "velocity_x"),
        _field("vel_e", "int16", "velocity_y"),
        _field("vel_d", "int16", "velocity_z"),
    ),
}
FC_LOG_ROWS = frozenset(_FC_LOG)

_SETTING = {"setting / JSON 객체": (_field("startupTime", "string", "raw_boot_elapsed"),)}
_ANDROID_PLAYBACK = _playback("android")
_IOS_PLAYBACK = _playback("ios")
MOBILE_LAYOUTS = {
    "playback / 0C:01 / FcHeart": (0x0C, 0x01, None),
    "playback / 0C:02 / FcSportState": (0x0C, 0x02, None),
    "playback / 0C:03 / FcSignalState": (0x0C, 0x03, None),
    "playback / 0C:04 / FcErrCode": (0x0C, 0x04, None),
    HOME_INFO: (0x0C, 0x06, None),
    "playback / 0B:02 / RC": (0x0B, 0x02, None),
    "playback / 0B:12 / RC 모드": (0x0B, 0x12, None),
    "playback / 0E:05 / Relay": (0x0E, 0x05, None),
    FC_YAW: (0x0A, 0x30, 77),
    FC_BAROMETRIC: (0x0A, 0x31, 64),
    FC_VELOCITY: (0x0A, 0x32, 104),
}
RULES = {
    "aircraft.blackbox": _BOX,
    "aircraft.sd_media": _SD_MEDIA,
    "android.playback": _ANDROID_PLAYBACK,
    "android.playback_mapped": _ANDROID_PLAYBACK,
    "ios.playback": _IOS_PLAYBACK,
    "ios.playback_mapped": _IOS_PLAYBACK,
    "android.setting": _SETTING,
    "android.setting_json": _SETTING,
    "ios.setting": _SETTING,
    "ios.setting_json": _SETTING,
    "android.thumbnail": {"썸네일 / 파일 속성": _MEDIA},
    "android.installation_cache": {
        INSTALL_CACHE: (
            _field("install_package_name", "string", "app_id", role="app_installation.app_id"),
            _field("install_version_code", "int32", "app_version",
                   condition="positive_install_version", role="app_installation.app_version"),
        ),
    },
    "android.account": {
        "외부 복호화 entry / JSON 객체": (
            _field("sp_key_user_detail.email", "string", "account_email",
                   role="account.user_detail_email"),
        ),
        "외부 복호화 entry / 논리 키": (
            _field("sp_key_user_info_email_or_iphone", "string", "account_email",
                   role="account.login_input"),
        ),
    },
    "ios.preferences": {
        "UAVX8/Setting.plist / 속성": (
            _field("set-device-sn", "string", "aircraft_sn", role="aircraft.app_saved_serial"),
        ),
        "Login/UserInfo.plist / 속성": (
            _field("lastEmail_utf8", "string", "account_email", role="account.app_saved_email"),
        ),
    },
    "android.additional_log": _FC_LOG,
    "ios.additional_log": _FC_LOG,
    "ios.realm": {},
}

for _platform in ("android", "ios"):
    for _format in ("playback", "setting", "additional_log"):
        RULES[f"{_platform}.{_format}_encrypted"] = RULES[f"{_platform}.{_format}"]



_PREVIOUS_RULES = {profile:dict(layouts) for profile,layouts in RULES.items()}
RULES = {profile:dict(layouts) for profile,layouts in RULES.items()}
RULES['aircraft.blackbox']['BOX / 0x0A / 431B'] = tuple(
    rule for rule in RULES['aircraft.blackbox']['BOX / 0x0A / 431B'] if rule.common_field != 'flight_action')
_REVIEWED_LAYOUTS = {
    'playback / 04:17 / AckGetLowPowerOpt': (0x04,0x17,24),
    'playback / 0C:05 / FcBattery': (0x0C,0x05,44),
    'playback / 11:01 / NoFlyNormal': (0x11,0x01,52),
    'playback / 11:03 / NfzState': (0x11,0x03,22),
    'playback / 0B:04 / RcState': (0x0B,0x04,22),
}
for profile,layouts in RULES.items():
    if profile.startswith(('android.','ios.')) and '.playback' in profile:
        for label in _REVIEWED_LAYOUTS:
            layouts[label] = (_field('경과시간','int32','raw_log_elapsed'),)
        layouts['playback / 04:17 / AckGetLowPowerOpt'] += (
            _group('request_result', ('lowPowerValue','uint8'),('seriousLowPowerValue','uint8'),
                   ('lowPowerOpt','uint8'),('seriousLowPowerOpt','uint8')),)
MOBILE_LAYOUTS.update({label:(g,m,None) for label,(g,m,_) in _REVIEWED_LAYOUTS.items()})

_V4_RULES = {profile: dict(layouts) for profile, layouts in RULES.items()}
RULES['android.account_secure'] = {ACCOUNT_LAYOUT: (
    _field('sp_key_user_detail.email', 'string', 'account_email', condition='email_address', role='account.verified_detail_email'),
    _field('sp_key_user_info_email_or_iphone', 'string', 'account_email', condition='email_address', role='account.verified_login_input'),
)}
RULES['ios.backup_info'] = {BACKUP_LAYOUT: (
    _field('product_type', 'string', 'device_model', role='backup_device.device_model'),
    _field('device_platform', 'string', 'device_platform', role='backup_device.device_platform'),
    _field('app_id', 'string', 'app_id', role='backup_app.app_id'),
    _field('bundleShortVersionString', 'string', 'app_version', role='backup_app.app_version'),
)}

_LEGACY_RULES = {
    profile: {**layouts, FC_POSITION: tuple(rule for rule in layouts[FC_POSITION] if rule is not _APP_SAMPLE_TIME)}
    if FC_POSITION in layouts else layouts for profile, layouts in _PREVIOUS_RULES.items()
}
_RULES_BY_VERSION = {MAPPING_VERSION:RULES, V4_MAPPING_VERSION:_V4_RULES, V3_MAPPING_VERSION:_V4_RULES,
                    PREVIOUS_MAPPING_VERSION:_PREVIOUS_RULES, LEGACY_MAPPING_VERSION:_LEGACY_RULES}


def profile_rules(profile, version):
    return _RULES_BY_VERSION.get(version, _LEGACY_RULES).get(profile, {})


RECORD_KINDS = {
    **dict.fromkeys(_BOX, "state_sample"),
    **dict.fromkeys(_IOS_PLAYBACK, "state_sample"),
    **dict.fromkeys(FC_LOG_ROWS, "raw_record"),
    **dict.fromkeys(_REVIEWED_LAYOUTS, "state_sample"),
    "playback / 04:17 / AckGetLowPowerOpt":"raw_record",
    "playback / 11:01 / NoFlyNormal":"raw_record",
    HOME_INFO: "raw_record",
    "playback / 0B:02 / RC": "control_sample",
    "playback / 0B:12 / RC 모드": "raw_record",
    "playback / 0E:05 / Relay": "raw_record",
    "촬영물 / 파일": "media_file",
    "썸네일 / 파일 속성": "capture",
    "setting / JSON 객체": "raw_record",
    INSTALL_CACHE: "raw_record",
    BACKUP_LAYOUT: 'raw_record',
    ACCOUNT_LAYOUT: 'raw_record',
    **dict.fromkeys(RULES["android.account"], "raw_record"),
    **dict.fromkeys(RULES["ios.preferences"], "raw_record"),
}


# Raw fields omitted from the mapping table.
HELD_FIELDS = {
    "takeoff_phase_bits": "Raw phase flags are not a request or a verified execution command; keep the byte without promoting it to flight_action.",
    "auto_takeoff_cap": "The aircraft value indicates whether automatic takeoff is permitted.",
    "autoTakeOffCap": "The Android value indicates takeoff capability.",
    "autoCapability": "The iOS value indicates takeoff capability.",
    "data.gpsTimestamp": "The Android setting is a cached device position timestamp.",
    "gpsTimestamp": "The iOS setting timestamp does not establish an aircraft sample time.",
    "Exif.DateTimeDigitized": "The EXIF value does not establish a UTC media timestamp.",
    "IFD0.DateTime": "The EXIF value does not establish a UTC media timestamp.",
    "mvhd.creation_time": "The movie header value does not establish a UTC media start.",
    "mvhd.modification_time": "The movie header value does not establish a UTC media end.",
}
