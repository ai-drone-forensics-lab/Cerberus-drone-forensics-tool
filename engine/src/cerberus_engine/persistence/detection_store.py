"""Read registered evidence and persist artifact detection decisions."""

import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from uuid import UUID, uuid4

from .evidence_store import _connect, _json, _latest_inventory_event, _now


_PLATFORMS = {"aircraft", "android", "ios"}
_TARGET_IDENTITY = (
    "manufacturer", "device_model", "data_format", "format_version", "profile_key", "profile_version",
)
_FINISHED_EVENT = "artifact_detection_finished"


@dataclass(frozen=True, slots=True)
class InventoryFile:
    file_id: UUID
    parent_id: UUID | None
    entry_type: str
    original_path: str
    access_state: str
    sha256: str | None
    work_relative_path: str | None
    error: str | None
    metadata: dict
    size_bytes: int | None = None
    modified_at: str | None = None
    link_target: str | None = None


@dataclass(frozen=True, slots=True)
class DetectionInventory:
    input_source_id: UUID
    platform_hint: str | None
    source_platform: str | None
    status: str
    files: dict[UUID, InventoryFile]
    original_uri: str
    scope: dict = field(default_factory=dict)
    issues: list[dict] = field(default_factory=list)
    processing: dict = field(default_factory=dict)
    original_links: dict[UUID, list[dict]] = field(default_factory=dict)
    source_metadata: dict = field(default_factory=dict)
    acquisition_source: str | None = None
    notices: list[dict] = field(default_factory=list)
    inventory_event_id: UUID | None = None


def _source(db: sqlite3.Connection, case_id: UUID, input_id: UUID) -> sqlite3.Row:
    rows = db.execute(
        """SELECT case_id, input_source_id, original_uri, source_kind, source_platform, source_metadata,
                  acquisition_source, acquired_at, source_sha256 FROM input_source LIMIT 2""",
    ).fetchall()
    if len(rows) != 1 or (rows[0]["case_id"], rows[0]["input_source_id"]) != (case_id.bytes, input_id.bytes):
        raise ValueError("Evidence DB does not belong to this case and input.")
    return rows[0]


def _object(value: str | None) -> dict:
    parsed = json.loads(value) if value is not None else None
    return parsed if isinstance(parsed, dict) else {}


def _registered_link_target(row: sqlite3.Row, locator: dict) -> str | None:
    target = locator.get("link_target")
    if (
        row["entry_type"] in {"link", "symlink"} and row["access_state"] == "NOT_FOLLOWED"
        and row["hash_status"] == "NOT_APPLICABLE" and row["sha256"] is None and row["size_bytes"] is None
        and locator.get("work_relative_path") is None and isinstance(target, str) and target and "\0" not in target
    ):
        return target
    return None


