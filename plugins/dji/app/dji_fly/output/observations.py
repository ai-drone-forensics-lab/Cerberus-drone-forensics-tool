"""Versioned, per-observation DJI Fly extension inside COMMON DB v5."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any


APP_SCHEMA_VERSION = 1


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def _hash(value: object) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


_DDL = (
    """CREATE TABLE IF NOT EXISTS dji_fly_schema_version
       (version INTEGER PRIMARY KEY CHECK(version=1)) STRICT""",
    """CREATE TABLE IF NOT EXISTS dji_fly_normalization_context
       (context_hash TEXT PRIMARY KEY, profile_json TEXT NOT NULL,
        CHECK(json_valid(profile_json))) STRICT""",
    """CREATE TABLE IF NOT EXISTS dji_fly_record_result
       (record_result_id TEXT PRIMARY KEY, canonical_record_id TEXT NOT NULL,
        profile_hash TEXT NOT NULL, parser_version TEXT NOT NULL,
        mapping_version TEXT NOT NULL, content_hash TEXT NOT NULL,
        parsed_snapshot_json TEXT NOT NULL, mapping_json TEXT NOT NULL,
        CHECK(json_valid(parsed_snapshot_json)), CHECK(json_valid(mapping_json))) STRICT""",
    """CREATE TABLE IF NOT EXISTS dji_fly_run_record
       (common_run_id TEXT NOT NULL REFERENCES common_run(common_run_id),
        source_record_id TEXT NOT NULL REFERENCES source_record(source_record_id),
        record_result_id TEXT NOT NULL REFERENCES dji_fly_record_result(record_result_id),
        PRIMARY KEY(common_run_id,source_record_id)) STRICT""",
    """CREATE TABLE IF NOT EXISTS dji_fly_common_observation
       (result_id TEXT PRIMARY KEY,
        observation_id TEXT NOT NULL,
        record_result_id TEXT NOT NULL REFERENCES dji_fly_record_result(record_result_id),
        context_hash TEXT NOT NULL REFERENCES dji_fly_normalization_context(context_hash),
        common_field TEXT NOT NULL, role TEXT NOT NULL, raw_value_json TEXT NOT NULL,
        raw_type TEXT NOT NULL, presence TEXT NOT NULL,
        source_fields_json TEXT NOT NULL, normalized_value_json TEXT,
        normalized_unit TEXT, normalized_basis_json TEXT NOT NULL,
        normalization_status TEXT NOT NULL, reason_code TEXT,
        mapping_rule_id TEXT, normalization_rule_id TEXT,
        normalization_version TEXT NOT NULL, content_hash TEXT NOT NULL,
        CHECK(json_valid(raw_value_json)), CHECK(json_valid(source_fields_json)),
        CHECK(normalized_value_json IS NULL OR json_valid(normalized_value_json)),
        CHECK(json_valid(normalized_basis_json))) STRICT""",
    """CREATE TABLE IF NOT EXISTS dji_fly_run_observation
       (common_run_id TEXT NOT NULL REFERENCES common_run(common_run_id),
        result_id TEXT NOT NULL REFERENCES dji_fly_common_observation(result_id),
        PRIMARY KEY(common_run_id,result_id)) STRICT""",
    """CREATE TABLE IF NOT EXISTS dji_fly_diagnostic
       (diagnostic_id INTEGER PRIMARY KEY,
        common_run_id TEXT NOT NULL REFERENCES common_run(common_run_id),
        source_record_id TEXT REFERENCES source_record(source_record_id),
        result_id TEXT REFERENCES dji_fly_common_observation(result_id),
        stage TEXT NOT NULL, reason_code TEXT NOT NULL,
        detail_json TEXT NOT NULL CHECK(json_valid(detail_json))) STRICT""",
)


def ensure_observation_schema(db: sqlite3.Connection) -> None:
    """Install only the app extension; canonical COMMON DB user_version stays 5."""
    for statement in _DDL:
        db.execute(statement)
    existing = db.execute("SELECT version FROM dji_fly_schema_version").fetchall()
    if existing and existing != [(APP_SCHEMA_VERSION,)]:
        raise ValueError("unsupported DJI Fly COMMON DB extension version")
    if not existing:
        db.execute("INSERT INTO dji_fly_schema_version(version) VALUES (?)",
                   (APP_SCHEMA_VERSION,))
    db.commit()


def record_observations(db: sqlite3.Connection, row: dict[str, Any],
                        common_run_id: str) -> None:
    """Reuse immutable logical results across runs and link each current run."""
    profile = {"profile_id": row["profile_id"], "schema_version": row["schema_version"],
               "prepared_sha256": row.get("prepared", {}).get("sha256"),
               "platform": row["platform"], "model": row.get("model"),
               "parser_version": row["parser_version"],
               "mapping_version": row["mapping_version"],
               "normalization_version": row["normalization_version"]}
    profile_hash = _hash(profile)
    context_hash = _hash({"profile": profile, "normalization_context": "source_profile_only"})
    db.execute("INSERT OR IGNORE INTO dji_fly_normalization_context VALUES (?,?)",
               (context_hash, _json(profile)))
    result_identity = {"canonical_record_id": row["canonical_record_id"],
                       "schema_version": row["schema_version"],
                       "parser_version": row["parser_version"],
                       "mapping_version": row["mapping_version"],
                       "profile_hash": profile_hash}
    record_result_id = _hash(result_identity)
    content = {"parsed_snapshot": row["parsed_snapshot"],
               "observations": row["observations"], "source": row["source"]}
    content_hash = _hash(content)
    previous = db.execute(
        "SELECT content_hash FROM dji_fly_record_result WHERE record_result_id=?",
        (record_result_id,),
    ).fetchone()
    if previous is not None and previous[0] != content_hash:
        raise ValueError("immutable DJI Fly parsed result conflicts with an earlier run")
    db.execute(
        """INSERT OR IGNORE INTO dji_fly_record_result
           (record_result_id,canonical_record_id,profile_hash,parser_version,
            mapping_version,content_hash,parsed_snapshot_json,mapping_json)
           VALUES (?,?,?,?,?,?,?,?)""",
        (record_result_id, row["canonical_record_id"], profile_hash,
         row["parser_version"], row["mapping_version"], content_hash,
         _json(row["parsed_snapshot"]), _json(row["observations"])),
    )
    db.execute("INSERT INTO dji_fly_run_record VALUES (?,?,?)",
               (common_run_id, row["record_id"], record_result_id))
    for index, item in enumerate(row["normalization"]["observations"]):
        observation_id = _hash({"record_result_id": record_result_id,
                                "source_field": item["source_field"], "occurrence": index})
        result_id = _hash({"observation_id": observation_id,
                           "record_result_id": record_result_id,
                           "normalization_version": row["normalization_version"],
                           "context_hash": context_hash})
        source_fields = {"field_path": item["source_field"],
                         "payload_offset": item.get("payload_offset"),
                         "byte_length": item.get("byte_length"),
                         "source_unit": item.get("source_unit")}
        normalized = item["normalized_value"] if item["normalization_status"] in {
            "converted", "preserved"} else None
        basis = {"basis": item.get("normalized_basis"),
                 "source_unit": item.get("source_unit")}
        immutable = {
            "observation_id": observation_id, "record_result_id": record_result_id,
            "context_hash": context_hash, "common_field": item["common_field"],
            "role": item["role"], "raw_value": item["raw_value"],
            "raw_type": item["raw_type"], "presence": item["presence"],
            "source_fields": source_fields, "normalized_value": normalized,
            "normalized_unit": item.get("normalized_unit"), "normalized_basis": basis,
            "normalization_status": item["normalization_status"],
            "reason_code": item.get("reason_code"),
            "mapping_rule_id": item.get("mapping_rule_id"),
            "normalization_rule_id": item.get("normalization_rule_id"),
            "normalization_version": row["normalization_version"],
        }
        immutable_hash = _hash(immutable)
        previous = db.execute(
            "SELECT content_hash FROM dji_fly_common_observation WHERE result_id=?",
            (result_id,),
        ).fetchone()
        if previous is not None and previous[0] != immutable_hash:
            raise ValueError("immutable DJI Fly observation conflicts with an earlier run")
        db.execute(
            """INSERT OR IGNORE INTO dji_fly_common_observation
               (result_id,observation_id,record_result_id,context_hash,common_field,role,
                raw_value_json,raw_type,presence,source_fields_json,normalized_value_json,
                normalized_unit,normalized_basis_json,normalization_status,reason_code,
                mapping_rule_id,normalization_rule_id,normalization_version,content_hash)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (result_id, observation_id, record_result_id, context_hash,
             item["common_field"], item["role"], _json(item["raw_value"]),
             item["raw_type"], item["presence"], _json(source_fields),
             _json(normalized) if normalized is not None else None,
             item.get("normalized_unit"), _json(basis),
             item["normalization_status"], item.get("reason_code"),
             item.get("mapping_rule_id"), item.get("normalization_rule_id"),
             row["normalization_version"], immutable_hash),
        )
        db.execute("INSERT INTO dji_fly_run_observation VALUES (?,?)",
                   (common_run_id, result_id))
        if item["normalization_status"] in {"no_rule", "error"}:
            db.execute(
                """INSERT INTO dji_fly_diagnostic
                   (common_run_id,source_record_id,result_id,stage,reason_code,detail_json)
                   VALUES (?,?,?,?,?,?)""",
                (common_run_id, row["record_id"], result_id, "normalization",
                 item.get("reason_code") or "NO_RULE",
                 _json({"source_field": item["source_field"]})),
            )
    if row["parsed_snapshot"]["parse_status"] != "ok":
        db.execute(
            """INSERT INTO dji_fly_diagnostic
               (common_run_id,source_record_id,stage,reason_code,detail_json)
               VALUES (?,?,?,?,?)""",
            (common_run_id, row["record_id"], "parse",
             row["parsed_snapshot"]["parse_status"],
             _json({"structure": row["parsed_snapshot"]["structure"]})),
        )
