"""Value-preserving NEO aircraft source-field to common-field mapping."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

from .contract import NeoParsedField, NeoParsedRecord


@dataclass(frozen=True, slots=True)
class NeoMappedObservation:
    common_field: str
    source_field: NeoParsedField
    rule_id: str
    role: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "common_field": self.common_field,
            "source_field": self.source_field.to_dict(),
            "rule_id": self.rule_id,
            "role": self.role,
        }


@dataclass(frozen=True, slots=True)
class NeoUnmappedField:
    field_path: str
    reason_code: str = "NO_MAPPING_RULE"


@dataclass(frozen=True, slots=True)
class NeoMappedRecord:
    parsed_record: NeoParsedRecord
    observations: tuple[NeoMappedObservation, ...]
    analysis_observations: tuple[NeoMappedObservation, ...]
    unmapped_fields: tuple[NeoUnmappedField, ...]
    mapping_status: str

    def to_dict(self) -> dict[str, Any]:
        """One JSON-ready mapping-stage object; the runner owns JSONL writing."""

        parsed = self.parsed_record.to_dict()
        return {
            **{key: parsed[key] for key in (
                "parser_version", "profile_id", "profile_revision",
                "manufacturer", "model", "platform", "record_ref",
                "parsed_snapshot",
            )},
            "observations": [item.to_dict() for item in self.observations],
            "analysis_observations": [item.to_dict() for item in self.analysis_observations],
            "unmapped_fields": [asdict(item) for item in self.unmapped_fields],
            "mapping_status": self.mapping_status,
            "normalization": None,
        }


# (record kind, original field name) -> (common field, role)
_RULES: dict[str, dict[str, tuple[str, str | None]]] = {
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

_BOX_ITEM = re.compile(r"^boxes\.items\[(\d+)\]\.(id|center\.x|center\.y|size\.w|size\.h)$")


def map_aircraft_record(record: NeoParsedRecord) -> NeoMappedRecord:
    """Map one parsed source record without changing its values or snapshot."""

    if record.parsed_snapshot.parse_status in {"error", "unsupported"}:
        return NeoMappedRecord(record, (), (), (), "not_applicable")
    rules = _RULES.get(record.record_ref.record_kind, {})
    observations: list[NeoMappedObservation] = []
    unmapped: list[NeoUnmappedField] = []
    for field in record.parsed_snapshot.fields + record.parsed_snapshot.captures:
        if field.field_status != "ok" or field.presence != "present":
            continue
        rule = rules.get(field.field_path)
        role: str | None = None
        if record.record_ref.record_kind == "target_manager.boxes":
            box = _BOX_ITEM.fullmatch(field.field_path)
            if box:
                rule = ("target_bbox", f"item[{box.group(1)}].{box.group(2)}")
            elif field.field_path == "boxes.items" and field.value == ():
                rule = ("target_bbox", "empty_array")
        if rule is None:
            unmapped.append(NeoUnmappedField(field.field_path))
            continue
        common_field, role = rule
        rule_key = re.sub(r"\[\d+\]", "[]", field.field_path)
        observations.append(NeoMappedObservation(
            common_field=common_field, source_field=field,
            rule_id=f"dji.neo.aircraft.{rule_key}.v1", role=role,
        ))
    status = ("partial" if record.parsed_snapshot.parse_status == "partial" else "ok") if observations else "not_applicable"
    return NeoMappedRecord(record, tuple(observations), (), tuple(unmapped), status)
