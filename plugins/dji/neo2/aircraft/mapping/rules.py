"""NEO2 aircraft source-field to common-field rules (without conversion)."""

from __future__ import annotations

import re


# (record kind, original field name) -> (common field, role)
RULES: dict[str, dict[str, tuple[str, str | None]]] = {
    "dat.tz_fs_input_record_data": {
        "tz_fs_input_record_data.drone_on_ground": ("flight_state", "on_ground_flag"),
    },
    "dat.osd_home_data": {
        "osd_home_data.longtitude": ("raw_longitude", "home_point"),
        "osd_home_data.latitude": ("raw_latitude", "home_point"),
    },
    "dat.tz_dronectrl_info_record_data": {
        "tz_dronectrl_info_record_data.on_ground": ("flight_state", "on_ground_flag"),
    },
    "dat.osd_general_data": {
        "osd_general_data.longtitude": ("raw_longitude", None),
        "osd_general_data.latitude": ("raw_latitude", None),
        "osd_general_data.relative_height": ("raw_altitude", "osd_relative_height"),
        "osd_general_data.vgx": ("velocity_x", None),
        "osd_general_data.vgy": ("velocity_y", None),
        "osd_general_data.vgz": ("velocity_z", None),
        "osd_general_data.mode1": ("flight_mode", None),
        "osd_general_data.roll": ("roll", None),
        "osd_general_data.pitch": ("pitch", None),
        "osd_general_data.yaw": ("yaw", None),
    },
    "dat.gnss_general_data_0": {
        "gnss_general_data_0.longitude_0": ("raw_longitude", "gnss"),
        "gnss_general_data_0.latitude_0": ("raw_latitude", "gnss"),
        "gnss_general_data_0.height_0": ("raw_altitude", "gnss_height"),
        "gnss_general_data_0.total_svs_num_0": ("raw_satellite_count", None),
    },
    "dat.mr_controller": {
        "mr_controller.cur_mis_type": ("flight_task", "mission_type"),
        "mr_controller.motor_state": ("motor_state", "controller"),
    },
    "dat.l_api_command": {
        "l_api.cmd": ("request_command", "basic_cmd_code"),
        "l_api.index": ("request_parameters", "index"),
    },
    "dat.impact_warning": {
        "dat.impact_warning": ("warning_event", "impact_diagnostic"),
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
    "export_list.product_info": {
        "product_info.sn": ("aircraft_sn", "export_product_sn"),
        "product_info.type": ("aircraft_model", "product_type"),
        "product_info.drone_type": ("aircraft_model", "drone_type"),
    },
    "unrd.identifier": {
        "unrd.ProductSN": ("aircraft_sn", "unrd_product_sn"),
    },
    "edcf.gis_info": {
        "edcf.ID": ("media_id", "gis_id"),
        "edcf.uuid": ("media_id", "gis_uuid"),
        "edcf.file_name": ("file_path", "original_media_path"),
        "edcf.file_basename": ("file_name", "edcf_basename"),
        "edcf.file_type": ("media_type", "file_type_code"),
        "edcf.encode_format": ("media_type", "encode_format_code"),
    },
    "srt.cue": {
        "srt.cue_start": ("raw_log_elapsed", "media_cue_elapsed"),
        "srt.latitude": ("raw_latitude", "srt"),
        "srt.longitude": ("raw_longitude", "srt"),
        "srt.rel_alt": ("raw_altitude", "srt_relative"),
        "srt.abs_alt": ("raw_altitude", "srt_absolute_unverified"),
    },
    "media.file": {
        "media.original_path": ("file_path", "collected_dcim_path"),
        "media.file_basename": ("file_name", "collected_dcim_name"),
    },
    "camera.product_sn": {"get_product_sn": ("aircraft_sn", "camera_product_sn")},
    "system.production_sn": {"production_sn": ("aircraft_sn", "system_production_sn")},
    "focus_track.state": {
        "focus_track.state": ("tracking_state", "state"),
        "focus_track.phase": ("tracking_state", "phase"),
        "focus_track.role": ("tracking_state", "transition_role"),
        "focus_track.transition": ("command_state", "stage_text"),
    },
    "target_manager.mission_change": {
        "tm.mission_from": ("flight_task", "previous_mission_type"),
        "tm.mission_to": ("flight_task", "mission_type"),
        "tm.transition": ("command_state", "stage_text"),
    },
    "target_manager.ml_transition": {
        "ml.from": ("tracking_state", "previous_state"),
        "ml.state": ("tracking_state", "state"),
        "ml.transition": ("command_state", "stage_text"),
    },
    "target_manager.ml_status": {
        "ml.state": ("tracking_state", "state"),
        "ml.result": ("command_state", "ml_result"),
        "ml.error": ("command_state", "ml_error"),
        "ml.status_text": ("command_state", "stage_text"),
    },
    "target_manager.mot_success": {
        "ml.state": ("tracking_state", "state"),
        "ml.result": ("command_state", "ml_result"),
        "ml.error": ("command_state", "ml_error"),
        "ml.status_text": ("command_state", "stage_text"),
    },
    "fl_motion.control_mode": {
        "motion.ctrl_mode_from": ("command_state", "previous_ctrl_mode"),
        "motion.ctrl_mode_to": ("command_state", "ctrl_mode"),
        "motion.transition": ("command_state", "stage_text"),
    },
    "focus_track.warning": {
        "focus_track.warning": ("warning_event", "warning"),
        "focus_track.warning_time": ("warning_event", "raw_time"),
    },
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
    "camera.confirmed_file": {
        "camera.confirmed_path": ("file_path", "confirmed_video_path"),
        "camera.confirmed_basename": ("file_name", "confirmed_video_name"),
    },
    "camera.record_started": {
        "camera.record_started_time": ("media_starttime", None),
    },
    "camera.record_stopped": {
        "camera.stop_record_time": ("media_endtime", None),
    },
}

BOX_ITEM = re.compile(r"^boxes\.items\[(\d+)\]\.(id|center\.x|center\.y|size\.w|size\.h)$")

# These values describe a parent message or the source representation. They
# stay in parsed_snapshot but do not become separate common observations.
SOURCE_METADATA = frozenset({
    "config.name", "config.type", "boxes.count", "sot.raw_code", "dcf.index_raw",
    "osd_general_data.gps_nums", "mr_controller.ctrl_mode",
    "vp.elapsed_s",
    "ml.status_time_raw",
    "product_info.type", "product_info.drone_type", "unrd.BoardSN",
    "edcf.dcf_index", "edcf.video_index", "edcf.image_index",
    "edcf.duration", "edcf.mtime",
    "srt.cue_end", "srt.raw_wallclock",
    "media.size_bytes",
})
