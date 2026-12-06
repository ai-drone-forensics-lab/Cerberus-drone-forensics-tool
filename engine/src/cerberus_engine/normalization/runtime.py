"""Apply verified rules and assemble final rows without changing mapped values."""

import base64
from collections import Counter, defaultdict
from copy import deepcopy
import json
import hashlib
import math
from uuid import UUID

from cerberus_engine.mapping.records import canonical, stable_id
from cerberus_engine.parsing.errors import freeze

from .columns import COMMON_COLUMNS, LINK_KEYS, NATIVE_CONTROL_COLUMNS, REASON_CODES, SOURCE_REF_KEYS, common_height_ref
from .context import NormalizationContext, _owned_native_copy, native
from .conversions import (ConversionError, angle_degrees, anchored_seconds, calendar_utc_seconds,
    elapsed_seconds, epoch_seconds, height_relative, local_neu, numeric, speed_m_s, wgs84_pair)
from .models import NormalizationRule
from .validation import (_observation_validator, validate_mapped_input_record,
                         validate_normalized_record, validate_observation)


def _problem(code, message):
    return ConversionError(code, message)


def _raw(observation, *, limits=None):
    encoding, value = observation["raw_value_encoding"], observation["raw_value"]
    if encoding == "native":
        return native(value)
    if encoding == "int_decimal":
        return int(value)
    if encoding == "binary_base64":
        return base64.b64decode(value, validate=True)
    if encoding in {"component_object", "ieee754_bits"}:
        from cerberus_engine.mapping.value_codec import decode
        try:
            if encoding == "component_object":
                from cerberus_engine.mapping.contracts import component_envelope, decode_group
                if not component_envelope(value):
                    return decode_group(observation, limits=limits)
            return decode(encoding, value, value_type=observation["raw_type"], limits=limits)
        except (ValueError, TypeError):
            raise _problem("NORMALIZATION_VALUE_INVALID", "The typed original value is invalid or unreadable.") from None
    raise _problem("NORMALIZATION_VALUE_INVALID", "The raw encoding is not available to this rule.")


def _group(kind, rule):
    return (rule.table, rule.group)


def _source(source, row, observation):
    return {"source_input_ref": source["source_input_ref"], "source_file_ref": source["source_file_ref"],
        "run_id": row["run_id"], "record_id": row["record_ref"]["record_id"],
        "profile_id": row["profile_id"], "profile_revision": row["profile_revision"],
        "snapshot_id": row["record_ref"]["snapshot_id"], "observation_id": observation["observation_id"], "path": None}


def observation_counts(row):
    handling = {}
    for result in row["normalization"]["records"]:
        for quality in result["quality"].values():
            for ref in quality["source_refs"]:
                if ref["observation_id"]:
                    mode = quality["context"].get("handling", "normalized")
                    old = handling.get(ref["observation_id"])
                    handling[ref["observation_id"]] = "normalized" if "normalized" in (mode, old) else "direct"
    for issue in row["normalization"]["issues"]:
        if issue["stage"] == "normalization" and issue.get("observation_id") not in handling and issue.get("observation_id"):
            handling[issue["observation_id"]] = "normalized"
    total = Counter(handling.values())
    total["excluded"] = len(row["observations"]) + len(row["analysis_observations"]) - len(handling)
    return {key: total[key] for key in ("direct", "normalized", "excluded")}


