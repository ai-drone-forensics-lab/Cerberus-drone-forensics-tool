"""Draft internal DTOs; no Common DB mapping is performed here."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from uuid import UUID, uuid4

from .errors import Diagnostic, freeze, thaw


class Missing(Enum):
    VALUE = "missing"


MISSING = Missing.VALUE


@dataclass(frozen=True, slots=True)
class TargetFile:
    file_entry_id: UUID
    input_source_id: UUID
    logical_path: str
    file_role: str
    is_required: bool
    path: Path | None = None
    sha256: str | None = None
    content_hash_snapshot: str | None = None
    source_platform: str | None = None
    provenance: Mapping = field(default_factory=dict)
    locator_space: str = "source_file"
    work_relative_path: str | None = None
    entry_type: str | None = None
    access_state: str | None = None
    hash_status: str | None = None
    size_bytes: int | None = None
    original_locator: Mapping | None = None

    def __post_init__(self):
        object.__setattr__(self, "provenance", freeze(self.provenance))
        if self.original_locator is not None:
            object.__setattr__(self, "original_locator", freeze(self.original_locator))


def validate_link_metadata(file):
    """Accept registered symlink metadata without opening its destination."""
    from .errors import fail
    target = file.provenance.get("link_target")
    original = file.original_locator
    if (file.entry_type != "symlink" or file.access_state != "NOT_FOLLOWED"
            or file.hash_status != "NOT_APPLICABLE" or file.path is not None
            or file.sha256 is not None or file.content_hash_snapshot is not None
            or file.size_bytes is not None or file.work_relative_path is not None
            or not isinstance(target, str) or not target or "\x00" in target
            or not isinstance(original, Mapping) or original.get("link_target") != target):
        raise fail("INPUT_LINK_METADATA_INVALID", "Registered link metadata is inconsistent.",
                   file_ref=file.file_entry_id)



@dataclass(frozen=True, slots=True)
class ParsingTarget:
    target_id: UUID
    case_id: UUID
    profile_key: str
    profile_version: str
    status: str
    files: tuple[TargetFile, ...]
    manufacturer: str | None = None
    device_model: str | None = None
    data_format: str | None = None
    format_version: str | None = None
    target_fingerprint: str | None = None

    def __post_init__(self):
        object.__setattr__(self, "files", tuple(self.files))


@dataclass(frozen=True, slots=True)
class ParsedField:
    field_path: str
    value: object = MISSING
    data_type: str = "string"
    value_state: str = "present"
    locator: Mapping = field(default_factory=dict)
    occurrence: int = 0
    context: Mapping = field(default_factory=dict)
    diagnostic: Diagnostic | None = None
    value_encoding: str = "json"
    origin: str = "source_value"
    field_id: UUID = field(default_factory=uuid4)

    def validate(self):
        if (not isinstance(self.field_path, str) or not self.field_path
                or type(self.occurrence) is not int or self.occurrence < 0
                or not isinstance(self.field_id, UUID)
                or not isinstance(self.locator, Mapping) or not isinstance(self.context, Mapping)
                or not isinstance(self.data_type, str) or not self.data_type
                or self.value_encoding not in {"json", "base64", "hex", "json-number-lexeme", "structured-components-v1", "object-pairs-v1"}
                or not isinstance(self.origin, str) or not self.origin
                or (self.diagnostic is not None and not isinstance(self.diagnostic, Diagnostic))):
            raise ValueError("Invalid parsed field contract")
        if self.value_state not in {"present", "null", "absent", "unreadable"}:
            raise ValueError("Invalid field value state")
        if ((self.value_state == "present" and (self.value is MISSING or self.value is None))
                or (self.value_state == "null" and self.value is not None)
                or (self.value_state in {"absent", "unreadable"} and self.value is not MISSING)
                or (self.value_state == "unreadable" and self.diagnostic is None)):
            raise ValueError("Invalid value for field state")
        if self.value_state == "present" and self.value_encoding == "object-pairs-v1":
            if (self.data_type != "object" or self.context.get("object_pairs") is not True
                    or not isinstance(self.value, (list, tuple))
                    or any(not isinstance(item, (list, tuple)) or len(item) != 2
                           or not isinstance(item[0], str) for item in self.value)):
                raise ValueError("Ordered object fields require their original named member pairs")

    def __post_init__(self):
        self.validate()
        if self.value is not MISSING:
            object.__setattr__(self, "value", freeze(self.value))
        object.__setattr__(self, "locator", freeze(self.locator))
        object.__setattr__(self, "context", freeze(self.context))

    def to_dict(self):
        result = {"field_id": str(self.field_id), "field_path": self.field_path,
                  "occurrence": self.occurrence, "data_type": self.data_type,
                  "value_state": self.value_state, "value_encoding": self.value_encoding,
                  "origin": self.origin, "locator": thaw(self.locator),
                  "context": thaw(self.context)}
        if self.value is not MISSING:
            result["value"] = thaw(self.value)
        if self.diagnostic:
            result["diagnostic"] = self.diagnostic.to_dict()
        return result


@dataclass(frozen=True, slots=True)
class ReadRecord:
    fields: tuple[ParsedField, ...]
    locator: Mapping
    source_sequence: int = 0
    locator_schema_version: str = "byte-line-v1"
    parent_locator: Mapping | None = None
    element_index: int | None = None
    record_kind: str | None = None
    context: Mapping = field(default_factory=dict)
    record_key: str | None = None
    parent_key: str | None = None

    def __post_init__(self):
        object.__setattr__(self, "fields", tuple(self.fields))
        object.__setattr__(self, "locator", freeze(self.locator))
        object.__setattr__(self, "context", freeze(self.context))
        if self.parent_locator is not None:
            object.__setattr__(self, "parent_locator", freeze(self.parent_locator))


@dataclass(frozen=True, slots=True)
class ParseExecution:
    """Verified execution identity, separate from plugin-supplied record context."""

    profile_id: str
    profile_revision: str
    plugin_id: str
    plugin_version: str
    parser_ruleset_version: str
    output_contract_version: str
    manufacturer: str | None = None
    model: str | None = None
    reader_versions: Mapping = field(default_factory=dict)
    reader_id: str | None = None
    reader_version: str | None = None

    def __post_init__(self):
        object.__setattr__(self, "reader_versions", freeze(self.reader_versions))

    def to_dict(self):
        return {"profile_id": self.profile_id, "profile_revision": self.profile_revision,
                "plugin_id": self.plugin_id, "plugin_version": self.plugin_version,
                "parser_ruleset_version": self.parser_ruleset_version,
                "output_contract_version": self.output_contract_version,
                "manufacturer": self.manufacturer, "model": self.model,
                "reader_versions": thaw(self.reader_versions),
                "reader_id": self.reader_id, "reader_version": self.reader_version}


@dataclass(frozen=True, slots=True)
class ParsedRecord:
    parse_run_id: UUID
    target_id: UUID
    input_source_id: UUID
    file_ref: UUID
    record_kind: str
    fields: tuple[ParsedField, ...]
    locator: Mapping
    parser_ruleset_version: str
    source_sequence: int = 0
    platform: str | None = None
    file_role: str | None = None
    reader_version: str | None = None
    locator_schema_version: str = "byte-line-v1"
    parent_locator: Mapping | None = None
    element_index: int | None = None
    parsed_record_id: UUID = field(default_factory=uuid4)
    schema_version: str = "cerberus-parsed-record-draft-v1"
    context: Mapping = field(default_factory=dict)
    provenance: Mapping = field(default_factory=dict)
    locator_space: str = "source_file"
    parent_record_id: UUID | None = None
    execution: ParseExecution | None = None

    def __post_init__(self):
        object.__setattr__(self, "fields", tuple(self.fields))
        object.__setattr__(self, "locator", freeze(self.locator))
        object.__setattr__(self, "context", freeze(self.context))
        object.__setattr__(self, "provenance", freeze(self.provenance))
        if self.parent_locator is not None:
            object.__setattr__(self, "parent_locator", freeze(self.parent_locator))

    def to_dict(self):
        return {"schema_version": self.schema_version, "record_type": "parsed_record",
                "parse_run_id": str(self.parse_run_id), "target_id": str(self.target_id),
                "input_source_id": str(self.input_source_id),
                "parsed_record_id": str(self.parsed_record_id),
                "parser_ruleset_version": self.parser_ruleset_version,
                "reader_version": self.reader_version,
                "execution": self.execution.to_dict() if self.execution else None,
                "context": thaw(self.context),
                "source": {"file_ref": str(self.file_ref), "platform": self.platform,
                           "file_role": self.file_role,
                           "record_kind": self.record_kind, "locator_schema_version": self.locator_schema_version,
                           "locator": thaw(self.locator), "source_sequence": self.source_sequence,
                           "parent_locator": thaw(self.parent_locator), "element_index": self.element_index,
                           "parent_record_id": str(self.parent_record_id) if self.parent_record_id else None,
                           "locator_space": self.locator_space, "provenance": thaw(self.provenance)},
                "fields": [item.to_dict() for item in self.fields]}


@dataclass(frozen=True, slots=True)
class RunResult:
    parse_run_id: UUID
    status: str
    records: tuple[ParsedRecord, ...]
    diagnostics: tuple[Diagnostic, ...]
    produced_record_count: int | None = None
    execution: ParseExecution | None = None
    persistence_confirmed: bool | None = None

    def __post_init__(self):
        object.__setattr__(self, "records", tuple(self.records))
        object.__setattr__(self, "diagnostics", tuple(self.diagnostics))

    def to_dict(self):
        return {"parse_run_id": str(self.parse_run_id), "status": self.status,
                "parsed_record_count": self.produced_record_count if self.produced_record_count is not None else len(self.records),
                "retained_record_count": len(self.records),
                "persistence_confirmed": self.persistence_confirmed,
                "execution": self.execution.to_dict() if self.execution else None,
                "records": [record.to_dict() for record in self.records],
                "diagnostics": [item.to_dict() for item in self.diagnostics]}
