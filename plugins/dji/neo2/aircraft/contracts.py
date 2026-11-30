"""NEO2 aircraft's in-memory ParsedRecord contract for the mapping boundary.

The existing DJI Fly ParsedRecord carries prepared-index fields. Aircraft DAT
and text logs use this narrower source-specific contract with the same logical
record_ref / parsed_snapshot boundary required by the integrated specification.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass
from typing import Any

from .records import AircraftField, AircraftRecord


@dataclass(frozen=True, slots=True)
class Neo2SourceRef:
    evidence_id: str
    source_file_id: str
    source_file: str
    source_sha256: str
    member_path: str
    member_sha256: str
    container_path: str | None = None
    container_sha256: str | None = None


@dataclass(frozen=True, slots=True)
class Neo2Locator:
    locator_space: str
    byte_offset: int
    byte_length: int
    source_byte_offset: int | None = None
    frame_byte_offset: int | None = None
    payload_byte_offset: int | None = None
    row_key: str | None = None


@dataclass(frozen=True, slots=True)
class Neo2RecordRef:
    record_id: str
    record_kind: str
    source: Neo2SourceRef
    session_id: str
    source_sequence: int
    locator: Neo2Locator
    parent_record_id: str | None = None
    record_type: int | None = None
    raw_header: int | None = None
    ticket: int | None = None
    schema_hash: str | None = None
    related_record_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Neo2ParsedField:
    field_path: str
    value_type: str
    value: Any
    locator: Neo2Locator
    field_status: str = "ok"
    presence: str = "present"
    value_encoding: str = "native"
    source_unit: str | None = None
    unit_basis: str | None = None
    sensitivity: str | None = None
    parent_path: str | None = None
    array_index: int | None = None
    error_refs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.field_status not in {"ok", "error"}:
            raise ValueError(f"invalid field_status: {self.field_status}")
        if self.presence not in {"present", "explicit_null", "missing"}:
            raise ValueError(f"invalid presence: {self.presence}")
        if self.presence in {"explicit_null", "missing"} and self.value is not None:
            raise ValueError(f"{self.presence} must not carry a value")
        if self.field_status == "ok" and self.presence == "present" and self.value is None:
            raise ValueError("a present field needs a value; use explicit_null or missing")
        if self.field_status == "error" and not self.error_refs:
            raise ValueError("a field read error needs an issue reference")

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        if self.presence == "missing" or self.field_status == "error":
            result.pop("value")
        elif self.value_type == "array" and isinstance(self.value, tuple):
            result["value"] = list(self.value)
        return result


@dataclass(frozen=True, slots=True)
class Neo2ParseIssue:
    issue_id: str
    stage: str
    code: str
    severity: str
    message: str
    record_id: str
    locator: Neo2Locator
    field_path: str | None = None
    rule_id: str = "dji.neo2.aircraft.parse.v1"
    cause_issue_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Neo2ParsedSnapshot:
    fields: tuple[Neo2ParsedField, ...]
    captures: tuple[Neo2ParsedField, ...]
    auxiliary: tuple[Neo2ParsedField, ...]
    context_inputs: tuple[Neo2ParsedField, ...]
    parse_status: str
    errors: tuple[Neo2ParseIssue, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "fields": [field.to_dict() for field in self.fields],
            "captures": [field.to_dict() for field in self.captures],
            "auxiliary": [field.to_dict() for field in self.auxiliary],
            "context_inputs": [field.to_dict() for field in self.context_inputs],
            "parse_status": self.parse_status,
            "errors": [asdict(issue) for issue in self.errors],
        }


@dataclass(frozen=True, slots=True)
class Neo2ParsedRecord:
    parser_version: str
    profile_id: str
    profile_revision: str
    manufacturer: str
    model: str
    platform: str
    record_ref: Neo2RecordRef
    parsed_snapshot: Neo2ParsedSnapshot

    def to_dict(self) -> dict[str, Any]:
        return {
            "parser_version": self.parser_version,
            "profile_id": self.profile_id,
            "profile_revision": self.profile_revision,
            "manufacturer": self.manufacturer,
            "model": self.model,
            "platform": self.platform,
            "record_ref": asdict(self.record_ref),
            "parsed_snapshot": self.parsed_snapshot.to_dict(),
        }


_BOX_FIELD = re.compile(r"^boxes\.items\[(\d+)\]\.")
_IDENTIFIERS = frozenset({"get_product_sn", "production_sn",
                          "product_info.sn", "unrd.ProductSN"})
_GNSS_CLOCK_FIELDS = frozenset({
    "gnss_general_data_0.utc_date_0",
    "gnss_general_data_0.utc_time_0",
    "gnss_general_data_0.timestamp_0",
})
_SOURCE_UNITS = {
    "osd_general_data.longtitude": "rad",
    "osd_general_data.latitude": "rad",
    "osd_general_data.relative_height": "dm",
    "osd_general_data.vgx": "dm/s",
    "osd_general_data.vgy": "dm/s",
    "osd_general_data.vgz": "dm/s",
    "osd_general_data.pitch": "0.1deg",
    "osd_general_data.roll": "0.1deg",
    "osd_general_data.yaw": "0.1deg",
    "gnss_general_data_0.longitude_0": "1e-7deg",
    "gnss_general_data_0.latitude_0": "1e-7deg",
    "fmu_fly_extend.in_air_time": "s",
    "srt.latitude": "deg", "srt.longitude": "deg",
    "srt.rel_alt": "m", "srt.abs_alt": "m",
}
_ISSUE_RULES = {
    "DAT_RESYNC_GAP": "dji.neo2.dat.frame.resync.v1",
    "DAT_TRUNCATED_FRAME": "dji.neo2.dat.frame.boundary.v1",
    "DAT_INVALID_LENGTH": "dji.neo2.dat.frame.length.v1",
    "DAT_CRC_MISMATCH": "dji.neo2.dat.frame.crc16.v1",
    "DAT_SCHEMA_UNMATCHED": "dji.neo2.dat.schema.select.v1",
    "NON_FINITE_NUMBER": "dji.neo2.dat.field.numeric.v1",
    "BOX_ITEM_PARTIAL": "dji.neo2.target_manager.box_item.v1",
    "BOX_COUNT_MISMATCH": "dji.neo2.target_manager.box_count.v1",
}


def _convert_field(raw: AircraftRecord, field: AircraftField) -> Neo2ParsedField:
    is_dat = raw.record_kind.startswith("dat.")
    if is_dat:
        space = "xor_decoded_payload"
        source_offset = raw.byte_offset + 10 + field.byte_offset
        encoding = "ticket_xor"
    else:
        space = raw.locator_space if raw.locator_space != "source_file" else "source_text_block"
        source_offset = (raw.byte_offset + field.byte_offset
                         if raw.locator_space == "source_file" else None)
        encoding = "native"
    box = _BOX_FIELD.match(field.field_path)
    return Neo2ParsedField(
        field_path=field.field_path,
        value_type=field.value_type,
        value=tuple(field.value) if isinstance(field.value, list) else field.value,
        locator=Neo2Locator(
            space, field.byte_offset, field.byte_length, source_offset,
            frame_byte_offset=raw.byte_offset if is_dat else None,
            payload_byte_offset=field.byte_offset if is_dat else None,
            row_key=raw.row_key,
        ),
        presence=field.presence,
        value_encoding=encoding,
        source_unit=_SOURCE_UNITS.get(field.field_path),
        unit_basis=("dji.neo2.aircraft.source_units.v1"
                    if field.field_path in _SOURCE_UNITS else None),
        sensitivity="aircraft_serial_number" if field.field_path in _IDENTIFIERS else None,
        parent_path="boxes.items" if box else None,
        array_index=int(box.group(1)) if box else None,
    )


def from_aircraft_record(raw: AircraftRecord) -> Neo2ParsedRecord:
    """Freeze one source record's original parse before the mapper sees it."""

    is_dat_frame = raw.record_kind.startswith("dat.") and raw.record_kind != "dat.invalid_span"
    source = Neo2SourceRef(
        evidence_id=raw.evidence_id,
        source_file_id=raw.source_file_id,
        source_file=raw.member_path,
        source_sha256=raw.source_sha256,
        member_path=raw.member_path,
        member_sha256=raw.source_sha256,
    )
    issues = tuple(
        Neo2ParseIssue(
            issue_id=hashlib.sha256(
                f"{raw.record_id}:{index}:{issue.code}:{issue.byte_offset}".encode()
            ).hexdigest(),
            stage="parse", code=issue.code,
            severity="warning" if issue.code == "DAT_RESYNC_GAP" else "error",
            message=issue.message, record_id=raw.record_id,
            locator=Neo2Locator(
                "xor_decoded_payload" if issue.field_path else "source_file",
                issue.byte_offset, issue.byte_length,
                raw.byte_offset + 10 + issue.byte_offset if issue.field_path else issue.byte_offset,
                frame_byte_offset=raw.byte_offset if is_dat_frame else None,
                payload_byte_offset=issue.byte_offset if issue.field_path else None,
            ),
            field_path=issue.field_path,
            rule_id=_ISSUE_RULES.get(issue.code, "dji.neo2.aircraft.parse.v1"),
        )
        for index, issue in enumerate(raw.issues)
    )
    parsed_fields = []
    context_inputs = []
    for field in raw.fields:
        converted = _convert_field(raw, field)
        if raw.record_kind == "dat.gnss_general_data_0" and field.field_path in _GNSS_CLOCK_FIELDS:
            context_inputs.append(converted)
        else:
            parsed_fields.append(converted)
    for issue, parsed_issue in zip(raw.issues, issues):
        if issue.field_path is not None:
            parsed_fields.append(Neo2ParsedField(
                field_path=issue.field_path,
                value_type=issue.value_type or "unknown",
                value=None,
                locator=parsed_issue.locator,
                field_status="error",
                value_encoding="ticket_xor",
                error_refs=(parsed_issue.issue_id,),
            ))
    parsed_captures = [_convert_field(raw, field) for field in raw.captures]
    if raw.record_kind == "target_manager.boxes":
        components = {"id": "uint32_t", "center.x": "float", "center.y": "float",
                      "size.w": "float", "size.h": "float"}
        present_indices = {field.array_index for field in parsed_captures
                           if field.array_index is not None}
        present_paths = {field.field_path for field in parsed_captures}
        for index in sorted(present_indices):
            for suffix, value_type in components.items():
                path = f"boxes.items[{index}].{suffix}"
                if path not in present_paths:
                    parsed_captures.append(Neo2ParsedField(
                        field_path=path, value_type=value_type, value=None,
                        locator=Neo2Locator("source_text_block", 0, 0, None),
                        presence="missing", parent_path="boxes.items", array_index=index,
                    ))
    auxiliary = []
    if raw.raw_time is not None:
        auxiliary.append(Neo2ParsedField(
            "source.raw_time", "raw_time", raw.raw_time,
            Neo2Locator("source_text_block", 0, len(raw.raw_time.encode()), raw.byte_offset),
        ))
    if raw.log_level is not None:
        level_offset = raw.raw_text.find(raw.log_level) if raw.raw_text else 0
        auxiliary.append(Neo2ParsedField(
            "source.log_level", "string", raw.log_level,
            Neo2Locator("source_text_block", level_offset, len(raw.log_level.encode()),
                       raw.byte_offset + level_offset),
        ))
    if raw.raw_text is not None:
        text_locator = (Neo2Locator(
            "xor_decoded_payload", 0, max(0, raw.byte_length - 12),
            raw.byte_offset + 10, frame_byte_offset=raw.byte_offset,
            payload_byte_offset=0) if is_dat_frame else
            Neo2Locator("source_file", 0, raw.byte_length, raw.byte_offset))
        auxiliary.append(Neo2ParsedField(
            "source.raw_text", "string", raw.raw_text,
            text_locator,
            sensitivity="aircraft_serial_number" if raw.record_kind.endswith("_sn") else None,
        ))
    snapshot = Neo2ParsedSnapshot(
        fields=tuple(parsed_fields),
        captures=tuple(parsed_captures),
        auxiliary=tuple(auxiliary), context_inputs=tuple(context_inputs),
        parse_status=raw.parse_status, errors=issues,
    )
    return Neo2ParsedRecord(
        parser_version=raw.parser_version, profile_id=raw.profile_id,
        profile_revision=raw.profile_revision,
        manufacturer=raw.manufacturer, model=raw.model, platform=raw.platform,
        record_ref=Neo2RecordRef(
            record_id=raw.record_id, record_kind=raw.record_kind,
            source=source, session_id=raw.session_id,
            source_sequence=raw.source_sequence,
            locator=Neo2Locator(raw.locator_space, raw.byte_offset, raw.byte_length,
                               raw.byte_offset,
                               frame_byte_offset=raw.byte_offset if is_dat_frame else None,
                               row_key=raw.row_key),
            parent_record_id=raw.parent_record_id,
            record_type=raw.record_type, raw_header=raw.raw_header, ticket=raw.ticket,
            schema_hash=raw.schema_hash,
            related_record_ids=raw.related_record_ids,
        ),
        parsed_snapshot=snapshot,
    )
