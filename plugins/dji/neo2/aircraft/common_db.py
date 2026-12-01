"""Store cerberus.mapped.v4 final rows in the repository's COMMON DB v5."""

from __future__ import annotations

import hashlib
import heapq
import json
import pickle
import sqlite3
import tempfile
import uuid
from contextlib import ExitStack, closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping

from plugins.dji.common_db_schema import migrate_common_db

from .contract_v4 import SCHEMA_VERSION, identity
from .jsonl import _read_jsonl
from ._load_buffer import LoadBuffer


@dataclass(frozen=True, slots=True)
class EvidenceBinding:
    """Actual Evidence UUIDs; file_ids are keyed by source_file paths in JSONL."""

    input_id: str
    parse_run_id: str
    file_ids: Mapping[str, str]


_TABLE_VALUES = {
    "aircraft": {"serial_number", "manufacturer", "model"},
    "device": {"platform", "model"},
    "time_position": {"sample_time_utc_s", "boot_elapsed_s", "flight_elapsed_s",
                      "log_elapsed_s", "latitude_deg", "longitude_deg", "height_m",
                      "height_ref", "position_x_m", "position_y_m", "position_z_m",
                      "local_origin_key", "position_status", "satellite_count"},
    "behavior": {"sample_time_utc_s", "flight_mode", "flight_state",
                 "flight_substate", "flight_task", "motor_state", "on_ground",
                 "roll_deg", "pitch_deg", "yaw_deg", "heading_deg",
                 "horizontal_speed_m_s", "vertical_speed_m_s", "velocity_x_m_s",
                 "velocity_y_m_s", "velocity_z_m_s", "motor_rpm_json",
                 "tracking_state", "target_detection_state", "target_bbox_json",
                 "warning_events_json"},
    "control": {"event_time_utc_s", "link_key", "event_role",
                "request_command", "request_parameters_json", "request_result",
                "command_state", "flight_action", "control_source",
                "control_aileron", "control_elevator", "control_throttle",
                "control_rudder", "manual_control_enabled",
                "gesture_control_available"},
    "media": {"media_id", "file_name", "file_path", "media_type",
              "media_start_utc_s", "media_end_utc_s"},
    "app_info": {"app_id", "app_version", "account_email"},
}
_JSON_VALUE_COLUMNS = {"motor_rpm_json", "target_bbox_json", "warning_events_json",
                       "request_parameters_json"}


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def _uuid_blob(value: str) -> bytes:
    return uuid.UUID(value).bytes


def _binding(source_file: str, evidence: Mapping[str, EvidenceBinding]):
    matches = [(name, binding) for name, binding in evidence.items()
               if source_file in binding.file_ids]
    if len(matches) != 1:
        raise ValueError(f"source_file must resolve to exactly one Evidence input: {source_file}")
    name, binding = matches[0]
    return name, binding, _uuid_blob(binding.file_ids[source_file])


