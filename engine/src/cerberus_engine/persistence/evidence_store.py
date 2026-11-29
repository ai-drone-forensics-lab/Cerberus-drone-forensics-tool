"""Store one input's inventory and audit events."""

import hashlib
import json
import sqlite3
import stat
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from ..evidence.entry_identity import EntryIndex, image_child_index
from ..evidence.errors import InputRegistrationCancelled, error_detail
from ..evidence.format_probe import probe_file_format
from ..evidence.limits import ResourceLimitError, check_entry_limit
from ..evidence.readers import EvidenceEntry, EvidenceReadError


MIGRATIONS = Path(__file__).resolve().parents[4] / "database/evidence/migrations"
EntryReader = Callable[[Callable[[EvidenceReadError], None]], Iterator[EvidenceEntry]]
RestoreEntryReader = Callable[[Callable[[EvidenceReadError], None], frozenset[str]], Iterator[EvidenceEntry]]
_WINDOWS_EXECUTABLE_SUFFIXES = {".bat", ".cmd", ".com", ".exe"}


@dataclass(frozen=True)
class Inventory:
    status: str
    entry_count: int
    issue_count: int
    manifest_hash: str | None


@dataclass(frozen=True, slots=True)
class RegisteredWorkEntry:
    file_id: UUID
    parent_id: UUID | None
    entry_type: str
    original_path: str
    archive_member_index: int | None
    work_relative_path: str | None
    sha256: str | None
    size_bytes: int | None
    access_state: str
    uncompressed_tar: dict | None = None
    image_child_index: int | None = None

    @property
    def has_registered_bytes(self) -> bool:
        return (self.entry_type == "file" and self.access_state == "READY"
                and bool(self.sha256) and self.size_bytes is not None)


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
    verify_source: Callable[[], None] | None = None,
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
                    image_source=metadata.get("image_source_identity"), verify_source=verify_source,
                )
        except (OSError, sqlite3.Error, KeyboardInterrupt, ResourceLimitError) as error:
            with db:
                diagnostic = error_detail(
                    error, module=__name__, details={"input_source_id": str(input_id)},
                    code="STORE_WRITE_FAILED" if isinstance(error, sqlite3.Error) else None,
                )
                _audit(db, case_id.bytes, "input_open_finished", {
                    "status": ("CANCELLED" if isinstance(error, InputRegistrationCancelled) else
                               "INTERRUPTED" if isinstance(error, KeyboardInterrupt) else "FAILED"),
                    "detail": str(error), "error": diagnostic,
                }, reason="INPUT_OPEN_ABORTED")
            raise


