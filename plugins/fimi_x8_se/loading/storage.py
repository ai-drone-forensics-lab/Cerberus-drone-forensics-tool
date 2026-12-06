"""Store FIMI projections with record-level rollback."""

from collections import ChainMap
from functools import lru_cache
import sqlite3
from uuid import UUID, uuid5
from cerberus_engine.persistence.common_database import COMMON_SCHEMA_VERSION
from plugins.fimi_x8_se.loading.observations import _RecordTimes, augment_quality
from plugins.fimi_x8_se.loading.projection import LEGACY_NORMALIZATION_VERSION, _confirmed_clock_context, project_results
from plugins.fimi_x8_se.loading.models import _CommonRun, _RejectedDependency
from plugins.fimi_x8_se.loading.rules import _FIXED_COLUMNS, _LINKS, _LOADER_VERSION, _TABLES, _TEXT_FORMS, _TIMING_VERSION
from plugins.fimi_x8_se.loading.serialization import _digest, _json, _load, _take, _utc_now
from plugins.fimi_x8_se.loading.timing import _compact_app_clock_anchor, _compact_app_clock_quality, _resolve_clock_proof, _timing_metadata
from plugins.fimi_x8_se.loading.settings_metadata import settings_snapshot


def _run_manifest(manifest, path, artifact, span, input_id, evidence, row):
    def describe(source_id):
        _, source = evidence.input(source_id)
        return {key: source[key] for key in ("original_uri", "source_kind", "source_platform", "source_sha256")}

    normalization = row["normalization"]
    return {
        "detected_aircraft": {
            "manufacturer": "XIAOMI", "model": "FIMI X8 SE 2022 V2",
            "basis": "parser_execution_profile", "profile_id": row["profile_id"],
            "parser_identity": {"manufacturer": row["manufacturer"], "model": row["model"]},
        },
        "inputs": {str(source_id): describe(source_id) for source_id in {input_id, span.input_id}},
        "files": {},
        "fimi_timing": {"version": _TIMING_VERSION, "app_record_anchors": {}},
        "handoff": {
            "path": str(path), "sha256": artifact["sha256"], "record_count": artifact["record_count"],
            "first_record_seq": span.start, "parse_record_count": span.count,
            "jsonl_schema_version": row["schema_version"], "mapping_run_id": manifest["mapping_run_id"],
            "normalization_run_id": normalization["run_id"], "normalization_config_hash": normalization["config_hash"],
            "parser_input_ref": str(span.input_id), "profile_id": span.profile, "profile_revision": span.revision,
            "loader_version": _LOADER_VERSION,
        },
    }


def _start_run(db, manifest, final_path, artifact, span, input_id, evidence, row):
    run_id = uuid5(evidence.case.case_id, f"{_LOADER_VERSION}/{manifest['normalization_run_id']}/"
                                       f"{span.parse_run_id}/{input_id}")
    metadata = _run_manifest(manifest, final_path, artifact, span, input_id, evidence, row)
    existing = db.execute("SELECT run_status, source_manifest_json FROM common_run WHERE common_run_id = ?",
                          (str(run_id),)).fetchone()
    if existing is not None:
        stored = _load(existing["source_manifest_json"])
        if existing["run_status"] not in {"SUCCEEDED", "PARTIAL"} or stored["handoff"]["sha256"] != artifact["sha256"]:
            raise ValueError("A different or incomplete artifact already uses this Common run identity.")
        enrich_timing = "fimi_timing" not in stored
        if enrich_timing:
            stored["fimi_timing"] = metadata["fimi_timing"]
        enrich_detection = "detected_aircraft" not in stored
        if enrich_detection:
            stored["detected_aircraft"] = metadata["detected_aircraft"]
        return _CommonRun(run_id, input_id, stored, True, enrich_timing=enrich_timing,
                          enrich_detection=enrich_detection)
    config_hash = _digest({"parser": span.parser_config, "mapping": row["mapping_version"],
                           "normalization": row["normalization"]["config_hash"], "loader": _LOADER_VERSION})
    db.execute(
        """INSERT INTO common_run
           (common_run_id, case_ref, plugin_id, manufacturer, parser_version, mapping_version,
            normalization_version, schema_version, config_hash, run_status, started_at_utc,
            source_manifest_json, source_input_ref, source_parse_run_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'RUNNING', ?, ?, ?, ?)""",
        (str(run_id), evidence.case.case_id.bytes, span.plugin, row["manufacturer"], span.parser_version,
         row["mapping_version"], row["normalization"]["version"], str(COMMON_SCHEMA_VERSION), config_hash,
         _utc_now(), _json(metadata), input_id.bytes, span.parse_run_id.bytes),
    )
    return _CommonRun(run_id, input_id, metadata, False)


