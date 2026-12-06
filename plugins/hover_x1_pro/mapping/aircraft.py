"""HOVER aircraft common-item correspondence; no values are normalized here."""

from collections import defaultdict
from collections.abc import Mapping
import re

from cerberus_engine.mapping.models import MappingIssue, MappingResult, ObservationDraft


COMMON_FIELDS = (
    "aircraft_sn", "device_model", "app_id", "app_version", "account_email", "raw_sample_time",
    "raw_boot_elapsed", "raw_flight_elapsed", "raw_log_elapsed", "raw_latitude", "raw_longitude",
    "raw_altitude", "raw_position_x", "raw_position_y", "raw_position_z", "raw_position_status",
    "raw_satellite_count", "flight_mode", "flight_state", "flight_substate", "flight_task", "motor_state",
    "roll", "pitch", "yaw", "heading", "horizontal_speed", "vertical_speed", "velocity_x", "velocity_y",
    "velocity_z", "motor_rpm", "tracking_state", "target_detection_state", "target_bbox", "warning_event",
    "request_command", "request_parameters", "request_result", "command_state", "flight_action", "control_source",
    "control_aileron", "control_elevator", "control_throttle", "control_rudder", "manual_control_enabled",
    "gesture_control_available", "media_id", "file_name", "file_path", "media_type", "media_starttime", "media_endtime",
)

UNAVAILABLE = frozenset(("device_model", "app_id", "app_version", "account_email", "target_detection_state",
                         "gesture_control_available"))
DEFERRED = {"target_bbox": "BBOX_COMMON_SHAPE_UNCONFIRMED / BBOX_LAYOUT_UNCONFIRMED",
            "media_endtime": "MEDIA_TIME_SEMANTICS_UNCONFIRMED"}
COVERAGE = {name: {"disposition": "unavailable" if name in UNAVAILABLE else "deferred" if name in DEFERRED else "conditional",
                   "reason": "NO_SOURCE_RULE" if name in UNAVAILABLE else DEFERRED.get(name)}
            for name in COMMON_FIELDS}

ULOG_RULES = {
    "sensor_gps": (("lat", "raw_latitude"), ("lon", "raw_longitude"), ("height", "raw_altitude"),
                   ("fix_type", "raw_position_status"), ("num_sv", "raw_satellite_count"), ("veld", "vertical_speed")),
    "drone_fusion": (("position_x", "raw_position_x"), ("position_y", "raw_position_y"), ("position_z", "raw_position_z"),
                     ("roll", "roll"), ("pitch", "pitch"), ("yaw", "yaw"), ("velocity_x", "velocity_x"),
                     ("velocity_y", "velocity_y"), ("velocity_z", "velocity_z")),
    "fusion_gps": (("filter_gps_lat", "raw_latitude"), ("filter_gps_lon", "raw_longitude"),
                   ("gps_status", "raw_position_status"), ("filter_gps_valid", "raw_position_status"), ("yaw", "heading")),
    "sensor_motor": (("motor_rpm_front_left", "motor_rpm"), ("motor_rpm_back_left", "motor_rpm"),
                     ("motor_rpm_back_right", "motor_rpm"), ("motor_rpm_front_right", "motor_rpm")),
    "control_captain": (("cmd_source", "control_source"),),
    "RCRecvInfo": (("timestamp", "raw_boot_elapsed"), ("control_src_type", "control_source"),
                   ("raw_roll", "control_aileron"), ("convert_roll", "control_aileron"),
                   ("raw_pitch", "control_elevator"), ("convert_pitch", "control_elevator"),
                   ("raw_thrust", "control_throttle"), ("convert_thrust", "control_throttle"),
                   ("raw_yaw", "control_rudder"), ("convert_yaw", "control_rudder")),
    "TrackerFrame": (("tracking_valid", "tracking_state"), ("frame_state", "tracking_state")),
}

# Preserve the clock even when synchronization or its UTC anchors are unconfirmed.
FFC_CLOCK_DATASETS = frozenset(("sensor_gps", "drone_fusion", "fusion_gps", "sensor_motor", "control_captain"))
for _dataset in FFC_CLOCK_DATASETS:
    ULOG_RULES[_dataset] = (("timestamp", "raw_boot_elapsed"), *ULOG_RULES[_dataset])

