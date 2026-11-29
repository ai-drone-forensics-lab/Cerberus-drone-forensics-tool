"""Match repeated intake to its registered acquisition."""

from contextlib import closing
from hashlib import file_digest
import json
import sqlite3
from uuid import UUID
from pathlib import Path

from ..persistence.evidence_store import recorded_inventory
from ..workspaces.workspace import local_path
from .image_source import capture_image_source
from .readers import _open_local, _stat_signature


def source_identity(source, input_format):
    if input_format == "img":
        return capture_image_source(source)
    before = source.lstat()
    with _open_local(source, before) as stream:
        sha256 = file_digest(stream, "sha256").hexdigest()
    if _stat_signature(before) != _stat_signature(source.lstat()):
        raise OSError("The original changed while checking its registered identity.")
    return {"sha256": sha256}


def registered_file(case, plan, source_kind, original_file=None):
    if plan.input_format == "fs":
        return None
    original = {tuple(map(str, original_file))} if original_file is not None else set()
    expected_metadata = {**plan.metadata, "retry_fat_by_path": True} if plan.input_format == "img" else plan.metadata
    candidates = []
    for path in sorted(case.evidence_dir.glob("*.sqlite3")):
        try:
            input_id = UUID(path.stem)
        except ValueError:
            continue
        path = local_path(path, must_exist=True)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute("""SELECT i.source_sha256, i.source_metadata, c.inventory_manifest_hash
                FROM input_source i JOIN investigation_case c USING (case_id)
                WHERE i.case_id=? AND i.input_source_id=? AND i.original_uri=?
                  AND i.source_kind=? AND i.acquisition_source IS ? AND i.acquired_at IS ?""",
                (case.case_id.bytes, input_id.bytes, plan.source.as_uri(), source_kind,
                 plan.item.acquisition_source, plan.item.acquired_at)).fetchall()
            if not rows:
                continue
            if len(rows) != 1 or db.execute("SELECT count(*) FROM input_source").fetchone()[0] != 1:
                raise ValueError("The registered Evidence database has conflicting input identities.")
            links = [json.loads(row[0]) for row in db.execute(
                "SELECT event_detail FROM audit_event WHERE case_id=? AND event_type='original_file_linked'",
                (case.case_id.bytes,))]
            linked = {tuple(item[key] for key in ("original_input_source_id", "original_file_entry_id",
                      "relation_type", "basis")) for item in links}
            if linked != original:
                continue
            sha256, raw_metadata, manifest_hash = rows[0]
            metadata = json.loads(raw_metadata)
            image_identity = metadata.pop("image_source_identity", None)
            if not sha256 or metadata != expected_metadata:
                continue
        try:
            recorded_inventory(path, case.case_id, manifest_hash)
        except ValueError:
            continue
        candidates.append((input_id, sha256, image_identity))
    if not candidates:
        return None
    identity = source_identity(plan.source, plan.input_format)
    matches = [input_id for input_id, sha256, image in candidates
               if sha256 == identity["sha256"] and (image is None or image == identity)]
    if len(matches) > 1:
        raise ValueError("Several registered inputs match this original; select an input ID explicitly.")
    return (matches[0], identity) if matches else None


def registered_folder(case, plan, snapshot):
    from .folder_identity import recorded_folder

    matches = []
    changed = False
    for path in sorted(case.evidence_dir.glob("*.sqlite3")):
        try:
            input_id = UUID(path.stem)
        except ValueError:
            continue
        path = local_path(path, must_exist=True)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"input_source", "investigation_case", "audit_event", "file_entry"} <= tables:
                continue
            rows = db.execute("""SELECT original_uri, source_metadata, acquisition_source, acquired_at
                FROM input_source WHERE case_id=? AND input_source_id=? AND source_kind='FS_FOLDER'""",
                (case.case_id.bytes, input_id.bytes)).fetchall()
            if not rows:
                continue
            if len(rows) != 1 or db.execute("SELECT count(*) FROM input_source").fetchone()[0] != 1:
                raise ValueError("The registered Evidence database has conflicting input identities.")
            uri, raw_metadata, acquisition_source, acquired_at = rows[0]
            if Path.from_uri(uri) != plan.source:
                continue
            metadata = json.loads(raw_metadata)
            expected = plan.metadata.copy()
            metadata.pop("display_name", None)
            expected.pop("display_name", None)
            same_acquisition = (metadata == expected and acquisition_source == plan.item.acquisition_source
                                and acquired_at == plan.item.acquired_at)
        entries = recorded_folder(path, case.case_id, input_id)
        if entries is None:
            continue
        if entries != snapshot.entries:
            changed = True
        elif same_acquisition:
            matches.append(input_id)
    if len(matches) > 1:
        raise ValueError("Several registered folders match this original; select an input ID explicitly.")
    return (matches[0] if matches else None), changed
