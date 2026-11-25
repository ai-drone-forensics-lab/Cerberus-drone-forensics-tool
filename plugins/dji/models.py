"""Immutable boundary objects used between parsing and mapping."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, TypeAlias


JsonScalar = str | int | float | bool | None


@dataclass(frozen=True, slots=True)
class EvidenceFileRef:
    """A file selected by the future Evidence DB adapter.

    Absolute paths are runtime-only input.  Parsed records carry Evidence DB
    identifiers and hashes instead of copying host paths into output.
    """

    evidence_id: str
    file_id: str
    path: Path
    expected_sha256: str | None = None
    logical_name: str | None = None

    def __post_init__(self) -> None:
        if not self.evidence_id.strip():
            raise ValueError("evidence_id must not be empty")
        if not self.file_id.strip():
            raise ValueError("file_id must not be empty")
        object.__setattr__(self, "path", Path(self.path))


@dataclass(frozen=True, slots=True)
class IdentityEvidence:
    """A detector/header fact supplied by the future Evidence DB adapter."""

    key: str
    value: JsonScalar
    source_file_id: str
    source_locator: str


@dataclass(frozen=True, slots=True)
class PreparedFlightRecordTarget:
    """Evidence DB-selected binary, sidecar, and collection manifest."""

    binary: EvidenceFileRef
    index: EvidenceFileRef
    manifest: EvidenceFileRef
    platform: str | None = None
    identity_evidence: tuple[IdentityEvidence, ...] = ()

    def __post_init__(self) -> None:
        _validate_same_evidence(self.binary, self.index)
        _validate_same_evidence(self.binary, self.manifest)
        if any(ref.expected_sha256 is None for ref in (self.binary, self.index, self.manifest)):
            raise ValueError("Evidence DB targets require all three snapshot SHA-256 values")
        if self.binary.logical_name is None:
            raise ValueError("Evidence DB targets require the binary logical_name")
        if self.index.logical_name is None:
            raise ValueError("Evidence DB targets require the index logical_name")
        if self.manifest.logical_name != "format-manifest.json":
            raise ValueError("Evidence DB manifest logical_name must be format-manifest.json")
        if self.platform not in {"android", "ios"}:
            raise ValueError("Evidence DB targets require platform android or ios")
        object.__setattr__(self, "identity_evidence", tuple(self.identity_evidence))


@dataclass(frozen=True, slots=True)
class LocalPreparedFlightRecordTarget:
    """Explicitly unanchored target for local development and fixture tests."""

    binary: EvidenceFileRef
    index: EvidenceFileRef
    manifest: EvidenceFileRef | None = None
    platform: str | None = None
    identity_evidence: tuple[IdentityEvidence, ...] = ()

    def __post_init__(self) -> None:
        _validate_same_evidence(self.binary, self.index)
        if self.manifest is not None:
            _validate_same_evidence(self.binary, self.manifest)
        object.__setattr__(self, "identity_evidence", tuple(self.identity_evidence))


FlightRecordTarget: TypeAlias = (
    PreparedFlightRecordTarget | LocalPreparedFlightRecordTarget
)


def _validate_same_evidence(binary: EvidenceFileRef, index: EvidenceFileRef) -> None:
    if binary.evidence_id != index.evidence_id:
        raise ValueError("binary and index must belong to the same evidence")


@dataclass(frozen=True, slots=True)
class InputProfile:
    manufacturer: str
    model: str
    platform: str | None
    profile: str
    profile_version: str


@dataclass(frozen=True, slots=True)
class FieldLocator:
    """Byte range inside the prepared output payload, not the original ciphertext."""

    payload_byte_offset: int
    byte_length: int


@dataclass(frozen=True, slots=True)
class ParsedField:
    """One source-named value; no common-field mapping is applied here."""

    field_path: str
    value_type: str
    value: JsonScalar
    locator: FieldLocator
    field_status: str = "ok"
    presence: str = "present"
    value_encoding: str = "native"
    source_unit: str | None = None
    unit_basis: str | None = None
    sensitivity: str | None = None


@dataclass(frozen=True, slots=True)
class ParseIssue:
    code: str
    message: str
    field_path: str | None = None
    issue_id: str | None = None
    stage: str | None = None
    severity: str | None = None
    record_id: str | None = None
    locator: IssueLocator | None = None
    rule_id: str | None = None
    cause_issue_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class IssueLocator:
    """Keep original and prepared offsets distinct for a record-local issue."""

    file_id: str
    record_index: int
    source_offset: int
    output_offset: int
    output_payload_byte_offset: int | None = None


@dataclass(frozen=True, slots=True)
class RecordRef:
    """Sidecar provenance; source paths are descriptive strings, never opened."""

    evidence_id: str
    binary_file_id: str
    index_file_id: str
    binary_sha256: str
    index_sha256: str
    manifest_format: str
    flightrecord_version: int
    record_index: int
    record_type: int
    record_structure: str
    candidate_layout: str | None
    feature: str | None
    conversion_status: str
    transform: str
    padding: str
    pkcs7_removed: bool
    output_offset: int
    output_payload_offset: int
    output_payload_length: int
    output_payload_sha256: str
    source_offset: int
    source_payload_offset: int
    source_payload_length: int
    source_payload_sha256: str
    manifest_file_id: str | None = None
    manifest_sha256: str | None = None
    source_file: str | None = None
    source_tar: str | None = None
    source_member: str | None = None
    source_sha256: str | None = None
    decoded_records_source: str | None = None
    decoded_records_source_sha256: str | None = None
    source_record_sequence: int | None = None
    parent_record_id: str | None = None


@dataclass(frozen=True, slots=True)
class ParsedRecord:
    """Owned, immutable snapshot handed directly to common-field mapping."""

    input_profile: InputProfile
    record_ref: RecordRef
    fields: tuple[ParsedField, ...]
    parse_status: str
    issues: tuple[ParseIssue, ...] = ()
    captures: tuple[ParsedField, ...] = ()
    auxiliary: tuple[ParsedField, ...] = ()
    context_inputs: tuple[Any, ...] = ()

    def fields_named(self, field_path: str) -> tuple[ParsedField, ...]:
        """Return all occurrences; duplicate source fields are never collapsed."""

        return tuple(field for field in self.fields if field.field_path == field_path)

    def to_dict(self) -> dict[str, Any]:
        """Produce a JSON-ready snapshot without runtime filesystem paths."""

        return asdict(self)