def _validated_final(data: dict, mapped_run: str | None,
                     normalization_run: str | None, seq: int) -> tuple[str, str]:
    if data.get("schema_version") != SCHEMA_VERSION or data.get("record_seq") != seq:
        raise ValueError(f"invalid JSONL version or record_seq at line {seq + 1}")
    norm = data["normalization"]
    if norm["status"] not in {"completed", "partial", "failed"}:
        raise ValueError("final normalization status is invalid")
    if norm["status"] == "failed" and norm["records"]:
        raise ValueError("failed normalization cannot contain final rows")
    if data["parsed_snapshot"]["parse_status"] == "unsupported":
        expected_status = ("partial" if data["parsed_snapshot"]["errors"]
                           else "completed")
        if (data["mapping_status"] != "unmapped" or norm["status"] != expected_status
                or norm["records"] or norm["analysis_results"]):
            raise ValueError("unsupported source record has an inconsistent empty handoff")
    if not norm["run_id"] or not norm["version"]:
        raise ValueError("normalization run and version are required")
    if len(norm["config_hash"]) != 64:
        raise ValueError("normalization config_hash is invalid")
    if mapped_run is not None and data["run_id"] != mapped_run:
        raise ValueError("mixed mapped runs in one NEO2 aircraft handoff")
    if normalization_run is not None and norm["run_id"] != normalization_run:
        raise ValueError("mixed normalization runs in one handoff")
    result_ids: set[str] = set()
    for result in norm["records"]:
        if result["result_id"] in result_ids:
            raise ValueError("duplicate final result_id")
        result_ids.add(result["result_id"])
        table = result["table"]
        if table not in _TABLE_VALUES or not result["values"]:
            raise ValueError(f"unsupported or empty final result: {table}")
        if set(result["values"]) - _TABLE_VALUES[table]:
            raise ValueError(f"unrecognized final column in {table}")
        if set(result["values"]) != set(result["quality"]):
            raise ValueError("final values and quality columns differ")
        if not isinstance(result["source_location"], dict) or not result["source_location"]:
            raise ValueError("result source_location is required")
        known_basis = {item["basis_ref"] for item in norm["bases"]}
        for key, value in result["values"].items():
            quality = result["quality"][key]
            status = quality["status"]
            if status not in {"valid", "preserved", "source_null",
                              "unavailable", "not_recorded"}:
                raise ValueError(f"invalid quality status for {table}.{key}")
            if status == "valid" and value is None:
                raise ValueError(f"valid {table}.{key} is null")
            if status == "preserved" and value is None:
                raise ValueError(f"preserved {table}.{key} is null")
            if status in {"unavailable", "source_null", "not_recorded"} and value is not None:
                raise ValueError(f"unavailable {table}.{key} has a value")
            if status == "unavailable" and not quality["reason_code"]:
                raise ValueError(f"unavailable {table}.{key} lacks a reason")
            if not quality["source_refs"]:
                raise ValueError(f"{table}.{key} lacks source_refs")
            if set(quality["basis_refs"]) - known_basis:
                raise ValueError(f"unknown basis for {table}.{key}")
    for result in norm["analysis_results"]:
        if result["result_id"] in result_ids:
            raise ValueError("duplicate final result_id")
        result_ids.add(result["result_id"])
        status = result["status"]
        if status not in {"valid", "source_null", "unavailable", "error"}:
            raise ValueError("invalid analysis result status")
        if norm["status"] == "failed" and status == "valid":
            raise ValueError("failed normalization has valid analysis result")
        if (status == "valid") != (result["normalized_value"] is not None):
            raise ValueError("analysis value and status disagree")
        if status in {"unavailable", "error"} and not result["reason_code"]:
            raise ValueError("analysis result lacks failure reason")
        if not result["source_refs"]:
            raise ValueError("analysis result lacks source_refs")
        if not isinstance(result["source_location"], dict) or not result["source_location"]:
            raise ValueError("analysis result source_location is required")
    return data["run_id"], norm["run_id"]


def _validate_provenance(data: dict, binding: EvidenceBinding) -> None:
    expected_files = set(binding.file_ids.values())
    results = data["normalization"]["records"]
    source_groups = [quality["source_refs"] for result in results
                     for quality in result["quality"].values()]
    source_groups.extend(result["source_refs"]
                         for result in data["normalization"]["analysis_results"])
    for group in source_groups:
        for source in group:
            if (source["source_input_ref"] != binding.input_id
                    or source["source_file_ref"] not in expected_files
                    or source["run_id"] != data["run_id"]):
                raise ValueError("final source_refs do not match the Evidence binding")