class Normalizer:
    """Normalize one verified mapped execution with explicitly scoped settings."""

    def __init__(self, rule_provider, *, run_id, version, config=None):
        if not callable(rule_provider) or not isinstance(version, str) or not version:
            raise ValueError("A normalization rule provider and version are required")
        self.rule_provider = rule_provider
        self.run_id, self.version = str(UUID(str(run_id))), version
        self.context = NormalizationContext(config)
        self.config, self.config_hash = self.context.config, self.context.config_hash
        session_factory = getattr(rule_provider, "session_resolver", None)
        self._sessions = session_factory() if callable(session_factory) else None

    def register_evidence(self, row, source_ref, *, target_status="parsed"):
        self.context.register_evidence(row, source_ref, target_status=target_status)
        if self._sessions is not None:
            self._sessions.register_evidence(row, source_ref, target_status=target_status)

    def seal_evidence(self):
        self.context.seal_evidence()
        if self._sessions is not None:
            self._sessions.seal_evidence()

    def attach_session(self, row, results):
        """Carry a source-verified session through direct and normalized results."""
        self.attach_aircraft_identity(row, results)
        assignment = self._sessions.resolve(row) if self._sessions is not None else None
        if assignment is None:
            return
        if (not isinstance(assignment, dict) or not isinstance(assignment.get("session_key"), str)
                or not assignment["session_key"]):
            raise ValueError("A resolved session requires a nonempty key and its evidence")
        for result in results:
            if "session_key" not in result["links"]:
                continue
            result["links"]["session_key"] = assignment["session_key"]
            for quality in result["quality"].values():
                quality["context"]["session"] = deepcopy(assignment)

    @staticmethod
    def attach_aircraft_identity(row, results):
        """Retain verified execution identity when the plugin requests projection."""
        for result in results:
            if result["table"] != "aircraft":
                continue
            original = result["quality"].get("serial_number")
            if not original or not original["context"].get("execution_aircraft_identity"):
                continue
            for column in ("manufacturer", "model"):
                value = row.get(column)
                if not isinstance(value, str) or not value.strip():
                    continue
                quality = deepcopy(original)
                quality.update(status="preserved", unit=None, time_basis=None,
                    coordinate_frame=None, basis_refs=[], reason_code=None,
                    rule_id=original["rule_id"].rsplit(".", 1)[0] + "." + column)
                quality["context"].update(identity_source="verified_parser_execution",
                    execution_identity_column=column, source_path="/" + column)
                result["values"][column] = value
                result["quality"][column] = quality

    def _issue(self, row, code, message, *, observation=None, rule=None, result_id=None, causes=(), serial=0):
        field = observation["source_fields"][0] if observation and observation.get("source_fields") else None
        if not isinstance(field, dict) or not isinstance(field.get("field_path"), str) or not isinstance(field.get("locator"), dict):
            field = None
        return {"issue_id": stable_id(self.run_id, row["record_ref"]["record_id"], code,
                    observation.get("observation_id") if observation else None, rule, serial),
            "stage": "normalization_input" if code in {"NORMALIZATION_INPUT_MISMATCH", "NORMALIZATION_INPUT_INVALID", "NORMALIZATION_INPUT_INCOMPLETE"} else "normalization",
            "code": code, "severity": REASON_CODES[code], "message": message,
            "record_id": row["record_ref"]["record_id"], "field_path": field["field_path"] if field else None,
            "locator": native(field["locator"]) if field else deepcopy(row["record_ref"]["locator"]),
            "rule_id": rule, "cause_issue_ids": list(causes), "result_id": result_id,
            "observation_id": observation.get("observation_id") if observation else None}

    def _basis(self, row, source, rule, params, override, *, kind, unit, time_basis=None, frame=None):
        file_id = UUID(source["source_file_ref"]).hex
        profile = row["profile_id"]
        scope = {"source_input_ref": source["source_input_ref"], "source_file_ref": source["source_file_ref"],
                 "profile_id": profile, "profile_revision": row["profile_revision"],
                 "session_id": row["record_ref"]["session_id"], "boot_id": row["record_ref"]["boot_id"]}
        if override:
            scope.update(override.get("scope", {}))
            if override.get("source_sha256"):
                scope["source_sha256"] = override["source_sha256"].lower()
        segment = scope.get("segment_key")
        suffix = "." + segment if segment else ""
        if rule.operation == "source_local" and params.get("source_origin"):
            suffix += "." + params["source_origin"]
        if kind == "position" and frame in {"WGS84", "GNSS_NATIVE"}:
            key, reference = frame.lower() + "." + profile, None
        elif kind in {"position", "height"}:
            origin_kind = "source_reference" if rule.operation == "source_local" else params.get("reference_kind", "takeoff")
            key, reference = f"{origin_kind}.{profile}.{file_id}{suffix}", f"{origin_kind}.{file_id}{suffix}"
        elif time_basis == "relative":
            clock_origin = params.get("origin", "media")
            key, reference = f"{clock_origin}_elapsed.{profile}.{file_id}{suffix}", None
        else:
            key, reference = f"utc.{profile}.{file_id}{suffix}", None
        # WGS84 is profile-defined; file-specific confirmation gets a scoped key.
        if kind == "position" and frame in {"WGS84", "GNSS_NATIVE"} and override:
            key += "." + file_id + suffix
        if kind == "position" and frame == "GNSS_NATIVE" and not override:
            # Native datum definitions retain their actual file and session scope.
            key += "." + hashlib.sha256(canonical(scope).encode("ascii")).hexdigest()
        if override:
            related = [item for item in self.context.overrides if item["profile_id"] == profile
                and item["profile_revision"] == row["profile_revision"]
                and item["source_input_ref"] == override["source_input_ref"]
                and item["source_file_ref"] == override["source_file_ref"]
                and item.get("scope", {}) == override.get("scope", {})
                and (item["common_field"] in {"raw_latitude", "raw_longitude"} if kind == "position" and frame in {"WGS84", "GNSS_NATIVE"} else
                     item["common_field"] in {"raw_position_x", "raw_position_y", "raw_position_z"} if kind == "position" else
                     item["common_field"] == override["common_field"])]
            evidence = sorted({canonical(ref): deepcopy(ref) for item in related for ref in item["evidence_refs"]}.values(), key=canonical)
        else:
            evidence = [{"kind": "profile_rule", "profile_id": profile,
                "profile_revision": row["profile_revision"], "normalization_version": self.version,
                "source_unit": params.get("source_unit"), "operation": rule.operation}]
        definition = {"description": "Confirmed " + kind + " basis from source-specific normalization rules.",
            "scope": scope, "evidence_refs": evidence}
        if rule.context.get("project_rule"):
            definition.update(description="Applied explicit project normalization policy.",
                              project_rule=rule.context["project_rule"])
        if override and override.get("evidence_scope"):
            definition["evidence_scope"] = deepcopy(override["evidence_scope"])
        if override and override.get("source_definition"):
            definition["source_definition"] = deepcopy(override["source_definition"])
        if params.get("source_height_kind"):
            definition["source_height_kind"] = params["source_height_kind"]
        if kind == "position" and frame == "WGS84":
            definition["crs"] = "EPSG:4326"
            definition["conversion"] = {key: params[key] for key in ("source_unit", "scale") if key in params}
            if not override:
                definition["scope"] = {key: scope[key] for key in ("source_input_ref", "profile_id", "profile_revision")}
        if kind == "position" and frame == "GNSS_NATIVE":
            definition.update(description="Original degree coordinates; receiver datum is unverified.",
                              crs="GNSS_NATIVE_UNVERIFIED", source_unit=params.get("source_unit"), datum_status="unverified",
                              transformation="identity" if params.get("source_unit") == "deg" else "angular_unit_to_degrees",
                              absolute_accuracy_verified=False)
            if params.get("source_unit") != "deg":
                definition["conversion"] = {name: params[name] for name in ("source_unit", "scale") if name in params}
        if kind == "position" and rule.operation == "source_local":
            definition.update(origin_kind="source_reference", local_frame="source_local",
                source_frame=params.get("source_frame"), source_unit=params.get("source_unit"),
                z_direction="up", transformation="preserve_xy_and_negate_down_z",
                project_rule=rule.context.get("project_rule"))
            definition["source_origin"] = params.get("source_origin", "source_reference")
        if kind in {"position", "height"} and (frame == "NEU" or kind == "height"):
            definition.update(origin_kind=params.get("reference_kind", "takeoff"), source_unit=params.get("source_unit"))
            if kind == "position":
                definition.update(local_frame="NEU", source_frame=params.get("frame"), origin=params.get("origin"), rotation=params.get("rotation"))
            else:
                definition.update(datum=params.get("datum"), takeoff_datum=params.get("takeoff_datum"),
                                  takeoff_height=params.get("takeoff_height"), direction=params.get("direction"))
        if kind == "time":
            definition["clock_kind"] = "relative" if time_basis == "relative" else "UTC"
            if time_basis == "relative":
                definition["clock_origin"] = params.get("origin", "media")
            definition["source_clock"] = {name: deepcopy(params[name]) for name in
                ("source_unit", "epoch", "origin", "timezone", "date", "gps_utc_offset", "calendar_origin") if name in params}
            if params.get("anchor"):
                definition["anchor"] = deepcopy(params["anchor"])
        anchor = None
        if override and (isinstance(params.get("origin"), dict) or any(name in params for name in ("anchor", "takeoff_height"))):
            anchor = {key: evidence[0][key] for key in ("source_input_ref", "source_file_ref", "run_id", "record_id", "profile_id", "profile_revision", "snapshot_id")}
        uncertainty = {"datum": "unverified"} if frame == "GNSS_NATIVE" else {}
        clock_scope = definition.get("source_definition", {}).get("clock_scope")
        if (kind == "time" and clock_scope and definition["source_definition"].get("kind")
                in {"h130_packet_boot_clock", "h130_packet_wall_clock"}):
            uncertainty["source_boot_interval"] = deepcopy(clock_scope)
            if time_basis == "relative" and isinstance(clock_scope.get("clock_id"), str):
                uncertainty["clock"] = {"id": clock_scope["clock_id"]}
        if rule.context.get("project_rule"):
            key += ".policy." + hashlib.sha256(canonical(rule.context["project_rule"]).encode("ascii")).hexdigest()[:24]
        return {"basis_ref": kind + ":" + key, "kind": kind, "key": key, "unit": unit,
            "time_basis": time_basis, "coordinate_frame": frame, "reference_key": reference,
            "anchor_record_ref": anchor, "definition": definition,
            "uncertainty": uncertainty}

    def _convert(self, row, observation, rule, source, entries):
        from .values import project_value
        return project_value(self, row, observation, rule, source, entries)

    def normalize(self, row, *, source_ref, target_status="parsed"):
        validate_mapped_input_record(row)
        if not isinstance(source_ref, dict) or set(source_ref) != SOURCE_REF_KEYS:
            raise ValueError("Normalization requires the actual complete source scope")
        for name in ("source_input_ref", "source_file_ref"):
            UUID(source_ref[name])
        for name in ("run_id", "profile_id", "profile_revision"):
            if source_ref[name] != row[name]:
                raise ValueError("The supplied source scope disagrees with the mapped execution")
        if source_ref["record_id"] != row["record_ref"]["record_id"] or source_ref["snapshot_id"] != row["record_ref"]["snapshot_id"]:
            raise ValueError("The supplied source scope disagrees with the actual record snapshot")
        if self.run_id == row["run_id"]:
            raise ValueError("Normalization must use a new execution ID")
        result = deepcopy(row)
        owned = _owned_native_copy(row, result)
        if owned:
            row = result
            validate_mapped_input_record(row)
            result = dict(row)
        norm = {"run_id": self.run_id, "version": self.version, "config_hash": self.config_hash,
            "status": "completed", "bases": [], "records": [], "analysis_results": [], "issues": []}
        result["normalization"] = norm
        if target_status != "parsed":
            norm["status"] = "failed"
            for observation in (*row["observations"], *row["analysis_observations"]):
                norm["issues"].append(self._issue(row, "NORMALIZATION_INPUT_INCOMPLETE", "This target did not finish its actual parsing attempt.", observation=observation, serial=len(norm["issues"])))
            if not norm["issues"]:
                norm["issues"].append(self._issue(row, "NORMALIZATION_INPUT_INCOMPLETE", "This target did not finish its actual parsing attempt."))
            validate_normalized_record(result, row)
            return result
        frozen = freeze(row)
        check_observation = (_observation_validator(row) if owned else
                             lambda observation: validate_observation(row, observation))
        frozen_obs = {item["observation_id"]: item for item in frozen["observations"]}
        entries = []
        for observation in row["observations"]:
            try:
                check_observation(observation)
            except (ValueError, KeyError, TypeError):
                norm["issues"].append(self._issue(row, "NORMALIZATION_INPUT_MISMATCH", "The observation does not match its actual parsed snapshot or mapping identity.", observation=observation, serial=len(norm["issues"])))
                continue
            try:
                rules = tuple(self.rule_provider(frozen, frozen_obs[observation["observation_id"]]))
            except Exception:
                norm["issues"].append(self._issue(row, "INTERNAL_UNEXPECTED", "The normalization rule provider failed.", observation=observation, serial=len(norm["issues"])))
                continue
            if not rules:
                norm["issues"].append(self._issue(row, "NORMALIZATION_INPUT_MISMATCH", "The source is not an approved mapping-table observation for this profile.", observation=observation, serial=len(norm["issues"])))
                continue
            for rule in rules:
                if not isinstance(rule, NormalizationRule) or (COMMON_COLUMNS.get(observation["common_field"]) != (rule.table, rule.column)
                        and not rule.derives_ground_state(observation)):
                    norm["issues"].append(self._issue(row, "NORMALIZATION_RULE_MISSING", "The source rule does not target a registered final column.", observation=observation, serial=len(norm["issues"])))
                    continue
                entries.append({"observation": observation, "rule": rule})
        for observation in row["analysis_observations"]:
            norm["issues"].append(self._issue(row, "NORMALIZATION_RULE_MISSING", "No analysis key definition is registered for this observation.", observation=observation, serial=len(norm["issues"])))
        groups = defaultdict(list)
        for entry in entries:
            groups[_group(row["record_ref"]["record_kind"], entry["rule"])].append(entry)
        occurrences, base_map = Counter(), {}
        for (table, group), members in groups.items():
            # Conflicting occurrences are split rather than overwritten or combined.
            rows = []
            for member in members:
                def compatible(slot):
                    operations = {entry["rule"].operation for entry in (*slot.values(), member)}
                    return not ({"time", "elapsed"} <= operations or {"coordinate", "local"} <= operations)
                row_slot = next((slot for slot in rows if member["rule"].column not in slot and compatible(slot)), None)
                if row_slot is None:
                    row_slot = {}
                    rows.append(row_slot)
                row_slot[member["rule"].column] = member
            for row_slot in rows:
                occurrence = occurrences[table]
                occurrences[table] += 1
                identifier = f"{row['record_ref']['record_id']}.{table}.{occurrence}"
                target = {"result_id": identifier, "table": table, "occurrence": occurrence,
                    "observation_role": row["record_ref"]["structure"].get("message_kind") or row["record_ref"]["record_kind"],
                    "values": {}, "quality": {}, "links": {key: None for key in LINK_KEYS[table]},
                    "source_location": {"locator": deepcopy(row["record_ref"]["locator"]), "fields": []}}
                target_bases = {}
                for column, entry in row_slot.items():
                    observation, rule = entry["observation"], entry["rule"]
                    try:
                        value, quality, bases = self._convert(row, observation, rule, source_ref, list(row_slot.values()))
                    except ConversionError as error:
                        value, bases = None, []
                        quality = {"status": "unavailable", "unit": None, "time_basis": None, "coordinate_frame": None,
                            "basis_refs": [], "rule_id": observation["mapping_rule_id"] + "." + column,
                            "source_refs": [_source(source_ref, row, observation)],
                            "context": {**native(rule.context), "source_group": rule.group, "handling": "normalized"}, "reason_code": error.code}
                        norm["issues"].append(self._issue(row, error.code, str(error), observation=observation,
                            rule=quality["rule_id"], result_id=identifier, serial=len(norm["issues"])))
                    except (ValueError, TypeError, KeyError, OverflowError) as error:
                        value, bases = None, []
                        code = "NORMALIZATION_RULE_MISSING" if isinstance(error, ValueError) else "NORMALIZATION_VALUE_INVALID"
                        quality = {"status": "unavailable", "unit": None, "time_basis": None, "coordinate_frame": None,
                            "basis_refs": [], "rule_id": observation["mapping_rule_id"] + "." + column,
                            "source_refs": [_source(source_ref, row, observation)],
                            "context": {**native(rule.context), "source_group": rule.group, "handling": "normalized"}, "reason_code": code}
                        norm["issues"].append(self._issue(row, code, str(error), observation=observation, rule=quality["rule_id"],
                            result_id=identifier, serial=len(norm["issues"])))
                    target["values"][column], target["quality"][column] = value, quality
                    target["source_location"]["fields"].extend({"field_path": field["field_path"], "locator": deepcopy(field["locator"])} for field in observation["source_fields"])
                    for basis in bases:
                        previous = target_bases.get(basis["basis_ref"]) or base_map.get(basis["basis_ref"])
                        if previous is not None and canonical(previous) != canonical(basis):
                            raise ValueError("A basis identity has conflicting applied definitions")
                        target_bases[basis["basis_ref"]] = basis
                # A DB row has only one FK for each basis kind; never mix incompatible scopes.
                incompatible = False
                for kind, link in (("time", "time_basis_ref"), ("position", "pos_basis_ref"), ("height", "height_basis_ref")):
                    references = {basis["basis_ref"] for basis in target_bases.values() if basis["kind"] == kind}
                    if len(references) > 1:
                        incompatible = True
                        break
                    if references and link in target["links"]:
                        target["links"][link] = next(iter(references))
                if table == "control":
                    roles = {entry["rule"].context.get("event_role") for entry in row_slot.values()}
                    if None in roles or not roles or not roles <= {"request", "response", "command_state", "control_input", "action", "mixed"}:
                        incompatible = True
                    else:
                        target["values"]["event_role"] = next(iter(roles)) if len(roles) == 1 else "mixed"
                        keys={q['context']['rpc_link_key'] for q in target['quality'].values()
                              if q['context'].get('rpc_link_key')}
                        if len(keys)>1:
                            incompatible=True
                        target["values"]["link_key"] = next(iter(keys)) if len(keys)==1 else None
                if incompatible:
                    occurrences[table] -= 1
                    for entry in row_slot.values():
                        observation = entry["observation"]
                        norm["issues"].append(self._issue(row, "NORMALIZATION_RULE_MISSING", "The final row has an unconfirmed event role or incompatible interpretation bases.", observation=observation, serial=len(norm["issues"])))
                    for issue in norm["issues"]:
                        if issue.get("result_id") == identifier:
                            issue["result_id"] = None
                    continue
                if target["links"].get("height_basis_ref"):
                    target["values"]["height_ref"] = common_height_ref(target_bases[target["links"]["height_basis_ref"]]["definition"]["origin_kind"])
                if target["links"].get("pos_basis_ref"):
                    basis = target_bases[target["links"]["pos_basis_ref"]]
                    if basis["coordinate_frame"] in {"NEU", "SOURCE_LOCAL"}:
                        target["values"]["local_origin_key"] = basis["reference_key"]
                base_map.update(target_bases)
                norm["records"].append(target)
        trustworthy = any(q["status"] in {"valid", "preserved", "source_null", "not_recorded"}
                          for item in norm["records"] for q in item["quality"].values())
        processing_failure = any(item["code"] in {"INTERNAL_UNEXPECTED", "NORMALIZATION_INPUT_INVALID", "NORMALIZATION_INPUT_INCOMPLETE"} for item in norm["issues"])
        if processing_failure and not trustworthy:
            norm.update(status="failed", records=[], bases=[])
            for issue in norm["issues"]:
                issue["result_id"] = None
        elif norm["issues"]:
            norm.update(status="partial", bases=list(base_map.values()))
        else:
            norm["bases"] = list(base_map.values())
        if not entries and not norm["issues"] and row["mapping_status"] in {"error", "upstream_error"}:
            norm["status"] = "failed"
            norm["issues"].append(self._issue(row, "NORMALIZATION_INPUT_INVALID", "The source record has no trustworthy upstream observations.",
                causes=[item["issue_id"] for item in (*row["issues"], *row["parsed_snapshot"]["errors"]) if item["severity"] == "error"]))
        self.attach_session(row, norm["records"])
        validate_normalized_record(result, row)
        return result
