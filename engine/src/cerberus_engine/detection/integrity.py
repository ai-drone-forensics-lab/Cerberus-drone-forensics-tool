"""Check the integrity of registered files without loading parser plugins."""

import json
import sqlite3
from collections import Counter
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import BinaryIO
from uuid import UUID, uuid4

from ..cases.session import CaseSession
from ..evidence.intake import _database_path, recover_missing_working_files, restore_input
from ..evidence.limits import ResourceLimitError
from ..evidence.readers import _local_kind, _open_local
from ..persistence.evidence_store import (
    RegisteredWorkEntry, _audit, _connect, _latest_inventory_event, has_active_workspace,
    read_source, registered_work_entries,
)
from ..workspaces.workspace import local_path, workspace_member_path
from .file_structure import check_file_structure
from .format_rules import FormatRule, format_rules_audit, match_format_rules


type StructureVerdict = tuple[str | None, str | None, str, str]


@dataclass(frozen=True, slots=True)
class FileIntegrity:
    file_entry_id: UUID
    original_path: str
    size_bytes: int | None
    file_format: str | None
    format_version: str | None
    structure_status: str
    reason: str


@dataclass(frozen=True, slots=True)
class IntegrityResult:
    input_source_id: UUID
    detection_run_id: UUID
    status: str
    inventory_status: str
    files: tuple[FileIntegrity, ...]

    @property
    def has_invalid_files(self) -> bool:
        return any(file.structure_status == "INVALID" for file in self.files)


def _catalog_format_rules() -> tuple[FormatRule, ...]:
    from .catalog import catalog_rules

    return tuple(dict.fromkeys(layout for rule in catalog_rules() for layout in rule.integrity_formats))


class IntegrityScan:
    """Reuse checks from files opened during the same detection run."""

    def __init__(self, input_source_id: UUID) -> None:
        self.input_source_id = input_source_id
        self._format_rules = _catalog_format_rules()
        self._checked_files: dict[UUID, FileIntegrity] = {}

    def check_candidate(
        self, file_id: UUID, original_path: str, stream: BinaryIO, size: int, structure: StructureVerdict,
    ) -> FileIntegrity:
        try:
            checked = _check_stream(stream, size, self._format_rules, structure)
        except (OSError, ValueError) as error:
            checked = None, None, "UNVERIFIED", str(error)
        return FileIntegrity(file_id, original_path, size, *checked)

    def record_candidate(self, checked: FileIntegrity) -> None:
        self._checked_files[checked.file_entry_id] = checked

    def finish(self, case: CaseSession) -> IntegrityResult:
        return detect_registered_files(
            case, self.input_source_id, format_rules=self._format_rules, _checked_files=self._checked_files,
        )


def _unavailable(file: RegisteredWorkEntry, reason: str, *, file_format: str | None = None) -> FileIntegrity:
    return FileIntegrity(file.file_id, file.original_path, file.size_bytes,
                         file_format, None, "UNVERIFIED", reason)


def _check_stream(
    stream: BinaryIO, size: int, format_rules: tuple[FormatRule, ...], standard: StructureVerdict | None = None,
) -> StructureVerdict:
    if standard is None:
        standard = check_file_structure(stream, size)
    matched = match_format_rules(stream, format_rules, size, search_frames=standard[0] is None)
    if matched is None:
        return standard
    file_format, version, structure, reason, base_format = matched
    if standard[0] == base_format and standard[2] == "INVALID":
        structure = "INVALID"
        reason = f"{reason} {standard[3]}"
    return file_format, version, structure, reason


