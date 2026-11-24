"""Store one input's inventory and audit events."""

import hashlib
import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from ..evidence.errors import error_detail
from ..evidence.format_probe import probe_file_format
from ..evidence.limits import ResourceLimitError, check_entry_limit
from ..evidence.readers import EvidenceEntry, EvidenceReadError


MIGRATIONS = Path(__file__).resolve().parents[4] / "database/evidence/migrations"
EntryReader = Callable[[Callable[[EvidenceReadError], None]], Iterator[EvidenceEntry]]


@dataclass(frozen=True)
class Inventory:
    status: str
    entry_count: int
    issue_count: int
    manifest_hash: str | None


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


@contextmanager
def _connect(path: Path, *, read_only: bool = False):
    mode = "ro" if read_only else "rw"
    with closing(sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        yield db


def _ensure_schema(db: sqlite3.Connection) -> None:
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version == 0:
        db.executescript((MIGRATIONS / "0001_init.sql").read_text(encoding="utf-8"))
    elif version not in (1, 2):
        raise ValueError(f"Unsupported Evidence DB schema version: {version}")


def _audit(db, case_id, event_type, detail, *, file_id=None, reason=None) -> None:
    db.execute(
        """INSERT INTO audit_event
           (audit_event_id, case_id, file_entry_id, event_type, reason_code, event_detail, occurred_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (uuid4().bytes, case_id, file_id, event_type, reason, _json(detail), _now()),
    )


def _workspace_detail(workspace: Path) -> dict[str, str]:
    return {
        "workspace_uri": workspace.as_uri(),
        "session_workspace_uri": workspace.parent.as_uri(),
    }


def create_evidence(
    path: Path,
    *,
    case_id: UUID,
    case_name: str,
    case_dir: Path,
    opened_at: str,
    input_id: UUID,
    source: Path,
    source_kind: str,
    source_platform: str | None,
    acquisition_source: str | None,
    acquired_at: str | None,
    workspace: Path,
    metadata: dict,
    preflight: dict,
    original_file: tuple[UUID, UUID, str, str] | None,
    read_entries: EntryReader,
) -> Inventory:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb"):
        pass

    with _connect(path) as db:
        _ensure_schema(db)
        with db:
            db.execute(
                """INSERT INTO investigation_case
                   (case_id, case_name, case_number, case_status, workspace_uri, opened_at)
                   VALUES (?, ?, ?, 'OPEN', ?, ?)""",
                (case_id.bytes, case_name, str(case_id), case_dir.as_uri(), opened_at),
            )
            db.execute(
                """INSERT INTO input_source
                   (input_source_id, case_id, source_kind, original_uri, acquisition_source,
                    acquired_at, source_metadata, source_platform)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (input_id.bytes, case_id.bytes, source_kind, source.as_uri(), acquisition_source,
                 acquired_at, _json(metadata), source_platform),
            )
            _audit(db, case_id.bytes, "input_preflight_checked", preflight)
            _audit(db, case_id.bytes, "input_open_started", {
                "input_format": metadata["input_format"], **_workspace_detail(workspace),
            })
        try:
            with db:
                return _register_inventory(
                    db, case_id.bytes, input_id.bytes, source_kind, source, workspace, original_file, read_entries,
                )
        except (OSError, sqlite3.Error, KeyboardInterrupt, ResourceLimitError) as error:
            with db:
                diagnostic = error_detail(
                    error, module=__name__, details={"input_source_id": str(input_id)},
                    code="STORE_WRITE_FAILED" if isinstance(error, sqlite3.Error) else None,
                )
                _audit(db, case_id.bytes, "input_open_finished", {
                    "status": "INTERRUPTED" if isinstance(error, KeyboardInterrupt) else "FAILED",
                    "detail": str(error), "error": diagnostic,
                }, reason="INPUT_OPEN_ABORTED")
            raise


def _register_inventory(
    db, case_id, input_id, source_kind, source: Path, workspace: Path,
    original_file: tuple[UUID, UUID, str, str] | None, read_entries: EntryReader,
) -> Inventory:
    file_ids: dict[int, bytes] = {}
    manifest = _new_manifest()
    issue_count = ready_count = ready_member_count = 0
    top_level_error = False
    format_run_id = str(uuid4())
    input_ref = {"input_source_id": str(UUID(bytes=input_id))}

    def report_issue(issue: EvidenceReadError) -> None:
        nonlocal issue_count, top_level_error
        issue_count += 1
        if issue.sequence is None or (source_kind != "FS_FOLDER" and issue.sequence == 0):
            top_level_error = True
        detail = {"operation": issue.operation, "original_path": issue.original_path, "detail": issue.detail}
        _record_inventory_issue(db, case_id, file_ids.get(issue.sequence), "INPUT_READ_ERROR",
                                input_ref, detail, issue.read_error or issue)

    try:
        for entry in read_entries(report_issue):
            file_id = uuid4().bytes
            locator = _locator(entry)
            _register_entry(db, input_id, file_id, file_ids, entry, locator)
            _hash_entry(manifest, entry, locator)
            file_ids[entry.sequence] = file_id
            is_source_file = source_kind != "FS_FOLDER" and entry.sequence == 0
            checked = _entry_format_check(entry, source, workspace, source_kind, is_source_file)
            _record_format_check(db, case_id, file_id, format_run_id, checked)
            collision = _path_collision_detail(entry)
            if collision is not None:
                _record_path_collision(db, case_id, file_id, collision)
            if is_source_file:
                db.execute(
                    "UPDATE input_source SET source_sha256 = ? WHERE input_source_id = ?",
                    (entry.sha256, input_id),
                )
                if original_file is not None:
                    _record_original_file(db, case_id, file_id, original_file)
                if entry.status != "ready":
                    top_level_error = True
            if entry.status == "ready":
                ready_count += 1
                if not is_source_file:
                    ready_member_count += 1
            if entry.status in ("failed", "unsupported") and not is_source_file:
                issue_count += 1
                detail = {
                    "operation": "materialize_entry", "original_path": entry.original_path, "detail": entry.error,
                }
                _record_inventory_issue(
                    db, case_id, file_id, "ENTRY_UNREADABLE" if entry.status == "failed" else "ENTRY_UNSUPPORTED",
                    input_ref, detail, entry.read_error or OSError(entry.error),
                )
    except EvidenceReadError as issue:
        report_issue(issue)

    if (top_level_error and not ready_member_count) or (issue_count and not ready_count):
        status = "FAILED"
    elif top_level_error or issue_count:
        status = "PARTIAL"
    else:
        status = "SUCCEEDED"
    digest = manifest.hexdigest() if status == "SUCCEEDED" else None
    db.execute("UPDATE investigation_case SET inventory_manifest_hash = ? WHERE case_id = ?", (digest, case_id))
    _audit(db, case_id, "input_open_finished", {
        "status": status, "entry_count": len(file_ids), "issue_count": issue_count, "inventory_manifest_hash": digest,
        **_workspace_detail(workspace),
    })
    return Inventory(status, len(file_ids), issue_count, digest)


def _record_inventory_issue(db, case_id, file_id, reason: str, input_ref: dict, detail: dict, error: Exception) -> None:
    diagnostic = error_detail(
        error, module=EvidenceReadError.__module__, details={**input_ref, **detail},
        code=None if isinstance(error, OSError) else "INPUT_READ_FAILED",
    )
    _audit(db, case_id, "input_open_issue", {**detail, "error": diagnostic}, file_id=file_id, reason=reason)


def _entry_format_check(
    entry: EvidenceEntry, source: Path, workspace: Path, source_kind: str, is_source_file: bool,
) -> dict:
    if entry.format_check is not None:
        return entry.format_check
    work_file = workspace / entry.work_relative_path if entry.work_relative_path is not None else None
    if is_source_file and source_kind == "DISK_IMAGE" and entry.status == "ready":
        work_file = source
    return probe_file_format(work_file, entry_type=entry.kind, access_state=entry.status, sha256=entry.sha256)


def _record_format_check(db, case_id, file_id, format_run_id: str, checked: dict) -> None:
    _audit(db, case_id, "file_format_checked", {
        **checked, "inspection_run_id": format_run_id, "file_entry_id": str(UUID(bytes=file_id)),
    }, file_id=file_id)


def _path_collision_detail(entry: EvidenceEntry) -> dict | None:
    if entry.path_collision is None:
        return None
    return {
        "original_path": entry.original_path,
        "archive_member_index": entry.archive_member_index,
        "conflicting_work_relative_path": entry.path_collision,
        "work_relative_path": entry.work_relative_path,
    }


def _record_path_collision(db, case_id, file_id, detail: dict) -> None:
    _audit(db, case_id, "file_work_path_disambiguated", detail, file_id=file_id, reason="WORK_PATH_COLLISION")


def _record_original_file(db, case_id, file_id, original: tuple[UUID, UUID, str, str]) -> None:
    input_id, entry_id, relation_type, basis = original
    _audit(
        db, case_id, "original_file_linked", {
            "original_input_source_id": str(input_id),
            "original_file_entry_id": str(entry_id),
            "relation_type": relation_type,
            "basis": basis,
        }, file_id=file_id,
    )


def _locator(entry: EvidenceEntry) -> dict:
    return {
        "sequence": entry.sequence, "parent_sequence": entry.parent_sequence,
        "original_path": entry.original_path, "archive_member_index": entry.archive_member_index,
        "modified_at": entry.modified_at, "link_target": entry.link_target, "metadata": entry.original_metadata,
    }


def _new_manifest():
    return hashlib.sha256(b"cerberus.inventory.v2\n")


def _hash_entry(manifest, entry: EvidenceEntry, locator: dict) -> None:
    metadata = locator["metadata"].copy()
    # The timestamp label describes stat fields already in the manifest.
    metadata.pop("modified_at_source", None)
    if "uncompressed_tar" in metadata:
        metadata["uncompressed_tar"] = {
            key: value for key, value in metadata["uncompressed_tar"].items() if key != "work_relative_path"
        }
    value = {**locator, "kind": entry.kind, "size_bytes": entry.size, "sha256": entry.sha256,
             "status": entry.status, "metadata": metadata}
    manifest.update((_json(value) + "\n").encode("utf-8"))


def _register_entry(db, input_id, file_id, file_ids, entry: EvidenceEntry, locator: dict) -> None:
    work_locator = {**locator, "work_relative_path": entry.work_relative_path, "error": entry.error}
    hash_status = "NOT_APPLICABLE"
    if entry.sha256 is not None:
        hash_status = "COMPUTED"
    elif entry.kind == "file":
        hash_status = "FAILED"
    parent_id = file_ids[entry.parent_sequence] if entry.parent_sequence is not None else None
    display_path = entry.original_path.encode("utf-8", errors="backslashreplace").decode("utf-8")
    db.execute(
        """INSERT INTO file_entry
           (file_entry_id, input_source_id, parent_file_id, entry_type, logical_path,
            vfs_path_spec, size_bytes, sha256, hash_status, access_state, discovered_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (file_id, input_id, parent_id, entry.kind, display_path, _json(work_locator),
         entry.size, entry.sha256, hash_status, entry.status.upper(), _now()),
    )


def read_source(path: Path, case_id: UUID, input_id: UUID) -> sqlite3.Row:
    with _connect(path, read_only=True) as db:
        row = db.execute(
            """SELECT i.original_uri, i.source_metadata, c.inventory_manifest_hash, c.workspace_uri, c.closed_at,
                      (SELECT COUNT(*) FROM file_entry) AS entry_count
               FROM input_source i JOIN investigation_case c USING (case_id)
               WHERE i.case_id = ? AND i.input_source_id = ?""",
            (case_id.bytes, input_id.bytes),
        ).fetchone()
        if row is None or db.execute("SELECT COUNT(*) FROM input_source").fetchone()[0] != 1:
            raise ValueError("Evidence DB does not belong to this case and input.")
    return row


def find_original_file(
    path: Path, case_id: UUID, input_id: UUID, *, file_id: UUID | None, original_path: str | None,
) -> UUID:
    with _connect(path, read_only=True) as db:
        rows = db.execute(
            """SELECT f.file_entry_id FROM file_entry f JOIN input_source i USING (input_source_id)
               WHERE i.case_id = ? AND i.input_source_id = ? AND f.entry_type = 'file'
                 AND (f.file_entry_id = ? OR json_extract(f.vfs_path_spec, '$.original_path') = ?)""",
            (case_id.bytes, input_id.bytes, file_id.bytes if file_id else None, original_path),
        ).fetchall()
    if len(rows) != 1:
        raise ValueError("The original file reference must identify exactly one file in its Evidence DB.")
    return UUID(bytes=rows[0][0])


def recorded_inventory(path: Path, case_id: UUID, manifest_hash: str | None) -> Inventory:
    with _connect(path, read_only=True) as db:
        row = db.execute(
            """SELECT event_detail FROM audit_event WHERE case_id = ? AND event_type = 'input_open_finished'
               ORDER BY occurred_at DESC LIMIT 1""", (case_id.bytes,),
        ).fetchone()
    if row is None:
        raise ValueError("The original evidence registration is incomplete.")
    detail = json.loads(row[0])
    status = detail["status"]
    if status not in ("SUCCEEDED", "PARTIAL"):
        raise ValueError("The original evidence registration has no restorable inventory.")
    return Inventory(status, detail["entry_count"], detail["issue_count"], manifest_hash)


def has_active_workspace(path: Path, case_id: UUID, workspace: Path) -> bool:
    with _connect(path, read_only=True) as db:
        row = db.execute(
            """SELECT 1 FROM audit_event
               WHERE case_id = ? AND json_extract(event_detail, '$.workspace_uri') = ?
                 AND (event_type = 'workspace_restored' OR (
                     event_type = 'input_open_finished'
                     AND json_extract(event_detail, '$.status') IN ('SUCCEEDED', 'PARTIAL')
                 ))
                 AND NOT EXISTS (
                     SELECT 1 FROM audit_event
                     WHERE case_id = ? AND event_type = 'workspace_closed'
                       AND json_extract(event_detail, '$.session_workspace_uri') = ?
                 )
               LIMIT 1""",
            (case_id.bytes, workspace.as_uri(), case_id.bytes, workspace.parent.as_uri()),
        ).fetchone()
    return row is not None


def restore_workspace(
    path: Path, case_id: UUID, source: Path, workspace: Path, inventory: Inventory, read_entries: EntryReader,
    *, case_dir: Path, opened_at: str,
) -> Inventory:
    expected = {}
    with _connect(path, read_only=True) as db:
        rows = db.execute(
            """SELECT file_entry_id, parent_file_id, entry_type, vfs_path_spec, sha256, size_bytes, access_state
               FROM file_entry""",
        )
        for index, row in enumerate(rows, start=1):
            check_entry_limit(index)
            locator = json.loads(row["vfs_path_spec"])
            key = (row["parent_file_id"], row["entry_type"], locator["original_path"], locator["archive_member_index"])
            expected[key] = (row, locator)
        source_kind = db.execute("SELECT source_kind FROM input_source WHERE case_id = ?", (case_id.bytes,)).fetchone()[0]
        legacy_inventory = db.execute(
            "SELECT 1 FROM audit_event WHERE event_type = 'input_preflight_checked' LIMIT 1",
        ).fetchone() is None

    ids: dict[int, bytes | None] = {}
    verified_archive_parents: set[int] = set()
    updates = []
    issues: list[EvidenceReadError] = []

    for entry in read_entries(issues.append):
        parent_id = ids.get(entry.parent_sequence)
        key = (parent_id, entry.kind, entry.original_path, entry.archive_member_index)
        if entry.parent_sequence is not None and parent_id is None:
            match = None
        else:
            match = expected.pop(key, None)
        if match is None:
            # Some older inventories skipped entries in renamed archives.
            # The stored archive hash verifies their source.
            if legacy_inventory and entry.parent_sequence in verified_archive_parents:
                ids[entry.sequence] = None
                verified_archive_parents.add(entry.sequence)
                continue
            raise ValueError("The original inventory changed since it was registered.")

        row, locator = match
        if (row["sha256"], row["size_bytes"], locator["link_target"], row["access_state"]) != (
            entry.sha256, entry.size, entry.link_target, entry.status.upper(),
        ):
            raise ValueError(f"The original inventory changed at {entry.original_path}.")
        ids[entry.sequence] = row["file_entry_id"]
        if entry.kind == "file" and entry.sha256 is not None:
            verified_archive_parents.add(entry.sequence)
        locator_update = None
        if "work_relative_path" not in locator or locator["work_relative_path"] != entry.work_relative_path:
            locator["work_relative_path"] = entry.work_relative_path
            locator_update = _json(locator)
        is_source_file = source_kind != "FS_FOLDER" and entry.sequence == 0
        checked = _entry_format_check(entry, source, workspace, source_kind, is_source_file)
        updates.append((row["file_entry_id"], locator_update, checked, _path_collision_detail(entry)))

    if expected:
        raise ValueError("The original inventory changed since it was registered.")
    if inventory.status == "SUCCEEDED" and issues:
        raise ValueError(f"An original input could not be read completely: {issues[0]}")

    with _connect(path) as db:
        _ensure_schema(db)
        with db:
            format_run_id = str(uuid4())
            for file_id, locator_update, checked, collision in updates:
                if locator_update is not None:
                    db.execute("UPDATE file_entry SET vfs_path_spec = ? WHERE file_entry_id = ?", (locator_update, file_id))
                _record_format_check(db, case_id.bytes, file_id, format_run_id, checked)
                if collision is not None:
                    _record_path_collision(db, case_id.bytes, file_id, collision)
            db.execute(
                """UPDATE investigation_case
                   SET workspace_uri = ?, opened_at = ?,
                       closed_at = CASE WHEN case_status = 'OPEN' THEN NULL ELSE closed_at END
                   WHERE case_id = ?""",
                (case_dir.as_uri(), opened_at, case_id.bytes),
            )
            _audit(db, case_id.bytes, "workspace_restored", {
                **_workspace_detail(workspace), "inventory_status": inventory.status,
            })
    return inventory


def record_workspace_closed(path: Path, case_id: UUID, workspace: Path, error: str | None) -> None:
    uri = workspace.as_uri()
    status = "CLEANUP_PENDING" if error else "DELETED"
    with _connect(path) as db, db:
        work = db.execute(
            """SELECT 1 FROM audit_event
               WHERE case_id = ? AND event_type IN ('input_open_started', 'workspace_restored')
                 AND json_extract(event_detail, '$.session_workspace_uri') = ?
               LIMIT 1""", (case_id.bytes, uri),
        ).fetchone()
        if work is None:
            row = db.execute(
                "SELECT workspace_uri FROM investigation_case WHERE case_id = ?", (case_id.bytes,),
            ).fetchone()
            # Older databases stored the temporary directory on the case row.
            if row is None or not (row[0] == uri or row[0].startswith(uri + "/")):
                return
        latest = db.execute(
            """SELECT event_detail FROM audit_event WHERE case_id = ? AND event_type = 'workspace_closed'
               AND json_extract(event_detail, '$.session_workspace_uri') = ? ORDER BY occurred_at DESC LIMIT 1""",
            (case_id.bytes, uri),
        ).fetchone()
        if latest and json.loads(latest[0])["status"] == status:
            return
        _audit(db, case_id.bytes, "workspace_closed", {
            "session_workspace_uri": uri, "status": status, "detail": error,
        }, reason="WORKSPACE_CLEANUP_FAILED" if error else None)