def load_common_db(jsonl_path: Path, db_path: Path, *, case_id: str,
                   evidence: Mapping[str, EvidenceBinding],
                   progress: Callable[[int], None] | None = None,
                   phase_progress: Callable[[str, int], None] | None = None) -> int:
    """Copy only normalized final rows; the DB loader performs no conversion."""

    case_ref = _uuid_blob(case_id)
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    sha = hashlib.sha256()
    with Path(jsonl_path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(chunk)
    handoff_sha256 = sha.hexdigest()
    now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    bulk = Path(jsonl_path).stat().st_size >= 128 * 1024 * 1024
    stage_dir = None
    staged_runs = {}
    chunks = []
    if bulk:
        stage_dir = Path(tempfile.mkdtemp(prefix="neo2-source-", dir=db_path.parent))
        try:
            staged_runs, chunks = _stage_source_rows(
                Path(jsonl_path), evidence, stage_dir, phase_progress)
        except BaseException:
            _remove_stage(stage_dir)
            raise
    try:
      with closing(sqlite3.connect(db_path)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA cache_size = -131072")
        migrate_common_db(connection)
        connection.execute("PRAGMA foreign_keys = ON")
        count = 0
        mapped_run = None
        normalization_run = None
        runs: set[str] = set()
        run_statuses: dict[str, str] = {}
        run_result_counts: dict[str, int] = {}
        try:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("PRAGMA defer_foreign_keys = ON")
            from plugins.dji.processing import CURRENT
            job = CURRENT.get()
            if job is not None:
                from cerberus_engine.jobs import processing as jobs
                cached = jobs.prepare(connection, job)
                if cached is not None:
                    connection.rollback()
                    return cached["source_records"]
            writer = LoadBuffer(connection)
            # Rebuild lookup-only indexes once after the bulk insert. The
            # source-record uniqueness indexes remain in place throughout.
            if bulk:
                connection.execute("DROP INDEX IF EXISTS ix_source_record_file")
                connection.execute("DROP INDEX IF EXISTS ix_source_record_parent")
            if bulk:
                for run_id, (input_ref, parse_ref, binding, evidence_id, data) in staged_runs.items():
                    _ensure_run(connection, run_id, case_ref, input_ref,
                                parse_ref, binding, evidence_id, data,
                                handoff_sha256, now)
                    runs.add(run_id)
                _insert_staged_sources(connection, chunks, staged_runs, phase_progress)
            for data in _read_jsonl(Path(jsonl_path), expected_normalized=True):
                mapped_run, normalization_run = _validated_final(
                    data, mapped_run, normalization_run, count)
                ref = data["record_ref"]
                source_file = ref["source"]["source_file"]
                evidence_id, binding, file_ref = _binding(source_file, evidence)
                _validate_provenance(data, binding)
                input_ref = _uuid_blob(binding.input_id)
                parse_ref = _uuid_blob(binding.parse_run_id)
                run_id = identity(normalization_run, evidence_id)
                status = data["normalization"]["status"]
                if (data["parsed_snapshot"]["parse_status"] != "unsupported"
                        or status == "partial"):
                    previous = run_statuses.get(run_id, "completed")
                    run_statuses[run_id] = ("failed" if "failed" in {previous, status}
                                            else "partial" if "partial" in {previous, status}
                                            else "completed")
                run_result_counts[run_id] = (run_result_counts.get(run_id, 0)
                                             + len(data["normalization"]["records"]))
                if run_id not in runs:
                    _ensure_run(connection, run_id, case_ref, input_ref,
                                parse_ref, binding, evidence_id, data,
                                handoff_sha256, now)
                    runs.add(run_id)
                source_id = identity(run_id, input_ref.hex(), file_ref.hex(),
                                     data["profile_id"], ref["snapshot_id"],
                                     ref["record_id"])
                parent = ref["parent_record_id"]
                parent_id = (identity(run_id, input_ref.hex(), file_ref.hex(),
                                      data["profile_id"], ref["snapshot_id"], parent)
                             if parent else None)
                if not bulk:
                    _ensure_source(connection, run_id, source_id, input_ref,
                                   file_ref, parent_id, data)
                basis_ids = _ensure_bases(connection, run_id, input_ref, data, writer)
                for result in data["normalization"]["records"]:
                    _insert_result(connection, result, data, run_id, source_id,
                                   file_ref, basis_ids, writer)
                for result in data["normalization"]["analysis_results"]:
                    if result["status"] == "valid":
                        _insert_analysis(connection, result, run_id, source_id,
                                         file_ref, basis_ids, writer)
                count += 1
                if progress is not None and count % 100_000 == 0:
                    progress(count)
                if phase_progress is not None and count % 100_000 == 0:
                    phase_progress("final_rows", count)
            writer.flush()
            for run_id in runs:
                state = run_statuses.get(run_id, "completed")
                run_status = ("SUCCEEDED" if state == "completed"
                              else "PARTIAL" if state == "partial" or run_result_counts[run_id]
                              else "FAILED")
                connection.execute("UPDATE common_run SET run_status=?, "
                                   "finished_at_utc=? WHERE common_run_id=? AND run_status='RUNNING'",
                                   (run_status, now, run_id))
            connection.execute(
                "CREATE INDEX IF NOT EXISTS ix_source_record_file ON source_record (source_file_ref)")
            connection.execute(
                "CREATE INDEX IF NOT EXISTS ix_source_record_parent "
                "ON source_record (common_run_id, parent_record_id, source_file_ref)")
            violations = connection.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise ValueError(f"COMMON DB foreign key violations: {violations[:3]}")
            if job is not None and runs:
                states = [connection.execute("SELECT run_status FROM common_run WHERE common_run_id=?",
                                             (run,)).fetchone()[0] for run in runs]
                state = "COMPLETE" if all(s == "SUCCEEDED" for s in states) else "PARTIAL"
                parse_ids = {binding.parse_run_id for binding in evidence.values()}
                if len(parse_ids) != 1:
                    raise ValueError("A NEO2 job requires one parse run")
                jobs.record(connection,job,state,
                            {"source_records":count,"common_runs":len(runs),
                             "parse_run_id":next(iter(parse_ids)),"jsonl_path":str(Path(jsonl_path).resolve())},
                            sorted(runs),execution_id=job["execution_id"])
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
    finally:
        if stage_dir is not None:
            _remove_stage(stage_dir)
    return count


def _ensure_run(connection, run_id, case_ref, input_ref, parse_ref,
                binding, evidence_id, data, handoff_sha256, now):
    norm = data["normalization"]
    config_hash = identity("dji.neo2.aircraft", data["parser_version"],
                           data["mapping_version"], norm["version"])
    manifest = {
        "inputs": {evidence_id: {"input_id": binding.input_id,
                                 "parse_run_id": binding.parse_run_id}},
        "files": dict(binding.file_ids),
        "handoff_inputs": {evidence_id: {
            "schema_version": data["schema_version"],
            "mapped_run_id": data["run_id"],
            "normalization_run_id": norm["run_id"],
            "normalization_config_hash": norm["config_hash"],
            "final_jsonl_sha256": handoff_sha256,
            "model": data["model"],
        }},
    }
    expected = (case_ref, input_ref, parse_ref, config_hash, _json(manifest))
    existing = connection.execute(
        "SELECT case_ref,source_input_ref,source_parse_run_id,config_hash,"
        "source_manifest_json FROM common_run WHERE common_run_id=?", (run_id,)).fetchone()
    if existing is not None:
        if existing != expected:
            raise ValueError(f"COMMON DB run identity conflict: {run_id}")
        return
    connection.execute(
        "INSERT INTO common_run (common_run_id,case_ref,plugin_id,manufacturer,"
        "parser_version,mapping_version,normalization_version,schema_version,"
        "config_hash,run_status,started_at_utc,source_manifest_json,"
        "source_input_ref,source_parse_run_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (run_id, case_ref, "dji.neo2.aircraft", data["manufacturer"],
         data["parser_version"], data["mapping_version"], norm["version"],
         "common.v5", config_hash, "RUNNING", now, _json(manifest),
         input_ref, parse_ref))


def _source_values(run_id, input_ref, file_ref, parent_id, data):
    ref = data["record_ref"]
    locator = _json({"source": ref["locator"], "handoff": {
        "mapped_run_id": data["run_id"], "record_seq": data["record_seq"],
        "record_id": ref["record_id"], "profile_id": data["profile_id"],
        "profile_revision": data["profile_revision"],
        "snapshot_id": ref["snapshot_id"],
        "related_record_ids": ref.get("related_record_ids", []),
    }})
    identity_key = identity(input_ref.hex(), file_ref.hex(), data["profile_id"],
                            ref["snapshot_id"], ref["record_id"])
    return (run_id, input_ref, file_ref, parent_id, data["platform"],
            ref["record_kind"], locator, ref["source_sequence"], identity_key)


def _ensure_source(connection, run_id, source_id, input_ref, file_ref,
                   parent_id, data):
    expected = _source_values(run_id, input_ref, file_ref, parent_id, data)
    inserted = connection.execute(
        "INSERT OR IGNORE INTO source_record (source_record_id,common_run_id,source_input_ref,"
        "source_file_ref,parent_record_id,platform,record_kind,record_locator,"
        "source_sequence,record_identity_key) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (source_id, *expected)).rowcount
    if inserted:
        return
    existing = connection.execute(
        "SELECT common_run_id,source_input_ref,source_file_ref,parent_record_id,"
        "platform,record_kind,record_locator,source_sequence,record_identity_key "
        "FROM source_record WHERE source_record_id=?", (source_id,)).fetchone()
    if existing != expected:
        raise ValueError(f"COMMON DB source record conflict: {source_id}")


def _stage_source_rows(path, evidence, stage_dir, phase_progress):
    """Sort source rows on disk so the source-record keys enter SQLite in order."""
    runs = {}
    chunks = []
    rows = []
    mapped_run = None
    normalization_run = None
    count = 0

    def flush():
        if not rows:
            return
        rows.sort(key=lambda row: row[0])
        chunk = stage_dir / f"{len(chunks):05d}.pkl"
        with chunk.open("wb") as stream:
            for row in rows:
                pickle.dump(row, stream, protocol=pickle.HIGHEST_PROTOCOL)
        chunks.append(chunk)
        rows.clear()

    for data in _read_jsonl(path, expected_normalized=True):
        mapped_run, normalization_run = _validated_final(
            data, mapped_run, normalization_run, count)
        ref = data["record_ref"]
        evidence_id, binding, file_ref = _binding(
            ref["source"]["source_file"], evidence)
        _validate_provenance(data, binding)
        input_ref = _uuid_blob(binding.input_id)
        parse_ref = _uuid_blob(binding.parse_run_id)
        run_id = identity(normalization_run, evidence_id)
        runs.setdefault(run_id, (input_ref, parse_ref, binding, evidence_id, data))
        source_id = identity(run_id, input_ref.hex(), file_ref.hex(),
                             data["profile_id"], ref["snapshot_id"],
                             ref["record_id"])
        parent = ref["parent_record_id"]
        parent_id = (identity(run_id, input_ref.hex(), file_ref.hex(),
                              data["profile_id"], ref["snapshot_id"], parent)
                     if parent else None)
        rows.append((source_id, *_source_values(
            run_id, input_ref, file_ref, parent_id, data)))
        count += 1
        if len(rows) == 25_000:
            flush()
        if phase_progress is not None and count % 100_000 == 0:
            phase_progress("stage_sources", count)
    flush()
    return runs, chunks


def _iter_staged_rows(stream):
    while True:
        try:
            yield pickle.load(stream)
        except EOFError:
            return


def _insert_staged_sources(connection, chunks, runs, phase_progress):
    sql = (
        "INSERT INTO source_record (source_record_id,common_run_id,source_input_ref,"
        "source_file_ref,parent_record_id,platform,record_kind,record_locator,"
        "source_sequence,record_identity_key) VALUES (?,?,?,?,?,?,?,?,?,?)")
    existing_run = any(connection.execute(
        "SELECT 1 FROM source_record WHERE common_run_id=? LIMIT 1",
        (run_id,)).fetchone() for run_id in runs)
    count = 0
    pending = []
    previous = None
    with ExitStack() as stack:
        streams = [stack.enter_context(path.open("rb")) for path in chunks]
        rows = heapq.merge(*(_iter_staged_rows(stream) for stream in streams),
                           key=lambda row: row[0])
        for row in rows:
            if previous is not None and row[0] == previous[0]:
                if row != previous:
                    raise ValueError(f"COMMON DB source record conflict: {row[0]}")
                continue
            previous = row
            if existing_run:
                inserted = connection.execute(sql.replace("INSERT INTO", "INSERT OR IGNORE INTO"),
                                              row).rowcount
                if not inserted:
                    found = connection.execute(
                        "SELECT common_run_id,source_input_ref,source_file_ref,"
                        "parent_record_id,platform,record_kind,record_locator,"
                        "source_sequence,record_identity_key FROM source_record "
                        "WHERE source_record_id=?", (row[0],)).fetchone()
                    if found != row[1:]:
                        raise ValueError(f"COMMON DB source record conflict: {row[0]}")
            else:
                pending.append(row)
                if len(pending) == 1000:
                    connection.executemany(sql, pending)
                    pending.clear()
            count += 1
            if phase_progress is not None and count % 100_000 == 0:
                phase_progress("insert_sources", count)
    if pending:
        connection.executemany(sql, pending)


def _remove_stage(stage_dir):
    if not stage_dir.name.startswith("neo2-source-"):
        raise ValueError("Refusing to remove an unexpected staging directory")
    for path in stage_dir.glob("*.pkl"):
        path.unlink()
    stage_dir.rmdir()


def _ensure_bases(connection, run_id: str, input_ref: bytes, data: dict,
                  writer: LoadBuffer | None = None) -> dict[str, str]:
    results = {}
    for basis in data["normalization"]["bases"]:
        basis_ref = basis["basis_ref"]
        basis_id = identity(run_id, basis_ref)
        results[basis_ref] = basis_id
        anchor = basis["anchor_record_ref"]
        anchor_id = None
        if anchor is not None:
            if (_uuid_blob(anchor["source_input_ref"]) != input_ref
                    or anchor["run_id"] != data["run_id"]):
                raise ValueError("basis anchor belongs to another Evidence input or mapped run")
            anchor_id = identity(
                run_id, input_ref.hex(), _uuid_blob(anchor["source_file_ref"]).hex(),
                anchor["profile_id"], anchor["snapshot_id"], anchor["record_id"])
        expected = (run_id, basis["kind"], basis["key"], basis["unit"],
                    basis["time_basis"], basis["coordinate_frame"],
                    basis["reference_key"], anchor_id,
                    _json(basis["definition"]), _json(basis["uncertainty"]))
        if writer is not None:
            columns = ('basis_id', 'common_run_id', 'basis_kind', 'basis_key', 'unit',
                       'time_basis', 'coordinate_frame', 'reference_key', 'anchor_record_id',
                       'definition_json', 'uncertainty_json')
            writer.add('value_basis', dict(zip(columns, (basis_id, *expected))),
                       ('basis_id',), f'COMMON DB basis conflict: {basis_ref}')
            continue
        existing = connection.execute(
            "SELECT common_run_id,basis_kind,basis_key,unit,time_basis,"
            "coordinate_frame,reference_key,anchor_record_id,definition_json,"
            "uncertainty_json FROM value_basis WHERE basis_id=?", (basis_id,)).fetchone()
        if existing is not None:
            if existing != expected:
                raise ValueError(f"COMMON DB basis conflict: {basis_ref}")
            continue
        connection.execute(
            "INSERT INTO value_basis (basis_id,common_run_id,basis_kind,basis_key,"
            "unit,time_basis,coordinate_frame,reference_key,anchor_record_id,"
            "definition_json,uncertainty_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (basis_id, *expected))
    return results


def _insert_result(connection, result: dict, data: dict, run_id: str,
                   source_id: str, file_ref: bytes, basis_ids: dict[str, str],
                   writer: LoadBuffer | None = None) -> None:
    table = result["table"]
    values = dict(result["values"])
    for key in _JSON_VALUE_COLUMNS & values.keys():
        if values[key] is not None:
            values[key] = _json(values[key])
    links = result["links"]
    basis_columns = {
        "time_basis_id": links.get("time_basis_ref"),
        "pos_basis_id": links.get("pos_basis_ref"),
        "height_basis_id": links.get("height_basis_ref"),
    }
    metadata = {
        "common_run_id": run_id, "source_record_id": source_id,
        "occurrence": result["occurrence"],
        "observation_role": result["observation_role"],
        "evidence_file_id": file_ref,
        "source_location": _json(result["source_location"]),
        "quality_json": _json(result["quality"]),
    }
    if table == "aircraft":
        metadata["aircraft_id"] = identity(run_id, result["result_id"])
    elif table == "device":
        metadata["device_id"] = identity(run_id, result["result_id"])
    else:
        if table != "app_info":
            metadata["session_key"] = links.get("session_key")
        for column, ref in basis_columns.items():
            if ref is not None:
                if column == "time_basis_id" and table == "app_info":
                    raise ValueError("app_info cannot have a time basis")
                if ref not in basis_ids:
                    raise ValueError(f"unresolved basis reference: {ref}")
                if column in {"pos_basis_id", "height_basis_id"} and table != "time_position":
                    raise ValueError(f"unsupported basis link for {table}")
                metadata[column] = basis_ids[ref]
        for link_name, column in (("aircraft_result_ref", "aircraft_id"),
                                  ("device_result_ref", "device_id")):
            if links.get(link_name) is not None:
                raise ValueError(f"unresolved cross-record link: {link_name}")
        if table == "control":
            metadata["event_role"] = result["observation_role"]
    row = {**metadata, **values}
    if writer is not None:
        writer.add(table, row, ('common_run_id', 'source_record_id', 'occurrence'),
                   f'COMMON DB final row conflict: {table}/{source_id}')
        return
    allowed = {item[1] for item in connection.execute(f"PRAGMA table_info({table})")}
    if set(row) - allowed:
        raise ValueError(f"unsupported COMMON DB columns for {table}: {set(row) - allowed}")
    columns = tuple(row)
    prior = connection.execute(
        f"SELECT {','.join(columns)} FROM {table} WHERE common_run_id=? AND source_record_id=? AND occurrence=?",
        (run_id, source_id, result["occurrence"])).fetchone()
    expected = tuple(row.values())
    if prior is not None:
        if prior != expected:
            raise ValueError(f"COMMON DB final row conflict: {table}/{source_id}")
        return
    placeholders = ",".join("?" for _ in row)
    connection.execute(
        f"INSERT INTO {table} ({','.join(columns)}) VALUES ({placeholders})",
        expected)


def _insert_analysis(connection, result: dict, run_id: str, source_id: str,
                     file_ref: bytes, basis_ids: dict[str, str],
                     writer: LoadBuffer | None = None) -> None:
    links = result["links"]
    if links.get("aircraft_result_ref") is not None or links.get("device_result_ref") is not None:
        raise ValueError("unresolved analysis cross-record link")
    row = {
        "common_run_id": run_id, "source_record_id": source_id,
        "occurrence": result["occurrence"],
        "observation_role": result["observation_role"],
        "evidence_file_id": file_ref,
        "source_location": _json(result["source_location"]),
        "key_namespace": result["key_namespace"],
        "key_name": result["key_name"],
        "definition_version": result["definition_version"],
        "key_description": result["key_description"],
        "value_type": result["value_type"],
        "normalized_unit": result["normalized_unit"],
        "normalized_value_json": _json(result["normalized_value"]),
        "session_key": links.get("session_key"),
        "context_json": _json({"context": result["context"],
                               "source_refs": result["source_refs"],
                               "rule_id": result["rule_id"]}),
    }
    for link_name, column in (("time_basis_ref", "time_basis_id"),
                              ("pos_basis_ref", "pos_basis_id"),
                              ("height_basis_ref", "height_basis_id")):
        ref = links.get(link_name)
        if ref is not None:
            if ref not in basis_ids:
                raise ValueError(f"unresolved analysis basis reference: {ref}")
            row[column] = basis_ids[ref]
    if writer is not None:
        writer.add('analysis_input', row, ('source_record_id', 'key_namespace', 'key_name', 'occurrence'),
                   'COMMON DB analysis input conflict')
        return
    columns = tuple(row)
    expected = tuple(row.values())
    prior = connection.execute(
        f"SELECT {','.join(columns)} FROM analysis_input "
        "WHERE source_record_id=? AND key_namespace=? AND key_name=? AND occurrence=?",
        (source_id, result["key_namespace"], result["key_name"],
         result["occurrence"])).fetchone()
    if prior is not None:
        if prior != expected:
            raise ValueError("COMMON DB analysis input conflict")
        return
    placeholders = ",".join("?" for _ in row)
    connection.execute(
        f"INSERT INTO analysis_input ({','.join(columns)}) VALUES ({placeholders})",
        expected)
