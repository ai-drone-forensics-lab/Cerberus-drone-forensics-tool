"""Map v14 binary fields to common observations and normalize once."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from .binary_v14 import ParsedBinaryRecord


MAPPING_VERSION = "dji_fly.binary_v14.mapping.6"
NORMALIZATION_VERSION = "dji_fly.binary_v14.normalization.10"

FIELD_RULES = {
    "component_serial.serial": "aircraft_sn",
    "recover.aircraft_sn": "aircraft_sn",
    "recover.app_version": "app_version",
    "custom.update_timestamp": "raw_sample_time",
    "osd.fly_time": "raw_flight_elapsed",
    "osd.latitude": "raw_latitude",
    "osd.longitude": "raw_longitude",
    "osd.altitude": "raw_altitude",
    "osd.gps_num": "raw_satellite_count",
    "osd.flight_mode": "flight_mode",
    "osd.is_motor_up": "motor_state",
    "osd.roll": "roll",
    "osd.pitch": "pitch",
    "osd.yaw": "yaw",
    "osd.speed_x": "velocity_x",
    "osd.speed_y": "velocity_y",
    "osd.speed_z": "velocity_z",
    "osd.voltage_warning": "warning_event",
    "osd.is_compass_error": "warning_event",
    "osd.is_motor_blocked": "warning_event",
    "osd.app_command": "request_command",
    "osd.flight_action": "flight_action",
    "rc.aileron": "control_aileron",
    "rc.elevator": "control_elevator",
    "rc.throttle": "control_throttle",
    "rc.rudder": "control_rudder",
}


def aircraft_serial_sources(records: tuple[ParsedBinaryRecord, ...], model: str) -> frozenset[int]:
    """Select identity within one file, without joining by a prefix alone.

    NEO and NEO2 component-2 serials are verified against aircraft metadata.
    Conflicts retain raw observations but publish no identity.
    """
    recover = {}
    full = {}
    for record in records:
        if record.parse_status != "ok":
            continue
        fields = {field.path: field.value for field in record.fields}
        if record.structure == "recover" and fields.get("recover.aircraft_sn"):
            recover[record.record.index] = fields["recover.aircraft_sn"]
        if (model in {"DJI NEO", "DJI NEO 2"} and record.structure == "component_serial"
                and fields.get("component_serial.component_type") == 2
                and len(fields.get("component_serial.serial", "")) == 20):
            full[record.record.index] = fields["component_serial.serial"]
    if not full:
        return frozenset(recover) if len(set(recover.values())) <= 1 else frozenset()
    values = set(full.values())
    if len(values) != 1 or any(len(sn) != 16 or not next(iter(values)).startswith(sn)
                               for sn in recover.values()):
        return frozenset()
    return frozenset(full)


def map_record(parsed: ParsedBinaryRecord, *, model: str | None = None,
               serial_sources: frozenset[int] | None = None) -> tuple[dict[str, Any], ...]:
    if parsed.parse_status != "ok":
        return ()
    # OSD reports persistent controller codes, not a new send/execute message
    # on every sample. Keep raw fields and observations; expose state only.
    def common_field(path: str) -> str:
        if path in {"recover.aircraft_sn", "component_serial.serial"}:
            if serial_sources is not None and parsed.record.index not in serial_sources:
                return "aircraft_sn_candidate"
            if path == "component_serial.serial" and serial_sources is None:
                return "aircraft_sn_candidate"
        if path in {"osd.app_command", "osd.flight_action"}:
            return "command_state"
        return FIELD_RULES[path]
    return tuple({
        "common_field": common_field(field.path),
        "role": field.path,
        "raw_value": field.value,
        "raw_type": field.value_type,
        "presence": field.presence,
        "source_unit": field.unit,
        "source_field": field.path,
        "payload_offset": field.payload_offset,
        "byte_length": field.byte_length,
        "mapping_rule_id": f"{MAPPING_VERSION}:{field.path}",
    } for field in parsed.fields if field.path in FIELD_RULES)


def normalize_record(parsed: ParsedBinaryRecord,
                     observations: tuple[dict[str, Any], ...]) -> tuple[dict[str, Any], ...]:
    fields = {field.path: field.value for field in parsed.fields}
    result: list[dict[str, Any]] = []
    for item in observations:
        field = item["common_field"]
        raw = item["raw_value"]
        status = "preserved"
        value: Any = raw
        unit = item["source_unit"]
        basis = "source_value"
        reason: str | None = None
        if raw is None:
            status, value, unit, basis = "absent", None, None, "explicit_null"
        elif field == "raw_sample_time":
            try:
                seconds, millis = divmod(raw, 1000)
                value = datetime.fromtimestamp(seconds, tz=timezone.utc).replace(
                    microsecond=millis * 1000).isoformat(timespec="microseconds").replace("+00:00", "Z")
                status, unit, basis = "converted", None, "unix_millisecond_to_UTC"
            except (ValueError, OverflowError, OSError):
                status, value, unit, basis, reason = "no_rule", None, None, "unusable_clock", "INVALID_TIMESTAMP"
        elif field in {"raw_longitude", "raw_latitude"}:
            limit = 180 if field == "raw_longitude" else 90
            value = math.degrees(raw) if isinstance(raw, (int, float)) and math.isfinite(raw) else None
            if fields.get("osd.gps_valid") is not True or value is None or abs(value) > limit:
                status, value, unit, basis, reason = "no_rule", None, None, "gps_valid_required", "INVALID_POSITION"
            else:
                status, unit, basis = "converted", "degree", "WGS84_radian_to_degree"
        elif field == "raw_altitude":
            status, value, unit, basis = "converted", raw / 10, "meter", "takeoff_relative_decimeter"
        elif field in {"velocity_x", "velocity_y", "velocity_z"}:
            status, value, unit, basis = "converted", raw / 10, "meter_per_second", "decimeter_per_second"
        elif field in {"roll", "pitch", "yaw"}:
            status, value, unit, basis = "converted", raw / 10, "degree", "decidegree"
        elif field == "raw_flight_elapsed":
            status, value, unit, basis = "converted", raw / 10, "second", "motor_start_decisecond"
        elif field == "raw_satellite_count":
            unit = "count"
        result.append({
            **item,
            "normalized_value": value,
            "normalized_unit": unit,
            "normalized_basis": basis,
            "normalization_status": status,
            "reason_code": reason,
            "normalization_rule_id": f"{NORMALIZATION_VERSION}:{item['source_field']}",
        })
    return tuple(result)
