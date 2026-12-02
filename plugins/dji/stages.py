"""Immutable contracts for mapping and normalization stages."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from .models import JsonScalar, ParseIssue, ParsedField, ParsedRecord


@dataclass(frozen=True, slots=True)
class MappedValue:
    """A source field associated with a common key without conversion."""

    common_field: str
    source_field: ParsedField
    rule_id: str
    quality: str = "preserved"


@dataclass(frozen=True, slots=True)
class AnalysisKey:
    key: str
    source_field: ParsedField
    rule_id: str


@dataclass(frozen=True, slots=True)
class MappedRecord:
    parsed_record: ParsedRecord
    observations: tuple[MappedValue, ...]
    analysis_keys: tuple[AnalysisKey, ...]
    mapping_status: str
    issues: tuple[ParseIssue, ...] = ()

    def observations_named(self, common_field: str) -> tuple[MappedValue, ...]:
        return tuple(
            item for item in self.observations if item.common_field == common_field
        )

    def analysis_keys_named(self, key: str) -> tuple[AnalysisKey, ...]:
        return tuple(item for item in self.analysis_keys if item.key == key)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class NormalizedField:
    field: str
    value: JsonScalar
    unit: str | None
    quality: str
    method: str | None
    basis_ref: str | None
    source_common_fields: tuple[str, ...]
    reason_code: str | None = None
    coordinate_frame: str | None = None
    height_ref: str | None = None
    time_basis: str | None = None


@dataclass(frozen=True, slots=True)
class NormalizedRecord:
    mapped_record: MappedRecord
    fields: tuple[NormalizedField, ...]
    normalization_status: str
    issues: tuple[ParseIssue, ...] = ()

    def fields_named(self, field: str) -> tuple[NormalizedField, ...]:
        return tuple(item for item in self.fields if item.field == field)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

