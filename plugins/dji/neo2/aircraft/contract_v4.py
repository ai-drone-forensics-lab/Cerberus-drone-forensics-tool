"""The cerberus.mapped.v4 JSONL boundary for NEO2 aircraft records."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from typing import Any, Mapping

from .contracts import (Neo2Locator, Neo2ParseIssue, Neo2ParsedField,
                        Neo2ParsedRecord, Neo2ParsedSnapshot, Neo2RecordRef,
                        Neo2SourceRef)
from .mapping.mapper import Neo2MappedObservation, Neo2MappedRecord, Neo2UnmappedField
from .normalization.normalizer import Neo2NormalizedRecord
from .normalization.flight_mode import mode_code, mode_context


SCHEMA_VERSION = "cerberus.mapped.v4"
MAPPING_VERSION = "dji.neo2.aircraft.mapping.v3"
NORMALIZATION_VERSION = "dji.neo2.aircraft.normalization.v9"
_GNSS_CONTEXT_FIELDS = frozenset({
    "gnss_general_data_0.utc_date_0", "gnss_general_data_0.utc_time_0",
    "gnss_general_data_0.timestamp_0",
})


def identity(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, ensure_ascii=False,
                             separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _sot_event_role(data: dict) -> str:
    """Do not count progress and completion lines as additional requests."""
    observations = data['observations']
    if any(item['common_field'] == 'request_result' for item in observations):
        return 'response'
    if any(item['common_field'] == 'command_state' for item in observations):
        return 'command_state'
    return 'request'


def field_document(field: Neo2ParsedField) -> dict[str, Any]:
    data = {
        "field_path": field.field_path, "value_type": field.value_type,
        "field_status": field.field_status, "presence": field.presence,
        "locator": asdict(field.locator),
        "source_semantics": {key: value for key, value in (
            ("unit", field.source_unit), ("unit_basis", field.unit_basis))
                             if value is not None},
        "error_refs": list(field.error_refs),
    }
    if field.parent_path is not None:
        data["parent_ref"] = field.parent_path
    if field.array_index is not None:
        data["array_index"] = field.array_index
    if field.field_status == "ok" and field.presence != "missing":
        data["value_encoding"] = "native"
        data["value"] = list(field.value) if isinstance(field.value, tuple) else field.value
    return data


def _issue(issue: Neo2ParseIssue) -> dict:
    return {
        "issue_id": issue.issue_id, "stage": issue.stage, "code": issue.code,
        "severity": issue.severity, "message": issue.message,
        "record_id": issue.record_id, "field_path": issue.field_path,
        "locator": asdict(issue.locator), "parent_ref": None,
        "array_index": None, "observation_id": None,
        "rule_id": issue.rule_id, "cause_issue_ids": list(issue.cause_issue_ids),
    }


def mapping_document(mapped: Neo2MappedRecord, run_id: str, record_seq: int) -> dict:
    if not run_id or record_seq < 0:
        raise ValueError("mapping run_id and nonnegative record_seq are required")
    parsed = mapped.parsed_record
    ref = parsed.record_ref
    source = ref.source
    is_dat = ref.record_kind.startswith("dat.")
    structure = {}
    if is_dat and ref.record_type is not None:
        structure = {"record_type": ref.record_type,
                     "payload_length_bytes": max(0, ref.locator.byte_length - 12)}
    elif not is_dat:
        structure = {"message_kind": ref.record_kind.split(".", 1)[-1]}
    source_doc = {
        "source_file": source.source_file, "source_sha256": source.source_sha256,
        "container_path": source.container_path,
        "container_sha256": source.container_sha256,
        "member_path": source.member_path if source.container_path else None,
        "member_sha256": source.member_sha256 if source.container_path else None,
    }
    auxiliary = list(parsed.parsed_snapshot.auxiliary)
    if ref.ticket is not None:
        auxiliary.append(Neo2ParsedField(
            "record_ref.ticket", "uint32_t", ref.ticket,
            Neo2Locator("source_file", 6, 4, ref.locator.byte_offset + 6)))
    if ref.raw_header is not None:
        auxiliary.append(Neo2ParsedField(
            "record_ref.raw_header", "uint8_t", ref.raw_header,
            Neo2Locator("source_file", 0, 1, ref.locator.byte_offset)))
    snapshot = parsed.parsed_snapshot
    observations = []
    for item in mapped.observations:
        field = item.source_field
        observations.append({
            "observation_id": identity(run_id, ref.record_id, item.common_field,
                                       field.field_path, field.array_index, item.role),
            "common_field": item.common_field, "role": item.role,
            "mapping_rule_id": item.rule_id,
            "mapping_condition_id": "dji.neo2.aircraft.readable_field.v1",
            "mapping_status": "mapped" if item.quality == "preserved" else "partial",
            "presence": field.presence, "raw_type": field.value_type,
            "raw_value_encoding": "native",
            "raw_value": list(field.value) if isinstance(field.value, tuple) else field.value,
            "source_fields": [field_document(field)],
            "source_semantics": field_document(field)["source_semantics"],
            "context_refs": [],
        })
    issues = []
    for index, field in enumerate(mapped.unmapped_fields):
        if field.reason_code == "SOURCE_METADATA":
            continue
        issues.append({
            "issue_id": identity(run_id, ref.record_id, index, field.reason_code),
            "stage": "mapping", "code": field.reason_code,
            "severity": "warning", "message": field.reason_code,
            "record_id": ref.record_id, "field_path": field.field_path,
            "locator": asdict(field.locator), "parent_ref": None,
            "array_index": None, "observation_id": None,
            "rule_id": "dji.neo2.aircraft.mapping.v1",
            "cause_issue_ids": [],
        })
    # An intact frame without a supported field decoder is not a parse error.
    status = {"ok": "mapped", "partial": "partial",
              "not_applicable": "upstream_error" if snapshot.parse_status == "error"
              else "unmapped"}.get(mapped.mapping_status, "error")
    return {
        "schema_version": SCHEMA_VERSION, "run_id": run_id,
        "record_seq": record_seq, "manufacturer": parsed.manufacturer,
        "model": parsed.model, "platform": parsed.platform,
        "profile_id": parsed.profile_id,
        "profile_revision": parsed.profile_revision,
        "parser_version": parsed.parser_version,
        "mapping_version": MAPPING_VERSION,
        "record_ref": {
            "record_id": ref.record_id, "source_sequence": ref.source_sequence,
            "parent_record_id": ref.parent_record_id,
            "related_record_ids": list(ref.related_record_ids),
            "record_kind": ref.record_kind, "structure": structure,
            "source": source_doc, "decoded": None, "decoder": None,
            "locator_space": "source", "locator": asdict(ref.locator),
            "session_id": ref.session_id, "boot_id": None,
            "schema_hash": ref.schema_hash, "snapshot_id": None, "snapshot": None,
        },
        "parsed_snapshot": {
            "fields": [field_document(f) for f in snapshot.fields + snapshot.context_inputs],
            "captures": [field_document(f) for f in snapshot.captures],
            "auxiliary": [field_document(f) for f in auxiliary],
            "context_inputs": [], "parse_status": snapshot.parse_status,
            "errors": [_issue(issue) for issue in snapshot.errors],
        },
        "observations": observations, "analysis_observations": [],
        "mapping_status": status, "issues": issues,
        "normalization": None,
    }


def _field(data: dict) -> Neo2ParsedField:
    semantics = data.get("source_semantics") or {}
    value = data.get("value")
    if isinstance(value, list) and data["value_type"] == "array":
        value = tuple(value)
    return Neo2ParsedField(
        field_path=data["field_path"], value_type=data["value_type"], value=value,
        locator=Neo2Locator(**data["locator"]),
        field_status=data["field_status"], presence=data["presence"],
        value_encoding=data.get("value_encoding", "native"),
        source_unit=semantics.get("unit"), unit_basis=semantics.get("unit_basis"),
        parent_path=data.get("parent_ref"), array_index=data.get("array_index"),
        error_refs=tuple(data.get("error_refs", ())),
    )


def mapped_from_document(data: dict) -> Neo2MappedRecord:
    if data.get("schema_version") != SCHEMA_VERSION or data.get("normalization") is not None:
        raise ValueError("expected unnormalized cerberus.mapped.v4 record")
    ref = data["record_ref"]
    source = ref["source"]
    source_ref = Neo2SourceRef(
        evidence_id=data["run_id"], source_file_id=source["source_file"],
        source_file=source["source_file"], source_sha256=source["source_sha256"],
        member_path=source["member_path"] or source["source_file"],
        member_sha256=source["member_sha256"] or source["source_sha256"],
        container_path=source["container_path"],
        container_sha256=source["container_sha256"],
    )
    auxiliary = [_field(item) for item in data["parsed_snapshot"]["auxiliary"]]
    ticket = next((item.value for item in auxiliary
                   if item.field_path == "record_ref.ticket"), None)
    raw_header = next((item.value for item in auxiliary
                       if item.field_path == "record_ref.raw_header"), None)
    structure = ref["structure"]
    record_ref = Neo2RecordRef(
        record_id=ref["record_id"], record_kind=ref["record_kind"],
        source=source_ref, session_id=ref["session_id"],
        source_sequence=ref["source_sequence"],
        locator=Neo2Locator(**ref["locator"]),
        parent_record_id=ref["parent_record_id"],
        record_type=structure.get("record_type"),
        raw_header=raw_header, ticket=ticket,
        schema_hash=ref.get("schema_hash"),
        related_record_ids=tuple(ref.get("related_record_ids", ())),
    )
    all_fields = [_field(item) for item in data["parsed_snapshot"]["fields"]]
    fields = tuple(item for item in all_fields
                   if item.field_path not in _GNSS_CONTEXT_FIELDS)
    context = tuple(item for item in all_fields
                    if item.field_path in _GNSS_CONTEXT_FIELDS)
    errors = tuple(Neo2ParseIssue(
        issue_id=item["issue_id"], stage=item["stage"], code=item["code"],
        severity=item["severity"], message=item["message"],
        record_id=item["record_id"], locator=Neo2Locator(**item["locator"]),
        field_path=item.get("field_path"), rule_id=item["rule_id"],
        cause_issue_ids=tuple(item["cause_issue_ids"]))
        for item in data["parsed_snapshot"]["errors"])
    snapshot = Neo2ParsedSnapshot(
        fields, tuple(_field(item) for item in data["parsed_snapshot"]["captures"]),
        tuple(auxiliary), context, data["parsed_snapshot"]["parse_status"], errors)
    parsed = Neo2ParsedRecord(
        parser_version=data["parser_version"], profile_id=data["profile_id"],
        profile_revision=data["profile_revision"],
        manufacturer=data["manufacturer"], model=data["model"],
        platform=data["platform"], record_ref=record_ref,
        parsed_snapshot=snapshot)
    observations = []
    originals = (data["parsed_snapshot"]["fields"] +
                 data["parsed_snapshot"]["captures"] +
                 data["parsed_snapshot"]["auxiliary"])
    for item in data["observations"]:
        if len(item["source_fields"]) != 1 or item["source_fields"][0] not in originals:
            raise ValueError("mapping observation lacks its parsed source field")
        source_field = item["source_fields"][0]
        if item["raw_value"] != source_field.get("value"):
            raise ValueError("mapping raw value differs from source field")
        observations.append(Neo2MappedObservation(
            item["common_field"], _field(source_field), item["mapping_rule_id"],
            item["role"], "preserved"))
    return Neo2MappedRecord(
        parsed, tuple(observations), (), (),
        {"mapped": "ok", "partial": "partial"}.get(data["mapping_status"],
                                                       "not_applicable"))


def normalization_document(data: dict, normalized: Neo2NormalizedRecord,
                           *, input_id: str, file_id: str,
                           normalization_run_id: str, config_hash: str,
                           anchor_refs: Mapping[str, dict] | None = None) -> dict:
    """Freeze final rows before the DB loader sees the record."""

    ref = data["record_ref"]
    fields = {field.field: field for field in normalized.fields}
    observations = data["observations"]
    anchor_refs = anchor_refs or {}

    def source_refs(keys: tuple[str, ...]) -> list[dict]:
        matches = [item for item in observations if item["common_field"] in keys]
        if not matches and ("record_ref.ticket" in keys or "source.raw_time" in keys):
            path = ("parsed_snapshot.auxiliary.record_ref.ticket"
                    if "record_ref.ticket" in keys else
                    "parsed_snapshot.auxiliary.source.raw_time")
            return [{"source_input_ref": input_id, "source_file_ref": file_id,
                     "run_id": data["run_id"], "record_id": ref["record_id"],
                     "profile_id": data["profile_id"],
                     "profile_revision": data["profile_revision"],
                     "snapshot_id": ref["snapshot_id"], "observation_id": None,
                     "path": path}]
        return [{"source_input_ref": input_id, "source_file_ref": file_id,
                 "run_id": data["run_id"], "record_id": ref["record_id"],
                 "profile_id": data["profile_id"],
                 "profile_revision": data["profile_revision"],
                 "snapshot_id": ref["snapshot_id"],
                 "observation_id": item["observation_id"],
                 "path": item["source_fields"][0]["field_path"]}
                for item in matches]

    basis_types = {
        "sample_time_utc_s": ("time", "s", "UTC", None),
        "boot_elapsed_s": ("time", "s", "relative", None),
        "flight_elapsed_s": ("time", "s", "relative", None),
        "source_elapsed_s": ("time", "s", "relative", None),
        "aligned_boot_elapsed_s": ("time", "s", "relative", None),
        "latitude_deg": ("position", "deg", None, "WGS84"),
        "longitude_deg": ("position", "deg", None, "WGS84"),
        "height_m": ("height", "m", None, None),
    }
    bases: dict[str, dict] = {}

    def basis_key(field, kind, time_basis):
        base = f"{field.basis_ref}:{time_basis}" if kind == "time" else field.basis_ref
        if kind == "height" and normalized.height_origin_record_id:
            # One origin per proven takeoff, never one origin per height sample.
            return identity(base, input_id, file_id, ref["session_id"],
                            normalized.height_origin_record_id)
        return f"{base}:{ref['record_id']}"

    for name, (kind, unit, time_basis, frame) in basis_types.items():
        field = fields.get(name)
        if field is None or field.value is None or not field.basis_ref:
            continue
        key = basis_key(field, kind, time_basis)
        basis_ref = identity(normalization_run_id, kind, key)
        # Time basis rows stay record-specific for provenance. Clock identity is a
        # separate, file-scoped statement: DAT segments are not joined merely
        # because their session name or nominal ticket rate agrees. The engine
        # splits decreases of this counter in source order into reset stretches.
        uncertainty = ({"seconds": normalized.clock_uncertainty_s}
                       if kind == "time" and normalized.clock_uncertainty_s is not None
                       else {})
        if name == "sample_time_utc_s" and normalized.clock_segment_record_id:
            segment = anchor_refs.get(normalized.clock_segment_record_id) or {}
            anchor = anchor_refs.get(normalized.clock_anchor_record_id) or {}
            scope_keys = ("source_file_ref", "source_sha256", "session_id")
            same_segment_file = (all(segment.get(k) for k in scope_keys)
                                 and all(segment.get(k) == anchor.get(k) for k in scope_keys))
            own_dat = ("boot_elapsed_s" in fields
                       and segment.get("source_file_ref") == file_id)
            aligned = fields.get("aligned_boot_elapsed_s")
            if same_segment_file and (own_dat or aligned is not None and aligned.value is not None):
                uncertainty.update({
                    "clock": {"id": "dji.neo2.gnss_utc.segment." + identity(
                        input_id, segment["source_file_ref"], segment["session_id"],
                        segment["source_sha256"], normalized.clock_segment_record_id)},
                    "scope": "verified_gnss_segment",
                    "segment_record_id": normalized.clock_segment_record_id,
                    "method": "GNSS-calibrated DAT UTC; companion values require verified alignment",
                })
        elif name == "boot_elapsed_s":
            uncertainty.update({
                "clock": {"id": "dji.neo2.dat.ticket." + identity(
                    input_id, file_id, ref["session_id"],
                    ref["source"]["source_sha256"])},
                "scope": "source_file",
                "reset_policy": "counter_decrease_in_source_order",
                "cross_file_continuity": "unverified",
                "utc_origin": "unverified",
            })
        elif name in {"source_elapsed_s", "flight_elapsed_s"}:
            uncertainty.update({
                "clock": {"id": "dji.neo2.file_elapsed." + identity(
                    input_id, file_id, ref["session_id"],
                    ref["source"]["source_sha256"], name)},
                "scope": "source_file", "cross_file_continuity": "unverified",
                "reset_policy": "counter_decrease_in_source_order",
            })
        elif name == "aligned_boot_elapsed_s":
            anchor = anchor_refs.get(normalized.clock_anchor_record_id) or {}
            if not all(anchor.get(key) for key in ("source_file_ref", "source_sha256", "session_id")):
                continue
            uncertainty.update({
                "clock": {"id": "dji.neo2.dat.ticket." + identity(
                    input_id, anchor["source_file_ref"], anchor["session_id"],
                    anchor["source_sha256"])},
                "scope": "verified_alignment_range",
                "alignment_uncertainty_s": normalized.clock_alignment_uncertainty_s,
                "verified_range_s": normalized.clock_alignment_verified_range_s,
                "method": "source elapsed plus independently verified DAT alignment",
            })
        bases[basis_ref] = {
            "basis_ref": basis_ref, "kind": kind, "key": key,
            "unit": unit, "time_basis": time_basis,
            "coordinate_frame": frame,
            "reference_key": normalized.height_origin_record_id if kind == "height" else None,
            "anchor_record_ref": anchor_refs.get(
                normalized.clock_anchor_record_id if kind == "time"
                else normalized.height_origin_record_id if kind == "height" else ""),
            "definition": {"description": field.method or field.basis_ref,
                           "scope": {"source_file": ref["source"]["source_file"],
                                     "session_id": ref["session_id"]},
                           "evidence_refs": ([anchor_refs[normalized.height_origin_record_id]]
                                             if kind == "height" and normalized.height_origin_record_id in anchor_refs
                                             else [] if kind == "height"
                                             else source_refs(field.source_common_fields)),
                           **({"anchor_record_id": normalized.clock_anchor_record_id,
                               "alignment_offset_s": normalized.clock_alignment_offset_s,
                               "alignment_verified_range_s":
                               normalized.clock_alignment_verified_range_s}
                              if kind == "time" else {}),
                           **({"crs": "EPSG:4326"} if frame == "WGS84" else {}),
                           **({"origin_kind": "takeoff",
                               "origin_record_id": normalized.height_origin_record_id}
                              if kind == "height" else {})},
            "uncertainty": uncertainty,
        }

    def basis_for(field_name: str) -> str | None:
        field = fields.get(field_name)
        if field is None or field.value is None or field_name not in basis_types:
            return None
        kind, _, time_basis, _ = basis_types[field_name]
        key = basis_key(field, kind, time_basis)
        identifier = identity(normalization_run_id, kind, key)
        return identifier if identifier in bases else None

    def value_and_quality(name: str, raw_key: str | None = None,
                          role: str | None = None):
        normalized_name = {
            "log_elapsed_s": "source_elapsed_s",
            "velocity_x_m_s": "speed_x_m_s",
            "velocity_y_m_s": "speed_y_m_s",
            "velocity_z_m_s": "speed_z_m_s",
        }.get(name, name)
        field = fields.get(normalized_name)
        if field is not None:
            status = "valid" if field.value is not None else "unavailable"
            refs = source_refs(field.source_common_fields)
            return field.value, {
                "status": status,
                "unit": {"second": "s", "meter": "m", "degree": "deg",
                         "meter_per_second": "m/s"}.get(field.unit, field.unit),
                "time_basis": field.time_basis,
                "coordinate_frame": field.coordinate_frame,
                "basis_refs": [basis_for(normalized_name)] if basis_for(normalized_name) else [],
                "rule_id": field.basis_ref or NORMALIZATION_VERSION,
                "source_refs": refs,
                "context": {"height_ref": field.height_ref,
                            "clock_uncertainty_s": normalized.clock_uncertainty_s},
                "reason_code": field.reason_code,
            }
        matches = [item for item in observations if item["common_field"] == raw_key
                   and (role is None or item["role"] == role)
                   and item["role"] != "on_ground_flag"] if raw_key else []
        if len(matches) != 1:
            return None, None
        item = matches[0]
        raw_value = item["raw_value"]
        textual_code = name in {"flight_mode", "flight_state", "flight_task",
                                "motor_state", "media_id", "media_type",
                                "request_command"}
        final_value = str(raw_value) if textual_code and raw_value is not None else raw_value
        context = {"raw_code": raw_value} if textual_code else {}
        if name == "flight_mode" and ref["record_kind"] == "dat.osd_general_data":
            decoded = mode_code(raw_value)
            if decoded is not None:
                final_value = str(decoded)
                context = mode_context(raw_value)
        return final_value, {
            "status": "valid" if item["raw_value"] is not None else "source_null",
            "unit": None, "time_basis": None, "coordinate_frame": None,
            "basis_refs": [], "rule_id": NORMALIZATION_VERSION,
            "source_refs": [source for source in source_refs((raw_key,))
                            if source["observation_id"] == item["observation_id"]],
            "context": context,
            "reason_code": None,
        }

    records = []

    def add_record(table: str, specifications: tuple[tuple[str, str | None, str | None], ...],
                   role: str) -> None:
        values = {}
        quality = {}
        for target, raw_key, raw_role in specifications:
            value, meta = value_and_quality(target, raw_key, raw_role)
            if meta is not None:
                values[target] = value
                quality[target] = meta
        if not values:
            return
        if table == "time_position" and values.get("height_m") is not None:
            height = fields["height_m"]
            values["height_ref"] = height.height_ref
            quality["height_ref"] = {**quality["height_m"], "unit": None}
        if table == "behavior" and set(values) == {"sample_time_utc_s"}:
            return
        links = {}
        if table not in {"aircraft", "device"}:
            links["aircraft_result_ref"] = None
            links["device_result_ref"] = None
            links["session_key"] = ref["session_id"]
            links["time_basis_ref"] = (basis_for("sample_time_utc_s") or
                                       basis_for("boot_elapsed_s") or
                                       basis_for("flight_elapsed_s") or
                                       basis_for("source_elapsed_s"))
            if table in {"time_position", "analysis_input"}:
                links["pos_basis_ref"] = basis_for("latitude_deg")
                links["height_basis_ref"] = basis_for("height_m")
        records.append({
            "result_id": identity(normalization_run_id, data["run_id"],
                                  ref["record_id"], table, 0),
            "table": table, "occurrence": 0, "observation_role": role,
            "values": values, "quality": quality, "links": links,
            "source_location": {"record_locator": ref["locator"]},
        })

    add_record("aircraft", (("serial_number", "aircraft_sn", None),
                            ("model", None, None)), "aircraft_identifier")
    add_record("time_position", (
        ("sample_time_utc_s", None, None), ("boot_elapsed_s", None, None),
        ("flight_elapsed_s", None, None), ("log_elapsed_s", None, None),
        ("latitude_deg", None, None), ("longitude_deg", None, None),
        ("height_m", None, None), ("satellite_count", "raw_satellite_count", None),
    ), ("home_point" if ref["record_kind"] == "dat.osd_home_data" else
        "gnss_receiver" if ref["record_kind"] == "dat.gnss_general_data_0" else "telemetry"))
    # A basis describes one clock. Preserve UTC and every relative counter in
    # independent rows, so neither UTC presence nor two elapsed columns hide
    # the supporting relative-clock relation from COMMON readers.
    primary = next((row for row in records if row["table"] == "time_position"), None)
    elapsed = (("boot_elapsed_s", "boot_elapsed_s"),
               ("flight_elapsed_s", "flight_elapsed_s"),
               ("log_elapsed_s", "source_elapsed_s"),
               ("boot_elapsed_s", "aligned_boot_elapsed_s"))
    keep = None
    if primary is not None and primary["values"].get("sample_time_utc_s") is None:
        keep = next((column for column, field in elapsed[:3]
                     if primary["values"].get(column) is not None), None)
    for column, field in elapsed:
        basis = basis_for(field)
        value, quality = value_and_quality(field)
        if field == "source_elapsed_s":
            value, quality = value_and_quality("log_elapsed_s")
        if primary is not None and field != "aligned_boot_elapsed_s":
            if column == keep:
                primary["links"]["time_basis_ref"] = basis
                continue
            primary["values"].pop(column, None)
            primary["quality"].pop(column, None)
        if value is None or quality is None or basis is None:
            continue
        occurrence = sum(row["table"] == "time_position" for row in records)
        records.append({
            "result_id": identity(normalization_run_id, data["run_id"], ref["record_id"],
                                  "time_position", occurrence),
            "table": "time_position", "occurrence": occurrence,
            "observation_role": "aligned_dat_clock" if field == "aligned_boot_elapsed_s" else "relative_clock",
            "values": {column: value}, "quality": {column: quality},
            "links": {"session_key": ref["session_id"], "time_basis_ref": basis,
                      "pos_basis_ref": None, "height_basis_ref": None,
                      "aircraft_result_ref": None, "device_result_ref": None},
            "source_location": {"record_locator": ref["locator"]},
        })
    add_record("behavior", (
        ("sample_time_utc_s", None, None),
        ("flight_mode", "flight_mode", None),
        ("flight_state", "flight_state", None),
        ("on_ground", None, None),
        ("horizontal_speed_m_s", None, None),
        ("flight_task", "flight_task", "mission_type"),
        ("motor_state", "motor_state", None),
        ("roll_deg", None, None), ("pitch_deg", None, None),
        ("yaw_deg", None, None),
        ("velocity_x_m_s", None, None),
        ("velocity_y_m_s", None, None),
        ("velocity_z_m_s", None, None),
        ("tracking_state", "tracking_state", "state"),
    ), ("focus_track_state" if ref["record_kind"] == "focus_track.state" else
        "target_manager_ml" if ref["record_kind"] in {
            "target_manager.ml_transition", "target_manager.ml_status", "target_manager.mot_success"} else
        "target_manager_mission" if ref["record_kind"] == "target_manager.mission_change" else "behavior"))
    add_record("control", (
        ("request_command", "request_command", None),
        ("control_aileron", "control_aileron", None),
        ("control_elevator", "control_elevator", None),
        ("control_throttle", "control_throttle", None),
        ("control_rudder", "control_rudder", None),
    ), _sot_event_role(data) if ref["record_kind"] == "target_manager.sot_index"
       else "control_input")
    add_record("media", (("media_id", "media_id", "gis_id"),
                         ("file_name", "file_name", None),
                         ("file_path", "file_path", None),
                         ("media_type", "media_type", "file_type_code")), "media")
    def attach(table: str, column: str, value: object,
               source_key: str, role: str) -> None:
        row = next((item for item in records if item["table"] == table), None)
        if row is None:
            links = {"aircraft_result_ref": None, "device_result_ref": None,
                     "session_key": ref["session_id"],
                     "time_basis_ref": (basis_for("sample_time_utc_s") or
                                        basis_for("boot_elapsed_s") or
                                        basis_for("flight_elapsed_s") or
                                        basis_for("source_elapsed_s"))}
            row = {"result_id": identity(normalization_run_id, data["run_id"],
                                         ref["record_id"], table, 0),
                   "table": table, "occurrence": 0,
                   "observation_role": role, "values": {}, "quality": {},
                   "links": links,
                   "source_location": {"record_locator": ref["locator"]}}
            records.append(row)
        row["values"][column] = value
        row["quality"][column] = {
            "status": "valid", "unit": None, "time_basis": None,
            "coordinate_frame": None, "basis_refs": [],
            "rule_id": NORMALIZATION_VERSION,
            "source_refs": source_refs((source_key,)), "context": {},
            "reason_code": None,
        }

    parameters = {item["role"]: item["raw_value"] for item in observations
                  if item["common_field"] == "request_parameters"
                  and item["role"] and item["presence"] == "present"}
    if parameters:
        attach("control", "request_parameters_json", parameters,
               "request_parameters", "request")
    for common, column, preferred in (
        ("command_state", "command_state", ("stage_text", "mark")),
        ("request_result", "request_result", ("result_text", "mark")),
    ):
        matches = [item for role in preferred for item in observations
                   if item["common_field"] == common and item["role"] == role]
        if matches:
            attach("control", column, str(matches[0]["raw_value"]), common,
                   "request" if ref["record_kind"] == "target_manager.sot_index" else "command_state")
    # Keep each component's state stream distinct, even when its UTC comes
    # from the same verified DAT clock. None of these stages is a user request.
    if ref["record_kind"] in {"focus_track.state", "target_manager.mission_change",
                              "target_manager.ml_transition", "target_manager.ml_status",
                              "target_manager.mot_success", "fl_motion.control_mode"}:
        component = ref["record_kind"].split(".", 1)[0]
        for row in records:
            if row["table"] != "control":
                continue
            row["values"]["event_role"] = "command_state"
            row["quality"]["event_role"] = {
                **row["quality"]["command_state"],
                "context": {"component": component, "reported_stage_only": True}}
            row["observation_role"] = ref["record_kind"].replace(".", "_")
            detail = {item["role"]: item["raw_value"] for item in observations
                      if item["role"] and item["role"] != "stage_text"}
            row["quality"]["command_state"]["context"].update(
                component=component, code_namespace=ref["record_kind"],
                reported_transition=detail, reported_stage_only=True)
    warnings = [{"role": item["role"], "value": item["raw_value"]}
                for item in observations if item["common_field"] == "warning_event"
                and item["presence"] == "present"]
    if warnings:
        attach("behavior", "warning_events_json", warnings,
               "warning_event", "warning")
    boxes: dict[str, dict[str, object]] = {}
    for item in observations:
        if item["common_field"] != "target_bbox" or not item["role"]:
            continue
        if item["role"].startswith("item[") and "]." in item["role"]:
            parent, component = item["role"].split("].", 1)
            boxes.setdefault(parent + "]", {})[component] = item["raw_value"]
    required = {"id", "center.x", "center.y", "size.w", "size.h"}
    explicit_empty = any(item["common_field"] == "target_bbox"
                         and item["role"] == "empty_array"
                         and item["presence"] == "present"
                         and item["raw_value"] == [] for item in observations)
    if (boxes and all(required <= set(box) for box in boxes.values())) or (not boxes and explicit_empty):
        attach("behavior", "target_bbox_json", {"items": boxes},
               "target_bbox", "detection")
    locator_by_observation = {
        item["observation_id"]: item["source_fields"][0]["locator"]
        for item in observations
    }
    for row in records:
        used_ids = {source["observation_id"]
                    for meta in row["quality"].values()
                    for source in meta["source_refs"]
                    if source["observation_id"] is not None}
        row["source_location"] = {
            "record_locator": ref["locator"],
            "field_locators": [
                {"observation_id": observation_id,
                 "locator": locator_by_observation[observation_id]}
                for observation_id in sorted(used_ids)
                if observation_id in locator_by_observation],
        }
    issues = []
    for field in normalized.fields:
        if field.value is None and field.reason_code:
            issues.append({
                "issue_id": identity(normalization_run_id, ref["record_id"],
                                     field.field, field.reason_code),
                "stage": "normalization", "code": field.reason_code,
                "severity": "warning", "message": field.reason_code,
                "record_id": ref["record_id"], "field_path": field.field,
                "locator": ref["locator"], "parent_ref": None,
                "array_index": None, "observation_id": None,
                "rule_id": field.basis_ref or NORMALIZATION_VERSION,
                "cause_issue_ids": [], "result_id": None,
            })
    used = {source["observation_id"]
            for row in records for meta in row["quality"].values()
            for source in meta["source_refs"] if source["observation_id"] is not None}
    for item in observations:
        if item["observation_id"] in used:
            continue
        reason = ("DIAGNOSTIC_STATE_ONLY"
                  if ref["record_kind"] == "dat.tz_dronectrl_info_record_data"
                  and item["role"] == "on_ground_flag"
                  else "HEIGHT_DATUM_UNVERIFIED" if item["role"] == "gnss_height"
                  else "NO_FINAL_RULE")
        issues.append({
            "issue_id": identity(normalization_run_id, item["observation_id"], reason),
            "stage": "normalization", "code": reason,
            "severity": "info", "message": reason,
            "record_id": ref["record_id"],
            "field_path": item["source_fields"][0]["field_path"],
            "locator": item["source_fields"][0]["locator"],
            "parent_ref": item["source_fields"][0].get("parent_ref"),
            "array_index": item["source_fields"][0].get("array_index"),
            "observation_id": item["observation_id"],
            "rule_id": NORMALIZATION_VERSION,
            "cause_issue_ids": [], "result_id": None,
        })
    if data["mapping_status"] in {"upstream_error", "error"}:
        status = "failed"
    elif (data["parsed_snapshot"]["parse_status"] == "unsupported"
          and data["mapping_status"] == "unmapped"):
        # A missing decoder is neutral; a schema mismatch remains a warning.
        status = "partial" if data["parsed_snapshot"]["errors"] else "completed"
    elif normalized.normalization_status == "partial" or issues:
        status = "partial" if records else "failed"
    else:
        status = "completed"
    return {
        "run_id": normalization_run_id, "version": NORMALIZATION_VERSION,
        "config_hash": config_hash, "status": status,
        "bases": list(bases.values()), "records": records,
        "analysis_results": [], "issues": issues,
    }
