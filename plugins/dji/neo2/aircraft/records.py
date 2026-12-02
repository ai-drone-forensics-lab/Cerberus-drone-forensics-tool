"""Read-only input and output contracts for a NEO2 aircraft flight session."""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterator

from plugins.dji._shared.errors import ParseError
from plugins.dji.models import EvidenceFileRef

PARSER_VERSION = "1.3.0"


@dataclass(frozen=True, slots=True)
class AircraftSessionTarget:
    """Files already selected by the Evidence DB for one flight session.

    Every DAT segment is retained. Companion logs are optional because the
    acquisition may be partial. No path discovery or session inference occurs
    inside the parser.
    """

    session_id: str
    dat_files: tuple[EvidenceFileRef, ...]
    cam_log: EvidenceFileRef | None = None
    system_log: EvidenceFileRef | None = None
    focus_track_log: EvidenceFileRef | None = None
    target_manager_log: EvidenceFileRef | None = None
    vp_log: EvidenceFileRef | None = None
    unrd_info: EvidenceFileRef | None = None
    export_list_json: EvidenceFileRef | None = None
    edcf_db: EvidenceFileRef | None = None
    srt_files: tuple[EvidenceFileRef, ...] = ()
    media_files: tuple[EvidenceFileRef, ...] = ()
    fl_motion_log: EvidenceFileRef | None = None

    def __post_init__(self) -> None:
        if not self.session_id or not self.dat_files:
            raise ValueError("session_id and at least one DAT are required")
        object.__setattr__(self, "dat_files", tuple(self.dat_files))
        refs = self.dat_files + tuple(
            ref for ref in (
                self.cam_log,
                self.system_log,
                self.focus_track_log,
                self.target_manager_log,
                self.vp_log, self.unrd_info, self.export_list_json, self.edcf_db,
                self.fl_motion_log,
            ) if ref is not None
        ) + tuple(self.srt_files) + tuple(self.media_files)
        object.__setattr__(self, "srt_files", tuple(self.srt_files))
        object.__setattr__(self, "media_files", tuple(self.media_files))
        if len({ref.file_id for ref in refs}) != len(refs):
            raise ValueError("file references must be distinct")
        if len({ref.evidence_id for ref in refs}) != 1:
            raise ValueError("session files must belong to one evidence")
        if any(not ref.logical_name for ref in refs):
            raise ValueError("each file needs its original member path as logical_name")
        if any(ref.expected_sha256 is None for ref in refs):
            raise ValueError("Evidence DB session files require snapshot SHA-256 values")


@dataclass(frozen=True, slots=True)
class AircraftField:
    field_path: str
    value_type: str
    value: Any
    byte_offset: int
    byte_length: int
    presence: str = "present"


@dataclass(frozen=True, slots=True)
class AircraftIssue:
    code: str
    message: str
    byte_offset: int
    byte_length: int
    field_path: str | None = None
    value_type: str | None = None


@dataclass(frozen=True, slots=True)
class AircraftRecord:
    """One original frame, text message/block, or damaged byte span."""

    record_id: str
    record_kind: str
    session_id: str
    evidence_id: str
    source_file_id: str
    source_sha256: str
    member_path: str
    byte_offset: int
    byte_length: int
    source_sequence: int
    parse_status: str
    fields: tuple[AircraftField, ...] = ()
    captures: tuple[AircraftField, ...] = ()
    issues: tuple[AircraftIssue, ...] = ()
    parent_record_id: str | None = None
    record_type: int | None = None
    raw_header: int | None = None
    ticket: int | None = None
    raw_time: str | None = None
    log_level: str | None = None
    raw_text: str | None = None
    parser_version: str = PARSER_VERSION
    profile_id: str = "dji.neo2.aircraft.flylog"
    profile_revision: str = "1"
    manufacturer: str = "DJI"
    model: str = "NEO2"
    platform: str = "aircraft"
    locator_space: str = "source_file"
    row_key: str | None = None
    schema_hash: str | None = None
    related_record_ids: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return asdict(self)


def sha256_file(ref: EvidenceFileRef) -> str:
    """Verify an Evidence DB snapshot before yielding records from a file."""

    digest = hashlib.sha256()
    with Path(ref.path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    actual = digest.hexdigest()
    if ref.expected_sha256 is not None and actual.lower() != ref.expected_sha256.lower():
        raise ParseError("PARSE_CHECKSUM_MISMATCH",
                         f"SHA-256 snapshot mismatch for file_id={ref.file_id}", path=ref.path)
    return actual


def record_id(sha256: str, member_path: str, offset: int) -> str:
    """Stable source identity: hash + member path + original byte offset."""

    return f"{sha256}:{member_path}:{offset}"


def companion_refs(target: AircraftSessionTarget) -> Iterator[tuple[str, EvidenceFileRef]]:
    for name, ref in (
        ("camera", target.cam_log),
        ("system", target.system_log),
        ("focus_track", target.focus_track_log),
        ("target_manager", target.target_manager_log),
        ("fl_motion", target.fl_motion_log),
        ("vp", target.vp_log),
        ("unrd", target.unrd_info),
        ("export_list", target.export_list_json),
        ("edcf", target.edcf_db),
    ):
        if ref is not None:
            yield name, ref
    for ref in target.srt_files:
        yield "srt", ref
    for ref in target.media_files:
        yield "media", ref