def _record_id(run, record_id):
    return str(uuid5(run.id, record_id))


def _store_source(db, run, row, file_id, timing):
    ref = row["record_ref"]
    record_id = _record_id(run, ref["record_id"])
    parent_id = _record_id(run, ref["parent_record_id"]) if ref["parent_record_id"] else None
    locator = {
        "locator": ref["locator"], "locator_space": ref["locator_space"], "snapshot": ref["snapshot"],
        "snapshot_id": ref["snapshot_id"], "schema_hash": ref["schema_hash"], "source": ref["source"],
        "decoded": ref["decoded"], "decoder": ref["decoder"], "structure": ref["structure"],
        "session_id": ref["session_id"], "boot_id": ref["boot_id"],
        "handoff": {"record_id": ref["record_id"], "run_id": row["run_id"], "record_seq": row["record_seq"],
                    "profile_id": row["profile_id"], "profile_revision": row["profile_revision"]},
    }
    if ref["decoded"] is not None:
        locator["decoded_locator"] = ref["decoded"]["locator"]
    if timing is not None:
        locator["fimi_timing"] = timing
    settings = settings_snapshot(row)
    if settings is not None:
        locator['fimi_settings'] = settings
    db.execute(
        """INSERT INTO source_record
           (source_record_id, common_run_id, source_input_ref, source_file_ref, parent_record_id, platform,
            record_kind, record_locator, source_sequence, record_identity_key)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (record_id, str(run.id), run.input_id.bytes, file_id.bytes, parent_id, row["platform"],
         ref["record_kind"], _json(locator), ref["source_sequence"], ref["record_id"]),
    )
    return record_id


def _record_file(run, row, file_id):
    ref = row["record_ref"]
    files = run.manifest["files"]
    file_metadata = files.setdefault(str(file_id), {"source_input_ref": str(run.input_id), **ref["source"],
                                                   "derived_outputs": {}})
    if ref["decoded"]:
        decoded = {key: ref["decoded"][key] for key in ("output_file", "output_sha256")}
        file_metadata["derived_outputs"][decoded["output_sha256"]] = {"decoded": decoded, "decoder": ref["decoder"]}


def _store_basis(db, run, row, basis, bases):
    ref = basis["basis_ref"]
    signature = _digest(basis)
    known = bases.get(ref)
    if known is not None:
        if known[1] != signature:
            raise ValueError("A Common basis reference has conflicting definitions.")
        return
    basis_id = str(uuid5(run.id, f"basis/{ref}"))
    anchor = basis["anchor_record_ref"]
    anchor_id = None
    if anchor is not None:
        if anchor["run_id"] != row["run_id"] or anchor["source_input_ref"] != str(run.input_id):
            raise ValueError("A Common basis anchor is outside the current run.")
        anchor_id = _record_id(run, anchor["record_id"])
        found = db.execute("SELECT source_file_ref FROM source_record WHERE source_record_id = ?",
                           (anchor_id,)).fetchone()
        if found is None and anchor["record_id"] in run.rejected_record_ids:
            raise _RejectedDependency("The Common basis anchor was rejected by the database.")
        if found is None or found[0] != UUID(anchor["source_file_ref"]).bytes:
            raise ValueError("A Common basis anchor is missing its original source record.")
    db.execute(
        """INSERT INTO value_basis
           (basis_id, common_run_id, basis_kind, basis_key, unit, time_basis, coordinate_frame, reference_key,
            anchor_record_id, definition_json, uncertainty_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (basis_id, str(run.id), basis["kind"], basis["key"], basis["unit"], basis["time_basis"],
         basis["coordinate_frame"], basis["reference_key"], anchor_id, _json(basis["definition"]),
         _json(basis["uncertainty"])),
    )
    bases[ref] = basis_id, signature, basis["kind"]


def _sql_value(table, column, declared_type, value):
    if value is None:
        return value
    if column.endswith("_json"):
        if not isinstance(value, (list, dict)):
            raise ValueError(f"Expected a group value for {table}.{column}.")
        return _json(value)
    if column in _TEXT_FORMS.get(table, ()):
        if isinstance(value, dict):
            return _json(value)
        if isinstance(value, list):
            raise ValueError(f"Expected a named group for {table}.{column}.")
    if declared_type == "TEXT":
        if isinstance(value, str):
            return value
        if type(value) in (int, bool):
            return str(int(value))
    elif declared_type == "INTEGER" and type(value) in (int, bool):
        return int(value)
    elif declared_type == "REAL" and type(value) in (int, float):
        return value
    raise ValueError(f"Invalid value type for {table}.{column}.")


def _required_reference(values, reference, rejected):
    try:
        return values[reference]
    except KeyError as error:
        if reference in rejected:
            raise _RejectedDependency("A result refers to a previously rejected Common row.") from error
        raise


def _check_result_columns(columns, result):
    data_columns = columns[result["table"]]
    values = result["values"]
    quality = result["quality"]
    if (not isinstance(values, dict) or not values or not isinstance(quality, dict)
            or values.keys() != quality.keys() or not values.keys() <= data_columns.keys()):
        raise ValueError("A Common result contains unexpected value or quality columns.")
    return data_columns


@lru_cache(maxsize=256)
def _insert_statement(table, columns):
    """Cache SQL shapes only, never evidence values or connections."""
    return f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})"


