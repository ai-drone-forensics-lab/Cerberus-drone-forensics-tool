"""Read iOS Playback MediaMap safely and load its observations to COMMON DB."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from plugins.dji.common_db_schema import migrate_common_db

from ..evidence.registrar import MediaTarget
from .observations import ensure_observation_schema, record_observations


SCHEMA_VERSION = "cerberus.dji_fly.media_map.1"
_COLUMNS = ("_id", "file_guid", "file_name", "phasset_path", "file_type")
_MAPPING = {"_id": "media_id", "file_guid": "media_id", "file_name": "file_name",
            "phasset_path": "file_path", "file_type": "media_type"}


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def _stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def publish_media_jsonl(path: Path, target: MediaTarget, run_id: UUID,
                        *, evidence_db: Path | None = None) -> int:
    """Read a main/WAL/SHM working copy without checkpointing original evidence."""
    if _sha(target.path) != target.sha256:
        raise ValueError("iOS media DB changed since Evidence registration")
    if evidence_db is not None:
        from .analytics import _snapshots
        snapshots = _snapshots(evidence_db,target)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise FileExistsError(path)
    with tempfile.TemporaryDirectory(prefix="dji-fly-media-") as directory:
        copy = Path(directory) / target.path.name
        for original in (target.path, Path(str(target.path) + "-wal"),
                         Path(str(target.path) + "-shm")):
            if original.is_file():
                shutil.copy2(original, Path(directory) / original.name)
        if _sha(copy) != target.sha256 or _sha(target.path) != target.sha256:
            raise ValueError("iOS media DB changed while making the working copy")
        if evidence_db is not None:
            for original,digest in snapshots.items():
                if _sha(copy.parent/original.name) != digest:
                    raise ValueError('SQLite companion changed while copying')
            _snapshots(evidence_db,target)
        fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp",
                                         dir=path.parent)
        try:
            with closing(sqlite3.connect(f"{copy.as_uri()}?mode=ro", uri=True)) as db, \
                    os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
                db.execute("PRAGMA query_only=ON")
                columns = {row[1] for row in db.execute("PRAGMA table_info(DJIPlayback_MediaMap)")}
                if not set(_COLUMNS).issubset(columns):
                    raise ValueError("iOS DJIPlayback_MediaMap required columns are missing")
                count = 0
                for values in db.execute(
                    "SELECT _id,file_guid,file_name,phasset_path,file_type "
                    "FROM DJIPlayback_MediaMap ORDER BY _id"
                ):
                    fields = []
                    observations = []
                    for name, value in zip(_COLUMNS, values, strict=True):
                        if isinstance(value, bytes):
                            value, value_type = value.hex(), "bytes"
                        else:
                            value_type = ("null" if value is None else
                                          "boolean" if isinstance(value, bool) else
                                          "integer" if isinstance(value, int) else
                                          "number" if isinstance(value, float) else "string")
                        presence = "explicit_null" if value is None else "present"
                        field = {"path": f"DJIPlayback_MediaMap.{name}", "value": value,
                                 "value_type": value_type, "presence": presence,
                                 "locator": {"table": "DJIPlayback_MediaMap",
                                             "row_key": values[0], "column": name}}
                        fields.append(field)
                        observations.append({
                            "common_field": _MAPPING[name], "role": name,
                            "source_field": field["path"], "raw_value": value,
                            "raw_type": value_type, "presence": presence,
                            "normalized_value": value, "normalized_unit": None,
                            "normalization_status": "absent" if value is None else "preserved",
                            "normalization_rule_id": f"dji_fly.media_map.preserve.1:{name}",
                        })
                    record_id = hashlib.sha256(
                        f"dji_fly:media:{target.sha256}:{count}:{values[0]}:{run_id}".encode()
                    ).hexdigest()
                    canonical_record_id = hashlib.sha256(
                        f"dji_fly:media:{target.sha256}:{count}:{values[0]}".encode()
                    ).hexdigest()
                    row = {
                        "schema_version": SCHEMA_VERSION, "record_seq": count,
                        "record_id": record_id, "canonical_record_id": canonical_record_id,
                        "run_id": str(run_id),
                        "profile_id": "dji_fly.ios.media_map", "platform": target.platform,
                        "parser_version": "dji_fly.media_map.1",
                        "mapping_version": "dji_fly.media_map.mapping.1",
                        "normalization_version": "dji_fly.media_map.normalization.1",
                        "source": {"input_id": str(target.input_id), "file_id": str(target.file_id),
                                   "sha256": target.sha256, "table": "DJIPlayback_MediaMap",
                                   "row_key": values[0]},
                        "parsed_snapshot": {"structure": "media_map_row", "parse_status": "ok",
                                            "fields": fields},
                        "mapping_status": "mapped", "observations": observations,
                        "normalization": {"status": "completed", "observations": observations},
                    }
                    stream.write(_json(row) + "\n")
                    count += 1
                stream.flush()
                os.fsync(stream.fileno())
            if evidence_db is not None: _snapshots(evidence_db,target)
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
    return count


def load_media_common_db(path: Path, jsonl_path: Path, target: MediaTarget,
                         run_id: UUID, expected_count: int) -> int:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        migrate_common_db(db)
        ensure_observation_schema(db)
        db.execute("BEGIN IMMEDIATE")
        config_hash = hashlib.sha256(_json({"profile": SCHEMA_VERSION,
                                            "source": target.sha256}).encode()).hexdigest()
        db.execute(
            """INSERT INTO common_run
               (common_run_id,case_ref,plugin_id,manufacturer,parser_version,mapping_version,
                normalization_version,schema_version,config_hash,run_status,started_at_utc,
                source_manifest_json,source_input_ref,source_parse_run_id)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (str(run_id), target.case_id.bytes, "dji_fly.app", "DJI",
             "dji_fly.media_map.1", "dji_fly.media_map.mapping.1",
             "dji_fly.media_map.normalization.1", "common.v5", config_hash,
             "RUNNING", _stamp(), _json({"inputs": {str(target.input_id): {}},
                                          "files": {str(target.file_id): target.sha256}}),
             target.input_id.bytes, run_id.bytes),
        )
        count = 0
        with Path(jsonl_path).open("r", encoding="utf-8") as stream:
            for line in stream:
                row = json.loads(line)
                if (row["schema_version"] != SCHEMA_VERSION or row["record_seq"] != count
                        or row["run_id"] != str(run_id)
                        or row["source"]["sha256"] != target.sha256
                        or row["source"]["file_id"] != str(target.file_id)):
                    raise ValueError(f"invalid media JSONL handoff at row {count}")
                record_id = row["record_id"]
                locator = {"table": "DJIPlayback_MediaMap", "row_key": row["source"]["row_key"]}
                db.execute(
                    """INSERT INTO source_record
                       (source_record_id,common_run_id,source_input_ref,source_file_ref,
                        platform,record_kind,record_locator,source_sequence,record_identity_key)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
                    (record_id, str(run_id), target.input_id.bytes, target.file_id.bytes,
                     target.platform, "media_map_row", _json(locator), count,
                     f"{target.sha256}:media:{count}"),
                )
                record_observations(db, row, str(run_id))
                values = {item["role"]: item["normalized_value"]
                          for item in row["normalization"]["observations"]}
                id_items = [(name, values.get(name)) for name in ("_id", "file_guid")
                            if values.get(name) is not None]
                if not id_items:
                    id_items = [("unidentified", None)]
                for occurrence, (role, value) in enumerate(id_items):
                    db.execute(
                        """INSERT INTO media
                           (common_run_id,source_record_id,occurrence,observation_role,evidence_file_id,
                            source_location,quality_json,media_id,file_name,file_path,media_type)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                        (str(run_id), record_id, occurrence, role, target.file_id.bytes,
                         _json(locator), _json({"observations": row["normalization"]["observations"]}),
                         str(value) if value is not None else None,
                         values.get("file_name"), values.get("phasset_path"),
                         str(values["file_type"]) if values.get("file_type") is not None else None),
                    )
                count += 1
        if count != expected_count:
            raise ValueError("media COMMON DB input count differs from parser output")
        db.execute("UPDATE common_run SET run_status='SUCCEEDED',finished_at_utc=? WHERE common_run_id=?",
                   (_stamp(), str(run_id)))
        db.commit()
    return count