def _inventory_file(row: sqlite3.Row, locator: dict) -> InventoryFile:
    original_path = locator.get("original_path")
    work_relative_path = locator.get("work_relative_path")
    error = locator.get("error")
    metadata = locator.get("metadata")
    restored = locator.get("restored_filesystem_metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    if isinstance(restored, dict):
        metadata = {**restored, **metadata}
    return InventoryFile(
        file_id=UUID(bytes=row["file_entry_id"]),
        parent_id=UUID(bytes=row["parent_file_id"]) if row["parent_file_id"] is not None else None,
        entry_type=row["entry_type"],
        original_path=original_path if isinstance(original_path, str) else row["logical_path"],
        access_state=row["access_state"],
        sha256=row["sha256"],
        work_relative_path=work_relative_path if isinstance(work_relative_path, str) else None,
        error=error if isinstance(error, str) else None,
        metadata=metadata,
        size_bytes=row["size_bytes"],
        modified_at=locator.get("modified_at") if isinstance(locator.get("modified_at"), str) else None,
        link_target=_registered_link_target(row, locator),
    )


def load_inventory(path: Path, case_id: UUID, input_id: UUID) -> DetectionInventory:
    """Read one evidence inventory and its registration scope."""
    with _connect(path, read_only=True) as db:
        db.execute("BEGIN")
        source = _source(db, case_id, input_id)
        registration = _latest_inventory_event(db, case_id.bytes)
        scope = _object(registration["event_detail"]) if registration is not None else {}
        status = scope.get("status")
        if not isinstance(status, str):
            raise ValueError("The evidence registration is incomplete.")

        files = {}
        for row in db.execute(
            """SELECT file_entry_id, parent_file_id, entry_type, logical_path, vfs_path_spec,
                      access_state, hash_status, sha256, size_bytes
               FROM file_entry WHERE input_source_id = ?""",
            (input_id.bytes,),
        ):
            file = _inventory_file(row, _object(row["vfs_path_spec"]))
            files[file.file_id] = file

        issues = []
        notices = []
        original_links: dict[UUID, list[dict]] = {}
        for row in db.execute(
            """SELECT event_type, file_entry_id, reason_code, event_detail FROM audit_event
               WHERE case_id = ? AND event_type IN ('input_open_issue', 'input_open_notice', 'original_file_linked')
               ORDER BY occurred_at, audit_event_id""",
            (case_id.bytes,),
        ):
            detail = _object(row["event_detail"])
            if row["event_type"] == "original_file_linked":
                if row["file_entry_id"] is not None:
                    file_id = UUID(bytes=row["file_entry_id"])
                    if file_id in files:
                        original_links.setdefault(file_id, []).append(detail)
                continue
            if row["file_entry_id"] is not None:
                detail["file_id"] = str(UUID(bytes=row["file_entry_id"]))
            if row["reason_code"] is not None:
                detail["reason_code"] = row["reason_code"]
            (notices if row["event_type"] == "input_open_notice" else issues).append(detail)

    metadata = _object(source["source_metadata"])
    hint = metadata.get("user_selected_platform")
    return DetectionInventory(
        input_source_id=input_id,
        platform_hint=hint if isinstance(hint, str) and hint in _PLATFORMS else None,
        source_platform=source["source_platform"],
        status=status,
        files=files,
        original_uri=source["original_uri"],
        scope=scope,
        issues=issues,
        processing={
            key: metadata[key] for key in ("external_processing", "original_evidence_id", "processing_tool", "processing_tool_version")
            if metadata.get(key) is not None
        },
        original_links=original_links,
        source_metadata=metadata,
        acquisition_source=source["acquisition_source"],
        notices=notices,
        inventory_event_id=UUID(bytes=registration["audit_event_id"]),
    )


def registered_provenance(path: Path, case_id: UUID, input_id: UUID, file_hashes: dict[UUID, str | None]) -> dict:
    """Expose recorded acquisition and container facts without asserting their meaning."""
    with _connect(path, read_only=True) as db:
        db.execute("BEGIN")
        source = _source(db, case_id, input_id)
        event = _latest_inventory_event(db, case_id.bytes)
        chains = {}
        for file_id, expected_hash in file_hashes.items():
            chain, seen = [], set()
            current = file_id.bytes
            while current is not None:
                if current in seen:
                    raise ValueError("The registered container chain contains a cycle.")
                seen.add(current)
                row = db.execute("""SELECT file_entry_id, parent_file_id, logical_path, sha256, vfs_path_spec
                    FROM file_entry WHERE input_source_id = ? AND file_entry_id = ?""",
                    (input_id.bytes, current)).fetchone()
                if row is None:
                    raise ValueError("The registered container chain is incomplete.")
                if not chain and row["sha256"] != expected_hash:
                    raise ValueError("The file registration changed during preparation.")
                locator = _object(row["vfs_path_spec"])
                chain.append({"file_id": str(UUID(bytes=current)), "path": row["logical_path"],
                              "sha256": row["sha256"], "metadata": locator.get("metadata", {})})
                current = row["parent_file_id"]
            chains[str(file_id)] = chain
        return {
            "input_source_id": str(input_id), "original_uri": source["original_uri"],
            "source_kind": source["source_kind"], "source_sha256": source["source_sha256"],
            "inventory_event_id": str(UUID(bytes=event["audit_event_id"])) if event else None,
            "inventory_status": _object(event["event_detail"]).get("status") if event else None,
            "external_processing": _object(source["source_metadata"]).get("external_processing"),
            "files": chains,
        }


def read_original_file(path: Path, case_id: UUID, source_id: UUID, file_id: UUID) -> dict | None:
    """Read a linked file's registration metadata from its own input."""
    with _connect(path, read_only=True) as db:
        source = _source(db, case_id, source_id)
        row = db.execute(
            """SELECT sha256, logical_path, vfs_path_spec FROM file_entry
               WHERE input_source_id = ? AND file_entry_id = ? AND entry_type = 'file'""",
            (source_id.bytes, file_id.bytes),
        ).fetchone()
    if row is None or not row["sha256"]:
        return None
    locator = _object(row["vfs_path_spec"])
    metadata = _object(source["source_metadata"])
    return {
        "original_sha256": row["sha256"],
        "original_path": locator.get("original_path") or row["logical_path"],
        "original_input_role": metadata.get("input_role"),
    }


def has_registered_original(
    path: Path, case_id: UUID, source_id: UUID, sha256: str, source_file: str,
    archive_name: str | None, member_path: str | None,
) -> bool:
    """Match one registered file in the explicitly linked original input."""
    expected_name = _original_parts(source_file)[-1:]
    expected_member = _original_parts(member_path) if member_path is not None else None
    expected_archive = _original_parts(archive_name)[-1:] if archive_name is not None else None
    matches = 0
    with _connect(path, read_only=True) as db:
        db.execute("BEGIN")
        _source(db, case_id, source_id)
        rows = db.execute(
            """SELECT parent_file_id, logical_path, vfs_path_spec FROM file_entry
               WHERE input_source_id = ? AND entry_type = 'file' AND sha256 = ?""",
            (source_id.bytes, sha256.casefold()),
        )
        for row in rows:
            original = _original_parts(_object(row["vfs_path_spec"]).get("original_path") or row["logical_path"])
            if original[-1:] != expected_name or (expected_member is not None and original != expected_member):
                continue
            if expected_archive is not None and not _has_archive_parent(db, source_id, row["parent_file_id"], expected_archive):
                continue
            matches += 1
            if matches > 1:
                return False
    return matches == 1


def _original_parts(path: str) -> tuple[str, ...]:
    return PurePosixPath(path.replace("\\", "/").casefold()).parts


def _has_archive_parent(db: sqlite3.Connection, source_id: UUID, parent_id: bytes | None, name: tuple[str, ...]) -> bool:
    seen = set()
    while parent_id is not None and parent_id not in seen:
        seen.add(parent_id)
        parent = db.execute(
            """SELECT parent_file_id, entry_type, logical_path, vfs_path_spec FROM file_entry
               WHERE input_source_id = ? AND file_entry_id = ?""",
            (source_id.bytes, parent_id),
        ).fetchone()
        if parent is None:
            break
        original = _object(parent["vfs_path_spec"]).get("original_path") or parent["logical_path"]
        if parent["entry_type"] == "file" and _original_parts(original)[-1:] == name:
            return True
        parent_id = parent["parent_file_id"]
    return False


def read_format_checks(path: Path, case_id: UUID, input_id: UUID) -> dict[UUID, dict]:
    """Read the latest current-hash format check for each file in one input."""
    with _connect(path, read_only=True) as db:
        db.execute("BEGIN")
        _source(db, case_id, input_id)
        checks = db.execute(
            """WITH ranked_checks AS (
                   SELECT a.file_entry_id, a.audit_event_id, ROW_NUMBER() OVER (
                       PARTITION BY a.file_entry_id ORDER BY a.occurred_at DESC, a.audit_event_id DESC
                   ) AS rank
                   FROM audit_event AS a JOIN file_entry AS f ON f.file_entry_id = a.file_entry_id
                   WHERE a.case_id = ? AND f.input_source_id = ? AND f.sha256 IS NOT NULL
                     AND a.event_type = 'file_format_checked'
                     AND json_extract(a.event_detail, '$.target_sha256') = f.sha256
               )
               SELECT r.file_entry_id, a.event_detail
               FROM ranked_checks AS r JOIN audit_event AS a ON a.audit_event_id = r.audit_event_id
               WHERE r.rank = 1""",
            (case_id.bytes, input_id.bytes),
        )
        return {UUID(bytes=row["file_entry_id"]): _object(row["event_detail"]) for row in checks}


def _audit(
    db: sqlite3.Connection, case_id: UUID, event_type: str, detail: dict, *,
    file_id: UUID | None = None, target_id: UUID | None = None, reason: str | None = None,
) -> None:
    db.execute(
        """INSERT INTO audit_event
           (audit_event_id, case_id, file_entry_id, target_id, event_type, reason_code, event_detail, occurred_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (uuid4().bytes, case_id.bytes, file_id.bytes if file_id is not None else None,
         target_id.bytes if target_id is not None else None, event_type, reason, _json(detail), _now()),
    )


def _latest_detection(
    db: sqlite3.Connection, case_id: UUID, input_id: UUID, *, target_selection: bool = False,
) -> dict:
    row = db.execute(
        """SELECT event_detail FROM audit_event
           WHERE case_id = ? AND event_type = ? AND json_extract(event_detail, '$.input_source_id') = ?
             AND (? = 0 OR COALESCE(json_extract(event_detail, '$.target_selection'), 1) = 1)
           ORDER BY json_extract(event_detail, '$.sequence') DESC, occurred_at DESC, audit_event_id DESC LIMIT 1""",
        (case_id.bytes, _FINISHED_EVENT, str(input_id), target_selection),
    ).fetchone()
    return _object(row[0]) if row is not None else {}


def _file_state(db: sqlite3.Connection, input_id: UUID, file_id: UUID) -> sqlite3.Row:
    row = db.execute(
        """SELECT sha256, access_state, entry_type, hash_status, size_bytes, vfs_path_spec
           FROM file_entry WHERE input_source_id = ? AND file_entry_id = ?""",
        (input_id.bytes, file_id.bytes),
    ).fetchone()
    if row is None:
        raise ValueError(f"Detection file {file_id} does not belong to the submitted input.")
    return row


def _target_members(
    db: sqlite3.Connection, input_id: UUID, target: dict,
) -> dict[tuple[bytes, str], tuple[int, str | None]]:
    members = {}
    link_input = target["data_format"] == "symlink"
    if link_input and (target["target_status"] != "READY" or len(target["files"]) != 1):
        raise ValueError("A symbolic link target must be ready with one primary member.")
    for member in target["files"]:
        file_id = member["file_entry_id"]
        snapshot = member["content_hash_snapshot"]
        required = member["is_required"]
        if not isinstance(required, bool):
            raise ValueError("Target file is_required must be a boolean.")
        state = _file_state(db, input_id, file_id)
        if state["sha256"] != snapshot:
            raise ValueError(f"The recorded hash changed for detection file {file_id}.")
        if link_input:
            link_target = _registered_link_target(state, _object(state["vfs_path_spec"]))
            if (member["file_role"] != "primary" or not required or link_target is None
                    or link_target != target.get("link_target")):
                raise ValueError(f"The registered symbolic link {file_id} does not match the target snapshot.")
        elif target["target_status"] == "READY" and required and (snapshot is None or state["access_state"] != "READY"):
            raise ValueError(f"Required file {file_id} is unavailable for a ready target.")
        key = (file_id.bytes, member["file_role"])
        value = (int(required), snapshot)
        if key in members and members[key] != value:
            raise ValueError(f"Conflicting target file records for {file_id}.")
        members[key] = value
    if not members:
        raise ValueError("A parsing target must have at least one file.")
    return members


def _save_target(db: sqlite3.Connection, case_id: UUID, input_id: UUID, target: dict) -> UUID:
    status = target["target_status"]
    if not all(target.get(key) for key in ("data_format", "profile_key", "profile_version")):
        raise ValueError("A parsing target requires an identified format and a selected parser profile.")
    members = _target_members(db, input_id, target)
    identity = tuple(target.get(name) for name in _TARGET_IDENTITY)
    fingerprint = target["target_fingerprint"]
    existing = db.execute(
        "SELECT * FROM parsing_target WHERE case_id = ? AND target_fingerprint = ?",
        (case_id.bytes, fingerprint),
    ).fetchone()
    if existing is not None:
        target_id = existing["target_id"]
        existing_members = {
            (row["file_entry_id"], row["file_role"]): (row["is_required"], row["content_hash_snapshot"])
            for row in db.execute(
                """SELECT file_entry_id, file_role, is_required, content_hash_snapshot
                   FROM target_file WHERE target_id = ?""",
                (target_id,),
            )
        }
        if tuple(existing[name] for name in _TARGET_IDENTITY) != identity or existing_members != members:
            raise ValueError("The target fingerprint already refers to different files or parsing rules.")
        decision_fields = ("target_status", "decision_source", "decision_basis", "confidence")
        decision = tuple(target.get(name) for name in decision_fields)
        if tuple(existing[name] for name in decision_fields) != decision:
            db.execute(
                """UPDATE parsing_target SET target_status = ?, decision_source = ?, decision_basis = ?, confidence = ?
                   WHERE target_id = ?""",
                (*decision, target_id),
            )
        return UUID(bytes=target_id)

    target_id = uuid4()
    db.execute(
        """INSERT INTO parsing_target
           (target_id, case_id, manufacturer, device_model, data_format, format_version, profile_key, profile_version,
            decision_source, decision_basis, confidence, target_fingerprint, target_status, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (target_id.bytes, case_id.bytes, *identity, target.get("decision_source"), target.get("decision_basis"),
         target.get("confidence"), fingerprint, status, _now()),
    )
    db.executemany(
        """INSERT INTO target_file (target_file_id, target_id, file_entry_id, file_role, is_required, content_hash_snapshot)
           VALUES (?, ?, ?, ?, ?, ?)""",
        ((uuid4().bytes, target_id.bytes, file_id, role, required, snapshot)
         for (file_id, role), (required, snapshot) in members.items()),
    )
    return target_id


def _save_relation(db: sqlite3.Connection, input_id: UUID, relation: dict) -> None:
    start = relation["from_file_id"]
    end = relation["to_file_id"]
    _file_state(db, input_id, start)
    _file_state(db, input_id, end)
    kind = relation["relation_type"]
    db.execute(
        """INSERT INTO file_relation (file_relation_id, from_file_id, to_file_id, relation_type, basis)
           SELECT ?, ?, ?, ?, ? WHERE NOT EXISTS (
               SELECT 1 FROM file_relation WHERE from_file_id = ? AND to_file_id = ? AND relation_type = ?
           )""",
        (uuid4().bytes, start.bytes, end.bytes, kind, relation.get("basis"), start.bytes, end.bytes, kind),
    )


def content_copy_aliases(path: Path, case_id: UUID, input_id: UUID, selected: set[UUID]) -> dict[str, str]:
    """Resolve excluded target copies only to selected, still-ready targets.

    Recheck all member hashes/roles and persisted relations before a processing
    job can use these aliases to replace a previous duplicated bundle.
    """
    from ..detection.content_copies import POLICY

    result = {}
    with _connect(path) as db:
        _source(db, case_id, input_id)
        rows = db.execute("SELECT * FROM parsing_target WHERE case_id=?", (case_id.bytes,)).fetchall()
        targets = {UUID(bytes=r['target_id']): r for r in rows}
        for identifier, row in targets.items():
            try:
                basis = _object(row['decision_basis']) if row['target_status']=='EXCLUDED' else {}
            except (ValueError, TypeError):
                continue
            if basis.get('policy') != POLICY:
                continue
            def members(target_id):
                return db.execute('''SELECT tf.*,f.sha256 FROM target_file tf JOIN file_entry f USING(file_entry_id)
                    WHERE tf.target_id=? AND f.input_source_id=?''', (target_id.bytes,input_id.bytes)).fetchall()
            copied = members(identifier)
            if not copied or len({m['file_role'] for m in copied}) != len(copied):
                continue
            matches = []
            for canonical in selected:
                rep = targets.get(canonical)
                if rep is None or rep['target_status']!='READY' or any(row[k]!=rep[k] for k in _TARGET_IDENTITY):
                    continue
                originals = {m['file_role']: m for m in members(canonical)}
                if len(originals) != len(copied):
                    continue
                valid = True
                for m in copied:
                    other = originals.get(m['file_role'])
                    if (other is None or not m['sha256'] or m['sha256']!=m['content_hash_snapshot']
                            or other['sha256']!=other['content_hash_snapshot'] or m['sha256']!=other['sha256']
                            or m['is_required']!=other['is_required'] or not db.execute(
                                "SELECT 1 FROM file_relation WHERE from_file_id=? AND to_file_id=? AND relation_type='same_content_copy'",
                                (m['file_entry_id'],other['file_entry_id'])).fetchone()):
                        valid = False
                        break
                if valid:
                    matches.append(canonical)
            if len(matches)==1:
                result[str(identifier)] = str(matches[0])
    return result


def save_detection(
    path: Path, case_id: UUID, input_id: UUID, *, run_id: UUID, outcomes: list[dict], summary: dict,
    select_targets: bool = True,
) -> list[UUID | None]:
    """Record a run atomically and return one target ID per outcome."""
    with _connect(path) as db, db:
        db.execute("BEGIN IMMEDIATE")
        source = _source(db, case_id, input_id)
        replay = db.execute(
            """SELECT event_detail FROM audit_event
               WHERE case_id = ? AND event_type = ? AND json_extract(event_detail, '$.input_source_id') = ?
                 AND json_extract(event_detail, '$.run_id') = ? LIMIT 1""",
            (case_id.bytes, _FINISHED_EVENT, str(input_id), str(run_id)),
        ).fetchone()
        if replay is not None:
            return [UUID(value) if value is not None else None for value in _object(replay[0])["target_ids"]]

        inventory = _latest_inventory_event(db, case_id.bytes)
        if inventory is None or summary.get("inventory_event_id") != str(UUID(bytes=inventory["audit_event_id"])):
            raise ValueError("The evidence inventory changed during detection. Run detection again.")
        latest = _latest_detection(db, case_id, input_id)
        target_ids: list[UUID | None] = []
        target_states: dict[UUID, str] = {}
        for outcome in outcomes:
            file_id = outcome["file_id"]
            _file_state(db, input_id, file_id)
            target = outcome.get("target")
            target_id = None
            detail = {**outcome["detail"], "run_id": str(run_id), "input_source_id": str(input_id)}
            if select_targets and target is not None:
                target_id = _save_target(db, case_id, input_id, target)
                target_states[target_id] = target["target_status"]
                detail["target_status"] = target["target_status"]
                detail["decision_source"] = target.get("decision_source")
                detail["decision_basis"] = target.get("decision_basis")
            relations = []
            for relation in outcome.get("relations", ()):
                _save_relation(db, input_id, relation)
                recorded = {
                    "from_file_id": str(relation["from_file_id"]),
                    "to_file_id": str(relation["to_file_id"]),
                    "relation_type": relation["relation_type"],
                    "basis": relation.get("basis"),
                }
                if "work_name_suffix" in relation:
                    recorded["work_name_suffix"] = relation["work_name_suffix"]
                relations.append(recorded)
            if relations:
                detail["relations"] = relations
            _audit(db, case_id, "artifact_detection_decision", detail, file_id=file_id,
                   target_id=target_id, reason=outcome["reason"])
            target_ids.append(target_id)

        previous_selection = latest
        if select_targets and latest.get("target_selection") is False:
            previous_selection = _latest_detection(db, case_id, input_id, target_selection=True)
        previous_ready = previous_selection.get("ready_target_ids", ()) if select_targets else ()
        for identifier in previous_ready:
            target_id = UUID(identifier)
            if target_id in target_states:
                continue
            changed = db.execute(
                """UPDATE parsing_target SET target_status = 'BLOCKED'
                   WHERE case_id = ? AND target_id = ? AND target_status = 'READY'""",
                (case_id.bytes, target_id.bytes),
            )
            if changed.rowcount:
                _audit(db, case_id, "artifact_target_not_reselected", {
                    "run_id": str(run_id), "input_source_id": str(input_id),
                }, target_id=target_id, reason="TARGET_NOT_RESELECTED")

        detail = {
            **summary,
            "run_id": str(run_id),
            "input_source_id": str(input_id),
            "sequence": latest.get("sequence", 0) + 1,
            "target_selection": select_targets,
            "target_ids": [str(target_id) if target_id is not None else None for target_id in target_ids],
            "ready_target_ids": [str(target_id) for target_id, status in target_states.items() if status == "READY"],
        }
        confirmed = summary.get("confirmed_platform")
        recorded = source["source_platform"]
        if isinstance(confirmed, str) and confirmed in _PLATFORMS:
            if recorded is None:
                db.execute("UPDATE input_source SET source_platform = ? WHERE input_source_id = ?",
                           (confirmed, input_id.bytes))
            elif recorded != confirmed:
                detail["platform_conflict"] = {"recorded": recorded, "proposed": confirmed}
        _audit(db, case_id, _FINISHED_EVENT, detail)
    return target_ids


def block_unprepared_targets(path: Path, case_id: UUID, input_id: UUID, failures: list[dict]) -> None:
    """Record failures for targets from the current detection run."""
    if not failures:
        return
    with _connect(path) as db, db:
        db.execute("BEGIN IMMEDIATE")
        _source(db, case_id, input_id)
        latest = _latest_detection(db, case_id, input_id, target_selection=True)
        ready_ids = set(latest.get("ready_target_ids", ()))
        for failure in failures:
            target_id = failure["target_id"]
            if failure["run_id"] != latest.get("run_id") or str(target_id) not in ready_ids:
                continue
            changed = db.execute(
                "UPDATE parsing_target SET target_status = 'BLOCKED' WHERE case_id = ? AND target_id = ? AND target_status = 'READY'",
                (case_id.bytes, target_id.bytes),
            )
            if changed.rowcount:
                file_id = failure.get("file_id")
                if file_id is not None:
                    _file_state(db, input_id, file_id)
                _audit(db, case_id, "artifact_target_preparation_failed", {
                    "run_id": failure["run_id"], "input_source_id": str(input_id), "detail": failure["detail"],
                }, file_id=file_id, target_id=target_id, reason=failure["reason"])


def load_ready_targets(path: Path, case_id: UUID, input_id: UUID) -> list[tuple[dict, list[dict]]]:
    """Load ready targets and member format checks from one DB snapshot."""
    with _connect(path, read_only=True) as db:
        db.execute("BEGIN")
        source = _source(db, case_id, input_id)
        source_detail = {
            "original_uri": source["original_uri"],
            "source_kind": source["source_kind"],
            "source_platform": source["source_platform"],
            "source_metadata": _object(source["source_metadata"]),
            "acquisition_source": source["acquisition_source"],
            "acquired_at": source["acquired_at"],
        }
        latest = _latest_detection(db, case_id, input_id, target_selection=True)
        inventory = _latest_inventory_event(db, case_id.bytes)
        if inventory is None:
            return []
        detected_inventory = latest.get("inventory_event_id")
        if detected_inventory is None:
            if inventory["event_type"] == "input_recovery_finished":
                return []
        elif detected_inventory != str(UUID(bytes=inventory["audit_event_id"])):
            return []
        targets = []
        for identifier in latest.get("ready_target_ids", ()):
            target_id = UUID(identifier)
            row = db.execute(
                "SELECT * FROM parsing_target WHERE case_id = ? AND target_id = ? AND target_status = 'READY'",
                (case_id.bytes, target_id.bytes),
            ).fetchone()
            if row is None:
                continue
            decision = db.execute(
                """SELECT event_detail FROM audit_event
                   WHERE target_id = ? AND event_type = 'artifact_detection_decision'
                     AND json_extract(event_detail, '$.run_id') = ?
                   LIMIT 1""",
                (target_id.bytes, latest.get("run_id")),
            ).fetchone()
            detail = _object(decision[0]) if decision is not None else {}
            target = {
                **dict(row), **source_detail, "target_id": target_id, "case_id": case_id, "decision_detail": detail,
                **{name: detail[name] for name in ("decision_source", "decision_basis") if name in detail},
            }
            files = []
            # A case timeline scan here repeats the whole audit history for every member.
            for member in db.execute(
                """SELECT m.target_file_id, m.file_role, m.is_required, m.content_hash_snapshot,
                          f.file_entry_id, f.input_source_id, f.parent_file_id, f.entry_type, f.logical_path,
                          f.vfs_path_spec, f.access_state, f.hash_status, f.sha256, f.size_bytes,
                          (
                              SELECT a.event_detail FROM audit_event AS a INDEXED BY ix_audit_event_file
                              WHERE a.file_entry_id = f.file_entry_id AND a.case_id = ?
                                AND a.event_type = 'file_format_checked'
                                AND json_extract(a.event_detail, '$.target_sha256') = f.sha256
                              ORDER BY a.occurred_at DESC, a.audit_event_id DESC LIMIT 1
                          ) AS format_check
                   FROM target_file AS m JOIN file_entry AS f ON f.file_entry_id = m.file_entry_id
                   WHERE m.target_id = ? ORDER BY m.file_role, f.logical_path, m.target_file_id""",
                (case_id.bytes, target_id.bytes),
            ):
                if member["input_source_id"] != input_id.bytes:
                    raise ValueError("Parsing target contains a file outside the submitted input.")
                locator = _object(member["vfs_path_spec"])
                file = _inventory_file(member, locator)
                files.append({
                    "target_file_id": UUID(bytes=member["target_file_id"]),
                    "file_entry_id": file.file_id,
                    "parent_id": file.parent_id,
                    "entry_type": file.entry_type,
                    "link_target": file.link_target,
                    "file_role": member["file_role"],
                    "is_required": bool(member["is_required"]),
                    "content_hash_snapshot": member["content_hash_snapshot"],
                    "original_path": file.original_path,
                    "work_relative_path": file.work_relative_path,
                    "access_state": file.access_state,
                    "sha256": file.sha256,
                    "size_bytes": member["size_bytes"],
                    "error": file.error,
                    "metadata": file.metadata,
                    "locator": locator,
                    "format_check": _object(member["format_check"]) if member["format_check"] is not None else None,
                })
            if files:
                targets.append((target, files))
    return targets