def _store_result(db, columns, run, row, file_id, record_id, result, bases, identities,
                  *, primary_time=False, frame_height=None, record_times=None):
    table = result["table"]
    data_columns = _check_result_columns(columns, result)
    values = result["values"]
    quality = _compact_app_clock_quality(result["quality"], run.manifest["fimi_timing"])
    occurrence = result["occurrence"]
    if type(occurrence) is not int or occurrence < 0:
        raise ValueError("A Common result has an invalid occurrence.")
    location = result["source_location"]
    if location.get("file_entry_id") not in (None, str(file_id)):
        raise ValueError("A Common result location points to a different original file.")
    handoff_ref = result.get("result_id")
    attrs = {
        "common_run_id": str(run.id), "source_record_id": record_id, "occurrence": occurrence,
        "evidence_file_id": file_id.bytes, "observation_role": result["observation_role"],
        "source_location": _json({**location, "file_entry_id": str(file_id),
                                  "handoff": {"result_id": handoff_ref, "record_id": row["record_ref"]["record_id"]}}),
    }
    if table in ("aircraft", "device"):
        identity = str(uuid5(run.id, f"{table}/{record_id}/{occurrence}"))
        attrs[f"{table}_id"] = identity
        if handoff_ref:
            identities[table, handoff_ref] = identity
    for key, value in result["links"].items():
        if value is None:
            continue
        column = _LINKS[key]
        if key.endswith("_basis_ref"):
            basis_id, _, kind = _required_reference(bases, value, run.rejected_basis_refs)
            if {"time_basis_ref": "time", "pos_basis_ref": "position", "height_basis_ref": "height"}[key] != kind:
                raise ValueError("A Common result uses a basis of the wrong kind.")
            value = basis_id
        elif key.endswith("_result_ref"):
            reference = key.split("_", 1)[0], value
            value = _required_reference(identities, reference, run.rejected_identity_refs)
        attrs[column] = value
    for column, value in values.items():
        attrs[column] = _sql_value(table, column, data_columns[column], value)
    attrs["quality_json"] = _json(augment_quality(
        db, row, attrs, quality, primary_time=primary_time, frame_height=frame_height,
        record_times=record_times))
    db.execute(_insert_statement(table, tuple(attrs)), tuple(attrs.values()))
    if table == "time_position" and record_times is not None:
        record_times.observe(attrs)


