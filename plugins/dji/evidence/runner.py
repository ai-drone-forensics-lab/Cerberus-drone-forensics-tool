"""Run one registered DJI aircraft target from Evidence DB to COMMON DB."""
# open_inputs()가 반환한 Evidence DB와 작업 공간을 input으로 받아 자동 등록 -> 기존 파싱 실행을 한 번에 연결

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing, nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

from plugins.dji.mavic_air2.aircraft.evidence_target import build_target as build_mavic
from plugins.dji.mavic_air2.aircraft.records import PARSER_VERSION as MAVIC_PARSER_VERSION
from plugins.dji.neo.aircraft.common_db import EvidenceBinding
from plugins.dji.neo.aircraft.records import PARSER_VERSION as NEO_PARSER_VERSION
from plugins.dji.neo.aircraft.evidence_target import build_target as build_neo
from plugins.dji.neo2.aircraft.evidence_target import build_target as build_neo2
from plugins.dji.neo2.aircraft.records import PARSER_VERSION as NEO2_PARSER_VERSION
from plugins.dji.plugin import DjiPlugin

from .paths import registered_workspace, resolve_file
from .reader import EvidenceTarget, read_ready_target
from .registrar import register_aircraft_targets


@dataclass(frozen=True, slots=True)
class AircraftRunResult:
    target_id: UUID
    parse_run_id: UUID
    model: str
    record_count: int
    jsonl_path: Path
    common_db_path: Path
    reused: bool = False


def _model(target: EvidenceTarget) -> str:
    if target.manufacturer is not None and target.manufacturer.strip().lower() != "dji":
        raise ValueError(f"target manufacturer is not DJI: {target.manufacturer}")
    aliases = {
        "neo": "neo", "dji neo": "neo",
        "neo2": "neo2", "neo 2": "neo2", "dji neo2": "neo2", "dji neo 2": "neo2",
        "mavic_air2": "mavic_air2", "mavic air 2": "mavic_air2",
        "dji mavic air 2": "mavic_air2", "dji mavic air2": "mavic_air2",
    }
    name = target.device_model.strip().lower() if target.device_model else None
    model = aliases.get(name) if name else None
    profile = target.profile_key.strip().lower() if target.profile_key else None
    profile_model = next((item for item in ("neo2", "neo", "mavic_air2")
                          if profile and profile.startswith(f"dji.{item}.aircraft")), None)
    if model is None and name is not None:
        raise ValueError(f"unsupported aircraft model: {target.device_model}")
    if profile and profile_model is None:
        raise ValueError(f"unsupported aircraft profile: {target.profile_key}")
    if model and profile_model and model != profile_model:
        raise ValueError("Evidence target model and profile disagree")
    selected = model or profile_model
    if selected is None:
        raise ValueError("Evidence target has no supported aircraft identity")
    return selected


def _stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _audit(db: sqlite3.Connection, target: EvidenceTarget, run_id: UUID,
           event_type: str, detail: dict, *, error_code: str | None = None) -> None:
    db.execute(
        """INSERT INTO audit_event
           (audit_event_id,case_id,target_id,parse_run_id,event_type,
            reason_code,event_detail,occurred_at)
           VALUES (?,?,?,?,?,?,?,?)""",
        (uuid4().bytes, target.case_id.bytes, target.target_id.bytes, run_id.bytes,
         event_type, error_code, json.dumps(detail, sort_keys=True), _stamp()),
    )


