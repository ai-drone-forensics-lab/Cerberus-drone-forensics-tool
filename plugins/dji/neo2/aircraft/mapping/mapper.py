"""Value-preserving NEO2 aircraft source-field to common-field mapping."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

from ..contracts import Neo2Locator, Neo2ParsedField, Neo2ParsedRecord
from .rules import BOX_ITEM, RULES, SOURCE_METADATA


@dataclass(frozen=True, slots=True)
class Neo2MappedObservation:
    common_field: str
    source_field: Neo2ParsedField
    rule_id: str
    role: str | None = None
    quality: str = "preserved"

    def to_dict(self) -> dict[str, Any]:
        return {
            "common_field": self.common_field,
            "source_field": self.source_field.to_dict(),
            "rule_id": self.rule_id,
            "role": self.role,
            "quality": self.quality,
        }


@dataclass(frozen=True, slots=True)
class Neo2UnmappedField:
    field_path: str
    reason_code: str
    locator: Neo2Locator
    field_status: str
    presence: str
    error_refs: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Neo2MappedRecord:
    parsed_record: Neo2ParsedRecord
    observations: tuple[Neo2MappedObservation, ...]
    analysis_observations: tuple[Neo2MappedObservation, ...]
    unmapped_fields: tuple[Neo2UnmappedField, ...]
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


def map_aircraft_record(record: Neo2ParsedRecord) -> Neo2MappedRecord:
    """Map one parsed source record without changing its values or snapshot."""

    record_mappable = record.parsed_snapshot.parse_status not in {"error", "unsupported"}
    rules = RULES.get(record.record_ref.record_kind, {})
    observations: list[Neo2MappedObservation] = []
    unmapped: list[Neo2UnmappedField] = []
    fields = record.parsed_snapshot.fields + record.parsed_snapshot.captures
    if record.record_ref.record_kind == "dat.gnss_general_data_0":
        fields += tuple(field for field in record.parsed_snapshot.context_inputs
                        if field.field_path.endswith(("utc_date_0", "utc_time_0")))
    if (record.record_ref.ticket is not None and
            record.record_ref.record_kind in {
                "dat.osd_general_data", "dat.gnss_general_data_0",
                "dat.mr_controller", "dat.fmu_fly_core", "dat.fmu_fly_extend",
                "dat.l_api_command", "dat.impact_warning", "dat.osd_home_data",
                "dat.tz_dronectrl_info_record_data", "dat.tz_fs_input_record_data"}):
        ref = record.record_ref
        fields += (Neo2ParsedField(
            "record_ref.ticket", "uint32_t", ref.ticket,
            Neo2Locator("source_file", 6, 4, ref.locator.byte_offset + 6)),)
    if record.record_ref.record_kind.startswith(("focus_track.", "target_manager.", "fl_motion.", "vp.")):
        fields += tuple(field for field in record.parsed_snapshot.auxiliary
                        if field.field_path == "source.raw_time"
                        and re.fullmatch(r"\d+(?:\.\d+)?", str(field.value)))
    for field in fields:
        rule = rules.get(field.field_path)
        role: str | None = None
        if field.field_path == "record_ref.ticket":
            rule = ("raw_boot_elapsed", "dat_tick")
        elif record.record_ref.record_kind == "dat.gnss_general_data_0" and field.field_path.endswith("utc_date_0"):
            rule = ("raw_sample_time", "gnss_utc_date")
        elif record.record_ref.record_kind == "dat.gnss_general_data_0" and field.field_path.endswith("utc_time_0"):
            rule = ("raw_sample_time", "gnss_utc_time")
        elif field.field_path == "source.raw_time" and field in record.parsed_snapshot.auxiliary:
            rule = ("raw_log_elapsed", "perception_elapsed")
        if record.record_ref.record_kind == "target_manager.boxes":
            box = BOX_ITEM.fullmatch(field.field_path)
            if box:
                rule = ("target_bbox", f"item[{box.group(1)}].{box.group(2)}")
            elif field.field_path == "boxes.items" and field.value == ():
                rule = ("target_bbox", "empty_array")
        if field.field_status == "error":
            reason = "SOURCE_READ_ERROR"
        elif field.presence == "missing":
            reason = "SOURCE_MISSING"
        elif not record_mappable:
            reason = "RECORD_NOT_MAPPABLE"
        elif rule is None:
            reason = "SOURCE_METADATA" if field.field_path in SOURCE_METADATA else "NO_MAPPING_RULE"
        else:
            reason = None
        if reason is not None:
            unmapped.append(Neo2UnmappedField(
                field_path=field.field_path, reason_code=reason,
                locator=field.locator, field_status=field.field_status,
                presence=field.presence, error_refs=field.error_refs,
            ))
            continue
        assert rule is not None
        common_field, role = rule
        rule_key = re.sub(r"\[\d+\]", "[]", field.field_path)
        observations.append(Neo2MappedObservation(
            common_field=common_field, source_field=field,
            rule_id=f"dji.neo2.aircraft.{rule_key}.to.{common_field}.v1", role=role,
        ))
    if not record_mappable:
        status = "not_applicable"
    elif record.parsed_snapshot.parse_status == "partial":
        status = "partial"
    else:
        status = "ok" if observations else "not_applicable"
    return Neo2MappedRecord(record, tuple(observations), (), tuple(unmapped), status)