TRAJECTORY_RULES = (("__parsed.trajectory.utc_time", "raw_sample_time"),
                    ("__parsed.trajectory.flight_time", "raw_flight_elapsed"),
                    ("__parsed.trajectory.presentation_time", "raw_log_elapsed"),
                      ("__parsed.trajectory.latitude", "raw_latitude"),
                      ("__parsed.trajectory.longitude", "raw_longitude"),
                      ("__parsed.trajectory.altitude", "raw_altitude"),
                      ("__parsed.trajectory.flight_speed", "horizontal_speed"))
WAYPOINT_RULES = (("x", "raw_position_x"), ("y", "raw_position_y"), ("z", "raw_position_z"), ("yaw", "yaw"))
SIDECAR_RULES = (("TrajectoryMode", "flight_mode"), ("__parsed.video_path_basename", "file_name"),
                 ("VideoPath", "file_path"), ("StartSystime", "media_starttime"),
                 ("__parsed.Duration.value", "media_endtime"))
MEDIA_RULES = (("MEDIADATA.uuid", "media_id"), ("MEDIADATA.path", "file_path"), ("MEDIADATA.type", "media_type"))
ACQUIRED_RULES = (("__parsed.acquired_media_name", "file_name"), ("__parsed.acquired_media_path", "file_path"),
                  ("__parsed.acquired_media_type", "media_type"))
UBX_RULES = (("utc", "raw_sample_time"), ("lat", "raw_latitude"), ("lon", "raw_longitude"),
             ("hMSL", "raw_altitude"), ("fixType", "raw_position_status"), ("numSV", "raw_satellite_count"))
AIRCRAFT_STATE_PARENTS = frozenset(("Report captain info(", "get_flight_status_response",
                                   "heartbeat_info_response.captain_info", "CaptainRequestAck.info"))
LOG_TRAJECTORY_RULES = (("utc_time", "raw_sample_time"), ("latitude", "raw_latitude"),
    ("longitude", "raw_longitude"), ("altitude", "raw_altitude"), ("gps_status", "raw_position_status"))
FC_INFO_RULES = (("flight_state", "flight_state"), ("navigation_info.gps_status", "raw_position_status"),
    ("navigation_info.position_e.x", "raw_latitude"), ("navigation_info.position_e.y", "raw_longitude"),
    ("navigation_info.position_e.z", "raw_altitude"),
    ("navigation_info.height_to_takeoff_point", "raw_altitude"),
    *(("navigation_info.position_f." + axis, "raw_position_" + axis) for axis in "xyz"),
    *(("navigation_info.velocity_f." + axis, "velocity_" + axis) for axis in "xyz"),
    ("navigation_info.drone_geo_yaw_deg", "heading"))
MESSAGE_RULES = (
    ("get_activate_state_response.manufacture_info.sn", "aircraft_sn"),
    ("get_gps_status_info_response", "raw_position_status"),
    ("heartbeat_info_response.system_state.gps_status", "raw_position_status"),
    ("get_flight_mode_response.type", "flight_mode"),
    ("heartbeat_info_response.flight_mode.type", "flight_mode"),
    ("flying_traj.substate", "flight_substate"),
    ("get_flight_status_response.flying_traj.substate", "flight_substate"),
    ("heartbeat_info_response.captain_info.flying_traj.substate", "flight_substate"),
    ("flying_traj.task", "flight_task"),
    ("get_flight_status_response.flying_traj.task", "flight_task"),
    ("heartbeat_info_response.captain_info.flying_traj.task", "flight_task"),
    ("heartbeat_info_response.can_dynamic_control.can_dynamic_control", "manual_control_enabled"),
)

_MESSAGE_PATHS = frozenset(path for path, _ in MESSAGE_RULES)
FOLLOW_SETTING = "captain_trajectory_settings.follow_settings.trajectory_params.dynamic_control_enable"
_INDEXED = re.compile(r"^(?P<base>__parsed\.(?:state_branches|rpc|additional_rpc))\[(?P<index>[0-9]+)\]\.(?P<name>[^.]+)$")
_EVENT = re.compile(r"^events\.events\[(?P<index>[0-9]+)\]\.id(?:\[[0-9]+\])?$")
_REPEATED_ROOT = re.compile(r"^(?P<name>[A-Za-z_][A-Za-z0-9_]*)\[[0-9]+\](?P<tail>(?:\..*)?)$")
_REQUEST_FIELDS = {
    "set_time_utc_request": ("time_utc", "time_zone", "time_zone_str"),
    "abort_flight_new_request": ("return_type",),
}
_EMPTY_REQUESTS = frozenset(("get_activate_state_request", "get_flight_status_request", "get_flight_mode_request",
                             "get_gps_status_info_request", "start_recording_sync_request", "heartbeat_info_request",
                             "takeoff_request"))


