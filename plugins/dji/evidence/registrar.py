"""Register model-selected aircraft sessions in an existing Evidence DB."""
#Evidence DB의 파일 상태 및 해시와 DAT 헤더를 확인하고 parsing_target, target_file을 등록. 같은 입력으로 다시 호출하면 중복 등록하지 않음

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from uuid import UUID, uuid4


class NoAircraftTargetsError(LookupError):
    """The registered acquisition contains no selected aircraft DAT session."""


_MODEL_CONFIG = {
    "neo": ("DJI NEO", "dji.neo.aircraft.flylog", "dji.neo.aircraft.evidence_selection.v1"),
    "neo2": ("DJI NEO2", "dji.neo2.aircraft.flylog", "dji.neo2.aircraft.evidence_selection.v1"),
    "mavic_air2": ("DJI Mavic Air 2", "dji.mavic_air2.aircraft.flylog",
                   "dji.mavic_air2.aircraft.evidence_selection.v1"),
}
_MODEL_LABEL = {"neo": "NEO", "neo2": "NEO2", "mavic_air2": "Mavic Air 2"}


@dataclass(frozen=True, slots=True)
class InventoryFile:
    file_entry_id: UUID
    logical_path: str
    work_relative_path: str | None
    size_bytes: int | None
    sha256: str | None
    hash_status: str
    access_state: str


@dataclass(frozen=True, slots=True)
class TargetMember:
    file: InventoryFile
    role: str
    required: bool


@dataclass(frozen=True, slots=True)
class TargetCandidate:
    session_key: str
    members: tuple[TargetMember, ...]
    excluded_companions: tuple[str, ...] = ()


def _stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _inventory(db: sqlite3.Connection, input_id: UUID) -> tuple[InventoryFile, ...]:
    rows = db.execute(
        """SELECT file_entry_id,logical_path,vfs_path_spec,size_bytes,sha256,
                  hash_status,access_state FROM file_entry
           WHERE input_source_id=? AND entry_type='file' ORDER BY logical_path""",
        (input_id.bytes,),
    ).fetchall()
    files = []
    for row in rows:
        try:
            spec = json.loads(row["vfs_path_spec"]) if row["vfs_path_spec"] else {}
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("Evidence inventory has an invalid VFS locator") from exc
        if not isinstance(spec, dict):
            raise ValueError("Evidence inventory VFS locator must be an object")
        files.append(InventoryFile(
            UUID(bytes=row["file_entry_id"]), row["logical_path"],
            spec.get("work_relative_path"), row["size_bytes"], row["sha256"],
            row["hash_status"], row["access_state"],
        ))
    return tuple(files)


def _work_file(root: Path, member: InventoryFile) -> Path:
    relative = member.work_relative_path
    if (not isinstance(relative, str) or not relative or "\\" in relative
            or "\x00" in relative or ":" in relative):
        raise ValueError(f"invalid Evidence work-relative path: {member.logical_path}")
    pure = PurePosixPath(relative)
    if pure.is_absolute() or any(part in {".", ".."} for part in relative.split("/")):
        raise ValueError(f"Evidence work-relative path escapes workspace: {member.logical_path}")
    path = root.joinpath(*pure.parts).resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f"Evidence target is not a regular work file: {member.logical_path}")
    return path


def _validate_candidate(candidate: TargetCandidate, workspace: Path, model: str) -> None:
    label = _MODEL_LABEL[model]
    if not candidate.members or not any(member.role == "representative" for member in candidate.members):
        raise ValueError(f"{label} session has no representative DAT: {candidate.session_key}")
    if len({member.file.file_entry_id for member in candidate.members}) != len(candidate.members):
        raise ValueError(f"{label} session repeats a file: {candidate.session_key}")
    for member in candidate.members:
        file = member.file
        digest = file.sha256
        if (file.hash_status != "COMPUTED" or file.access_state != "READY"
                or not isinstance(digest, str) or len(digest) != 64
                or any(char not in "0123456789abcdefABCDEF" for char in digest)):
            raise ValueError(f"{label} target file is not hashed and READY: {file.logical_path}")
        path = _work_file(workspace, file)
        if file.size_bytes is not None and path.stat().st_size != file.size_bytes:
            raise ValueError(f"{label} target file size differs from inventory: {file.logical_path}")
        if member.role in {"representative", "dat"}:
            with path.open("rb") as stream:
                header = stream.read(256)
            if len(header) != 256 or b"DJI_LOG_V3" not in header or b"BUILD " not in header:
                raise ValueError(f"{label} DAT header is invalid: {file.logical_path}")


def _fingerprint(input_id: UUID, candidate: TargetCandidate, model: str) -> str:
    basis = {
        "input_id": str(input_id), "profile": _MODEL_CONFIG[model][1],
        "session": candidate.session_key,
        "members": [(member.role, str(member.file.file_entry_id), member.file.sha256.lower())
                    for member in candidate.members],
    }
    return hashlib.sha256(json.dumps(basis, sort_keys=True, separators=(",", ":"))
                           .encode("utf-8")).hexdigest()


def _existing_members(db: sqlite3.Connection, target_id: UUID) -> tuple[tuple[str, UUID, str], ...]:
    return tuple((row[0], UUID(bytes=row[1]), row[2].lower() if row[2] else "")
                 for row in db.execute(
                     """SELECT file_role,file_entry_id,content_hash_snapshot
                        FROM target_file WHERE target_id=? ORDER BY file_role,file_entry_id""",
                     (target_id.bytes,)))


