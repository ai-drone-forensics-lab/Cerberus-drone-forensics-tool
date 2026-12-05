"""Result types, cancellation and per-run FIMI loading state."""

from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID


class CommonIngestionCancelled(Exception):
    """The Common load was cancelled before commit."""


class _RejectedDependency(Exception):
    """This row depends on an earlier rejected record."""


@dataclass(frozen=True, slots=True)
class CommonIngestionResult:
    database: Path
    source_records: int
    result_rows: int
    common_runs: int
    normalization_failures: int = 0
    rejected_records: int = 0
    log: Path | None = None
    reused: bool = False
    new_source_records: int | None = None
    diagnostics: tuple[dict, ...] = ()


@dataclass(frozen=True, slots=True)
class _Span:
    start: int
    count: int
    parse_run_id: UUID
    target_id: UUID
    input_id: UUID
    members: dict
    profile: str
    revision: str
    plugin: str
    parser_version: str
    parser_config: str | None


@dataclass(slots=True)
class _CommonRun:
    id: UUID
    input_id: UUID
    manifest: dict
    replay: bool
    enrich_timing: bool = False
    enrich_detection: bool = False
    attempted_records: int = 0
    source_records: int = 0
    result_rows: int = 0
    normalization_failures: int = 0
    bases: dict = field(default_factory=dict)
    identities: dict = field(default_factory=dict)
    rejections: list = field(default_factory=list)
    rejected_record_ids: set = field(default_factory=set)
    rejected_basis_refs: set = field(default_factory=set)
    rejected_identity_refs: set = field(default_factory=set)


def _cancel_if_requested(cancel):
    if cancel is not None and cancel.is_set():
        raise CommonIngestionCancelled("Common DB ingestion was cancelled and rolled back.")
