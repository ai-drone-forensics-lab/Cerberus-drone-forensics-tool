"""Final value columns from the approved Common migration and C correspondence."""


def common_height_ref(origin_kind):
    """Project consumer labels while preserving the detailed origin in value_basis."""
    return {"gnss_hmsl": "msl", "first_valid_sample": "relative"}.get(origin_kind, origin_kind)


COMMON_COLUMNS = {
    "aircraft_sn": ("aircraft", "serial_number"), "device_model": ("device", "model"),
    "app_id": ("app_info", "app_id"), "app_version": ("app_info", "app_version"),
    "account_email": ("app_info", "account_email"),
    "raw_sample_time": ("time_position", "sample_time_utc_s"),
    "raw_boot_elapsed": ("time_position", "boot_elapsed_s"),
    "raw_flight_elapsed": ("time_position", "flight_elapsed_s"),
    "raw_log_elapsed": ("time_position", "log_elapsed_s"),
    "raw_latitude": ("time_position", "latitude_deg"), "raw_longitude": ("time_position", "longitude_deg"),
    "raw_altitude": ("time_position", "height_m"),
    "raw_position_x": ("time_position", "position_x_m"), "raw_position_y": ("time_position", "position_y_m"),
    "raw_position_z": ("time_position", "position_z_m"),
    "raw_position_status": ("time_position", "position_status"),
    "raw_satellite_count": ("time_position", "satellite_count"),
    "flight_mode": ("behavior", "flight_mode"), "flight_state": ("behavior", "flight_state"),
    "flight_substate": ("behavior", "flight_substate"), "flight_task": ("behavior", "flight_task"),
    "motor_state": ("behavior", "motor_state"), "on_ground": ("behavior", "on_ground"),
    "roll": ("behavior", "roll_deg"), "pitch": ("behavior", "pitch_deg"),
    "yaw": ("behavior", "yaw_deg"), "heading": ("behavior", "heading_deg"),
    "horizontal_speed": ("behavior", "horizontal_speed_m_s"),
    "vertical_speed": ("behavior", "vertical_speed_m_s"),
    "velocity_x": ("behavior", "velocity_x_m_s"), "velocity_y": ("behavior", "velocity_y_m_s"),
    "velocity_z": ("behavior", "velocity_z_m_s"), "motor_rpm": ("behavior", "motor_rpm_json"),
    "tracking_state": ("behavior", "tracking_state"), "target_detection_state": ("behavior", "target_detection_state"),
    "target_bbox": ("behavior", "target_bbox_json"), "warning_event": ("behavior", "warning_events_json"),
    "request_command": ("control", "request_command"), "request_parameters": ("control", "request_parameters_json"),
    "request_result": ("control", "request_result"), "command_state": ("control", "command_state"),
    "flight_action": ("control", "flight_action"), "control_source": ("control", "control_source"),
    "control_aileron": ("control", "control_aileron"), "control_elevator": ("control", "control_elevator"),
    "control_throttle": ("control", "control_throttle"), "control_rudder": ("control", "control_rudder"),
    "manual_control_enabled": ("control", "manual_control_enabled"),
    "gesture_control_available": ("control", "gesture_control_available"),
    "media_id": ("media", "media_id"), "file_name": ("media", "file_name"), "file_path": ("media", "file_path"),
    "media_type": ("media", "media_type"), "media_starttime": ("media", "media_start_utc_s"),
    "media_endtime": ("media", "media_end_utc_s"),
}

TABLE_COLUMNS = {table: {column for target, column in COMMON_COLUMNS.values() if target == table}
                 for table in ("aircraft", "device", "time_position", "behavior", "control", "media", "app_info")}
TABLE_COLUMNS["aircraft"] |= {"manufacturer", "model"}
TABLE_COLUMNS["device"] |= {"platform"}
TABLE_COLUMNS["time_position"] |= {"height_ref", "local_origin_key"}
TABLE_COLUMNS["behavior"] |= {"sample_time_utc_s"}
TABLE_COLUMNS["control"] |= {"event_time_utc_s", "event_role", "link_key"}
AUXILIARY_COLUMNS = {"height_ref", "local_origin_key", "event_role", "link_key"}

LINK_KEYS = {
    "aircraft": (), "device": (), "app_info": ("device_result_ref",),
    "time_position": ("aircraft_result_ref", "device_result_ref", "session_key", "time_basis_ref", "pos_basis_ref", "height_basis_ref"),
    **{table: ("aircraft_result_ref", "device_result_ref", "session_key", "time_basis_ref")
       for table in ("behavior", "control", "media")},
}
JSON_COLUMNS = {"motor_rpm_json", "target_bbox_json", "warning_events_json", "request_parameters_json"}
REAL_COLUMNS = {"sample_time_utc_s", "boot_elapsed_s", "flight_elapsed_s", "log_elapsed_s", "latitude_deg",
    "longitude_deg", "height_m", "position_x_m", "position_y_m", "position_z_m", "roll_deg", "pitch_deg",
    "yaw_deg", "heading_deg", "horizontal_speed_m_s", "vertical_speed_m_s", "velocity_x_m_s", "velocity_y_m_s",
    "velocity_z_m_s", "event_time_utc_s", "media_start_utc_s", "media_end_utc_s", "control_aileron", "control_elevator",
    "control_throttle", "control_rudder"}
INTEGER_COLUMNS = {"satellite_count", "on_ground", "manual_control_enabled", "gesture_control_available"}
NATIVE_CONTROL_COLUMNS = {"control_aileron", "control_elevator", "control_throttle", "control_rudder"}
SOURCE_REF_KEYS = {"source_input_ref", "source_file_ref", "run_id", "record_id", "profile_id", "profile_revision",
                   "snapshot_id", "observation_id", "path"}
QUALITY_KEYS = {"status", "unit", "time_basis", "coordinate_frame", "basis_refs", "rule_id", "source_refs", "context", "reason_code"}
BASIS_KEYS = {"basis_ref", "kind", "key", "unit", "time_basis", "coordinate_frame", "reference_key", "anchor_record_ref", "definition", "uncertainty"}
RESULT_KEYS = {"result_id", "table", "occurrence", "observation_role", "values", "quality", "links", "source_location"}
NORMALIZATION_KEYS = {"run_id", "version", "config_hash", "status", "bases", "records", "analysis_results", "issues"}
REASON_CODES = {
    "NORMALIZATION_COORDINATE_BASIS_UNCONFIRMED": "info",
    "NORMALIZATION_POSITION_UNAVAILABLE": "info",
    "NORMALIZATION_SOURCE_NULL": "info", "NORMALIZATION_NOT_RECORDED": "info",
    "NORMALIZATION_TIME_ANCHOR_UNAVAILABLE": "info", "NORMALIZATION_TIME_BASIS_UNCONFIRMED": "info",
    "NORMALIZATION_HEIGHT_ORIGIN_UNAVAILABLE": "info", "NORMALIZATION_UNIT_UNCONFIRMED": "info",
    "NORMALIZATION_RULE_MISSING": "warning", "NORMALIZATION_VALUE_INVALID": "warning",
    "NORMALIZATION_VALUE_OUT_OF_RANGE": "warning", "NORMALIZATION_PAIR_INCOMPLETE": "warning",
    "NORMALIZATION_INPUT_MISMATCH": "error", "NORMALIZATION_INPUT_INVALID": "error",
    "NORMALIZATION_INPUT_INCOMPLETE": "error", "INTERNAL_UNEXPECTED": "error",
}