def _register(db: sqlite3.Connection, case_id: UUID, input_id: UUID,
              candidate: TargetCandidate, model: str) -> UUID:
    device_model, profile, selection_rule = _MODEL_CONFIG[model]
    decision_source = f"automatic_dji_{model}_selection"
    fingerprint = _fingerprint(input_id, candidate, model)
    expected = tuple(sorted((member.role, member.file.file_entry_id,
                             member.file.sha256.lower()) for member in candidate.members))
    previous = db.execute(
        """SELECT target_id,target_status,device_model,profile_key FROM parsing_target
           WHERE case_id=? AND target_fingerprint=?""",
        (case_id.bytes, fingerprint),
    ).fetchone()
    if previous is not None:
        target_id = UUID(bytes=previous["target_id"])
        if (previous["target_status"] != "READY" or previous["device_model"] != device_model
                or previous["profile_key"] != profile
                or _existing_members(db, target_id) != expected):
            raise ValueError(f"existing Evidence target conflicts with {_MODEL_LABEL[model]} session: {candidate.session_key}")
        return target_id
    target_id = uuid4()
    stamp = _stamp()
    basis = json.dumps({"rule": selection_rule,
                        "session_key": candidate.session_key,
                        "excluded_companions": candidate.excluded_companions}, sort_keys=True)
    db.execute(
        """INSERT INTO parsing_target
           (target_id,case_id,manufacturer,device_model,data_format,format_version,
            profile_key,profile_version,decision_source,decision_basis,confidence,
            target_fingerprint,target_status,created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (target_id.bytes, case_id.bytes, "DJI", device_model, "DJI Log v3", "3",
         profile, "1", decision_source, basis,
         1.0, fingerprint, "READY", stamp),
    )
    for member in candidate.members:
        db.execute(
            """INSERT INTO target_file
               (target_file_id,target_id,file_entry_id,file_role,is_required,content_hash_snapshot)
               VALUES (?,?,?,?,?,?)""",
            (uuid4().bytes, target_id.bytes, member.file.file_entry_id.bytes,
             member.role, int(member.required), member.file.sha256.lower()),
        )
    db.execute(
        """INSERT INTO audit_event
           (audit_event_id,case_id,target_id,event_type,event_detail,occurred_at)
           VALUES (?,?,?,?,?,?)""",
        (uuid4().bytes, case_id.bytes, target_id.bytes, "target_registered",
         json.dumps({"decision_source": decision_source,
                     "session_key": candidate.session_key,
                     "file_entry_ids": [str(member.file.file_entry_id)
                                        for member in candidate.members]}, sort_keys=True),
         stamp),
    )
    return target_id


def register_aircraft_targets(evidence_db_path: Path, input_source_id: UUID, *,
                              model: str, workspace_root: Path) -> tuple[UUID, ...]:
    """Register every supported session in one aircraft Evidence input atomically.

    Call while the Evidence work copy is active. Repeating this call with the
    same inventory returns the same target IDs and writes no duplicate rows.
    """
    if model not in _MODEL_CONFIG:
        raise ValueError(f"automatic aircraft target selection is unavailable for {model!r}")
    from plugins.dji.neo.aircraft.evidence_selection import select_neo_sessions
    from plugins.dji.neo2.aircraft.evidence_selection import select_neo2_sessions
    from plugins.dji.mavic_air2.aircraft.evidence_selection import select_mavic_sessions

    path = Path(evidence_db_path).resolve(strict=True)
    workspace = Path(workspace_root).resolve(strict=True)
    input_id = UUID(str(input_source_id))
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        if db.execute("PRAGMA user_version").fetchone()[0] not in (1, 2):
            raise ValueError("unsupported Evidence DB schema version")
        try:
            db.execute("BEGIN IMMEDIATE")
            source = db.execute(
                """SELECT case_id,source_metadata FROM input_source
                   WHERE input_source_id=?""", (input_id.bytes,),
            ).fetchone()
            if source is None:
                raise LookupError(f"Evidence input not found: {input_id}")
            metadata = json.loads(source["source_metadata"]) if source["source_metadata"] else {}
            if not isinstance(metadata, dict):
                raise ValueError(f"Evidence input is not a DJI {model} aircraft input")
            aliases = {
                "neo": {"dji neo", "neo"},
                "neo2": {"dji neo2", "dji neo 2", "neo2", "neo 2"},
                "mavic_air2": {"dji mavic air 2", "mavic air 2", "dji mavic air2", "mavic_air2"},
            }[model]
            declared = metadata.get("aircraft_model", "DJI NEO" if model == "neo" else None)
            if (metadata.get("input_role", "aircraft") != "aircraft"
                    or not isinstance(declared, str) or declared.casefold() not in aliases):
                raise ValueError(f"Evidence input is not a DJI {model} aircraft input")
            case_id = UUID(bytes=source["case_id"])
            inventory = _inventory(db, input_id)
            candidates = (select_neo_sessions(inventory, source_name=metadata.get("display_name"))
                          if model == "neo" else
                          select_neo2_sessions(inventory, source_name=metadata.get("display_name"))
                          if model == "neo2" else select_mavic_sessions(inventory, workspace))
            if not candidates:
                raise NoAircraftTargetsError(f"no {_MODEL_LABEL[model]} DAT session found in Evidence input: {input_id}")
            for candidate in candidates:
                _validate_candidate(candidate, workspace, model)
            target_ids = tuple(_register(db, case_id, input_id, candidate, model)
                               for candidate in candidates)
            db.commit()
            return target_ids
        except BaseException:
            db.rollback()
            raise