def _register_inventory(
    db, case_id, input_id, source_kind, source: Path, workspace: Path,
    original_file: tuple[UUID, UUID, str, str] | None, read_entries: EntryReader,
    *, image_source: dict | None = None, verify_source: Callable[[], None] | None = None,
) -> Inventory:
    file_ids: dict[int, bytes] = {}
    manifest = _new_manifest()
    issue_count = notice_count = ready_count = ready_member_count = 0
    top_level_error = False
    format_run_id = str(uuid4())
    input_ref = {"input_source_id": str(UUID(bytes=input_id))}
    image_links: dict[bytes, dict] = {}

    def report_issue(issue: EvidenceReadError) -> None:
        nonlocal issue_count, notice_count, top_level_error
        if issue.affects_inventory:
            issue_count += 1
            if issue.sequence is None or (source_kind != "FS_FOLDER" and issue.sequence == 0):
                top_level_error = True
        else:
            notice_count += 1
        _record_inventory_issue(
            db, case_id, file_ids.get(issue.sequence), issue.reason or "INPUT_READ_ERROR",
            input_ref, _issue_detail(issue), issue.read_error or issue,
            affects_inventory=issue.affects_inventory, error_code=issue.error_code,
        )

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
            _record_recovered_file(db, case_id, file_id, entry)
            link = entry.original_metadata.get("image_link_resolution")
            if link is not None:
                image_links[file_id] = link
            collision = _path_collision_detail(entry)
            if collision is not None:
                _record_path_collision(db, case_id, file_id, collision)
            if is_source_file:
                source_sha256 = entry.sha256
                if image_source is not None and source_sha256 is not None:
                    if source_sha256 != image_source["segments"][0]["sha256"]:
                        raise OSError("The first disk image file changed while registering its inventory.")
                    source_sha256 = image_source["sha256"]
                db.execute(
                    "UPDATE input_source SET source_sha256 = ? WHERE input_source_id = ?",
                    (source_sha256, input_id),
                )
                if original_file is not None:
                    _record_original_file(db, case_id, file_id, original_file)
                if entry.status != "ready":
                    top_level_error = True
            if entry.status == "ready":
                ready_count += 1
                if not is_source_file:
                    ready_member_count += 1
            if entry.status == "metadata_only":
                notice_count += 1
                _record_member_finding(db, case_id, file_id, input_ref, entry)
            if entry.status in ("failed", "unsupported") and not is_source_file:
                issue_count += 1
                _record_member_finding(db, case_id, file_id, input_ref, entry)
    except EvidenceReadError as issue:
        report_issue(issue)

    if verify_source is not None:
        verify_source()
    _record_image_links(db, case_id, input_id, image_links)
    status = _inventory_status(ready_count, ready_member_count, issue_count, top_level_error)
    digest = manifest.hexdigest() if status == "SUCCEEDED" else None
    db.execute("UPDATE investigation_case SET inventory_manifest_hash = ? WHERE case_id = ?", (digest, case_id))
    _audit(db, case_id, "input_open_finished", {
        "status": status, "entry_count": len(file_ids), "issue_count": issue_count, "notice_count": notice_count,
        "inventory_manifest_hash": digest,
        **({"image_source_sha256": image_source["sha256"], "image_segment_count": len(image_source["segments"])}
           if image_source is not None else {}),
        **_workspace_detail(workspace),
    })
    return Inventory(status, len(file_ids), issue_count, digest)


def _inventory_status(ready_count: int, ready_member_count: int, issue_count: int, top_level_error: bool) -> str:
    if (top_level_error and not ready_member_count) or (issue_count and not ready_count):
        return "FAILED"
    if top_level_error or issue_count:
        return "PARTIAL"
    return "SUCCEEDED"


def _issue_detail(issue: EvidenceReadError) -> dict:
    return {
        **issue.details, "operation": issue.operation, "original_path": issue.original_path, "detail": issue.detail,
    }


def _record_member_finding(db, case_id, file_id, input_ref: dict, entry: EvidenceEntry) -> None:
    if entry.status == "metadata_only":
        diagnostic = EvidenceReadError(
            entry.sequence, "record_entry_metadata", entry.original_path,
            f"Recorded {entry.original_metadata['special_file_type']} metadata.",
        )
        _record_inventory_issue(
            db, case_id, file_id, "ENTRY_SPECIAL_FILE", input_ref, _issue_detail(diagnostic), diagnostic,
            affects_inventory=False, error_code="UNSUPPORTED_FORMAT",
        )
    elif entry.status in {"failed", "unsupported"}:
        detail = {"operation": "materialize_entry", "original_path": entry.original_path, "detail": entry.error}
        reason, error_code = "ENTRY_UNREADABLE", None
        if entry.status == "unsupported":
            reason, error_code = "ENTRY_UNSUPPORTED", "UNSUPPORTED_FORMAT"
        elif entry.original_metadata.get("archive_format") == "zip" and isinstance(entry.read_error, NotImplementedError):
            reason, error_code = "ARCHIVE_FORMAT_UNSUPPORTED", "UNSUPPORTED_FORMAT"
        _record_inventory_issue(
            db, case_id, file_id, reason, input_ref, detail, entry.read_error or OSError(entry.error), error_code=error_code,
        )