def _begin_run(target: EvidenceTarget, model: str) -> UUID:
    run_id = uuid4()
    plugin_id = f"dji.{model}.aircraft"
    config = json.dumps(
        [str(target.target_id), model,
         [(str(item.file_entry_id), item.content_hash_snapshot) for item in target.files]],
        sort_keys=True, separators=(",", ":"))
    config_hash = hashlib.sha256(config.encode()).hexdigest()
    from plugins.dji.processing import CURRENT
    if CURRENT.get() is not None:
        config_hash = CURRENT.get()["job_key"]
    path = target.evidence_db_path
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True)) as db:
        db.execute("PRAGMA foreign_keys = ON")
        try:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT target_status FROM parsing_target WHERE target_id=? AND case_id=?",
                (target.target_id.bytes, target.case_id.bytes),
            ).fetchone()
            if row is None or row[0] != "READY":
                raise ValueError("Evidence target is no longer READY")
            attempt = db.execute(
                "SELECT COALESCE(MAX(attempt_number),0)+1 FROM parse_run WHERE target_id=?",
                (target.target_id.bytes,),
            ).fetchone()[0]
            db.execute(
                """INSERT INTO parse_run
                   (parse_run_id,target_id,attempt_number,plugin_id,plugin_version,
                    parser_version,config_hash,parse_status,started_at,parsed_record_count)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (run_id.bytes, target.target_id.bytes, attempt, plugin_id, "1",
                 MAVIC_PARSER_VERSION if model == "mavic_air2" else NEO_PARSER_VERSION if model == "neo" else NEO2_PARSER_VERSION,
                 # No records have completed when the attempt starts. Engine
                 # recovery requires an integer count if this process exits.
                 config_hash, "RUNNING", _stamp(), 0),
            )
            from plugins.dji.processing import CURRENT
            owner = None
            if CURRENT.get() is not None:
                from cerberus_engine.workspaces.parse_owner import owner_for
                owner = owner_for(target.case_id)
            _audit(db, target, run_id, "parse_started",
                   {"plugin_id": plugin_id, "attempt_number": attempt,
                    "case_owner": owner})
            db.commit()
        except BaseException:
            db.rollback()
            raise
    return run_id


def _finish_run(target: EvidenceTarget, run_id: UUID, *,
                count: int | None, error: BaseException | None) -> None:
    status = "SUCCEEDED" if error is None else (
        "INTERRUPTED" if isinstance(error, KeyboardInterrupt) else "FAILED")
    code = None if error is None else str(getattr(error, "code", type(error).__name__))
    with closing(sqlite3.connect(f"{target.evidence_db_path.as_uri()}?mode=rw", uri=True)) as db:
        db.execute("PRAGMA foreign_keys = ON")
        try:
            db.execute("BEGIN IMMEDIATE")
            updated = db.execute(
                """UPDATE parse_run SET parse_status=?,error_code=?,parsed_record_count=?,
                   finished_at=? WHERE parse_run_id=? AND parse_status='RUNNING'""",
                (status, code if status == "FAILED" else None, count,
                 _stamp(), run_id.bytes),
            )
            if updated.rowcount != 1:
                raise ValueError("Evidence parse run did not remain RUNNING")
            _audit(db, target, run_id, "parse_finished",
                   {"status": status, "record_count": count}, error_code=code)
            db.commit()
        except BaseException:
            db.rollback()
            raise


def run_registered_aircraft_target(
    evidence_db_path: Path, target_id: UUID, *, jsonl_path: Path,
    common_db_path: Path, workspace_root: Path | None = None,
    case_session=None, parser_settings: dict | None = None,
) -> AircraftRunResult:
    """Resolve one READY target and execute its model-specific aircraft pipeline.

    The optional workspace root supports a caller-controlled restored workspace.
    Without it, the latest available successful workspace audit event is used.
    All files are confined to that workspace and verified by the aircraft parser.
    """

    target = read_ready_target(evidence_db_path, target_id)
    model = _model(target)
    if model in {"neo", "neo2", "mavic_air2"} and case_session is not None:
        from plugins.dji.processing import run
        with case_session.execution_context():
            return run(case_session, target, jsonl_path=jsonl_path,
                       common_db_path=common_db_path, settings=parser_settings, model=model,
                       execute=lambda: run_registered_aircraft_target(
                           evidence_db_path,target_id,jsonl_path=jsonl_path,
                           common_db_path=common_db_path,workspace_root=workspace_root))
    sources = {item.input_source_id for item in target.files}
    if len(sources) != 1:
        raise ValueError("one aircraft target must belong to one Evidence input")
    workspace = Path(workspace_root) if workspace_root is not None else registered_workspace(target)
    files = {str(item.file_entry_id): resolve_file(target, item, workspace)
             for item in target.files}
    aircraft = (build_neo(target, files) if model == "neo"
                else build_neo2(target, files) if model == "neo2"
                else build_mavic(target, files))
    jsonl_path = Path(jsonl_path).resolve()
    common_db_path = Path(common_db_path).resolve()
    if jsonl_path == common_db_path or target.evidence_db_path in {jsonl_path, common_db_path}:
        raise ValueError("pipeline output path overlaps an Evidence DB or another output")
    if any(ref.path in {jsonl_path, common_db_path} for ref in files.values()):
        raise ValueError("pipeline output path overlaps an Evidence source file")
    run_id = _begin_run(target, model)
    if model in {"neo", "neo2", "mavic_air2"}:
        # The fixed summary filename belongs to one parse execution directory.
        jsonl_path = jsonl_path.parent / str(run_id) / jsonl_path.name
    input_id = next(iter(sources))
    binding = EvidenceBinding(
        input_id=str(input_id), parse_run_id=str(run_id),
        file_ids={str(item.file_entry_id): str(item.file_entry_id)
                  for item in target.files},
    )
    try:
        count = DjiPlugin().run_aircraft_pipeline(
            aircraft, model=model, jsonl_path=jsonl_path,
            common_db_path=common_db_path, run_id=str(run_id),
            case_id=str(target.case_id), evidence={str(input_id): binding},
        )
    except BaseException as error:
        _finish_run(target, run_id, count=None, error=error)
        raise
    _finish_run(target, run_id, count=count, error=None)
    return AircraftRunResult(
        target_id=target.target_id, parse_run_id=run_id, model=model,
        record_count=count, jsonl_path=jsonl_path, common_db_path=common_db_path,
    )


def run_aircraft_evidence_input(
    evidence_db_path: Path, input_source_id: UUID, *, model: str,
    workspace_root: Path, jsonl_dir: Path, common_db_path: Path,
    case_session=None, parser_settings: dict | None = None,
) -> tuple[AircraftRunResult, ...]:
    """Register every session in an active Evidence input, then run each one.

    The caller passes the ``workspace_path`` returned by ``open_inputs``.
    Registration is idempotent. Pass the active case_session to enable NEO
    processing-job reuse and atomic replacement in case/common.sqlite3.
    """
    target_ids = register_aircraft_targets(
        evidence_db_path, input_source_id, model=model,
        workspace_root=workspace_root)
    output_dir = Path(jsonl_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    from plugins.dji.common_loading import common_load_batch
    context = (common_load_batch(common_db_path,
               report_path=output_dir/'common-load-batch-timing.json')
               if model == 'neo' else nullcontext())
    with context:
        results = tuple(run_registered_aircraft_target(
            evidence_db_path, target_id,
            jsonl_path=output_dir / f"{target_id}.jsonl",
            common_db_path=common_db_path, workspace_root=workspace_root,
            case_session=case_session, parser_settings=parser_settings)
            for target_id in target_ids)
    if model == 'mavic_air2':
        from plugins.dji.mavic_air2.aircraft.normalization.auto_terminal_utc import align_common_db
        align_common_db(common_db_path)
    return results