def _canonical_path(path):
    match = _REPEATED_ROOT.fullmatch(path)
    return match["name"] + match["tail"] if match else path


def _without_indexes(path):
    return re.sub(r"\[[0-9]+\]", "", path)


def _empty_object(source):
    return (source.value_state == "present" and source.data_type == "object"
            and isinstance(source.value, (Mapping, tuple)) and len(source.value) == 0)


def _inside(source, parent):
    start, length = parent.locator.get("byte_offset"), parent.locator.get("byte_length")
    child_start, child_length = source.locator.get("byte_offset"), source.locator.get("byte_length")
    if all(type(value) is int for value in (start, length, child_start, child_length)):
        return start <= child_start and child_start + child_length <= start + length
    return True


class _Mapping:
    def __init__(self, record):
        self.record = record
        self.paths = defaultdict(list)
        for source in record.fields:
            self.paths[source.field_path].append(source)
        self.observations = []
        self.issues = []
        self.role_fields = tuple(self.paths.get("__parsed.record_role", ()))

    def add(self, source, common_field, *, context=(), semantics=None, suffix=None):
        self.observations.append(ObservationDraft(
            common_field, source, context_fields=tuple(context), rule_suffix=suffix,
            source_semantics={**source.context.get("source_semantics", {}), **(semantics or {})}))

    def direct(self, rules, *, semantics=None):
        for path, common_field in rules:
            for source in self.paths.get(path, ()):
                self.add(source, common_field, context=self.role_fields, semantics=semantics)

    def message_fields(self):
        structure = self.record.context.get("structure", {})
        is_rpc = structure.get("wrapper") == "[rpc]"
        selected_paths = _MESSAGE_PATHS
        indexed = defaultdict(lambda: defaultdict(list))
        for source in self.record.fields:
            path = _without_indexes(_canonical_path(source.field_path))
            if path in selected_paths:
                indexed[path][source.field_path.split(".", 1)[0]].append(source)
        for selected, common_field in MESSAGE_RULES:
            for sources in indexed.get(selected, {}).values():
                if not (is_rpc or structure.get("message_kind") == "Report captain info" and selected.startswith("flying_traj.")):
                    continue
                if selected.startswith("flying_traj.") and is_rpc:
                    continue
                if len(sources) != 1:
                    self.issue("The same selected message field occurs more than once in one group.", common_field, sources,
                               code="MAPPING_CONDITION_NOT_MET", severity="warning")
                    continue
                source = sources[0]
                if _canonical_path(source.field_path) != selected:
                    self.issue("The selected scalar field has an unsupported repeated shape.", common_field, (source,))
                    continue
                semantics = {"scope": "runtime_capability"} if common_field == "manual_control_enabled" else None
                self.add(source, common_field, context=self.role_fields, semantics=semantics)

    def issue(self, message, common_field, sources, *, code="MAPPING_ON_HOLD", severity="info", suffix=None):
        self.issues.append(MappingIssue(code, message, common_field=common_field, sources=tuple(sources),
                                        severity=severity, rule_suffix=suffix))

    def single(self, sources, common_field, *, description):
        if len(sources) != 1:
            self.issue(description + " is missing or repeated; no candidate was selected.", common_field, sources,
                       code="MAPPING_CONDITION_NOT_MET" if sources else "MAPPING_ON_HOLD",
                       severity="warning" if sources else "info")
            return None
        source = sources[0]
        if source.value_state != "present":
            self.issue(description + " is not a present condition value.", common_field, sources,
                       code="MAPPING_UPSTREAM_ERROR" if source.value_state == "unreadable" else "MAPPING_ON_HOLD",
                       severity="warning" if source.value_state == "unreadable" else "info")
            return None
        return source

    def groups(self, base):
        groups = defaultdict(lambda: defaultdict(list))
        for path, sources in self.paths.items():
            match = _INDEXED.fullmatch(path)
            if match and match["base"] == "__parsed." + base:
                groups[int(match["index"])][match["name"]].extend(sources)
        return groups

    def states(self):
        structure = self.record.context.get("structure", {})
        if structure.get("message_kind") != "Report captain info" and structure.get("wrapper") not in {"[rpc]", "CaptainRequestAck"}:
            return
        for index, group in self.groups("state_branches").items():
            actual = tuple(item for sources in group.values() for item in sources)
            parent = self.single(group.get("parent_path", ()), "flight_state", description="The state parent")
            selection = self.single(group.get("selection", ()), "flight_state", description="The state selection")
            if parent is None or selection is None:
                continue
            expected_parent = {"Report captain info": "Report captain info(",
                "get_flight_status_response": "get_flight_status_response",
                "heartbeat_info_response": "heartbeat_info_response.captain_info",
                "CaptainRequestAck": "CaptainRequestAck.info"}.get(structure.get("message_kind"))
            if parent.value != expected_parent or selection.value != "single":
                self.issue("The captain state branch is not an unambiguous supported selection.",
                           "flight_state", actual, suffix=str(index))
                continue
            name = self.single(group.get("name", ()), "flight_state", description="The state branch name")
            if name is not None:
                self.add(name, "flight_state", context=(parent, selection), semantics={"source_role": "captain_state_branch"})

    def warnings(self):
        if self.record.context.get("structure", {}).get("message_kind") != "PublishToModules":
            return
        for source in self.record.fields:
            match = re.fullmatch(r"__parsed\.exception_events\[(\d+)\]", source.field_path)
            if match:
                originals = self.paths.get(f"exceptions.exceptions[{match[1]}].error_code", ())
                if len(originals) == 1:
                    self.add(source, "warning_event", context=originals,
                             semantics={"source_role": "published_exception", "exception_index": int(match[1])},
                             suffix="exception." + match[1])
        classes = self.paths.get("__parsed.warning_class", ())
        modules = tuple(self.paths.get("module_id", ()))
        events = defaultdict(list)
        for source in self.record.fields:
            match = _EVENT.fullmatch(source.field_path)
            if match is not None:
                events[int(match["index"])].append(source)
        for index, sources in events.items():
            if len(sources) != 1:
                self.issue("The same published event has repeated id fields; no warning was selected.", "warning_event", sources,
                           code="MAPPING_CONDITION_NOT_MET", severity="warning", suffix=str(index))
                continue
            source = sources[0]
            candidates = tuple(item for item in classes if item.occurrence == index)
            category = self.single(candidates, "warning_event", description="The same event's warning classification")
            if category is None:
                continue
            if category.value == "warning":
                self.add(source, "warning_event", context=(category, *modules),
                         semantics={"source_role": "published_warning", "event_index": index})
            elif category.value != "non_warning":
                self.issue("WARNING_SEMANTICS_UNCONFIRMED: the published event has no confirmed warning classification.",
                           "warning_event", (source, category), suffix=str(index))

    def rpc(self):
        groups = self.groups("rpc")
        additional = self.groups("additional_rpc")
        identity = tuple(item for item in self.record.fields if item.field_path in {
            "id", "request_code", "response_code", "session", "session_id", "channel"})
        for index in dict.fromkeys((*groups, *additional)):
            group = groups.get(index, {})
            support = group.get("support", ())
            if len(support) > 1:
                self.issue("The RPC support condition occurs more than once.", "request_command", support,
                           code="MAPPING_CONDITION_NOT_MET", severity="warning")
                continue
            supported = len(support) == 1 and support[0].value_state == "present" and support[0].value == "supported"
            if index in additional and not supported:
                group = additional[index]
                support = ()
            elif not supported:
                actual = tuple(item for sources in group.values() for item in sources)
                self.issue("No supported or structurally confirmed additional RPC was selected.", "request_command", actual)
                continue
            name = self.single(group.get("message_name", ()), "request_command", description="The RPC message name")
            direction = self.single(group.get("direction", ()), "request_command", description="The RPC direction")
            if name is None or direction is None:
                continue
            actual = tuple(item for sources in group.values() for item in sources)
            if direction.value not in {"request", "response"}:
                self.issue("The RPC request/response direction is unknown; no command or result was inferred.",
                           "request_command", actual)
                continue
            context = (name, direction, *support, *identity)
            if direction.value == "request":
                self.add(name, "request_command", context=tuple(item for item in context if item is not name),
                         semantics={"source_role": "request_name"})
            payloads = group.get("payload", ())
            common_field = "request_parameters" if direction.value == "request" else "request_result"
            for payload in payloads:
                self.add(payload, common_field, context=context,
                         semantics={"source_role": "request_payload" if direction.value == "request" else "response_payload"})
            if not payloads:
                self.issue("The confirmed RPC has no parsed payload; a payload was not reconstructed.", common_field,
                           (name, direction), code="MAPPING_SOURCE_MISSING")

    def supported_rpc_fields(self, name, direction, payload, context):
        sources = tuple(item for item in self.record.fields if _inside(item, payload))
        if direction.value == "request":
            selected = {name.value + "." + suffix for suffix in _REQUEST_FIELDS.get(name.value, ())}
            if name.value in _EMPTY_REQUESTS:
                selected.add(name.value)
            common_field = "request_parameters"
        else:
            selected = {name.value} if name.value in {"abort_flight_new_response", "set_time_utc_response", "takeoff_response"} else set()
            common_field = "request_result"
        candidates = tuple(source for source in sources if _without_indexes(source.field_path) in selected)
        counts = defaultdict(list)
        for source in candidates:
            counts[_without_indexes(source.field_path)].append(source)
        duplicates = tuple(source for group in counts.values() if len(group) > 1 for source in group)
        if duplicates:
            self.issue("A selected RPC field occurs more than once; the parameter/result group was not mapped.", common_field,
                       duplicates, code="MAPPING_CONDITION_NOT_MET", severity="warning")
            return
        for source in candidates:
            path = _canonical_path(source.field_path)
            if path not in selected:
                self.issue("The selected RPC field has an unsupported repeated shape.", common_field, (source,))
                continue
            if path == name.value:
                if name.value == "abort_flight_new_response":
                    if source.value_state == "present" and source.data_type != "bool":
                        self.issue("The supported abort response is not its selected bool value.", common_field, (source,))
                        continue
                elif not _empty_object(source):
                    self.issue("The selected RPC requires an original empty object; no replacement payload was made.",
                               common_field, (source,))
                    continue
            self.add(source, common_field, context=context,
                     semantics={"source_role": "request_parameter" if direction.value == "request" else "response_value"})


