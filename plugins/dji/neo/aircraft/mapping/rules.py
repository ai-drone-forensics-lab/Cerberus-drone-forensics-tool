"""NEO aircraft source-field to common-field rules (without conversion)."""

from __future__ import annotations

import re


# (record kind, original field name) -> (common field, role)
RULES: dict[str, dict[str, tuple[str, str | None]]] = {
    "dat.osd_general_data": {
        "osd_general_data.longtitude": ("raw_longitude", None),
        "osd_general_data.latitude": ("raw_latitude", None),
        "osd_general_data.mode1": ("flight_mode", None),
        "osd_general_data.roll": ("roll", None),
        "osd_general_data.pitch": ("pitch", None),
        "osd_general_data.yaw": ("yaw", None),
    },
    "dat.gnss_general_data_0": {
        "gnss_general_data_0.height_0": ("raw_altitude", None),
        "gnss_general_data_0.total_svs_num_0": ("raw_satellite_count", None),
    },
    "dat.fmu_fly_core": {
        "fmu_fly_core.flight_state": ("flight_state", None),
        "fmu_fly_core.motor_state": ("motor_state", None),
        "fmu_fly_core.rc_input_roll": ("control_aileron", None),
        "fmu_fly_core.rc_input_pitch": ("control_elevator", None),
        "fmu_fly_core.rc_input_thr": ("control_throttle", None),
        "fmu_fly_core.rc_input_yaw": ("control_rudder", None),
    },
    "dat.fmu_fly_extend": {
        "fmu_fly_extend.in_air_time": ("raw_flight_elapsed", None),
    },
    "camera.product_sn": {"get_product_sn": ("aircraft_sn", "camera_product_sn")},
    "system.production_sn": {"production_sn": ("aircraft_sn", "system_production_sn")},
    "focus_track.state": {
        "focus_track.state": ("tracking_state", "state"),
        "focus_track.phase": ("tracking_state", "phase"),
        "focus_track.role": ("tracking_state", "transition_role"),
    },
    "focus_track.warning": {"focus_track.warning": ("warning_event", None)},
    "target_manager.sot_index": {
        "sot.command_name": ("request_command", None),
        "sot.index": ("request_parameters", "index"),
        "sot.mission_type": ("request_parameters", "mission_type"),
        "sot.start_timeout": ("request_parameters", "start_timeout"),
        "sot.result_timeout": ("request_parameters", "result_timeout"),
        "sot.mark": ("command_state", "mark"),
        "sot.stage_text": ("command_state", "stage_text"),
        "sot.result_mark": ("request_result", "mark"),
        "sot.result_text": ("request_result", "result_text"),
    },
    "camera.dcf_file": {
        "dcf.index": ("media_id", "dcf_index"),
        "dcf.file_no": ("media_id", "file_no"),
        "dcf.file_name": ("file_path", None),
        "camera.file_basename": ("file_name", None),
    },
    "camera.record_started": {
        "camera.record_started_time": ("media_starttime", None),
    },
    "camera.record_stopped": {
        "camera.stop_record_time": ("media_endtime", None),
    },
}

BOX_ITEM = re.compile(r"^boxes\.items\[(\d+)\]\.(id|center\.x|center\.y|size\.w|size\.h)$")