def _record_inventory_issue(
    db, case_id, file_id, reason: str, input_ref: dict, detail: dict, error: Exception, *,
    affects_inventory: bool = True, error_code: str | None = None,
) -> None:
    diagnostic = error_detail(
        error, module=EvidenceReadError.__module__, details={**detail, **input_ref},
        code=error_code or (None if isinstance(error, OSError) else "INPUT_READ_FAILED"),
    )
    event_type = "input_open_issue" if affects_inventory else "input_open_notice"
    _audit(db, case_id, event_type, {**detail, "error": diagnostic}, file_id=file_id, reason=reason)


def _record_recovered_file(db, case_id, file_id, entry: EvidenceEntry) -> None:
    recovery = entry.original_metadata.get("archive_recovery")
    if recovery is not None and entry.status == "ready" and entry.sha256 is not None:
        _audit(db, case_id, "evidence_member_recovered", {
            **recovery, "original_path": entry.original_path, "sha256": entry.sha256, "size_bytes": entry.size,
        }, file_id=file_id)


def _record_image_links(db, case_id, input_id, links: dict[bytes, dict]) -> int:
    requested = {
        file_id: (link["target_path"], _json(link["target_path_spec"]))
        for file_id, link in links.items()
        if link.get("status") == "resolved" and link.get("target_path_spec") is not None
    }
    if not requested:
        return 0
    keys = set(requested.values())
    target_paths = {path for path, _ in keys}
    targets: dict[tuple[str, str], list[bytes]] = {}
    for row in db.execute(
        """SELECT file_entry_id, vfs_path_spec
           FROM file_entry WHERE input_source_id = ? AND entry_type IN ('file', 'directory')""", (input_id,),
    ):
        locator = json.loads(row["vfs_path_spec"])
        metadata = locator["metadata"]
        if (
            locator["original_path"] not in target_paths or metadata.get("backend") != "dfvfs"
            or metadata.get("path_spec") is None or metadata.get("raw_partition")
        ):
            continue
        key = (locator["original_path"], _json(metadata["path_spec"]))
        if key in keys:
            targets.setdefault(key, []).append(row["file_entry_id"])
    inserted = 0
    for file_id, key in requested.items():
        matches = targets.get(key, ())
        if len(matches) != 1:
            continue
        target_id = matches[0]
        link = links[file_id]
        relation_type = "symbolic_link_target"
        result = db.execute(
            """INSERT INTO file_relation (file_relation_id, from_file_id, to_file_id, relation_type, basis, confidence)
               SELECT ?, ?, ?, ?, ?, 1.0 WHERE NOT EXISTS (
                   SELECT 1 FROM file_relation WHERE from_file_id = ? AND to_file_id = ? AND relation_type = ?
               )""",
            (uuid4().bytes, file_id, target_id, relation_type, _json(link), file_id, target_id, relation_type),
        )
        if result.rowcount:
            inserted += 1
            _audit(db, case_id, "evidence_link_resolved", {
                **link, "target_file_entry_id": str(UUID(bytes=target_id)),
            }, file_id=file_id)
    return inserted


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
    metadata = entry.original_metadata
    locator = {
        "sequence": entry.sequence, "parent_sequence": entry.parent_sequence,
        "original_path": entry.original_path, "archive_member_index": entry.archive_member_index,
        "modified_at": entry.modified_at, "link_target": entry.link_target, "metadata": metadata,
    }
    if entry.kind == "file" and metadata.get("backend") == "dfvfs" and "fat_directory_entry" in metadata:
        locator["metadata"] = {key: value for key, value in metadata.items() if key != "fat_directory_entry"}
        locator["parser_context"] = {"provenance": {"fat_directory_entry": metadata["fat_directory_entry"]}}
    return locator


def _new_manifest():
    return hashlib.sha256(b"cerberus.inventory.v2\n")


def _hash_entry(manifest, entry: EvidenceEntry, locator: dict) -> None:
    _hash_inventory_row(manifest, locator, entry.kind, entry.status, entry.sha256, entry.size)


