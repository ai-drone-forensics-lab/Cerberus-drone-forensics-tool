"""Register selected DJI Fly originals and derived binaries in Evidence DB."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, NAMESPACE_URL, uuid4, uuid5

from ..conversion.runner import ConversionResult
from ..flightrecord.binary_v14 import PARSER_VERSION


_SCHEMA = Path(__file__).resolve().parents[5] / "database/evidence/migrations/0001_init.sql"


def _stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def case_identity(case_dir: Path) -> UUID:
    settings = Path(case_dir) / 'case.json'
    if settings.is_file():
        data = json.loads(settings.read_text(encoding='utf-8'))
        return UUID(data['case_id'])
    return uuid5(NAMESPACE_URL, Path(case_dir).resolve().as_uri())


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True, slots=True)
class AppTarget:
    target_id: UUID
    case_id: UUID
    input_id: UUID
    original_file_id: UUID
    prepared_file_id: UUID
    original_path: Path
    prepared_path: Path
    original_sha256: str
    prepared_sha256: str
    model: str
    platform: str


@dataclass(frozen=True, slots=True)
class MediaTarget:
    target_id: UUID
    case_id: UUID
    input_id: UUID
    file_id: UUID
    path: Path
    sha256: str
    platform: str
    artifact_kind: str = 'media_map'


def _file(db: sqlite3.Connection, input_id: UUID, root: Path,
          path: Path, digest: str) -> UUID:
    relative = path.resolve(strict=True).relative_to(root.resolve(strict=True)).as_posix()
    file_id = uuid5(input_id, relative)
    row = db.execute("SELECT sha256,size_bytes,logical_path FROM file_entry WHERE file_entry_id=?",
                     (file_id.bytes,)).fetchone()
    size = path.stat().st_size
    if row:
        if row != (digest, size, relative):
            raise ValueError(f"Evidence file changed at registered path: {relative}")
        return file_id
    db.execute(
        """INSERT INTO file_entry
           (file_entry_id,input_source_id,entry_type,logical_path,vfs_path_spec,
            size_bytes,sha256,hash_status,access_state,discovered_at)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (file_id.bytes, input_id.bytes, "file", relative,
         _json({"source_relative_path": relative}), size, digest,
         "COMPUTED", "READY", _stamp()),
    )
    return file_id