def _check_file(
    file: RegisteredWorkEntry, workspace: Path | None, error: str | None, format_rules: tuple[FormatRule, ...],
) -> FileIntegrity:
    if file.access_state != "READY" or not file.work_relative_path:
        return _unavailable(file, f"No readable working file. Access state: {file.access_state}.")
    if workspace is None or error is not None:
        return _unavailable(file, error or "The input workspace is unavailable.")
    try:
        path = workspace_member_path(workspace, file.work_relative_path)
        stat = path.lstat()
        if _local_kind(stat) != "file":
            return _unavailable(file, "The working entry is not a regular file.")
        with _open_local(path, stat) as stream:
            checked = _check_stream(stream, stat.st_size, format_rules)
    except (OSError, ValueError) as exc:
        return _unavailable(file, str(exc))
    return FileIntegrity(file.file_id, file.original_path, stat.st_size, *checked)


def detect_registered_files(
    case: CaseSession, input_source_id: UUID | str, *, format_rules: tuple[FormatRule, ...] | None = None,
    _checked_files: Mapping[UUID, FileIntegrity] | None = None,
) -> IntegrityResult:
    """Check registered regular files and record one evidence-only audit run."""
    case.require_open()
    if format_rules is None:
        format_rules = _catalog_format_rules()
    checked_files = _checked_files or {}
    input_id = UUID(str(input_source_id))
    database = local_path(_database_path(case, input_id), must_exist=True)
    case.activate()
    saved = read_source(database, case.case_id, input_id)
    metadata = json.loads(saved["source_metadata"])

    workspace = local_path(case.workspace_path / str(input_id))
    error = None
    if not workspace.is_dir() or not has_active_workspace(database, case.case_id, workspace):
        try:
            workspace = restore_input(case, input_id).workspace_path
        except (OSError, ValueError, sqlite3.Error, ResourceLimitError) as exc:
            workspace, error = None, str(exc)

    with _connect(database, read_only=True) as db:
        registration = _latest_inventory_event(db, case.case_id.bytes)
        if registration is None:
            raise ValueError("The evidence registration is incomplete.")
    inventory_status = json.loads(registration["event_detail"])["status"]
    files = tuple(file for file in registered_work_entries(database, input_id).values() if file.entry_type == "file")
    image_source = None
    if metadata.get("input_format") == "img":
        image_source = next((file for file in files if file.parent_id is None
                             and not file.work_relative_path), None)

    recovery_errors = {}
    if workspace is not None:
        recovery = recover_missing_working_files(
            case, input_id, (file.file_id for file in files if file.access_state == "READY"
                             and file.work_relative_path and file.file_id not in checked_files),
        )
        recovery_errors = recovery.errors
    results = tuple(
        _unavailable(file, "This detector does not validate disk image structure.", file_format="img")
        if file is image_source
        else checked_files.get(file.file_id)
        or _check_file(file, workspace, recovery_errors.get(file.file_id, error), format_rules)
        for file in files
    )
    incomplete = inventory_status != "SUCCEEDED" or any(file.structure_status == "UNVERIFIED" for file in results)
    result = IntegrityResult(input_id, uuid4(), "INCOMPLETE" if incomplete else "COMPLETE", inventory_status, results)
    run = {"input_source_id": str(input_id), "detection_run_id": str(result.detection_run_id)}
    with _connect(database) as db, db:
        db.execute("BEGIN IMMEDIATE")
        latest = _latest_inventory_event(db, case.case_id.bytes)
        if latest is None or latest["audit_event_id"] != registration["audit_event_id"]:
            raise ValueError("The evidence inventory changed during detection. Run detection again.")
        for file in results:
            _audit(db, case.case_id.bytes, "artifact_file_integrity_checked", {
                **run, **asdict(file), "file_entry_id": str(file.file_entry_id),
            }, file_id=file.file_entry_id.bytes)
        _audit(db, case.case_id.bytes, "artifact_file_integrity_finished", {
            **run, "status": result.status, "inventory_status": inventory_status,
            "inventory_event_id": str(UUID(bytes=registration["audit_event_id"])),
            "format_rules": format_rules_audit(format_rules),
            "structure_counts": dict(Counter(file.structure_status for file in results)),
        })
    return result