def _hash_inventory_row(manifest, locator: dict, kind: str, status: str, sha256: str | None, size: int | None) -> None:
    metadata = locator["metadata"].copy()
    # The manifest already covers the underlying timestamps.
    metadata.pop("modified_at_source", None)
    if "uncompressed_tar" in metadata:
        metadata["uncompressed_tar"] = {
            key: value for key, value in metadata["uncompressed_tar"].items() if key != "work_relative_path"
        }
    value = {**locator, "kind": kind, "size_bytes": size, "sha256": sha256, "status": status, "metadata": metadata}
    value.pop("work_relative_path", None)
    value.pop("error", None)
    value.pop("restored_filesystem_metadata", None)
    manifest.update((_json(value) + "\n").encode("utf-8"))


def _persisted_manifest(db, input_id: bytes) -> str:
    manifest = _new_manifest()
    for row in db.execute(
        """SELECT vfs_path_spec, entry_type, access_state, sha256, size_bytes FROM file_entry
           WHERE input_source_id = ? ORDER BY json_extract(vfs_path_spec, '$.sequence')""", (input_id,),
    ):
        _hash_inventory_row(
            manifest, json.loads(row["vfs_path_spec"]), row["entry_type"], row["access_state"].lower(),
            row["sha256"], row["size_bytes"],
        )
    return manifest.hexdigest()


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
            """SELECT i.original_uri, i.source_metadata, i.source_sha256, c.inventory_manifest_hash, c.workspace_uri, c.closed_at,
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


def _latest_inventory_event(db: sqlite3.Connection, case_id: bytes) -> sqlite3.Row | None:
    return db.execute(
        """SELECT audit_event_id, event_type, event_detail FROM audit_event WHERE case_id = ?
             AND event_type IN ('input_open_finished', 'input_recovery_finished')
           ORDER BY occurred_at DESC, event_type DESC, audit_event_id DESC LIMIT 1""", (case_id,),
    ).fetchone()


def recorded_inventory(path: Path, case_id: UUID, manifest_hash: str | None) -> Inventory:
    with _connect(path, read_only=True) as db:
        row = _latest_inventory_event(db, case_id.bytes)
    if row is None:
        raise ValueError("The original evidence registration is incomplete.")
    detail = json.loads(row["event_detail"])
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


def registered_work_entries(path: Path, input_id: UUID) -> dict[UUID, RegisteredWorkEntry]:
    with _connect(path, read_only=True) as db:
        rows = db.execute(
            """SELECT file_entry_id, parent_file_id, entry_type, vfs_path_spec, sha256, size_bytes, access_state
               FROM file_entry WHERE input_source_id = ?""", (input_id.bytes,),
        )
        entries = {}
        for index, row in enumerate(rows, start=1):
            check_entry_limit(index)
            file_id = UUID(bytes=row["file_entry_id"])
            parent = row["parent_file_id"]
            locator = json.loads(row["vfs_path_spec"])
            metadata = locator.get("metadata")
            tar_cache = metadata.get("uncompressed_tar") if isinstance(metadata, dict) else None
            entries[file_id] = RegisteredWorkEntry(
                file_id, UUID(bytes=parent) if parent is not None else None, row["entry_type"],
                locator["original_path"], locator.get("archive_member_index"), locator.get("work_relative_path"),
                row["sha256"], row["size_bytes"], row["access_state"],
                tar_cache if isinstance(tar_cache, dict) else None, image_child_index(metadata),
            )
    return entries


def record_working_file_recovery(
    path: Path, case_id: UUID, input_id: UUID, workspace: Path, recovered: tuple[UUID, ...], errors: dict[UUID, str],
) -> None:
    status = "PARTIAL" if recovered and errors else "FAILED" if errors else "SUCCEEDED"
    with _connect(path) as db, db:
        _audit(db, case_id.bytes, "working_file_recovery_finished", {
            **_workspace_detail(workspace), "input_source_id": str(input_id), "status": status,
            "recovered_file_ids": [str(file_id) for file_id in recovered],
            "errors": {str(file_id): detail for file_id, detail in errors.items()},
        })


def restore_workspace(
    path: Path, case_id: UUID, source: Path, workspace: Path, inventory: Inventory, read_entries: RestoreEntryReader,
    *, case_dir: Path, opened_at: str, recover_archives: bool = False, verify_source: Callable[[], None] | None = None,
) -> Inventory:
    expected: EntryIndex[tuple[sqlite3.Row, dict]] = EntryIndex()
    existing_sequences: set[int] = set()
    retained_windows_failures: set[str] = set()
    with _connect(path, read_only=True) as db:
        input_id, source_kind, saved_metadata, revision = db.execute(
            """SELECT i.input_source_id, i.source_kind, i.source_metadata, c.evidence_revision
               FROM input_source i JOIN investigation_case c USING (case_id) WHERE i.case_id = ?""",
            (case_id.bytes,),
        ).fetchone()
        source_metadata = json.loads(saved_metadata)
        legacy_windows_inventory = (
            source_kind == "FS_FOLDER" and inventory.status == "PARTIAL" and not source_metadata.get("windows_stat_compatible")
        )
        rows = db.execute(
            """SELECT file_entry_id, parent_file_id, entry_type, vfs_path_spec, sha256, size_bytes, access_state
               FROM file_entry WHERE input_source_id = ?""", (input_id,),
        )
        for index, row in enumerate(rows, start=1):
            check_entry_limit(index)
            locator = json.loads(row["vfs_path_spec"])
            expected.add((
                row["parent_file_id"], row["entry_type"], locator["original_path"], locator.get("archive_member_index"),
                image_child_index(locator.get("metadata")),
            ), (row, locator))
            if recover_archives:
                sequence = locator.get("sequence")
                if type(sequence) is not int or sequence < 0 or sequence in existing_sequences:
                    raise ValueError("The recorded inventory lacks unique sequence metadata for recovery.")
                existing_sequences.add(sequence)
            if (
                legacy_windows_inventory and row["entry_type"] == "file" and row["access_state"] == "FAILED"
                and row["sha256"] is None and locator.get("error") == "Source changed before it could be read."
                and "archive_format" not in locator["metadata"]
                and Path(locator["original_path"]).suffix.casefold() in _WINDOWS_EXECUTABLE_SUFFIXES
            ):
                retained_windows_failures.add(locator["original_path"])
        legacy_inventory = db.execute(
            "SELECT 1 FROM audit_event WHERE event_type = 'input_preflight_checked' LIMIT 1",
        ).fetchone() is None

    ids: dict[int, bytes | None] = {}
    verified_archive_parents: dict[int, str] = {}
    added_recovery_tree: set[int] = set()
    next_sequence = max(existing_sequences, default=-1) + 1
    stored_sequences: dict[int, int] = {}
    additions = []
    updates = []
    issues: list[EvidenceReadError] = []
    image_links: dict[bytes, dict] = {}
    input_ref = {"input_source_id": str(UUID(bytes=input_id))}
    provenance_enriched = False
    ready_count = ready_member_count = entry_issue_count = 0
    top_level_error = False

    for entry in read_entries(issues.append, frozenset(retained_windows_failures)):
        parent_id = ids.get(entry.parent_sequence)
        identity = (parent_id, entry.kind, entry.original_path, entry.archive_member_index,
                    image_child_index(entry.original_metadata))
        if entry.parent_sequence is not None and parent_id is None:
            match = None
        else:
            match = expected.match(identity, consume=True)
        is_source_file = source_kind != "FS_FOLDER" and entry.sequence == 0
        if match is None:
            recovery = entry.original_metadata.get("archive_recovery")
            parent_hash = verified_archive_parents.get(entry.parent_sequence)
            direct_recovery = (
                parent_hash is not None and recovery is not None and recovery.get("container_sha256") == parent_hash
                and entry.status == "ready" and (
                    (recovery.get("kind") in {"xz", "partial_zip"} and entry.kind == "file" and entry.sha256 is not None)
                    or (recovery.get("kind") == "partial_zip" and entry.kind == "directory")
                )
            )
            if recover_archives and parent_id is not None and (
                direct_recovery or entry.parent_sequence in added_recovery_tree
            ):
                file_id = uuid4().bytes
                locator = _locator(entry)
                locator.update(sequence=next_sequence, parent_sequence=stored_sequences[entry.parent_sequence])
                ids[entry.sequence] = file_id
                stored_sequences[entry.sequence] = next_sequence
                next_sequence += 1
                added_recovery_tree.add(entry.sequence)
                if entry.sha256 is not None:
                    verified_archive_parents[entry.sequence] = entry.sha256
                additions.append((file_id, entry, locator, _entry_format_check(entry, source, workspace, source_kind, False)))
                if entry.status == "ready":
                    ready_count += 1
                    ready_member_count += 1
                elif entry.status in {"failed", "unsupported"}:
                    entry_issue_count += 1
                continue
            # Replay omissions from older inventories only under a verified archive.
            if legacy_inventory and entry.parent_sequence in verified_archive_parents:
                ids[entry.sequence] = None
                verified_archive_parents[entry.sequence] = verified_archive_parents[entry.parent_sequence]
                continue
            raise ValueError("The original inventory changed since it was registered.")

        row, locator = match
        recorded_special_type = locator["metadata"].get("special_file_type")
        current_special_type = entry.original_metadata.get("special_file_type")
        access_state = entry.status.upper()
        if entry.status == "metadata_only" and row["access_state"] == "UNSUPPORTED" and recorded_special_type is None:
            # Legacy inventories stored special nodes as unsupported.
            recorded_mode = locator["metadata"].get("mode")
            if "archive_format" not in locator["metadata"] and recorded_mode is not None:
                if stat.S_IFMT(recorded_mode) != stat.S_IFMT(entry.original_metadata["mode"]):
                    raise ValueError(f"The original inventory changed at {entry.original_path}.")
            access_state = "UNSUPPORTED"
        if (row["sha256"], row["size_bytes"], locator["link_target"], row["access_state"]) != (
            entry.sha256, entry.size, entry.link_target, access_state,
        ) or (recorded_special_type is not None and recorded_special_type != current_special_type):
            raise ValueError(f"The original inventory changed at {entry.original_path}.")
        if entry.original_path in retained_windows_failures and entry.status == "failed":
            if locator["metadata"].get("mtime_ns") != entry.original_metadata.get("mtime_ns"):
                raise ValueError(f"The original inventory changed at {entry.original_path}.")
        ids[entry.sequence] = row["file_entry_id"]
        if recover_archives:
            stored_sequences[entry.sequence] = locator["sequence"]
        if entry.kind == "file" and entry.sha256 is not None:
            verified_archive_parents[entry.sequence] = entry.sha256
        if entry.status == "ready":
            ready_count += 1
            if not is_source_file:
                ready_member_count += 1
        elif is_source_file:
            top_level_error = True
        elif access_state in {"FAILED", "UNSUPPORTED"}:
            entry_issue_count += 1
        locator_update, enriched = _restore_locator(entry, locator, recover_archives)
        provenance_enriched |= enriched
        link = locator["metadata"].get("image_link_resolution")
        if recover_archives and link is not None:
            image_links[row["file_entry_id"]] = link
        checked = None if recover_archives else _entry_format_check(entry, source, workspace, source_kind, is_source_file)
        updates.append((row["file_entry_id"], locator_update, checked, _path_collision_detail(entry)))

    if expected:
        raise ValueError("The original inventory changed since it was registered.")
    blocking_issue = next((issue for issue in issues if issue.affects_inventory), None)
    if not recover_archives and inventory.status == "SUCCEEDED" and blocking_issue is not None:
        raise ValueError(f"An original input could not be read completely: {blocking_issue}")
    if verify_source is not None:
        verify_source()

    with _connect(path) as db:
        _ensure_schema(db)
        with db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute(
                """SELECT i.source_metadata, c.evidence_revision FROM input_source i
                   JOIN investigation_case c USING (case_id) WHERE i.input_source_id = ? AND i.case_id = ?""",
                (input_id, case_id.bytes),
            ).fetchone()
            if current is None or tuple(current) != (saved_metadata, revision):
                raise ValueError("The evidence database changed while preparing its workspace.")
            format_run_id = str(uuid4())
            for file_id, locator_update, checked, collision in updates:
                if locator_update is not None:
                    db.execute("UPDATE file_entry SET vfs_path_spec = ? WHERE file_entry_id = ?", (locator_update, file_id))
                if checked is not None:
                    _record_format_check(db, case_id.bytes, file_id, format_run_id, checked)
                if checked is not None and collision is not None:
                    _record_path_collision(db, case_id.bytes, file_id, collision)
            for file_id, entry, locator, checked in additions:
                _register_entry(db, input_id, file_id, ids, entry, locator)
                _record_format_check(db, case_id.bytes, file_id, format_run_id, checked)
                _record_recovered_file(db, case_id.bytes, file_id, entry)
                _record_member_finding(db, case_id.bytes, file_id, input_ref, entry)
                collision = _path_collision_detail(entry)
                if collision is not None:
                    _record_path_collision(db, case_id.bytes, file_id, collision)
            if recover_archives:
                top_level_error |= any(
                    issue.affects_inventory and (issue.sequence is None or (source_kind != "FS_FOLDER" and issue.sequence == 0))
                    for issue in issues
                )
                issue_count = entry_issue_count + sum(issue.affects_inventory for issue in issues)
                status = _inventory_status(ready_count, ready_member_count, issue_count, top_level_error)
                if status == "FAILED" and ready_count:
                    status = "PARTIAL"
                added_links = _record_image_links(db, case_id.bytes, input_id, image_links)
                entry_count = inventory.entry_count + len(additions)
                if (
                    additions or provenance_enriched or added_links or not source_metadata.get("recover_archives")
                    or (status, issue_count) != (inventory.status, inventory.issue_count)
                ):
                    inventory = _finish_recovery(
                        db, case_id.bytes, input_id, source_metadata, inventory, status, entry_count, issue_count,
                        workspace, ids, issues, len(additions), added_links,
                    )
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


def _restore_locator(entry: EvidenceEntry, locator: dict, recover_archives: bool) -> tuple[str | None, bool]:
    changed = "work_relative_path" not in locator or locator["work_relative_path"] != entry.work_relative_path
    locator["work_relative_path"] = entry.work_relative_path
    enriched = False
    for key in ("archive_recovery", "archive_recovery_result", "image_link_resolution"):
        old = locator["metadata"].get(key)
        new = entry.original_metadata.get(key)
        if old is not None and old != new:
            raise ValueError(f"The recorded provenance changed at {entry.original_path}.")
        if recover_archives and old is None and new is not None and key != "archive_recovery":
            locator["metadata"][key] = new
            enriched = True
    if entry.original_metadata.get("backend") == "dfvfs":
        context = locator.get("parser_context")
        provenance = context.get("provenance") if isinstance(context, dict) else None
        if (isinstance(provenance, dict) and "fat_directory_entry" in provenance
                and provenance["fat_directory_entry"] != entry.original_metadata.get("fat_directory_entry")):
            raise ValueError(f"The recorded FAT directory entry changed at {entry.original_path}.")
        restored = {
            key: entry.original_metadata[key]
            for key in ("file_system_type", "fat_modified_at", "fat_directory_entry_offset")
            if key in entry.original_metadata and key not in locator["metadata"]
        }
        if restored and restored != locator.get("restored_filesystem_metadata"):
            locator["restored_filesystem_metadata"] = restored
            changed = True
    return (_json(locator) if changed or enriched else None), enriched


def _finish_recovery(
    db, case_id, input_id, source_metadata: dict, prior: Inventory, status: str, entry_count: int, issue_count: int,
    workspace: Path, ids: dict[int, bytes | None], issues: list[EvidenceReadError], added_count: int, added_links: int,
) -> Inventory:
    for issue in issues:
        file_id = ids.get(issue.sequence)
        reason = issue.reason or "INPUT_READ_ERROR"
        event_type = "input_open_issue" if issue.affects_inventory else "input_open_notice"
        recorded = db.execute(
            """SELECT 1 FROM audit_event WHERE case_id = ? AND file_entry_id IS ? AND event_type = ? AND reason_code = ?
                 AND json_extract(event_detail, '$.operation') = ? AND json_extract(event_detail, '$.original_path') = ?
                 AND json_extract(event_detail, '$.detail') = ? LIMIT 1""",
            (case_id, file_id, event_type, reason, issue.operation, issue.original_path, issue.detail),
        ).fetchone()
        if recorded is None:
            _record_inventory_issue(
                db, case_id, file_id, reason, {"input_source_id": str(UUID(bytes=input_id))}, _issue_detail(issue),
                issue.read_error or issue, affects_inventory=issue.affects_inventory, error_code=issue.error_code,
            )
    source_metadata["recover_archives"] = True
    db.execute("UPDATE input_source SET source_metadata = ? WHERE input_source_id = ?", (_json(source_metadata), input_id))
    digest = _persisted_manifest(db, input_id) if status == "SUCCEEDED" else None
    db.execute("UPDATE investigation_case SET inventory_manifest_hash = ? WHERE case_id = ?", (digest, case_id))
    if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise sqlite3.IntegrityError("Evidence recovery produced a foreign key violation.")
    _audit(db, case_id, "input_recovery_finished", {
        "status": status, "entry_count": entry_count, "issue_count": issue_count, "entries_added": added_count,
        "link_relations_added": added_links, "previous_inventory_manifest_hash": prior.manifest_hash,
        "inventory_manifest_hash": digest, **_workspace_detail(workspace),
    })
    return Inventory(status, entry_count, issue_count, digest)


def record_workspace_closed(path: Path, case_id: UUID, workspace: Path, error: str | None) -> None:
    uri = workspace.as_uri()
    status = "CLEANUP_PENDING" if error else "DELETED"
    with _connect(path) as db, db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"audit_event", "investigation_case"} <= tables:
            return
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
            # Legacy databases kept the temporary path on the case row.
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


def record_input_reused(path: Path, case_id: UUID, input_id: UUID) -> None:
    """Audit reuse without changing the registered acquisition or inventory."""
    with _connect(path) as db, db:
        row = db.execute("""SELECT original_uri, source_sha256 FROM input_source
            WHERE case_id=? AND input_source_id=?""", (case_id.bytes, input_id.bytes)).fetchone()
        if row is None:
            raise ValueError("The reused input does not belong to this case.")
        _audit(db, case_id.bytes, "input_reused", {"input_source_id": str(input_id),
               "original_uri": row["original_uri"], "source_sha256": row["source_sha256"]})


def registered_folder_entries(path: Path, case_id: UUID, input_id: UUID) -> tuple[dict, ...] | None:
    """Read a completed folder inventory without updating its evidence rows."""
    with _connect(path, read_only=True) as db:
        source = db.execute("""SELECT c.inventory_manifest_hash FROM input_source i
            JOIN investigation_case c USING (case_id)
            WHERE i.case_id=? AND i.input_source_id=? AND i.source_kind='FS_FOLDER'""",
            (case_id.bytes, input_id.bytes)).fetchone()
        event = _latest_inventory_event(db, case_id.bytes)
        if source is None or not source[0] or event is None:
            return None
        detail = json.loads(event["event_detail"])
        if (detail.get("status") != "SUCCEEDED" or detail.get("inventory_manifest_hash") != source[0]
                or _persisted_manifest(db, input_id.bytes) != source[0]):
            return None
        rows = db.execute("""SELECT entry_type, access_state, sha256, size_bytes, vfs_path_spec
            FROM file_entry WHERE input_source_id=?""", (input_id.bytes,)).fetchall()
        if len(rows) != detail.get("entry_count"):
            return None
        return tuple(dict(row) for row in rows)
