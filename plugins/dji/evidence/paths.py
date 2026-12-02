"""Resolve Evidence work-copy locators without trusting stored relative paths."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit
from urllib.request import url2pathname

from plugins.dji.models import EvidenceFileRef

from .reader import EvidenceTarget, EvidenceTargetFile


def _file_uri_path(uri: str) -> Path:
    parts = urlsplit(uri)
    if (parts.scheme != "file" or parts.netloc not in {"", "localhost"}
            or parts.query or parts.fragment):
        raise ValueError("Evidence workspace must have a local file URI")
    return Path(url2pathname(parts.path)).resolve(strict=True)


def registered_workspace(target: EvidenceTarget) -> Path:
    """Read the active work-copy URI from the Evidence audit trail.

    investigation_case.workspace_uri names the case directory, not the
    materialized file workspace. The inventory writer records the latter in
    successful input/recovery or workspace-restoration audit events.
    """

    path = target.evidence_db_path.resolve(strict=True)
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
        rows = db.execute(
            """SELECT event_detail FROM audit_event
               WHERE case_id = ? AND (
                   (event_type IN ('input_open_finished','input_recovery_finished')
                    AND json_extract(event_detail,'$.status') IN ('SUCCEEDED','PARTIAL'))
                   OR event_type = 'workspace_restored')
               ORDER BY occurred_at DESC""",
            (target.case_id.bytes,),
        ).fetchall()
    for (detail,) in rows:
        data = json.loads(detail)
        uri = data.get("workspace_uri")
        if isinstance(uri, str):
            try:
                workspace = _file_uri_path(uri)
            except (OSError, ValueError):
                continue
            if workspace.is_dir():
                return workspace
    raise ValueError("no available Evidence work-copy workspace is recorded")


def resolve_file(target: EvidenceTarget, member: EvidenceTargetFile,
                 workspace: Path) -> EvidenceFileRef:
    """Return an existing regular file confined to a verified workspace."""

    if member.sha256 is None or member.content_hash_snapshot is None:
        raise ValueError(f"target file has no verified hash snapshot: {member.file_entry_id}")
    if member.hash_status.upper() != "COMPUTED" or member.access_state.upper() != "READY":
        raise ValueError(f"target file is not ready: {member.file_entry_id}")
    spec = member.vfs_path_spec or {}
    relative = spec.get("work_relative_path")
    if (not isinstance(relative, str) or not relative
            or "\\" in relative or "\x00" in relative or ":" in relative):
        raise ValueError(f"invalid Evidence work-relative path: {member.file_entry_id}")
    pure = PurePosixPath(relative)
    if pure.is_absolute() or any(part in {".", ".."} for part in relative.split("/")):
        raise ValueError(f"Evidence work-relative path escapes workspace: {member.file_entry_id}")
    root = Path(workspace).resolve(strict=True)
    file_path = root.joinpath(*pure.parts).resolve(strict=True)
    if not file_path.is_relative_to(root) or not file_path.is_file():
        raise ValueError(f"Evidence file is outside workspace or not regular: {member.file_entry_id}")
    if member.size_bytes is not None and file_path.stat().st_size != member.size_bytes:
        raise ValueError(f"Evidence file size differs from inventory: {member.file_entry_id}")
    return EvidenceFileRef(
        evidence_id=str(member.input_source_id),
        file_id=str(member.file_entry_id), path=file_path,
        expected_sha256=member.content_hash_snapshot,
        logical_name=member.logical_path,
    )
