"""Snapshot raw records before applying pure vendor mapping rules."""

import base64
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import asdict, replace
import hashlib
import json
import math
import re
from uuid import UUID, NAMESPACE_URL, uuid5

from .models import MappingIssue, MappingResult, MappingSource
from .value_codec import encode, codec_limits as _codec_limits


SCHEMA_VERSION = "cerberus.mapped.v4"
COMMON_FIELDS = frozenset((
    "aircraft_sn", "device_model", "app_id", "app_version", "account_email",
    "raw_sample_time", "raw_boot_elapsed", "raw_flight_elapsed", "raw_log_elapsed",
    "raw_latitude", "raw_longitude", "raw_altitude", "raw_position_x", "raw_position_y",
    "raw_position_z", "raw_position_status", "raw_satellite_count", "flight_mode",
    "flight_state", "flight_substate", "flight_task", "motor_state", "on_ground", "roll", "pitch", "yaw",
    "heading", "horizontal_speed", "vertical_speed", "velocity_x", "velocity_y", "velocity_z",
    "motor_rpm", "tracking_state", "target_detection_state", "target_bbox", "warning_event",
    "request_command", "request_parameters", "request_result", "command_state", "flight_action",
    "control_source", "control_aileron", "control_elevator", "control_throttle", "control_rudder",
    "manual_control_enabled", "gesture_control_available", "media_id", "file_name", "file_path",
    "media_type", "media_starttime", "media_endtime"))


def plain(value):
    """Copy JSON-native metadata without changing floating point values."""
    if value is None or isinstance(value, (str, bool)):
        return value
    if type(value) is int:
        if abs(value) > 2**53 - 1:
            raise ValueError("Nested integer needs an approved component encoding")
        return value
    if type(value) is float and math.isfinite(value):
        return value
    if isinstance(value, Mapping):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    raise ValueError("Value needs an approved non-native encoding")


def encoded(value, **options):
    return encode(value, **options)


def canonical(value):
    return json.dumps(value, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":"))


def stable_id(*values):
    return str(uuid5(NAMESPACE_URL, "cerberus.mapped.v4:" + canonical(values)))


def resolve_platform(record):
    if record.execution is None:
        raise ValueError("Verified parser execution metadata is required")
    parts = record.execution.profile_id.split(".")
    profile_platform = parts[2] if len(parts) >= 4 else None
    if profile_platform not in {"aircraft", "android", "ios"}:
        raise ValueError("The verified profile does not identify a source platform")
    if record.platform is not None and record.platform != profile_platform:
        raise ValueError("Registered source platform and verified profile disagree")
    return profile_platform


def _context_entries(anchor, value, path=()):
    try:
        encoding, result = encoded(value)
        return [{**anchor, "component_path": list(path), "value_encoding": encoding, "value": result}]
    except ValueError:
        if isinstance(value, Mapping):
            entries = [{**anchor, "component_path": list(path), "container_kind": "object", "keys": list(value)}]
            for key, item in value.items():
                entries.extend(_context_entries(anchor, item, (*path, key)))
            return entries
        if isinstance(value, (tuple, list)):
            entries = [{**anchor, "component_path": list(path), "container_kind": "array", "length": len(value)}]
            for index, item in enumerate(value):
                entries.extend(_context_entries(anchor, item, (*path, index)))
            return entries
        raise ValueError("Actual parser context contains an unrepresentable scalar") from None


def rule_ids(record, common_field=None, suffix=None):
    parts = record.execution.profile_id.split(".", 2)
    if len(parts) != 3:
        raise ValueError("A canonical manufacturer.model.profile identity is required")
    kind = record.context.get("structure", {}).get("message_kind") or record.record_kind
    condition = f"{parts[1]}.{parts[2]}.{kind}"
    rule = f"{condition}.{common_field}" if common_field else None
    if rule and suffix:
        rule += "." + suffix
    return condition, rule, kind


def _issue(record_id, code, message, *, stage="mapping", severity="info", field=None,
           rule_id=None, causes=(), serial=0):
    locator = plain(field.locator) if field else {}
    path = field.field_path if field else None
    return {"issue_id": stable_id(record_id, stage, code, path, locator, rule_id, serial),
            "stage": stage, "code": code, "severity": severity, "message": message,
            "record_id": record_id, "field_path": path, "locator": locator,
            "rule_id": rule_id, "cause_issue_ids": list(causes)}


