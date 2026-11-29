"""FIMI normalization versions, source roles and projection rules."""
import re
from ..mapping.mapper import SCHEMA_VERSION
from ..mapping.rules import FC_BAROMETRIC, FC_POSITION, FC_VELOCITY, FC_YAW, HOME_INFO, _REVIEWED_LAYOUTS
from .validation import BOX_POSITION, FC_HEART, PLAYBACK_RELAY

VERSION = "fimi-x8-se-2022-v2-normalization-13"
SCOPED_SPATIAL_VERSIONS = frozenset((VERSION, "fimi-x8-se-2022-v2-normalization-12",
                                    "fimi-x8-se-2022-v2-normalization-11"))
COMPACT_CLOCK_VERSIONS = SCOPED_SPATIAL_VERSIONS | {"fimi-x8-se-2022-v2-normalization-9",
                                                  "fimi-x8-se-2022-v2-normalization-10"}
PREVIOUS_VERSIONS = COMPACT_CLOCK_VERSIONS - {VERSION} | {"fimi-x8-se-2022-v2-normalization-8"}
SCHEMA = SCHEMA_VERSION
BOX_ATTITUDE = "BOX / 0x32 / 519B"
MEDIA = "촬영물 / 파일"
SETTING = "setting / JSON 객체"
FC_HOME = HOME_INFO
HOME_POINT = "home_point"
NATIVE_TRACK_ROWS = frozenset((BOX_POSITION, BOX_ATTITUDE, FC_POSITION, FC_YAW, FC_VELOCITY))
NATIVE_HEIGHT_ROWS = frozenset((FC_POSITION, FC_BAROMETRIC, FC_VELOCITY))
PLAYBACK_ROWS = frozenset((
    *_REVIEWED_LAYOUTS,
    FC_HEART, FC_POSITION, FC_HOME, PLAYBACK_RELAY,
    "playback / 0C:03 / FcSignalState", "playback / 0C:04 / FcErrCode",
    "playback / 0B:02 / RC", "playback / 0B:12 / RC 모드",
))
GEO_FIELDS = {
    "raw_latitude": ("latitude_deg", 90, ("GPS.GPSLatitude", "GPS.GPSLatitudeRef"), "NS"),
    "raw_longitude": ("longitude_deg", 180, ("GPS.GPSLongitude", "GPS.GPSLongitudeRef"), "EW"),
}
ATTITUDE_AXES = {"roll": "body_x", "pitch": "body_y"}
MOTION_COLUMNS = {
    "horizontal_speed": "horizontal_speed_m_s", "vertical_speed": "vertical_speed_m_s",
    "heading": "heading_deg", "roll": "roll_deg", "pitch": "pitch_deg",
    "yaw": "yaw_deg", "velocity_x": "velocity_x_m_s", "velocity_y": "velocity_y_m_s",
    "velocity_z": "velocity_z_m_s",
}
FC_MOTION = {
    "yaw": (FC_YAW, "yaw_true", "deg", {"reference": "true_north", "direction": "clockwise"}),
    "velocity_x": (FC_VELOCITY, "vel_n", "m/s", {"axis": "north"}),
    "velocity_y": (FC_VELOCITY, "vel_e", "m/s", {"axis": "east"}),
    "velocity_z": (FC_VELOCITY, "vel_d", "m/s", {"axis": "down"}),
}
TARGET_COLUMNS = {
    "app_version": "app_version",
    "raw_boot_elapsed": "boot_elapsed_s", "raw_flight_elapsed": "flight_elapsed_s",
    "raw_log_elapsed": "log_elapsed_s", "raw_sample_time": "sample_time_utc_s",
    "media_starttime": "media_start_utc_s",
    "raw_latitude": "latitude_deg", "raw_longitude": "longitude_deg",
    "raw_altitude": "height_m", "on_ground": "on_ground", "flight_state": "on_ground", **MOTION_COLUMNS,
}
DECIMAL_TEXT = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?")
EXIF_UTC_OFFSET = re.compile(r"([+-])([01][0-9]|2[0-3]):([0-5][0-9])")
LINKS = ("aircraft_result_ref", "device_result_ref", "session_key",
         "time_basis_ref", "pos_basis_ref", "height_basis_ref")