def map_aircraft(record):
    """Correspond one immutable aircraft record to documented common items."""
    if record.platform != "aircraft":
        return MappingResult()
    if record.execution is not None and not record.execution.profile_id.startswith("hover.x1_pro.aircraft."):
        return MappingResult()
    result = _Mapping(record)
    kind = record.record_kind
    if kind == "ulog_sample":
        dataset = record.locator.get("dataset")
        for path, common_field in ULOG_RULES.get(dataset, ()):
            for source in result.paths.get(path, ()):
                semantics = {"source_dataset": dataset}
                if dataset == "RCRecvInfo" and path.startswith(("raw_", "convert_")):
                    semantics["source_channel"] = "raw" if path.startswith("raw_") else "converted"
                if dataset in {"control_captain", "RCRecvInfo"} and common_field == "control_source":
                    semantics["code_space"] = dataset + "." + path
                result.add(source, common_field, context=result.role_fields, semantics=semantics)
        if dataset == "TrackerFusionInfo":
            sources = tuple(item for item in record.fields if item.field_path.startswith("roi_bboxes[")
                            or item.field_path == "roi_targets_count")
            if sources:
                result.issue("BBOX_LAYOUT_UNCONFIRMED: the 15 scalar values have no confirmed box layout.",
                             "target_bbox", sources)
    elif kind == "ubx_nav_pvt":
        result.direct(UBX_RULES, semantics={"source_role": "gnss_nav_pvt"})
    elif kind == "waypoint":
        result.direct(WAYPOINT_RULES, semantics={"source_role": "waypoint"})
    elif kind == "trajectory_sample":
        markers = result.paths.get("__parsed.trajectory.source", ())
        source_id = markers[0].value if len(markers) == 1 else None
        for path, key in TRAJECTORY_RULES:
            if key == "horizontal_speed" and source_id != 2:
                speeds = tuple(result.paths.get(path, ()))
                if speeds:
                    result.issue("Media source=1 speed is 3D; no common 3D-speed column is approved. Unidentified sources remain unclassified.",
                                 key, speeds)
                continue
            controller = source_id == 2 and key in {"raw_latitude", "raw_longitude", "horizontal_speed"}
            result.direct(((path, key),), semantics={"source_role": "aircraft_sample", "media_source": source_id,
                          "source_subject": "controller_gnss" if controller else "aircraft"})
    elif kind == "key_value":
        result.direct((("hover", "aircraft_sn"),))
    elif kind == "config_property":
        result.direct(((FOLLOW_SETTING, "manual_control_enabled"),), semantics={"scope": "stored_follow_setting"})
    elif kind == "sidecar_property":
        result.direct(tuple(pair for pair in SIDECAR_RULES if pair[1]!='media_endtime'), semantics={"source_role": "sidecar_metadata"})
        units=result.paths.get('__parsed.Duration.unit',())
        starts=result.paths.get('StartSystime',())
        if len(units)==len(starts)==1 and units[0].value=='ms':
            for source in result.paths.get('__parsed.Duration.value',()):
                result.add(source,'media_endtime',context=(*result.role_fields,*units,*starts),semantics={'source_role':'recorded_media_duration'})
    elif kind == "sqlite_row" and record.locator.get("table") == "MEDIADATA":
        for path, common_field in MEDIA_RULES:
            for source in result.paths.get(path, ()):
                if common_field == "media_id" and source.value_state == "null":
                    result.issue("MEDIADATA.uuid is NOT NULL; no media identifier was generated.", common_field,
                                 (source,), code="MAPPING_SOURCE_NULL")
                else:
                    result.add(source, common_field, context=result.role_fields,
                               semantics={"code_space": "MEDIADATA.type"} if common_field == "media_type" else None)
        if result.paths.get("MEDIADATA.createtime"):
            result.issue("MEDIA_TIME_SEMANTICS_UNCONFIRMED: createtime is not a confirmed media end event.",
                         "media_endtime", result.paths["MEDIADATA.createtime"])
    elif kind == "input_metadata":
        role = record.context.get("structure", {}).get("media_role")
        if role in {"acquired_video", "acquired_thumbnail", "acquired_preview", "acquired_last_frame"}:
            result.direct(ACQUIRED_RULES, semantics={"source_role": role})
    elif kind == "trajectory_log_sample":
        source = result.single(result.paths.get("source", ()), "raw_latitude", description="The trajectory subject")
        if source is not None and source.value == "TRAJECTORY_DATA_DRONE":
            result.direct(LOG_TRAJECTORY_RULES, semantics={"source_role": "trajectory_sample", "source_subject": "aircraft"})
        else:
            result.issue("The printed trajectory does not identify an aircraft sample.", "raw_latitude", (source,) if source else ())
    elif kind == "aircraft_message":
        clocks = result.paths.get("__parsed.log.clock", ())
        for source in result.paths.get("__parsed.log.elapsed_token", ()):
            result.add(source, "raw_boot_elapsed", context=clocks,
                       semantics={"source_role": "log_written_time", "source_unit": "ms",
                                  "clock_kind": "CLOCK_BOOTTIME"})
        result.message_fields()
        message = record.context.get("structure", {}).get("message_kind")
        if message == "fc_state_changed":
            result.direct((("state", "flight_state"),))
        elif message == "Fc Info":
            result.direct(FC_INFO_RULES, semantics={"source_role": "fc_navigation_sample",
                                                   "measurement_time_unconfirmed": True})
            for path, sources in result.paths.items():
                if re.fullmatch(r"navigation_info\.drone_motor_rpm\[[0-9]+\]", path):
                    for source in sources:
                        result.add(source, "motor_rpm", semantics={"source_role": "fc_navigation_sample",
                                                                  "measurement_time_unconfirmed": True})
        elif message in {"mission_enter", "mission_exit"}:
            result.direct((("mission", "flight_action"),))
            if message == "mission_exit":
                result.direct((("status", "command_state"),))
        elif message == "det(cls score xyxywh)":
            sources = tuple(item for item in record.fields if item.field_path in {
                "label", "class_id", "score", "x1", "y1", "x2", "y2", "w", "h"})
            result.issue("BBOX_COMMON_SHAPE_UNCONFIRMED: detection coordinates were not converted or split.",
                         "target_bbox", sources)
        result.states()
        result.warnings()
        if record.context.get("structure", {}).get("wrapper") == "[rpc]":
            result.rpc()
    return MappingResult(tuple(result.observations), tuple(result.issues))