class RecordMapper:
    """Map one input stream; retain only identity and parent indexes."""

    def __init__(self, mapper, *, run_id: UUID, mapping_version: str, parser_version: str, codec_limits=None):
        if not callable(mapper) or not mapping_version or not parser_version:
            raise ValueError("A mapper and explicit parser/mapping versions are required")
        self.mapper = mapper
        self.run_id = str(UUID(str(run_id)))
        self.mapping_version = mapping_version
        self.parser_version = parser_version
        self.codec_limits = _codec_limits(codec_limits)
        self._parents = {}
        self._seen = set()
        self._input = None
        self._sequence = 0

    def map(self, record, source: MappingSource):
        if record.execution is None:
            raise ValueError("Verified parser execution metadata is required")
        if self._input not in (None, record.input_source_id):
            raise ValueError("One mapper cannot combine different evidence inputs")
        execution = record.execution
        platform = resolve_platform(record)
        if not execution.manufacturer or re.fullmatch(r"[1-9][0-9]*", execution.profile_revision) is None:
            raise ValueError("Manufacturer and numeric profile revision are required")
        if int(execution.profile_revision) < 1:
            raise ValueError("Profile revision must be positive")
        scope = (str(record.input_source_id), str(record.file_ref), str(record.parse_run_id))
        parent = None
        if record.parent_record_id:
            previous = self._parents.get(record.parent_record_id)
            if previous is None or previous[1] != scope:
                raise ValueError("The actual parent must precede its child in the same source attempt")
            parent = previous[0]
        snapshot = {"fields": [], "captures": [], "auxiliary": [], "context_inputs": [],
                    "parse_status": "ok", "errors": []}
        native_errors = {str(item.diagnostic.error_id) for item in record.fields if item.diagnostic is not None}
        fields_by_id, field_errors, native_fields = {}, {}, {}
        codec_used = False
        for item in record.fields:
            if item.field_id in fields_by_id:
                raise ValueError("Duplicate raw field identity")
            native_fields[item.field_id] = item
            result = {"field_path": item.field_path, "value_type": item.data_type,
                      "field_status": "ok", "locator": plain(item.locator),
                      "source_semantics": plain(item.context.get("source_semantics", {}))}
            section = item.context.get("section", item.context.get("field_group"))
            if section not in {"fields", "captures", "auxiliary"}:
                section = "auxiliary" if item.field_path.startswith("__parsed.") else "fields"
            field_ref = f"/parsed_snapshot/{section}/{len(snapshot[section])}"
            if item.occurrence:
                result["occurrence"] = item.occurrence
            for name in ("parent_ref", "array_index"):
                if name in item.context:
                    result[name] = plain(item.context[name])
            error = None
            if item.value_state == "unreadable":
                error = (item.diagnostic.code, item.diagnostic.message, str(item.diagnostic.error_id))
            elif item.value_state == "absent":
                result["presence"] = "missing"
            else:
                result["presence"] = "explicit_null" if item.value_state == "null" else "present"
                try:
                    codec_used |= item.context.get("component") is not None
                    result["value_encoding"], result["value"] = encoded(item.value,
                        value_type=item.data_type, source_field_ref=field_ref, locator=result["locator"],
                        component=item.context.get("component"), limits=self.codec_limits, errors=native_errors)
                    codec_used |= result["value_encoding"] == "component_object"
                except ValueError:
                    codec_used |= isinstance(item.value, (Mapping, list, tuple))
                    error = ("RAW_VALUE_ENCODING_UNSUPPORTED",
                             "The raw value requires an unspecified component or bit encoding; original source retained.", None)
            if error:
                result.pop("presence", None)
                result["field_status"] = "error"
                result.pop("value_encoding", None)
                result.pop("value", None)
                result["error_refs"] = []
                field_errors[item.field_id] = error
            snapshot[section].append(result)
            fields_by_id[item.field_id] = result
            metadata = {key: value for key, value in item.context.items() if key != "source_semantics"}
            if metadata:
                snapshot["context_inputs"].extend(_context_entries(
                    {"field_path": item.field_path, "locator": result["locator"], "occurrence": item.occurrence}, metadata))
        for name, value in (("parser_context", record.context), ("source_provenance", record.provenance)):
            if value:
                snapshot["context_inputs"].extend(_context_entries({"name": name}, value))
        if codec_used:
            snapshot["context_inputs"].append({"name": "value_codec_limits", "value_encoding": "native",
                                               "value": dict(self.codec_limits)})
        if record.platform is None:
            snapshot["context_inputs"].append({"name": "platform_resolution", "value_encoding": "native",
                "value": {"registered_source_platform": None, "platform": platform,
                          "basis": "verified_profile_id", "profile_id": execution.profile_id}})
        structure = plain(record.context.get("structure", {}))
        # Field content distinguishes SQLite snapshots even when a row locator repeats.
        source_is_native = type(source) is MappingSource and all(
            value is None or type(value) is str for value in (
                source.source_file, source.source_sha256, source.container_path,
                source.container_sha256, source.member_path, source.member_sha256))
        source_snapshot = asdict(source)
        locator_snapshot = plain(record.locator)
        identity = {"source": source_snapshot, "file": str(record.file_ref),
                    "profile": execution.profile_id, "profile_revision": execution.profile_revision,
                    "kind": record.record_kind, "locator": locator_snapshot,
                    "snapshot": {key: snapshot[key] for key in ("fields", "captures", "auxiliary")}}
        record_id = stable_id(hashlib.sha256(canonical(identity).encode("utf-8")).hexdigest())
        if record_id in self._seen:
            raise ValueError("Duplicate content/location record identity in this mapped run")
        diagnostic_refs = {}
        for item in record.fields:
            errors = [field_errors[item.field_id]] if item.field_id in field_errors else []
            if item.diagnostic:
                actual = (item.diagnostic.code, item.diagnostic.message, str(item.diagnostic.error_id))
                if actual not in errors:
                    errors.append(actual)
            for code, message, diagnostic_id in errors:
                issue = _issue(record_id, code, message, stage="parsing" if diagnostic_id else "mapping_input",
                               severity=item.diagnostic.severity if diagnostic_id else "error", field=item,
                               serial=len(snapshot["errors"]))
                if diagnostic_id:
                    issue["issue_id"] = diagnostic_id
                existing = next((item for item in snapshot["errors"] if item["issue_id"] == issue["issue_id"]), None)
                if existing is None:
                    snapshot["errors"].append(issue)
                elif existing["code"] != issue["code"] or existing["message"] != issue["message"]:
                    raise ValueError("One diagnostic ID cannot describe different raw errors")
                diagnostic_refs.setdefault(item.field_id, []).append(issue["issue_id"])
                if item.field_id in field_errors:
                    fields_by_id[item.field_id].setdefault("error_refs", []).append(issue["issue_id"])
                else:
                    snapshot["context_inputs"].append({"name": "field_diagnostic", "field_path": item.field_path,
                        "locator": plain(item.locator), "value_encoding": "native", "value": {"issue_id": issue["issue_id"]}})
        if snapshot["errors"]:
            snapshot["parse_status"] = "partial" if any(
                item["field_status"] == "ok" and item.get("presence") != "missing"
                for section in ("fields", "captures", "auxiliary") for item in snapshot[section]) else "error"
        # The snapshot exists before a vendor callback sees this read-only record.
        try:
            drafts = self.mapper(record if record.platform is not None else replace(record, platform=platform))
            if not isinstance(drafts, MappingResult):
                raise TypeError("Vendor mapper must return MappingResult")
        except Exception:
            drafts = MappingResult(issues=(MappingIssue("INTERNAL_UNEXPECTED", "The vendor mapping callback failed.", severity="error"),))
        observations, issues = [], []
        incomplete_group = False
        source_rows = defaultdict(set)
        for draft in drafts.observations:
            source_rows[draft.common_field].add(re.sub(r"\[[0-9]+\]", "", draft.source.field_path))
        for draft in drafts.observations:
            if draft.common_field not in COMMON_FIELDS:
                raise ValueError("An observation uses an unregistered common field")
            sources = (draft.source, *draft.context_fields)
            if any(native_fields.get(item.field_id) is not item for item in sources):
                raise ValueError("Observation sources must be the actual snapshot fields")
            source_path = re.sub(r"\[[0-9]+\]", "", draft.source.field_path)
            suffix = draft.rule_suffix or (source_path if len(source_rows[draft.common_field]) > 1 else None)
            condition, rule, kind = rule_ids(record, draft.common_field, suffix)
            field = fields_by_id[draft.source.field_id]
            bad = [item for item in sources if fields_by_id[item.field_id]["field_status"] == "error"
                   or item.diagnostic is not None and item.diagnostic.severity == "error"]
            missing = [item for item in sources if fields_by_id[item.field_id].get("presence") == "missing"]
            if bad or missing:
                incomplete_group |= bool(missing and draft.source not in missing)
                failed = (bad or missing)[0]
                causes = list(dict.fromkeys(ref for item in bad for ref in diagnostic_refs[item.field_id]))
                issues.append(_issue(record_id, "MAPPING_UPSTREAM_ERROR" if bad else "MAPPING_SOURCE_MISSING",
                                     "An applicable mapping source could not be read." if bad else "An applicable source field is absent.",
                                     severity="warning" if bad else "info", field=failed, rule_id=rule,
                                     causes=causes, serial=len(issues)))
                continue
            observation = {"observation_id": stable_id(record_id, rule, field, len(observations)),
                "common_field": draft.common_field, "role": draft.role or f"{kind}.{draft.common_field}",
                "mapping_condition_id": condition, "mapping_rule_id": rule,
                "mapping_status": draft.mapping_status, "presence": field["presence"],
                "raw_type": field["value_type"], "raw_value_encoding": field["value_encoding"],
                "raw_value": field["value"], "source_fields": [field],
                "source_semantics": plain(draft.source_semantics),
                "context_refs": [fields_by_id[item.field_id] for item in draft.context_fields]}
            observations.append(observation)
        for draft in drafts.issues:
            if any(native_fields.get(item.field_id) is not item for item in draft.sources):
                raise ValueError("Mapping issues must reference actual raw fields")
            _, rule, _ = rule_ids(record, draft.common_field, draft.rule_suffix)
            causes = list(dict.fromkeys(ref for item in draft.sources for ref in diagnostic_refs.get(item.field_id, ())))
            issues.append(_issue(record_id, draft.code, draft.message, severity=draft.severity,
                                 field=draft.sources[0] if draft.sources else None, rule_id=rule,
                                 causes=causes, serial=len(issues)))
            incomplete_group |= draft.code == "MAPPING_CONDITION_NOT_MET" and draft.severity == "warning"
        if not observations and not issues:
            issues.append(_issue(record_id, "MAPPING_NO_RULE", "No common-item mapping rule applies to this record."))
        upstream = any(item["severity"] == "error" for item in snapshot["errors"]) or any(
            item["code"] == "MAPPING_UPSTREAM_ERROR" for item in issues)
        unexpected = any(item["code"] == "INTERNAL_UNEXPECTED" for item in issues)
        status = ("error" if unexpected else "partial" if observations and (upstream or snapshot["errors"] or incomplete_group or any(
            item["mapping_status"] == "partial" for item in observations)) else "mapped" if observations else
            "upstream_error" if upstream else "unmapped")
        row = {"schema_version": SCHEMA_VERSION, "run_id": self.run_id, "record_seq": self._sequence,
               "manufacturer": execution.manufacturer, "model": execution.model, "platform": platform,
               "profile_id": execution.profile_id, "profile_revision": execution.profile_revision,
               "parser_version": self.parser_version, "mapping_version": self.mapping_version,
               "record_ref": {"record_id": record_id, "source_sequence": record.source_sequence,
                   "parent_record_id": parent, "record_kind": record.record_kind, "structure": structure,
                   "source": source_snapshot if source_is_native else asdict(source),
                   "decoded": None, "decoder": None,
                   "locator_space": "source" if record.locator_space in {"source_file", "source"} else "decoded",
                   "locator": locator_snapshot, "session_id": None, "boot_id": None,
                   "schema_hash": None, "snapshot_id": None, "snapshot": None},
               "parsed_snapshot": snapshot, "observations": observations, "analysis_observations": [],
               "mapping_status": status, "issues": issues, "normalization": None}
        if row["record_ref"]["locator_space"] == "decoded":
            raise ValueError("Decoded-space records require a verified external decoder contract")
        self._parents[record.parsed_record_id] = (record_id, scope)
        self._seen.add(record_id)
        self._input = record.input_source_id
        self._sequence += 1
        return row
