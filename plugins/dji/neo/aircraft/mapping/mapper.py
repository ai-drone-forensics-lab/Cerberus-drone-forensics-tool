"""Value-preserving NEO aircraft source-field to common-field mapping."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

from ..contracts import NeoParsedField, NeoParsedRecord
from .rules import BOX_ITEM, RULES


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


def map_aircraft_record(record: NeoParsedRecord) -> NeoMappedRecord:
    """Map one parsed source record without changing its values or snapshot."""

    if record.parsed_snapshot.parse_status in {"error", "unsupported"}:
        return NeoMappedRecord(record, (), (), (), "not_applicable")
    rules = RULES.get(record.record_ref.record_kind, {})
    observations: list[NeoMappedObservation] = []
    unmapped: list[NeoUnmappedField] = []
    for field in record.parsed_snapshot.fields + record.parsed_snapshot.captures:
        if field.field_status != "ok" or field.presence != "present":
            continue
        rule = rules.get(field.field_path)
        role: str | None = None
        if record.record_ref.record_kind == "target_manager.boxes":
            box = BOX_ITEM.fullmatch(field.field_path)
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