def _value_columns(db):
    columns = {}
    for table in _TABLES:
        columns[table] = {row["name"]: row["type"] for row in db.execute(f"PRAGMA table_info({table})")
                          if not row["pk"] and row["name"] not in _FIXED_COLUMNS}
    return columns


def _rejection_source(row, timing):
    ref = row["record_ref"]
    source = {**_take(ref, ("locator_space", "locator", "source_sequence", "source")),
              "profile_id": row["profile_id"]}
    if timing is not None:
        source["fimi_timing"] = timing
    return source


def _enrich_replayed_timing(db, run, row, timing):
    record_id = row["record_ref"]["record_id"]
    for rejection in run.manifest.get("rejections", ()):
        if (rejection["record_seq"], rejection["record_id"]) == (row["record_seq"], record_id):
            rejection["source"] = _rejection_source(row, timing)
            return
    if timing is not None:
        common_record_id = _record_id(run, record_id)
        updated = db.execute("""
            UPDATE source_record
            SET record_locator = json_set(record_locator, '$.fimi_timing', json(?))
            WHERE common_run_id = ? AND source_record_id = ?
        """, (_json(timing), str(run.id), common_record_id)).rowcount
        if updated != 1:
            raise ValueError("The original Common source record for FIMI timing is missing.")
        for result in timing["results"]:
            key = result["context"].get("app_record_time_anchor_key")
            if key is not None:
                proof = _compact_app_clock_anchor(run.manifest["fimi_timing"]["app_record_anchors"][key])
                db.execute("""
                    UPDATE time_position
                    SET quality_json = json_set(quality_json, '$.log_elapsed_s.context.app_record_time_evidence', json(?))
                    WHERE common_run_id = ? AND source_record_id = ?
                      AND json_extract(quality_json, '$.log_elapsed_s.context.app_record_time_evidence.key') = ?
                      AND json_type(quality_json, '$.log_elapsed_s.context.app_record_time_evidence.definition.evidence_refs')
                          = 'array'
                """, (_json(proof), str(run.id), common_record_id, key))


