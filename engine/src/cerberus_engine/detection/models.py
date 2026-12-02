"""Detection rules and the parser handoff."""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, Literal
from uuid import UUID

if TYPE_CHECKING:
    from .format_rules import FormatRule
    from ..persistence.detection_store import DetectionInventory, InventoryFile

MatchStage = Literal["S1", "S2", "S3"]
ProbeStatus = Literal["identified", "unknown", "invalid", "unsupported", "pending", "inspection_failed"]


@dataclass(frozen=True, slots=True)
class FormatProbe:
    format: str | None
    version: str | None
    status: ProbeStatus
    basis: str
    confirmed_platform: str | None = None
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class DetectionContext:
    database_path: Path
    file_id: UUID
    original_path: str
    sha256: str
    work_path: Path
    inventory: "DetectionInventory"
    original_links: tuple[dict[str, Any], ...]
    resolve_related: Callable[[UUID], Path]
    find_original_file: Callable[[str, str, str | None, str | None], bool] | None = None

    @property
    def input_source_metadata(self) -> dict[str, Any]:
        return self.inventory.source_metadata


@dataclass(frozen=True, slots=True)
class CompanionRule:
    """Match an original-name suffix or a companion identified by the probe."""

    suffix: str | None
    role: str
    required: bool
    relation_type: str
    require_adjacent_name: bool = False
    block_if_registered: bool = False
    verified_file_key: str | None = None


@dataclass(frozen=True, slots=True)
class DetectionRule:
    """Match an original path and its enclosing containers, nearest first."""

    key: str
    match: Callable[[str, tuple[str, ...]], MatchStage | Sequence[MatchStage] | None]
    probe: Callable[[BinaryIO, Path], FormatProbe]
    formats: tuple[str, ...] = ()
    signature: Callable[[bytes], bool] | None = None
    version: str = "1"
    entry_types: tuple[str, ...] = ("file",)
    pending_reason: str | None = None
    context_check: Callable[[DetectionContext, FormatProbe], FormatProbe] | None = None
    input_check: Callable[["DetectionInventory", Iterable[DetectionContext]], dict] | None = None
    requirements: tuple[str, ...] = ()
    context_check_on_unknown: bool = False
    input_source_rules: tuple[str, ...] = ()
    model_condition: str | None = None
    companions: tuple[CompanionRule, ...] = ()
    platform_hints: tuple[str, ...] = ()
    signature_may_occur_later: bool = False
    extended_signature: bool = False
    entry_check: Callable[["InventoryFile"], FormatProbe] | None = None
    redetect_versions: tuple[str, ...] = ()
    require_observed_model: bool = False
    normalize_observed_model: Callable[[str], str] = str.casefold
    readiness_check: Callable[[FormatProbe], tuple[str, str] | None] | None = None
    integrity_formats: tuple["FormatRule", ...] = ()
    profiles: tuple["ParserProfile", ...] = ()
    redetect_on_version_change: bool = False


@dataclass(frozen=True, slots=True)
class ParserProfile:
    """Bind a parser to an artifact format."""

    key: str
    version: str
    artifact_key: str
    format_version: str | None
    aircraft_model: str | None = None
    manufacturer: str | None = None
    companions: tuple[CompanionRule, ...] = ()
    # None leaves that selector unrestricted.
    data_format: str | None = None
    format_variant: str | None = None
    # Loaded extraction roles and the companions each extraction can consume.
    extraction_roles: tuple[tuple[str, frozenset[str]], ...] | None = field(default=None, compare=False)
    require_available: bool = field(default=False, compare=False)
    # Opt in only when mirrored path/content fully identify parser input;
    # metadata-dependent profiles must retain separate targets.
    content_copy_safe: bool = False


@dataclass(frozen=True, slots=True)
class CandidateResult:
    file_entry_id: UUID
    original_path: str
    match_stage: MatchStage
    status: str
    reason: str
    target_id: UUID | None
    artifact_key: str | None = None
    data_format: str | None = None
    format_version: str | None = None
    match_stages: tuple[MatchStage, ...] = ()
    detail: str | None = None
    hold_kinds: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class DetectionResult:
    input_source_id: UUID
    detection_run_id: UUID
    status: str
    inventory_status: str
    candidates: tuple[CandidateResult, ...]
    search: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class TargetFile:
    file_entry_id: UUID
    file_role: str
    is_required: bool
    original_path: str
    original_locator: dict[str, Any]
    work_path: Path | None
    access_state: str
    content_hash_snapshot: str | None
    size_bytes: int | None
    format_check: dict[str, Any] | None

    @property
    def available(self) -> bool:
        """Return whether a working path was resolved for this session."""
        return self.work_path is not None


@dataclass(frozen=True, slots=True)
class ParsingTarget:
    """A prepared artifact, its input files, and its selected parser profile."""

    target_id: UUID
    case_id: UUID
    input_source_id: UUID
    source_platform: str | None
    source_kind: str
    original_uri: str
    acquisition_source: str | None
    acquired_at: str | None
    source_metadata: dict[str, Any]
    manufacturer: str | None
    device_model: str | None
    data_format: str
    format_version: str | None
    profile_key: str
    profile_version: str
    decision_source: str
    decision_basis: str
    decision_detail: dict[str, Any]
    files: tuple[TargetFile, ...]


@dataclass(frozen=True, slots=True)
class PreparedParsingInput:
    """The Evidence DB, working directory, and ready targets for one input."""

    case_id: UUID
    input_source_id: UUID
    database_path: Path
    workspace_path: Path
    targets: tuple[ParsingTarget, ...]
