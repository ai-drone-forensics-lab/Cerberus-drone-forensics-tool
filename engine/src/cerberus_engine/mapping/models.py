"""Immutable inputs and drafts for common-item mapping."""

from collections.abc import Mapping
from dataclasses import dataclass, field

from cerberus_engine.parsing.errors import freeze
from cerberus_engine.parsing.models import ParsedField


@dataclass(frozen=True, slots=True)
class ObservationDraft:
    common_field: str
    source: ParsedField
    role: str | None = field(default=None, kw_only=True)
    context_fields: tuple[ParsedField, ...] = field(default=(), kw_only=True)
    source_semantics: Mapping = field(default_factory=dict, kw_only=True)
    rule_suffix: str | None = field(default=None, kw_only=True)
    mapping_status: str = field(default="mapped", kw_only=True)

    def __post_init__(self):
        if self.mapping_status not in {"mapped", "partial"}:
            raise ValueError("Invalid observation mapping status")
        object.__setattr__(self, "context_fields", tuple(self.context_fields))
        object.__setattr__(self, "source_semantics", freeze(self.source_semantics))


@dataclass(frozen=True, slots=True)
class MappingIssue:
    code: str
    message: str
    common_field: str | None = field(default=None, kw_only=True)
    sources: tuple[ParsedField, ...] = field(default=(), kw_only=True)
    rule_suffix: str | None = field(default=None, kw_only=True)
    severity: str = field(default="info", kw_only=True)

    def __post_init__(self):
        object.__setattr__(self, "sources", tuple(self.sources))
        if self.severity not in {"info", "warning", "error"}:
            raise ValueError("Invalid mapping issue severity")


@dataclass(frozen=True, slots=True)
class MappingResult:
    observations: tuple[ObservationDraft, ...] = ()
    issues: tuple[MappingIssue, ...] = ()

    def __post_init__(self):
        object.__setattr__(self, "observations", tuple(self.observations))
        object.__setattr__(self, "issues", tuple(self.issues))


@dataclass(frozen=True, slots=True)
class MappingSource:
    """Verified registered source metadata, supplied outside vendor rules."""

    source_file: str
    source_sha256: str
    container_path: str | None = None
    container_sha256: str | None = None
    member_path: str | None = None
    member_sha256: str | None = None

    def __post_init__(self):
        for value in (self.source_sha256, self.container_sha256, self.member_sha256):
            if value is not None and (len(value) != 64 or any(c not in "0123456789abcdef" for c in value)):
                raise ValueError("Source SHA-256 must be a lowercase hexadecimal digest")
        if not self.source_file:
            raise ValueError("A registered source path is required")
        if (self.container_path is None) != (self.container_sha256 is None):
            raise ValueError("Container path and verified hash must be supplied together")
        if (self.member_path is None) != (self.member_sha256 is None):
            raise ValueError("Member path and verified hash must be supplied together")
