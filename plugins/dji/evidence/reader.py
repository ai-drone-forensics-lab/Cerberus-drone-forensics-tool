"""Read registered READY targets without interpreting model-specific file roles.

The Evidence DB remains the source of IDs, logical paths, and hash snapshots.
This module does not materialize VFS files or create parse runs.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID


@dataclass(frozen=True, slots=True)
class EvidenceTargetFile:
    target_file_id: UUID
    file_entry_id: UUID
    input_source_id: UUID
    role: str
    required: bool
    logical_path: str
    vfs_path_spec: dict[str, Any] | None
    size_bytes: int | None
    sha256: str | None
    content_hash_snapshot: str | None
    hash_status: str
    access_state: str
    source_kind: str
    source_platform: str | None


@dataclass(frozen=True, slots=True)
class EvidenceTarget:
    evidence_db_path: Path
    case_id: UUID
    workspace_uri: str
    target_id: UUID
    manufacturer: str | None
    device_model: str | None
    data_format: str | None
    format_version: str | None
    profile_key: str | None
    profile_version: str | None
    decision_source: str | None
    decision_basis: str | None
    confidence: float | None
    target_fingerprint: str
    files: tuple[EvidenceTargetFile, ...]


def _uuid(value: object, label: str) -> UUID:
    if not isinstance(value, bytes) or len(value) != 16:
        raise ValueError(f"invalid Evidence DB UUID: {label}")
    return UUID(bytes=value)


def _sha256(value: object, label: str) -> str | None:
    if value is None:
        return None
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in "0123456789abcdefABCDEF" for char in value)):
        raise ValueError(f"invalid Evidence DB SHA-256: {label}")
    return value.lower()


def _file(row: sqlite3.Row, target_id: UUID, case_id: UUID) -> EvidenceTargetFile:
    if row["target_file_id"] is None or row["file_entry_id"] is None:
        raise ValueError(f"READY target has a missing file relation: {target_id}")
    if row["file_case_id"] != case_id.bytes:
        raise ValueError(f"target file belongs to another case: {target_id}")
    if row["entry_type"] != "file":
        raise ValueError(f"target member is not a file: {target_id}")
    role = row["file_role"]
    logical_path = row["logical_path"]
    if not isinstance(role, str) or not role.strip():
        raise ValueError(f"target file has no role: {target_id}")
    if not isinstance(logical_path, str) or not logical_path:
        raise ValueError(f"target file has no logical path: {target_id}")
    try:
        spec = json.loads(row["vfs_path_spec"]) if row["vfs_path_spec"] is not None else None
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid target VFS locator: {target_id}") from exc
    if spec is not None and not isinstance(spec, dict):
        raise ValueError(f"target VFS locator must be an object: {target_id}")
    digest = _sha256(row["sha256"], "file_entry.sha256")
    snapshot = _sha256(row["content_hash_snapshot"], "target_file.content_hash_snapshot")
    if snapshot is not None and digest != snapshot:
        raise ValueError(f"target snapshot differs from file inventory hash: {target_id}")
    required = row["is_required"] == 1
    if required and (digest is None or snapshot is None):
        raise ValueError(f"required target file lacks a hash snapshot: {target_id}")
    return EvidenceTargetFile(
        target_file_id=_uuid(row["target_file_id"], "target_file_id"),
        file_entry_id=_uuid(row["file_entry_id"], "file_entry_id"),
        input_source_id=_uuid(row["input_source_id"], "input_source_id"),
        role=role, required=required, logical_path=logical_path,
        vfs_path_spec=spec, size_bytes=row["size_bytes"],
        sha256=digest, content_hash_snapshot=snapshot,
        hash_status=row["hash_status"], access_state=row["access_state"],
        source_kind=row["source_kind"], source_platform=row["source_platform"],
    )


def _read_targets(db_path: Path, *, case_id: UUID | None,
                  target_id: UUID | None) -> tuple[EvidenceTarget, ...]:
    """Select READY targets and verify their case and file snapshot metadata."""

    path = Path(db_path).resolve(strict=True)
    uri = f"{path.as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only = ON")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (1, 2):
            raise ValueError(f"unsupported Evidence DB schema version: {version}")
        rows = db.execute(
            """SELECT t.target_id, t.case_id, c.workspace_uri,
                      t.manufacturer, t.device_model, t.data_format,
                      t.format_version, t.profile_key, t.profile_version,
                      t.decision_source, t.decision_basis, t.confidence,
                      t.target_fingerprint,
                      tf.target_file_id, tf.file_role, tf.is_required,
                      tf.content_hash_snapshot,
                      f.file_entry_id, f.input_source_id, f.entry_type,
                      f.logical_path, f.vfs_path_spec, f.size_bytes,
                      f.sha256, f.hash_status, f.access_state,
                      i.case_id AS file_case_id, i.source_kind, i.source_platform
               FROM parsing_target AS t
               JOIN investigation_case AS c ON c.case_id = t.case_id
               LEFT JOIN target_file AS tf ON tf.target_id = t.target_id
               LEFT JOIN file_entry AS f ON f.file_entry_id = tf.file_entry_id
               LEFT JOIN input_source AS i ON i.input_source_id = f.input_source_id
               WHERE t.target_status = 'READY'
                 AND (? IS NULL OR t.case_id = ?)
                 AND (? IS NULL OR t.target_id = ?)
               ORDER BY t.target_id, tf.target_file_id""",
            (case_id.bytes if case_id else None, case_id.bytes if case_id else None,
             target_id.bytes if target_id else None,
             target_id.bytes if target_id else None),
        ).fetchall()
    targets: list[EvidenceTarget] = []
    current_id: UUID | None = None
    current_rows: list[sqlite3.Row] = []

    def finish() -> None:
        if not current_rows:
            return
        first = current_rows[0]
        selected_id = _uuid(first["target_id"], "target_id")
        selected_case = _uuid(first["case_id"], "case_id")
        members = tuple(_file(row, selected_id, selected_case) for row in current_rows)
        if len({member.file_entry_id for member in members}) != len(members):
            raise ValueError(f"target contains the same file more than once: {selected_id}")
        targets.append(EvidenceTarget(
            evidence_db_path=path, case_id=selected_case,
            workspace_uri=first["workspace_uri"], target_id=selected_id,
            manufacturer=first["manufacturer"], device_model=first["device_model"],
            data_format=first["data_format"], format_version=first["format_version"],
            profile_key=first["profile_key"], profile_version=first["profile_version"],
            decision_source=first["decision_source"],
            decision_basis=first["decision_basis"], confidence=first["confidence"],
            target_fingerprint=first["target_fingerprint"], files=members,
        ))

    for row in rows:
        row_id = _uuid(row["target_id"], "target_id")
        if current_id is not None and row_id != current_id:
            finish()
            current_rows = []
        current_id = row_id
        current_rows.append(row)
    finish()
    return tuple(targets)


def read_ready_targets(db_path: Path, *, case_id: UUID | None = None) -> tuple[EvidenceTarget, ...]:
    """Read every READY target and its members from one Evidence DB, without writes."""

    return _read_targets(db_path, case_id=case_id, target_id=None)


def read_ready_target(db_path: Path, target_id: UUID, *,
                      case_id: UUID | None = None) -> EvidenceTarget:
    """Select one registered READY target by UUID."""

    matches = _read_targets(db_path, case_id=case_id, target_id=target_id)
    if len(matches) != 1:
        raise LookupError(f"READY Evidence target not found: {target_id}")
    return matches[0]
