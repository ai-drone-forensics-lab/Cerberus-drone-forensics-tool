"""Conservative Mavic final values; unresolved source semantics stay in JSONL."""

from __future__ import annotations

import math
from typing import Any

from ..records import stable_id
from .physical import RULE as PHYSICAL_RULE, VERIFICATION as PHYSICAL_VERIFICATION
from .clock_alignment import source_elapsed
from .flight_mode import mode_context, state_context


VERSION = "dji.mavic_air2.aircraft.normalization.v12"


def normalize_document(data: dict, *, input_id: str, file_id: str,
                       run_id: str, config_hash: str) -> dict:
    """Return final v4 normalization without changing parsed/mapped input."""
    ref = data["record_ref"]
    observations = data["observations"]
    by_name: dict[str, list[dict]] = {}
    for item in observations:
        by_name.setdefault(item["common_field"], []).append(item)
    used: set[str] = set()
    bases: list[dict] = []
    records: list[dict] = []
    issues: list[dict] = []

    def source_refs(items: list[dict]) -> list[dict]:
        refs = []
        for item in items:
            for source in item["source_fields"]:
                refs.append({
                    "source_input_ref": input_id, "source_file_ref": file_id,
                    "run_id": data["run_id"], "record_id": ref["record_id"],
                    "profile_id": data["profile_id"],
                    "profile_revision": data["profile_revision"],
                    "snapshot_id": ref["snapshot_id"],
                    "observation_id": item["observation_id"],
                    "path": source["field_path"],
                })
        return refs

    def observation(name: str) -> dict | None:
        items = by_name.get(name, [])
        return items[0] if len(items) == 1 else None

    def issue_for(item: dict, code: str, *, severity: str = "warning") -> None:
        source = item["source_fields"][0]
        issues.append({
            "issue_id": stable_id(run_id, item["observation_id"], code),
            "stage": "normalization", "code": code, "severity": severity,
            "message": code, "record_id": ref["record_id"],
            "field_path": source["field_path"], "locator": source["locator"],
            "parent_ref": source.get("parent_ref"),
            "array_index": source.get("array_index"),
            "observation_id": item["observation_id"],
            "rule_id": VERSION, "cause_issue_ids": [], "result_id": None,
        })

    def basis(kind: str, unit: str, *, time_basis: str | None = None,
              frame: str | None = None, items: list[dict],
              shared_key: str | None = None) -> str:
        key = shared_key or f"dji.mavic_air2.{kind}.{ref['record_id']}"
        identifier = stable_id(run_id, kind, key)
        bases.append({
            "basis_ref": identifier, "kind": kind, "key": key,
            "unit": unit, "time_basis": time_basis,
            "coordinate_frame": frame, "reference_key": shared_key,
            "anchor_record_ref": None,
            "definition": {
                "description": ("WGS84 OSD radians converted to decimal degrees"
                                if kind == "position" and frame == "WGS84" else
                                "VIO source-local XYZ retained without a geodetic origin or axis transform"
                                if kind == "position" and frame == "SOURCE_LOCAL" else
                                "Perception 100-microsecond clock converted to relative seconds"
                                if kind == "time" and ref["record_kind"] == "vio.pose" else
                                "kernel uptime in seconds from the original boot"),
                "scope": {"source_file": ref["source"]["source_file"],
                          "session_id": ref["session_id"],
                          **({"local_segment": ref["structure"]["local_segment"]}
                             if shared_key and "local_segment" in ref["structure"] else {})},
                "evidence_refs": [] if shared_key else source_refs(items),
            },
            "uncertainty": ({"geodetic_origin": "unverified",
                             "axis_orientation": "unverified",
                             "vertical_reference": "unverified"}
                            if frame == "SOURCE_LOCAL" else {}),
        })
        return identifier

    def quality(item: dict, status: str, *, unit: str | None = None,
                time_basis: str | None = None,
                frame: str | None = None, basis_refs: tuple[str, ...] = (),
                context: dict | None = None, reason: str | None = None,
                extra: list[dict] | None = None) -> dict:
        related = [item] + (extra or [])
        used.update(obj["observation_id"] for obj in related)
        return {"status": status, "unit": unit, "time_basis": time_basis,
                "coordinate_frame": frame, "basis_refs": list(basis_refs),
                "rule_id": VERSION, "source_refs": source_refs(related),
                "context": context or {}, "reason_code": reason}

    def add(table: str, values: dict, qualities: dict, role: str,
            *, time_basis_ref: str | None = None,
            pos_basis_ref: str | None = None) -> None:
        if not values:
            return
        linked = {"aircraft_result_ref": None, "device_result_ref": None,
                  "session_key": ref["session_id"],
                  "time_basis_ref": time_basis_ref}
        if table == "time_position":
            linked["pos_basis_ref"] = pos_basis_ref
            linked["height_basis_ref"] = None
        used_ids = {source["observation_id"] for meta in qualities.values()
                    for source in meta["source_refs"] if source["observation_id"]}
        field_locations = [
            {"observation_id": item["observation_id"],
             "locators": [source["locator"] for source in item["source_fields"]]}
            for item in observations if item["observation_id"] in used_ids]
        records.append({
            "result_id": stable_id(run_id, data["run_id"], ref["record_id"], table),
            "table": table, "occurrence": 0, "observation_role": role,
            "values": values, "quality": qualities,
            "links": {} if table == "aircraft" else linked,
            "source_location": {"record_locator": ref["locator"],
                                "field_locators": field_locations},
        })

    sn = observation("aircraft_sn")
    if sn:
        add("aircraft", {"serial_number": sn["raw_value"]},
            {"serial_number": quality(sn, "preserved",
                                      context={"role": "production_sn"})},
            "aircraft_identifier")

    position_values: dict[str, Any] = {}
    position_quality: dict[str, dict] = {}
    pos_basis_ref = None
    height_basis_ref = None
    height = observation("raw_altitude")
    origin = ref["structure"].get("height_origin")
    if height and origin and ref["record_kind"] == "dat.osd_general_data":
        anchor = origin["osd"]
        key = "dji.mavic_air2.height." + stable_id(input_id, file_id, origin["motor_start"]["record_id"])
        height_basis_ref = basis("height", "m", items=[height], shared_key=key)
        bases[-1]["anchor_record_ref"] = {
            "source_input_ref": input_id, "source_file_ref": file_id,
            "run_id": data["run_id"], "profile_id": data["profile_id"],
            "snapshot_id": anchor["snapshot_id"], "record_id": anchor["record_id"]}
        bases[-1]["definition"] = {"rule": PHYSICAL_RULE, "origin": origin,
            "verification": PHYSICAL_VERIFICATION, "method": "OSD decimetres; source zero verified near motor start and FS air state; no baseline subtraction"}
        position_values.update(height_m=height["raw_value"] / 10, height_ref="takeoff_relative")
        position_quality["height_m"] = quality(height, "valid", unit="m", basis_refs=(height_basis_ref,),
            context={"rule": PHYSICAL_RULE, "source_scale": 0.1, "origin_record_id": anchor["record_id"]})
        position_quality["height_ref"] = quality(height, "valid", basis_refs=(height_basis_ref,),
            context={"meaning": "per_motor_run_verified_takeoff_zero"})
    latitude, longitude = observation("raw_latitude"), observation("raw_longitude")
    if latitude and longitude:
        raw_lat, raw_lon = latitude["raw_value"], longitude["raw_value"]
        valid = (type(raw_lat) in {int, float} and type(raw_lon) in {int, float}
                 and math.isfinite(raw_lat) and math.isfinite(raw_lon)
                 and abs(raw_lat) <= math.pi / 2 and abs(raw_lon) <= math.pi
                 and (raw_lat != 0 or raw_lon != 0)
                 and latitude["source_semantics"].get("unit") == "rad"
                 and longitude["source_semantics"].get("unit") == "rad")
        if valid:
            pos_basis_ref = basis("position", "deg", frame="WGS84",
                                  items=[latitude, longitude])
        else:
            issue_for(latitude, "OSD_POSITION_UNVERIFIED")
            issue_for(longitude, "OSD_POSITION_UNVERIFIED")
        for column, item, raw in (("latitude_deg", latitude, raw_lat),
                                  ("longitude_deg", longitude, raw_lon)):
            position_values[column] = raw * 180 / math.pi if valid else None
            position_quality[column] = quality(
                item, "valid" if valid else "unavailable", unit="deg",
                frame="WGS84" if valid else None,
                basis_refs=(pos_basis_ref,) if pos_basis_ref else (),
                reason=None if valid else "OSD_POSITION_UNVERIFIED")
    elif latitude or longitude:
        for item in (latitude, longitude):
            if item:
                issue_for(item, "OSD_COORDINATE_PAIR_INCOMPLETE")

    vio_axes = [observation(f"raw_position_{axis}") for axis in "xyz"]
    local_key = None
    if ref["record_kind"] == "vio.pose" and "local_segment" in ref["structure"]:
        local_key = "dji.mavic_air2.local." + stable_id(
            ref["session_id"], ref["source"]["source_file"],
            ref["structure"]["local_segment"])
    if ref["record_kind"] == "vio.pose" and all(vio_axes):
        # SOURCE_LOCAL preserves the measured axes. It does not assert that
        # their origin is home, takeoff, or WGS84, or that Z points upward.
        local_basis_ref = basis("position", "m", frame="SOURCE_LOCAL",
                                items=vio_axes,
                                shared_key=f"{local_key}.position" if local_key else None)
        for axis, item in zip("xyz", vio_axes):
            column = f"position_{axis}_m"
            position_values[column] = item["raw_value"]
            position_quality[column] = quality(
                item, "preserved", unit="m", frame="SOURCE_LOCAL",
                basis_refs=(local_basis_ref,),
                context={"source_axis": axis, "origin": "unverified",
                         "axis_orientation": "unverified",
                         "scale": "metre_scale_correlated_with_navigation_and_gnss"})
            issue_for(item, "VIO_FRAME_OR_ORIGIN_UNVERIFIED")
        pos_basis_ref = local_basis_ref
        if local_key:
            position_values["local_origin_key"] = local_key
            position_quality["local_origin_key"] = quality(
                vio_axes[0], "valid", frame="SOURCE_LOCAL",
                basis_refs=(local_basis_ref,),
                context={"meaning": "source_local_segment_identity",
                         "derivation": "source_file_and_local_segment",
                         "geodetic_origin": "unverified"})

    boot = observation("raw_boot_elapsed")
    time_basis_ref = None
    if boot:
        value = boot["raw_value"]
        valid = type(value) in {int, float} and math.isfinite(value) and value >= 0
        if valid:
            time_basis_ref = basis("time", "s", time_basis="relative", items=[boot])
        else:
            issue_for(boot, "BOOT_ELAPSED_INVALID")
        position_values["boot_elapsed_s"] = value if valid else None
        position_quality["boot_elapsed_s"] = quality(
            boot, "valid" if valid else "unavailable", unit="s",
            time_basis="relative", basis_refs=(time_basis_ref,) if valid else (),
            context={"origin": "boot"},
            reason=None if valid else "BOOT_ELAPSED_INVALID")
    vio_clock = observation("raw_log_elapsed_100us")
    if ref["record_kind"] == "vio.pose" and vio_clock:
        raw_clock = vio_clock["raw_value"]
        time_basis_ref = basis("time", "s", time_basis="relative",
                               items=[vio_clock],
                               shared_key=f"{local_key}.time" if local_key else None)
        position_values["log_elapsed_s"] = raw_clock / 10_000
        position_quality["log_elapsed_s"] = quality(
            vio_clock, "valid", unit="s", time_basis="relative",
            basis_refs=(time_basis_ref,),
            context={"source_unit": "100us", "origin": "perception_clock"})
    counter = observation("raw_dat_counter")
    clock_proven = all(key in ref['structure'] for key in (
        'clock_origin_counter', 'clock_segment', 'clock_origin_offset'))
    if counter and not clock_proven:
        issue_for(counter, 'DAT_CLOCK_UNBRACKETED')
        used.add(counter['observation_id'])
    if counter and clock_proven:
        structure = ref["structure"]
        origin = structure["clock_origin_counter"]
        segment = structure["clock_segment"]
        clock_key = "dji.mavic_air2.dat." + stable_id(
            input_id, file_id, segment)
        # Each basis retains its own counter/bracket evidence; clock.id metadata
        # identifies the shared clock independently of those basis rows.
        time_basis_ref = basis("time", "s", time_basis="relative", items=[counter])
        bases[-1]["definition"] = {
            "description": "DAT header counter relative to first OSD of this file segment",
            "ticks_per_second": 15000,
            "origin_counter": origin,
            "origin_source_byte_offset": structure["clock_origin_offset"],
            "bracket": structure.get('clock_bracket'),
            "scope": {"source_file": ref["source"]["source_file"], "segment": segment},
            "verification": {"method": "GPS stable intervals and type20560 valid timestamp crosscheck",
                             "fixtures": ["FLY056.DAT", "FLY057.DAT"],
                             "rule": "dji.mavic_air2.dat.header_clock.v2",
                             "condition": "OSD observation or own counter inside two OSD records of one segment within one second"},
        }
        bases[-1]["uncertainty"] = {
            "clock": {"id": clock_key}, "utc_origin": "unverified",
            "boot_origin": "unverified", "subsecond_accuracy": "unverified"}
        position_values["log_elapsed_s"] = (counter["raw_value"] - origin) / 15000
        position_quality["log_elapsed_s"] = quality(
            counter, "valid", unit="s", time_basis="relative",
            basis_refs=(time_basis_ref,),
            context={"ticks_per_second": 15000, "origin_counter": origin,
                     "meaning": "elapsed_since_first_osd_in_file_segment"})
    companion = observation("raw_companion_elapsed")
    if companion:
        elapsed = source_elapsed(ref["record_kind"],companion["raw_value"])
        segment = ref["structure"].get("companion_clock_segment")
        if elapsed is not None and segment is not None:
            key="dji.mavic_air2.companion."+stable_id(input_id,file_id,segment)
            time_basis_ref=basis("time","s",time_basis="relative",items=[companion],shared_key=key)
            bases[-1]["definition"]={"description":"File-local companion counter; no DAT or UTC alignment",
                "source_unit":"us" if ref["record_kind"]=="navi_tracking.message" else "s",
                "scope":{"source_file":ref["source"]["source_file"],"segment":segment}}
            bases[-1]["uncertainty"]={"clock":{"id":key},"DAT_alignment":"unverified","UTC_origin":"unverified"}
            position_values["log_elapsed_s"]=elapsed
            position_quality["log_elapsed_s"]=quality(companion,"preserved",unit="s",time_basis="relative",
                basis_refs=(time_basis_ref,),context={"alignment":"source_local_only","segment":segment})
        else:
            used.add(companion["observation_id"])
            issue_for(companion,"COMPANION_TIME_INVALID_OR_UNSEGMENTED")
    gps = observation("raw_sample_time")
    if gps:
        position_values["sample_time_utc_s"] = None
        position_quality["sample_time_utc_s"] = quality(
            gps, "unavailable", unit="s", time_basis="UTC",
            reason="GPS2096_TIME_SCALE_UNVERIFIED")
        issue_for(gps, "GPS2096_TIME_SCALE_UNVERIFIED")
    for common, column in (("raw_satellite_count", "satellite_count"),
                           ("raw_position_status", "position_status")):
        item = observation(common)
        if item:
            raw = item["raw_value"]
            position_values[column] = str(raw) if column == "position_status" else raw
            position_quality[column] = quality(
                item, "preserved", context={"raw_code": raw}
                if column == "position_status" else {})
    add("time_position", position_values, position_quality,
        "home_point" if ref["record_kind"] == "dat.osd_home_data" else "telemetry",
        time_basis_ref=time_basis_ref, pos_basis_ref=pos_basis_ref)
    if height_basis_ref:
        records[-1]["links"]["height_basis_ref"] = height_basis_ref

    behavior_values: dict[str, Any] = {}
    behavior_quality: dict[str, dict] = {}
    if (ref["record_kind"] == "dat.osd_general_data"
            and ref["structure"].get("payload_length_bytes") == 70):
        for common, column in (("velocity_x", "velocity_x_m_s"), ("velocity_y", "velocity_y_m_s"),
                               ("velocity_z", "velocity_z_m_s"), ("roll", "roll_deg"),
                               ("pitch", "pitch_deg"), ("yaw", "yaw_deg")):
            item = observation(common)
            if item and type(item["raw_value"]) is int:
                value = item["raw_value"] / 10
                if common in {"roll", "pitch", "yaw"} and abs(value) > 360:
                    issue_for(item, "OSD_ANGLE_OUT_OF_RANGE")
                    continue
                behavior_values[column] = value
                behavior_quality[column] = quality(item, "valid", unit="deg" if column.endswith("_deg") else "m/s",
                    frame="SOURCE_EULER" if column.endswith("_deg") else "NED",
                    context={"rule": PHYSICAL_RULE, "scale": 0.1, "verification": PHYSICAL_VERIFICATION,
                             "heading_reference": "unverified"} if column.endswith("_deg") else
                            {"rule": PHYSICAL_RULE, "scale": 0.1, "verification": PHYSICAL_VERIFICATION})
        vx, vy, vz = (observation("velocity_"+axis) for axis in "xyz")
        if all(item and type(item["raw_value"]) is int for item in (vx,vy,vz)):
            behavior_values["horizontal_speed_m_s"] = math.hypot(vx["raw_value"],vy["raw_value"])/10
            behavior_quality["horizontal_speed_m_s"] = quality(vx, "valid", unit="m/s",extra=[vy],
                context={"rule": PHYSICAL_RULE, "method": "hypot(vgx,vgy)/10"})
            behavior_values["vertical_speed_m_s"] = -vz["raw_value"]/10
            behavior_quality["vertical_speed_m_s"] = quality(vz, "valid", unit="m/s",
                context={"rule": PHYSICAL_RULE, "positive_direction": "up", "source_positive_direction": "down"})
    for common, column in (("flight_mode", "flight_mode"),
                           ("flight_state", "flight_state"),
                           ("flight_task", "flight_task"),
                           ("motor_state", "motor_state"),
                           ("target_detection_state", "target_detection_state")):
        item = observation(common)
        if item:
            raw = item["raw_value"]
            if column == "flight_state" and item.get("role") == "on_ground_flag":
                # The two streams update at different times; mixing them invents transitions.
                # Keep its parsed and mapped observation, but project only FS input to COMMON.
                if ref["record_kind"] == "dat.tz_dronectrl_info_record_data":
                    used.add(item["observation_id"])
                    continue
                valid = type(raw) is int and raw in (0, 1)
                behavior_values["on_ground"] = raw if valid else None
                behavior_quality["on_ground"] = quality(
                    item, "valid" if valid else "unavailable",
                    context={"meaning": "1=ground, 0=air"},
                    reason=None if valid else "ON_GROUND_CODE_UNSUPPORTED")
                if not valid:
                    issue_for(item, "ON_GROUND_CODE_UNSUPPORTED")
                continue
            behavior_values[column] = str(raw)
            context = {"raw_code": raw}
            if column == "flight_mode" and ref["record_kind"] == "dat.mr_controller":
                context = mode_context(raw, "mr_controller.ctrl_mode")
            elif column == "flight_state" and ref["record_kind"] == "dat.text" and item.get("role") == "fsm_state":
                context = state_context(raw)
            behavior_quality[column] = quality(item, "preserved",
                                               context=context)
    tracking = observation("tracking_state")
    if tracking:
        raw = tracking["raw_value"]
        behavior_values["tracking_state"] = raw.get("tracking_state_token") if isinstance(raw, dict) else str(raw)
        behavior_quality["tracking_state"] = quality(
            tracking, "preserved", context={"transition": raw.get("transition_direction")}
            if isinstance(raw, dict) else {})
    box = observation("target_bbox")
    if box:
        behavior_values["target_bbox_json"] = box["raw_value"]
        behavior_quality["target_bbox_json"] = quality(
            box, "preserved", context={"box_frame": "source_screen_unverified"})
    warnings = by_name.get("warning_event", [])
    if warnings:
        behavior_values["warning_events_json"] = [
            {"role": item["role"], "value": item["raw_value"]}
            for item in warnings]
        behavior_quality["warning_events_json"] = quality(
            warnings[0], "preserved", extra=warnings[1:])
    add("behavior", behavior_values, behavior_quality, "behavior")

    control_values: dict[str, Any] = {}
    control_quality: dict[str, dict] = {}
    for common, column in (("control_aileron", "control_aileron"),
                           ("control_elevator", "control_elevator"),
                           ("control_throttle", "control_throttle"),
                           ("control_rudder", "control_rudder"),
                           ("request_command", "request_command"),
                           ("request_result", "request_result")):
        item = observation(common)
        if item:
            raw = item["raw_value"]
            control_values[column] = str(raw) if column == "request_result" else raw
            control_quality[column] = quality(
                item, "preserved", context={"raw_scale": "unverified"}
                if column.startswith("control_") else {"raw_code": raw}
                if column == "request_result" else {})
    params = observation("request_parameters")
    if params:
        control_values["request_parameters_json"] = params["raw_value"]
        if params.get("role") == "internal_transition_details" and not isinstance(params["raw_value"], dict):
            control_values["request_parameters_json"] = {
                params["source_fields"][0]["field_path"]: params["raw_value"]}
        control_quality["request_parameters_json"] = quality(
            params, "preserved", context={"source_role": params.get("role"),
                                          "request_identity": "unverified"})
    command = observation("command_state")
    if command:
        raw = command["raw_value"]
        control_values["command_state"] = str(raw.get("command_state_to")) if isinstance(raw, dict) else str(raw)
        control_quality["command_state"] = quality(command, "preserved",
            context={"transition": raw, "source_role": command.get("role"),
                     "request_link": "unverified", "physical_success": "unverified"})
    request = observation("request_command")
    response = observation("request_result")
    if response:
        control_quality["request_result"]["context"].update({
            "source_role": response.get("role"), "request_link": "unverified",
            "physical_success": "unverified",
            "code_interpretation": "source_literal_only"})
    if request and request.get("role") == "tracking_submode_request":
        control_quality["request_command"]["context"].update({
            "source_role": "tracking_submode_request", "meaning": "requested_submode",
            "tracking_execution": "unverified"})
    add("control", control_values, control_quality,
        "mixed" if request and response else "request" if request else
        "response" if response else
        "command_state" if command or params else "control_input")

    media_values: dict[str, Any] = {}
    media_quality: dict[str, dict] = {}
    for common, column in (("media_id", "media_id"), ("file_name", "file_name"),
                           ("file_path", "file_path"), ("media_type", "media_type")):
        item = observation(common)
        if item:
            media_values[column] = item["raw_value"]
            media_quality[column] = quality(item, "preserved")
    for common, column in (("media_starttime", "media_start_utc_s"),
                           ("media_endtime", "media_end_utc_s")):
        item = observation(common)
        if item:
            media_values[column] = None
            media_quality[column] = quality(item, "unavailable", unit="s",
                                             time_basis="UTC",
                                             reason="CAMERA_TIMEZONE_UNVERIFIED")
            issue_for(item, "CAMERA_TIMEZONE_UNVERIFIED")
    add("media", media_values, media_quality, "media")

    for item in observations:
        if item["observation_id"] not in used:
            common = item["common_field"]
            code = ("HEIGHT_BASIS_UNVERIFIED" if common == "raw_altitude" else
                    "VIO_FRAME_OR_ORIGIN_UNVERIFIED" if common.startswith("raw_position_") else
                    "PHYSICAL_UNIT_UNVERIFIED" if common in {
                        "velocity_x", "velocity_y", "velocity_z", "roll", "pitch", "yaw"} else
                    "NO_FINAL_RULE")
            issue_for(item, code)
    if (data["parsed_snapshot"]["parse_status"] == "unsupported"
            and data["mapping_status"] == "unmapped"):
        status = "partial" if data["parsed_snapshot"]["errors"] else "completed"
    elif data["mapping_status"] in {"error", "upstream_error"}:
        status = "failed"
    elif issues:
        status = "partial" if records else "failed"
    else:
        status = "completed"
    return {"run_id": run_id, "version": VERSION,
            "config_hash": config_hash, "status": status,
            "bases": bases, "records": records,
            "analysis_results": [], "issues": issues}
