"""Source-preserving Mavic Air 2 aircraft to common-field mapping."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..records import MavicParsedRecord, stable_id


SCHEMA_VERSION = "cerberus.mapped.v4"
MAPPING_VERSION = "dji.mavic_air2.aircraft.mapping.v8"

_SIMPLE: dict[str, dict[str, tuple[str, str | None]]] = {
    "info.product": {"/common/production_sn": ("aircraft_sn", "production_sn")},
    "dat.osd_home_data": {
        "osd_home_data.longtitude": ("raw_longitude", "home_point"),
        "osd_home_data.latitude": ("raw_latitude", "home_point"),
    },
    "dat.tz_dronectrl_info_record_data": {
        "tz_dronectrl_info_record_data.on_ground": ("flight_state", "on_ground_flag"),
    },
    "dat.osd_general_data": {
        "dat.header_counter24": ("raw_dat_counter", "dat_log_clock"),
        "osd_general_data.longtitude": ("raw_longitude", None),
        "osd_general_data.latitude": ("raw_latitude", None),
        "osd_general_data.relative_height": ("raw_altitude", "osd_relative_height"),
        "osd_general_data.vgx": ("velocity_x", None),
        "osd_general_data.vgy": ("velocity_y", None),
        "osd_general_data.vgz": ("velocity_z", None),
        "osd_general_data.pitch": ("pitch", None),
        "osd_general_data.roll": ("roll", None),
        "osd_general_data.yaw": ("yaw", None),
        "osd_general_data.gps_nums": ("raw_satellite_count", None),
    },
    "dat.mr_controller": {
        "mr_controller.ctrl_mode": ("flight_mode", None),
        "mr_controller.motor_state": ("motor_state", None),
        "mr_controller.cur_mis_type": ("flight_task", None),
    },
    "dat.rc_debug_info": {
        "rc_debug_info.A": ("control_aileron", None),
        "rc_debug_info.E": ("control_elevator", None),
        "rc_debug_info.T": ("control_throttle", None),
        "rc_debug_info.R": ("control_rudder", None),
    },
    "dat.tz_fs_input_record_data": {
        "tz_fs_input_record_data.drone_on_ground": ("flight_state", "on_ground_flag"),
        "tz_fs_input_record_data.drone_pos_valid": ("raw_position_status", None),
    },
    "dat.text": {
        "fsm_current_state": ("flight_state", "fsm_state"),
        "api_command_name": ("request_command", "api_command"),
        "tracking_request": ("request_command", "tracking_submode_request"),
        "basic_command_dispatch": ("command_state", "basic_command_dispatch"),
        "execution_observation": ("command_state", "execution_observation"),
        "sdk_ack_observation": ("command_state", "unlinked_sdk_ack"),
        "sdk_ack_code": ("request_result", "unlinked_sdk_ack_code"),
        "motor_stop_reason": ("warning_event", "motor_stop_reason"),
        "diagnostic_message": ("warning_event", "diagnostic"),
    },
    "vio.pose": {
        "timestamp_100us": ("raw_log_elapsed_100us", "vio_clock"),
        "px": ("raw_position_x", "vio_x"),
        "py": ("raw_position_y", "vio_y"),
        "pz": ("raw_position_z", "vio_z"),
    },
    "nav.target_manager": {
        "BOX_detection_flag": ("target_detection_state", None),
    },
    "navi_tracking.message": {"sot_result": ("request_result", "sot_result"),
                              "source.raw_time": ("raw_companion_elapsed", "tracking_microseconds")},
    "target_manager.message": {
        "source.raw_time": ("raw_companion_elapsed", "navigation_seconds"),
        "transition_result": ("request_result", "internal_transition_result"),
    },
    "kernel.message": {"kernel_uptime": ("raw_boot_elapsed", "kernel_uptime")},
    "system.message": {
        "media_uuid": ("media_id", "system_uuid"),
        "media_path": ("file_path", None),
        "media_basename": ("file_name", None),
        "media_kind_token": ("media_type", None),
    },
    "camera.message": {"media_event_time_text": ("media_event_time", "event_time")},
}


@dataclass(frozen=True, slots=True)
class MavicMappedRecord:
    parsed: MavicParsedRecord
    observations: tuple[dict[str, Any], ...]
    status: str
    issues: tuple[dict[str, Any], ...]

    def to_document(self, run_id: str, record_seq: int) -> dict:
        ref = self.parsed.record_ref
        observations = []
        for item in self.observations:
            fields = item["source_fields"]
            observations.append({
                "observation_id": stable_id(run_id, ref["record_id"],
                                            item["common_field"], item["role"],
                                            [f["field_path"] for f in fields]),
                "common_field": item["common_field"], "role": item["role"],
                "mapping_rule_id": item["mapping_rule_id"],
                "mapping_condition_id": "dji.mavic_air2.aircraft.source_role.v1",
                "mapping_status": "mapped", "presence": item["presence"],
                "raw_type": item["raw_type"],
                "raw_value_encoding": "native", "raw_value": item["raw_value"],
                "source_fields": fields, "source_semantics": item["source_semantics"],
                "context_refs": [],
            })
        return {
            "schema_version": SCHEMA_VERSION, "run_id": run_id,
            "record_seq": record_seq,
            "manufacturer": self.parsed.manufacturer,
            "model": self.parsed.model, "platform": self.parsed.platform,
            "profile_id": self.parsed.profile_id,
            "profile_revision": self.parsed.profile_revision,
            "parser_version": self.parsed.parser_version,
            "mapping_version": MAPPING_VERSION,
            "record_ref": ref, "parsed_snapshot": self.parsed.parsed_snapshot,
            "observations": observations, "analysis_observations": [],
            "mapping_status": self.status, "issues": list(self.issues),
            "normalization": None,
        }


def _mapped(common: str, role: str | None, fields: tuple[dict, ...],
            *, raw_value: Any | None = None) -> dict:
    if raw_value is None and len(fields) == 1:
        raw_value = fields[0].get("value")
    if raw_value is None and len(fields) > 1:
        raw_value = {f["field_path"].rsplit(".", 1)[-1]: f.get("value") for f in fields}
    return {"common_field": common, "role": role,
            "mapping_rule_id": f"dji.mavic_air2.aircraft.{fields[0]['field_path']}.to.{common}.v1",
            "source_fields": list(fields),
            "presence": "explicit_null" if all(f["presence"] == "explicit_null" for f in fields) else "present",
            "raw_type": fields[0]["value_type"] if len(fields) == 1 else "object",
            "raw_value": raw_value,
            "source_semantics": fields[0]["source_semantics"] if len(fields) == 1 else {},
            }


def map_record(parsed: MavicParsedRecord) -> MavicMappedRecord:
    ref = parsed.record_ref
    snapshot = parsed.parsed_snapshot
    candidates = snapshot["fields"] + snapshot["captures"] + [
        f for f in snapshot.get("auxiliary",[]) if f["field_path"] == "source.raw_time"]
    mappable = snapshot["parse_status"] not in {"error", "unsupported"}
    usable = {f["field_path"]: f for f in candidates
              if f["field_status"] == "ok" and f["presence"] in {"present", "explicit_null"}}
    observations = []
    used: set[str] = set()
    if mappable:
        rules = dict(_SIMPLE.get(ref["record_kind"], {}))
        if ref['record_kind'].startswith('dat.') and 'dat.header_counter24' in usable:
            rules['dat.header_counter24'] = ('raw_dat_counter', 'dat_log_clock')
        for path, (common, role) in rules.items():
            if path in usable:
                if ref["record_kind"] == "camera.message" and path == "media_event_time_text":
                    event = next((f.get("value") for f in candidates
                                  if f["field_path"] == "media_event"), None)
                    common = "media_starttime" if event == "start" else "media_endtime" if event == "stop" else "media_event_time"
                observations.append(_mapped(common, role, (usable[path],)))
                used.add(path)

        def composite(paths: tuple[str, ...], common: str, role: str) -> None:
            if all(path in usable for path in paths):
                observations.append(_mapped(common, role, tuple(usable[path] for path in paths)))
                used.update(paths)

        if ref["record_kind"] == "dat.gps2096":
            composite(("gps2096.date", "gps2096.time"), "raw_sample_time", "gps_calendar_time")
        elif ref["record_kind"] == "dat.mr_controller":
            composite(("mr_controller.cur_plan_req", "mr_controller.cur_plan"),
                      "request_parameters", "mission_plan_state")
        elif ref["record_kind"] == "navi_tracking.message":
            composite(("tracking_state_token", "transition_direction"),
                      "tracking_state", "transition")
            paths = tuple(f"user_draw_box.{name}" for name in ("x", "y", "width", "height"))
            composite(paths, "target_bbox", "user_draw_box")
            composite(paths, "request_parameters", "user_draw_box")
        elif ref["record_kind"] == "target_manager.message":
            composite(("command_state_from", "command_state_to"),
                      "command_state", "transition")
            paths = tuple(path for path in ("transition_target", "transition_reason")
                          if path in usable)
            if paths:
                composite(paths, "request_parameters", "internal_transition_details")

    issues = []
    for item in candidates:
        if item["field_path"] in used or item["field_path"] in {
            "diagnostic_level", "media_event", "codec"}:
            continue
        code = ("SOURCE_READ_ERROR" if item["field_status"] == "error"
                else "SOURCE_MISSING" if item["presence"] == "missing"
                else "RECORD_NOT_MAPPABLE" if not mappable else "NO_MAPPING_RULE")
        issues.append({
            "issue_id": stable_id(ref["record_id"], item["field_path"], code),
            "stage": "mapping", "code": code, "severity": "info",
            "message": code, "record_id": ref["record_id"],
            "field_path": item["field_path"], "locator": item["locator"],
            "parent_ref": item.get("parent_ref"),
            "array_index": item.get("array_index"),
            "observation_id": None,
            "rule_id": MAPPING_VERSION, "cause_issue_ids": [],
        })
    status = ("upstream_error" if snapshot["parse_status"] == "error"
              else "partial" if snapshot["parse_status"] == "partial"
              else "mapped" if observations else "unmapped")
    return MavicMappedRecord(parsed, tuple(observations), status, tuple(issues))