def _store_row(db, columns, run, row, file_id, published):
    final = row["normalization"]
    if final["analysis_results"]:
        raise ValueError("The FIMI loader does not have a registered analysis result definition.")
    run.attempted_records += 1
    if run.replay and not run.enrich_timing:
        if published is not None:
            for record in final["records"]:
                quality = record["quality"].get("log_elapsed_s")
                if quality is not None:
                    proof = _confirmed_clock_context(quality["context"]).get("app_record_time_evidence")
                    if proof is not None:
                        _resolve_clock_proof(row, proof, published)
        return
    timing = _timing_metadata(row, run.manifest["fimi_timing"]["app_record_anchors"], published)
    if run.replay:
        _enrich_replayed_timing(db, run, row, timing)
        return
    normalized = final["status"] != "failed"
    confirmed_only = final["version"] != LEGACY_NORMALIZATION_VERSION
    if normalized and confirmed_only:
        for result in final["records"]:
            _check_result_columns(columns, result)
    results = project_results(row)
    definitions = list(final["bases"]) if normalized else []
    if definitions:
        applied_bases = {result["links"].get(link) for result in results
                         for link in _LINKS if link.endswith("_basis_ref")}
        applied_bases.update(reference for result in results for info in result["quality"].values()
                             for reference in info["basis_refs"])
        definitions = [basis for basis in definitions if basis["basis_ref"] in applied_bases]
    for result in results:
        definitions.extend(result.get("bases", ()))
    bases = ChainMap({}, run.bases)
    identities = ChainMap({}, run.identities)
    db.execute("SAVEPOINT fimi_record")
    try:
        record_id = _store_source(db, run, row, file_id, timing)
        record_times = _RecordTimes(str(run.id), record_id)
        for basis in definitions:
            _store_basis(db, run, row, basis, bases)
        times = [result for result in results if result["table"] == "time_position"]
        primary = min(times, key=lambda result: (
            result["observation_role"] != "state_sample", result["occurrence"])) if times else None
        heights = {}
        for result in times:
            kind = {"takeoff_relative": "takeoff", "msl": "msl"}.get(result["values"].get("height_ref"))
            ref = result["links"].get("height_basis_ref")
            if kind and ref in bases and result["values"].get("height_m") is not None:
                key = bases[ref][0]
                heights[kind, key] = {"kind": kind, "key": key, "status": "supported",
                                      "value": result["values"]["height_m"]}
        height = next(iter(heights.values())) if len(heights) == 1 else None
        # Resolve same-record clocks before publishing dependent observation metadata.
        rank = {"aircraft": 0, "device": 0, "time_position": 1}
        for result in sorted(results, key=lambda item: rank.get(item["table"], 2)):
            _store_result(db, columns, run, row, file_id, record_id, result, bases, identities,
                          primary_time=result is primary, frame_height=height, record_times=record_times)
    except (sqlite3.IntegrityError, _RejectedDependency) as error:
        if not db.in_transaction:
            raise
        db.execute("ROLLBACK TO fimi_record")
        db.execute("RELEASE fimi_record")
        record_ref = row["record_ref"]["record_id"]
        code = ("REJECTED_COMMON_DEPENDENCY" if isinstance(error, _RejectedDependency)
                else getattr(error, "sqlite_errorname", "SQLITE_CONSTRAINT"))
        run.rejections.append({"record_seq": row["record_seq"], "record_id": record_ref,
                               "code": code, "message": str(error), "source": _rejection_source(row, timing)})
        run.rejected_record_ids.add(record_ref)
        run.rejected_basis_refs.update(basis["basis_ref"] for basis in definitions)
        run.rejected_identity_refs.update((result["table"], result["result_id"]) for result in results
                                          if result["table"] in ("aircraft", "device") and result.get("result_id"))
        return
    db.execute("RELEASE fimi_record")
    run.bases.update(bases.maps[0])
    run.identities.update(identities.maps[0])
    _record_file(run, row, file_id)
    run.source_records += 1
    run.result_rows += len(results)
    run.normalization_failures += not normalized


def _finish_runs(db, runs):
    for run in runs.values():
        if run.replay:
            stored = run.manifest["counts"]
            rejected = stored.get("rejected_records", 0)
            run.rejections = run.manifest.get("rejections", [])
            current_records = db.execute("SELECT count(*) FROM source_record WHERE common_run_id = ?",
                                         (str(run.id),)).fetchone()[0]
            if (run.attempted_records != stored["source_records"] + rejected
                    or current_records != stored["source_records"] or len(run.rejections) != rejected):
                raise ValueError("Repeated ingestion has a different source record count.")
            run.source_records = current_records
            run.result_rows = stored["result_rows"]
            run.normalization_failures = stored.get("normalization_failures", 0)
            if run.enrich_timing or run.enrich_detection:
                db.execute("UPDATE common_run SET source_manifest_json = ? WHERE common_run_id = ?",
                           (_json(run.manifest), str(run.id)))
            continue
        run.manifest["counts"] = {"source_records": run.source_records, "result_rows": run.result_rows,
                                  "normalization_failures": run.normalization_failures,
                                  "rejected_records": len(run.rejections)}
        if run.rejections:
            run.manifest["rejections"] = run.rejections
        status = "PARTIAL" if run.normalization_failures or run.rejections else "SUCCEEDED"
        db.execute("""UPDATE common_run SET run_status = ?, finished_at_utc = ?, source_manifest_json = ?
                      WHERE common_run_id = ?""", (status, _utc_now(), _json(run.manifest), str(run.id)))