def register_flightrecord_targets(
    db_path: Path, *, case_dir: Path, original_root: Path,
    prepared_dir: Path, conversions: tuple[ConversionResult, ...],
    models: dict[str, str], platform: str = "ios", prepared_bundle: bool = False,
) -> tuple[AppTarget, ...]:
    """Register only selected files; never include key material in Evidence DB."""
    if platform not in {"ios", "android"} or not conversions:
        raise ValueError("platform and conversion results are required")
    case_dir = Path(case_dir).resolve()
    original_root = Path(original_root).resolve(strict=True)
    prepared_dir = Path(prepared_dir).resolve(strict=True)
    if case_dir.is_relative_to(original_root):
        raise ValueError("case storage and original extraction must be separate")
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    fresh = not db_path.exists()
    with closing(sqlite3.connect(db_path)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        if fresh:
            db.executescript(_SCHEMA.read_text(encoding="utf-8"))
        case_id = case_identity(case_dir)
        original_input = uuid5(case_id, f"{platform}:original:{original_root.as_uri()}")
        prepared_input = uuid5(case_id, f"{platform}:prepared:{prepared_dir.as_uri()}")
        db.execute(
            """INSERT OR IGNORE INTO investigation_case
               (case_id,case_name,case_number,case_status,workspace_uri,opened_at)
               VALUES (?,?,?,?,?,?)""",
            (case_id.bytes, case_dir.name, str(case_id), "OPEN", case_dir.as_uri(), _stamp()),
        )
        for input_id, root, role in ((original_input, original_root, "original"),
                                     (prepared_input, prepared_dir, "prepared")):
            db.execute(
                """INSERT OR IGNORE INTO input_source
                   (input_source_id,case_id,source_kind,original_uri,source_metadata,source_platform)
                   VALUES (?,?,?,?,?,?)""",
                (input_id.bytes, case_id.bytes, "FS_FOLDER", root.as_uri(),
                 _json({"input_role": f"dji_fly_{role}", "scope": "selected_files",
                        "platform": platform}), platform),
            )
        targets: list[AppTarget] = []
        for item in conversions:
            source = item.source.resolve(strict=True)
            output = item.output.resolve(strict=True)
            name = source.name
            if name not in models:
                raise ValueError(f"product identity is missing for {name}")
            source_id = _file(db, original_input, original_root, source,
                              item.verification.source_sha256)
            output_id = _file(db, prepared_input, prepared_dir, output,
                              item.verification.output_sha256)
            relation_id = uuid5(output_id, f"derived_from:{source_id}")
            db.execute(
                """INSERT OR IGNORE INTO file_relation
                   (file_relation_id,from_file_id,to_file_id,relation_type,basis,confidence)
                   VALUES (?,?,?,?,?,?)""",
                (relation_id.bytes, output_id.bytes, source_id.bytes,
                 "indexes" if prepared_bundle else "derived_from",
                 "verified decrypted-v1 index" if prepared_bundle else "FRDPAY02 source SHA-256 and record verification", 1.0),
            )
            fingerprint = hashlib.sha256(_json({
                "source": item.verification.source_sha256,
                "prepared": item.verification.output_sha256,
                "platform": platform, "profile": "dji_fly.binary_v14.1",
            }).encode()).hexdigest()
            target_id = uuid5(case_id, fingerprint)
            db.execute(
                """INSERT OR IGNORE INTO parsing_target
                   (target_id,case_id,manufacturer,device_model,data_format,format_version,
                    profile_key,profile_version,decision_source,decision_basis,confidence,
                    target_fingerprint,target_status,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (target_id.bytes, case_id.bytes, "DJI", models[name],
                 "DJI Fly FlightRecord", "14", "dji_fly.binary_v14", "1",
                 "verified_recover_product_type", _json({"source_sha256": item.verification.source_sha256,
                                                         "prepared_sha256": item.verification.output_sha256}),
                 1.0, fingerprint, "READY", _stamp()),
            )
            registered = db.execute(
                """SELECT device_model,profile_key,target_fingerprint,target_status
                   FROM parsing_target WHERE target_id=?""",
                (target_id.bytes,),
            ).fetchone()
            if registered != (models[name], "dji_fly.binary_v14", fingerprint, "READY"):
                raise ValueError("registered DJI Fly target conflicts with verified source")
            for file_id, role in ((source_id, "prepared_binary" if prepared_bundle else "original_flightrecord"),
                                  (output_id, "prepared_index" if prepared_bundle else "prepared_frdpay02")):
                member_id = uuid5(target_id, f"{role}:{file_id}")
                digest = (item.verification.source_sha256 if file_id == source_id
                          else item.verification.output_sha256)
                db.execute(
                    """INSERT OR IGNORE INTO target_file
                       (target_file_id,target_id,file_entry_id,file_role,is_required,content_hash_snapshot)
                       VALUES (?,?,?,?,?,?)""",
                    (member_id.bytes, target_id.bytes, file_id.bytes, role, 1, digest),
                )
                member = db.execute(
                    """SELECT file_entry_id,content_hash_snapshot FROM target_file
                       WHERE target_file_id=?""", (member_id.bytes,),
                ).fetchone()
                if member != (file_id.bytes, digest):
                    raise ValueError("registered DJI Fly target file snapshot conflicts")
            targets.append(AppTarget(target_id, case_id, original_input,
                                     source_id, output_id, source, output,
                                     item.verification.source_sha256,
                                     item.verification.output_sha256,
                                     models[name], platform))
        db.commit()
    return tuple(targets)


def begin_parse_run(db_path: Path, target: AppTarget | MediaTarget) -> UUID:
    run_id = uuid4()
    with closing(sqlite3.connect(db_path)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT target_status FROM parsing_target WHERE target_id=?",
                         (target.target_id.bytes,)).fetchone()
        if row != ("READY",):
            raise ValueError("DJI Fly target is not READY")
        attempt = db.execute("SELECT COALESCE(MAX(attempt_number),0)+1 FROM parse_run WHERE target_id=?",
                             (target.target_id.bytes,)).fetchone()[0]
        config_hash = hashlib.sha256(_json({"target": str(target.target_id),
                                            "source": target.original_sha256 if isinstance(target, AppTarget) else target.sha256,
                                            "prepared": target.prepared_sha256 if isinstance(target, AppTarget) else None}).encode()).hexdigest()
        db.execute(
            """INSERT INTO parse_run
               (parse_run_id,target_id,attempt_number,plugin_id,plugin_version,parser_version,
                config_hash,parse_status,started_at) VALUES (?,?,?,?,?,?,?,?,?)""",
            (run_id.bytes, target.target_id.bytes, attempt, "dji_fly.app", "1",
             PARSER_VERSION if isinstance(target, AppTarget) else f"dji_fly.{target.artifact_kind}.1",
             config_hash, "RUNNING", _stamp()),
        )
        db.commit()
    return run_id


def register_media_target(db_path: Path, *, case_dir: Path,
                          original_root: Path, media_path: Path,
                          platform: str = "ios", artifact_kind: str = 'media_map') -> MediaTarget:
    """Register the iOS media SQLite main file and any acquired WAL/SHM companions."""
    case_dir = Path(case_dir).resolve()
    root = Path(original_root).resolve(strict=True)
    media_path = Path(media_path).resolve(strict=True)
    case_id = case_identity(case_dir)
    input_id = uuid5(case_id, f"{platform}:original:{root.as_uri()}")
    if artifact_kind not in {'media_map', 'analytics'}:
        raise ValueError('unsupported app artifact kind')
    with closing(sqlite3.connect(db_path)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        if db.execute("SELECT 1 FROM input_source WHERE input_source_id=?",
                      (input_id.bytes,)).fetchone() is None:
            raise ValueError("original app input must be registered before media")
        digest = hashlib.sha256(media_path.read_bytes()).hexdigest()
        file_id = _file(db, input_id, root, media_path, digest)
        companions = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                      for p in (media_path, Path(str(media_path)+'-wal'), Path(str(media_path)+'-shm')) if p.is_file()}
        fingerprint = hashlib.sha256(_json({"files": companions, "platform": platform,
                                            "input": str(input_id), 'path': str(media_path.relative_to(root)),
                                            "profile": f"dji_fly.{platform}.{artifact_kind}.1"}).encode()).hexdigest()
        target_id = uuid5(case_id, fingerprint)
        db.execute(
            """INSERT OR IGNORE INTO parsing_target
               (target_id,case_id,manufacturer,device_model,data_format,profile_key,
                profile_version,decision_source,decision_basis,confidence,
                target_fingerprint,target_status,created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (target_id.bytes, case_id.bytes, "DJI", "DJI Fly app", "SQLite",
             f"dji_fly.{platform}.{artifact_kind}", "1", "sqlite_candidate",
             _json({"source_sha256": digest, 'snapshot': companions}), 1.0, fingerprint, "READY", _stamp()),
        )
        for path, role, required in ((media_path, "media_db", 1),
                                     (Path(str(media_path) + "-wal"), "media_db_wal", 0),
                                     (Path(str(media_path) + "-shm"), "media_db_shm", 0)):
            if not path.is_file():
                continue
            file_hash = hashlib.sha256(path.read_bytes()).hexdigest()
            member_file_id = _file(db, input_id, root, path, file_hash)
            db.execute(
                """INSERT OR IGNORE INTO target_file
                   (target_file_id,target_id,file_entry_id,file_role,is_required,content_hash_snapshot)
                   VALUES (?,?,?,?,?,?)""",
                (uuid5(target_id, f"{role}:{member_file_id}").bytes, target_id.bytes,
                 member_file_id.bytes, role, required, file_hash),
            )
        db.commit()
    return MediaTarget(target_id, case_id, input_id, file_id, media_path,
                       digest, platform, artifact_kind)


def finish_parse_run(db_path: Path, run_id: UUID, *, count: int | None,
                     error: BaseException | None = None) -> None:
    status = "SUCCEEDED" if error is None else (
        "INTERRUPTED" if isinstance(error, KeyboardInterrupt) else "FAILED")
    code = None if error is None else type(error).__name__
    with closing(sqlite3.connect(db_path)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        result = db.execute(
            """UPDATE parse_run SET parse_status=?,error_code=?,parsed_record_count=?,finished_at=?
               WHERE parse_run_id=? AND parse_status='RUNNING'""",
            (status, code if status == "FAILED" else None, count, _stamp(), run_id.bytes),
        )
        if result.rowcount != 1:
            raise ValueError("parse run is not RUNNING")
        db.commit()
