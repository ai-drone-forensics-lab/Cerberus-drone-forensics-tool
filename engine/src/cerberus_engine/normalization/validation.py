"""Validate normalized v4 rows without changing the mapped input contract."""

from collections import Counter
import math
import re
from uuid import UUID

from cerberus_engine.mapping.records import canonical
from cerberus_engine.mapping.validation import validate_record, require, ISSUE_KEYS, _native, logical_id, _validate_observations
from .columns import (AUXILIARY_COLUMNS, BASIS_KEYS, INTEGER_COLUMNS, JSON_COLUMNS, LINK_KEYS, NATIVE_CONTROL_COLUMNS,
                      NORMALIZATION_KEYS, QUALITY_KEYS, REAL_COLUMNS, REASON_CODES, RESULT_KEYS,
                      SOURCE_REF_KEYS, TABLE_COLUMNS)
from .context import native, pointer


def validate_mapped_input_record(row):
    """Check structure here; isolate observation mismatches during normalization."""
    require(isinstance(row, dict), "Mapped input records must be objects")
    for name in ("observations", "analysis_observations"):
        require(isinstance(row.get(name), list), "Mapped observation collections must be arrays")
        for item in row[name]:
            require(isinstance(item, dict) and isinstance(item.get("observation_id"), str), "An observation needs its identity")
            logical_id(item["observation_id"])
    require(row.get("mapping_status") in {"mapped", "partial", "unmapped", "error", "upstream_error"}, "Invalid original mapping status")
    status = "upstream_error" if row.get("parsed_snapshot", {}).get("errors") else "unmapped"
    view = {**row, "observations": [], "analysis_observations": [], "mapping_status": status, "normalization": None}
    validate_record(view)
    seen = [item["observation_id"] for item in (*row["observations"], *row["analysis_observations"])]
    require(len(seen) == len(set(seen)), "Duplicate input observation identity")


def validate_observation(row, observation):
    view = {**row, "observations": [observation], "analysis_observations": [], "mapping_status": "partial" if row["parsed_snapshot"]["errors"] else "mapped", "normalization": None}
    validate_record(view)
    _observation_field_errors(row, observation)


def _observation_field_errors(row, observation):
    errors = {item["issue_id"] for item in row["parsed_snapshot"]["errors"] if item["severity"] == "error"}
    if not errors:
        return
    diagnostics = [entry for entry in row["parsed_snapshot"]["context_inputs"]
                   if entry.get("name") == "field_diagnostic"
                   and isinstance(entry.get("value"), dict)
                   and entry["value"].get("issue_id") in errors]
    for field in (*observation["source_fields"], *observation["context_refs"]):
        for entry in diagnostics:
            if (entry.get("name") == "field_diagnostic" and entry.get("field_path") == field["field_path"]
                    and entry.get("locator") == field["locator"] and isinstance(entry.get("value"), dict)
                    and entry["value"].get("issue_id") in errors):
                raise ValueError("An observation depends on a field with an actual parsing error")


def _observation_validator(row):
    """Use only after validate_mapped_input_record, within one synchronous validation.

    The private decoded row is not mutated by these validators. No validation state
    escapes this call, and every source reference is still checked independently.
    """
    fields = [field for section in ("fields", "captures", "auxiliary")
              for field in row["parsed_snapshot"][section]]
    field_objects = {id(field) for field in fields}
    serialized_fields = {canonical(field) for field in fields}
    # This closure owns one unchanged snapshot; cache by complete observation value.
    verified_observations = set()

    def validate(observation):
        try:
            fingerprint = canonical(observation)
        except (ValueError, TypeError, OverflowError, RecursionError):
            fingerprint = None
        if fingerprint is not None and fingerprint in verified_observations:
            return
        view = {**row, "observations": [observation], "analysis_observations": [],
                "mapping_status": "partial" if row["parsed_snapshot"]["errors"] else "mapped",
                "normalization": None}
        _validate_observations(view, field_objects=field_objects, serialized_fields=serialized_fields,
                               _validated_base=True)
        _observation_field_errors(row, observation)
        if fingerprint is not None:
            verified_observations.add(fingerprint)

    return validate


def _source(ref, row, *, observation_validator=None):
    require(isinstance(ref, dict) and set(ref) == SOURCE_REF_KEYS, "Incomplete normalization source reference")
    for key in ("source_input_ref", "source_file_ref", "run_id"):
        UUID(ref[key])
    logical_id(ref["record_id"])
    require(ref["record_id"] == row["record_ref"]["record_id"] and ref["run_id"] == row["run_id"]
            and ref["profile_id"] == row["profile_id"] and ref["profile_revision"] == row["profile_revision"]
            and ref["snapshot_id"] == row["record_ref"]["snapshot_id"], "A quality source must refer to the current mapped record")
    if ref["observation_id"] is not None:
        require(any(item["observation_id"] == ref["observation_id"] for item in row["observations"]), "A quality source observation does not exist")
        observation = next(item for item in row["observations"] if item["observation_id"] == ref["observation_id"])
        if observation_validator is None:
            validate_observation(row, observation)
        else:
            observation_validator(observation)
    require(ref["observation_id"] is not None or ref["path"] is not None, "A source reference must identify actual evidence")
    if ref["path"] is not None:
        pointer(row, ref["path"])


def _column(column, value):
    if value is None:
        return
    if column in INTEGER_COLUMNS:
        require(type(value) is int and -(2**63) <= value <= 2**63 - 1, "Final integer value is invalid")
        if column == "satellite_count":
            require(value >= 0, "Satellite count cannot be negative")
        else:
            require(value in (0, 1), "Final boolean must be 0 or 1")
    elif column in REAL_COLUMNS:
        require(type(value) in (int, float) and math.isfinite(value), "Final physical value must be finite")
        if type(value) is int:
            require(int(float(value)) == value, "The integer loses precision in a Common REAL column")
        if column == "latitude_deg":
            require(-90 <= value <= 90, "Latitude is outside the Common range")
        elif column == "longitude_deg":
            require(-180 <= value <= 180, "Longitude is outside the Common range")
        elif column in {"boot_elapsed_s", "flight_elapsed_s", "log_elapsed_s", "horizontal_speed_m_s"}:
            require(value >= 0, "Final duration or speed is negative")
    elif column in JSON_COLUMNS:
        _native(value)
    else:
        require(isinstance(value, str), "Final text must not contain an invented JSON representation")


def _validate_normalized_record(row, input_row=None, *, _accounted=(), _mapped_validation=None):
    if _mapped_validation is None:
        validate_mapped_input_record(row)
        observation_validator = _observation_validator(row)
    else:
        verified, observation_validator = _mapped_validation
        require(row.keys() == verified.keys()
                and all(value is verified[key] for key, value in row.items() if key != "normalization"),
                "Normalization changed the original mapped record")
    if input_row is not None and _mapped_validation is None:
        require(canonical({key: value for key, value in row.items() if key != "normalization"}) ==
                canonical({key: value for key, value in input_row.items() if key != "normalization"}), "Normalization changed the original mapped record")
    norm = row.get("normalization")
    require(isinstance(norm, dict) and set(norm) == NORMALIZATION_KEYS, "Incomplete normalization object")
    UUID(norm["run_id"])
    require(norm["run_id"] != row["run_id"], "Normalization needs a separate execution identity")
    require(isinstance(norm["version"], str) and norm["version"] and isinstance(norm["config_hash"], str)
            and re.fullmatch(r"[0-9a-f]{64}", norm["config_hash"]), "Invalid normalization version or configuration hash")
    require(norm["status"] in {"completed", "partial", "failed"}, "Invalid normalization status")
    for key in ("bases", "records", "analysis_results", "issues"):
        require(isinstance(norm[key], list), "Normalization collections must be arrays")
    require(norm["analysis_results"] == [], "No HOVER analysis key definitions are registered")
    bases = {}
    for basis in norm["bases"]:
        require(isinstance(basis, dict) and set(basis) == BASIS_KEYS and basis["kind"] in {"time", "position", "height"}, "Invalid applied basis")
        require(basis["basis_ref"] == basis["kind"] + ":" + basis["key"] and basis["basis_ref"] not in bases, "Conflicting basis identity")
        require(isinstance(basis["definition"], dict) and isinstance(basis["definition"].get("description"), str)
                and basis["definition"]["description"] and isinstance(basis["definition"].get("scope"), dict)
                and isinstance(basis["definition"].get("evidence_refs"), list) and basis["definition"]["evidence_refs"], "A basis needs its actual definition, scope, and evidence")
        require(isinstance(basis["uncertainty"], dict), "Invalid basis uncertainty")
        if basis["kind"] == "time":
            require(basis["unit"] == "s" and basis["time_basis"] in {"UTC", "relative"} and basis["coordinate_frame"] is None, "Invalid clock basis")
        elif basis["kind"] == "height":
            require(basis["unit"] == "m" and basis["time_basis"] is None and basis["coordinate_frame"] is None
                    and basis["reference_key"] and basis["definition"].get("origin_kind") in
                    {"takeoff", "first_valid_sample", "gnss_hmsl", "gnss_ellipsoid"}, "Invalid height basis")
        else:
            require(basis["time_basis"] is None and basis["coordinate_frame"] in {"WGS84", "GNSS_NATIVE", "SOURCE_LOCAL", "NEU", "WGS84+NEU"}, "Invalid coordinate basis")
            require(basis["unit"] == {"WGS84": "deg", "GNSS_NATIVE": "deg", "SOURCE_LOCAL": "m", "NEU": "m", "WGS84+NEU": "deg+m"}[basis["coordinate_frame"]], "Coordinate unit and frame disagree")
            if basis["coordinate_frame"] == "GNSS_NATIVE":
                require(basis["definition"].get("crs") == "GNSS_NATIVE_UNVERIFIED"
                        and basis["definition"].get("datum_status") == "unverified"
                        and basis["definition"].get("transformation") in {"identity", "angular_unit_to_degrees"},
                        "Native coordinates must retain their unverified datum")
            if basis["coordinate_frame"] == "SOURCE_LOCAL":
                require(basis["reference_key"] and basis["definition"].get("local_frame") == "source_local"
                        and basis["definition"].get("origin_kind") == "source_reference"
                        and basis["definition"].get("source_frame") in {"NED", "FFC_LOCAL"}
                        and basis["definition"].get("source_unit") == "m", "Source-local coordinates need their named original frame")
            if "WGS84" in (basis["coordinate_frame"] or ""):
                require(basis["definition"].get("crs") == "EPSG:4326", "WGS84 needs its confirmed CRS")
            if "NEU" in (basis["coordinate_frame"] or ""):
                require(basis["reference_key"] and basis["definition"].get("local_frame") == "NEU"
                        and basis["definition"].get("origin_kind") == "takeoff", "NEU needs a confirmed takeoff origin")
        bases[basis["basis_ref"]] = basis
    existing_issues = {item["issue_id"] for item in (*row["issues"], *row["parsed_snapshot"]["errors"])}
    observed_ids = {item["observation_id"] for item in (*row["observations"], *row["analysis_observations"])}
    accounted, result_ids, occurrences, used_bases = set(_accounted), set(), Counter(), set()
    for result in norm["records"]:
        require(isinstance(result, dict) and set(result) == RESULT_KEYS and result["table"] in TABLE_COLUMNS, "Invalid normalized result row")
        table = result["table"]
        require(result["occurrence"] == occurrences[table], "Result occurrences must be contiguous inside each source record and table")
        occurrences[table] += 1
        require(result["result_id"] == f"{row['record_ref']['record_id']}.{table}.{result['occurrence']}" and result["result_id"] not in result_ids, "Invalid result row identity")
        result_ids.add(result["result_id"])
        require(result["observation_role"] == (row["record_ref"]["structure"].get("message_kind") or row["record_ref"]["record_kind"]), "Invalid result observation role")
        values, quality, links = result["values"], result["quality"], result["links"]
        require(isinstance(values, dict) and values and set(values) <= TABLE_COLUMNS[table], "Unknown or empty final value columns")
        require(isinstance(quality, dict) and set(quality) == set(values) - AUXILIARY_COLUMNS, "Final values and quality columns differ")
        require(isinstance(links, dict) and set(links) == set(LINK_KEYS[table]), "Invalid result table links")
        require(isinstance(result["source_location"], dict) and result["source_location"], "A result needs an actual source location")
        for column, value in values.items():
            _column(column, value)
        for column, item in quality.items():
            require(isinstance(item, dict) and set(item) == QUALITY_KEYS, "Incomplete final-column quality")
            require(item["status"] in {"valid", "preserved", "source_null", "unavailable", "not_recorded"}, "Invalid final-column status")
            require(isinstance(item["context"], dict) and isinstance(item["basis_refs"], list), "Invalid final-column context")
            require(isinstance(item["source_refs"], list) and item["source_refs"], "A final value needs actual source references")
            for ref in item["source_refs"]:
                _source(ref, row, observation_validator=observation_validator)
                if ref["observation_id"]:
                    accounted.add(ref["observation_id"])
            expected_rule = {obs["mapping_rule_id"] + "." + column for obs in row["observations"] if obs["observation_id"] in {ref["observation_id"] for ref in item["source_refs"]}}
            require(item["rule_id"] in expected_rule, "A quality rule does not correspond to an actual mapping observation")
            require(all(ref in bases for ref in item["basis_refs"]), "A final value refers to an unresolved basis")
            used_bases.update(item["basis_refs"])
            if item["status"] in {"source_null", "unavailable", "not_recorded"}:
                require(values[column] is None, "Unavailable or absent final values must remain null")
            else:
                require(values[column] is not None, "A valid or preserved value cannot be null")
            if item["status"] == "unavailable":
                require(item["reason_code"] in REASON_CODES, "An unavailable value needs its canonical reason")
            source_observations = [obs for obs in row["observations"] if obs["observation_id"] in {ref["observation_id"] for ref in item["source_refs"]}]
            if item["context"].get("identity_source") == "verified_parser_execution":
                require(table == "aircraft" and column in {"model", "manufacturer"}
                        and item["context"].get("execution_aircraft_identity") is True
                        and item["context"].get("execution_identity_column") == column
                        and item["context"].get("source_path") == "/" + column
                        and values[column] == row.get(column)
                        and isinstance(row.get(column), str) and bool(row[column].strip())
                        and len(source_observations) == 1
                        and source_observations[0]["common_field"] == "aircraft_sn",
                        "Aircraft execution identity must equal the verified mapped metadata")
            if "parameters_representation" in item["context"]:
                from .response import PARAMETERS_FORMAT, typed_parameters, value_limits
                require(table == "control" and column == "request_parameters_json" and values.get("event_role") == "request"
                        and item["context"].get("event_role") == "request" and item["status"] == "preserved"
                        and item["context"].get("handling") == "direct" and item["unit"] is None
                        and item["context"]["parameters_representation"] == PARAMETERS_FORMAT
                        and len(source_observations) == 1 and source_observations[0]["common_field"] == "request_parameters",
                        "Typed request parameters need their original request role and source")
                expected, marker = typed_parameters(source_observations[0], limits=value_limits(row))
                require(canonical(values[column]) == canonical(expected)
                        and all(item["context"].get(key) == val for key, val in marker.items()),
                        "Typed request parameters differ from their original value")
            if "result_representation" in item["context"]:
                from .response import RESULT_FORMAT, compound_response, value_limits
                require(table == "control" and column == "request_result" and values.get("event_role") == "response"
                        and item["context"].get("event_role") == "response" and item["status"] == "preserved"
                        and item["context"].get("handling") == "direct" and item["unit"] is None
                        and item["context"]["result_representation"] == RESULT_FORMAT
                        and len(source_observations) == 1 and source_observations[0]["common_field"] == "request_result",
                        "Compound response TEXT must retain its approved representation, role and source")
                expected, marker = compound_response(source_observations[0], limits=value_limits(row))
                require(values[column] == expected and all(item["context"].get(key) == val for key, val in marker.items()),
                        "Compound response TEXT differs from its original typed value")
            if item["context"].get("scalar_representation") == "literal_scalar":
                from .runtime import _raw
                require(table == "control" and column == "request_result" and values.get("event_role") == "response"
                        and item["context"].get("event_role") == "response" and item["status"] == "preserved"
                        and len(source_observations) == 1 and source_observations[0]["common_field"] == "request_result"
                        and len(source_observations[0]["source_fields"]) == 1,
                        "Literal scalar text must retain its actual response role and source")
                original = _raw(source_observations[0])
                expected = "1" if original is True else "0" if original is False else str(original)
                require(type(original) in (bool, int) and values[column] == expected
                        and item["context"].get("source_type") == ("boolean" if type(original) is bool else "integer"),
                        "Literal scalar text differs from its original value or type")
            if item["status"] == "source_null":
                require(source_observations and all(obs["presence"] == "explicit_null" for obs in source_observations), "Source null needs actual explicit-null observations")
            if item["status"] == "not_recorded":
                require(item["context"].get("zero_pair_is_not_recorded") is True and len(source_observations) == 2
                        and all(obs["presence"] == "present" and type(obs["raw_value"]) in (int, float) and obs["raw_value"] == 0 for obs in source_observations), "Not-recorded coordinates need their explicit sentinel policy and original pair")
            if column in REAL_COLUMNS and values[column] is not None:
                native_control = (table == "control" and column in NATIVE_CONTROL_COLUMNS
                    and item["status"] == "preserved" and item["unit"] is None
                    and item["context"].get("preservation") == "native_control"
                    and item["context"].get("native_scale") == "source"
                    and item["context"].get("control_stage") in {"raw", "converted"}
                    and len(source_observations) == 1 and source_observations[0]["common_field"] == column
                    and len(source_observations[0]["source_fields"]) == 1)
                native_coordinate = (table == "time_position" and column in {"latitude_deg", "longitude_deg"}
                    and item["status"] == "preserved" and item["unit"] == "deg"
                    and item["coordinate_frame"] == "GNSS_NATIVE"
                    and item["context"].get("preservation") == "native_degrees"
                    and item["context"].get("datum_status") == "unverified"
                    and item["reason_code"] == "NORMALIZATION_COORDINATE_BASIS_UNCONFIRMED"
                    and len(source_observations) == 2)
                require(item["status"] == "valid" or native_control or native_coordinate, "Physical values cannot bypass validation as preserved")
                if native_coordinate:
                    expected_field = "raw_latitude" if column == "latitude_deg" else "raw_longitude"
                    originals = [obs for obs in source_observations if obs["common_field"] == expected_field]
                    require(len(originals) == 1 and type(originals[0]["raw_value"]) in (int, float)
                            and values[column] == originals[0]["raw_value"]
                            and item["basis_refs"] and all(bases[ref]["coordinate_frame"] == "GNSS_NATIVE" for ref in item["basis_refs"]),
                            "Native degree coordinates must equal their original values and basis")
                if native_control:
                    from .runtime import _raw
                    from .conversions import numeric
                    observation = source_observations[0]
                    source_path = observation["source_fields"][0]["field_path"]
                    source_channel = source_path.rsplit(".", 1)[-1]
                    expected_stage = ("converted" if source_channel.startswith("convert_") else
                                      "raw" if source_channel.startswith("raw_") or ".rc_cmd_raw." in source_path else None)
                    require(item["context"].get("source_path") == source_path
                            and item["context"].get("source_channel") == source_channel
                            and (expected_stage is None or item["context"].get("control_stage") == expected_stage)
                            and canonical(float(values[column])) == canonical(numeric(_raw(observation)))
                            and not any(item["context"].get(key) is not None for key in ("scale", "source_unit", "neutral", "range")),
                            "Preserved control values must retain their actual native channel and value")
        if table == "time_position":
            require((values.get("latitude_deg") is None) == (values.get("longitude_deg") is None), "A final coordinate pair is incomplete")
        for column, value in values.items():
            if value is None:
                continue
            needed = ("height_basis_ref" if column == "height_m" else "pos_basis_ref" if column in {
                "latitude_deg", "longitude_deg", "position_x_m", "position_y_m", "position_z_m"} else
                "time_basis_ref" if column in {"sample_time_utc_s", "event_time_utc_s", "media_start_utc_s", "media_end_utc_s", "boot_elapsed_s", "flight_elapsed_s", "log_elapsed_s"} else None)
            if needed:
                require(links.get(needed) in bases and links[needed] in quality[column]["basis_refs"], "A final physical value is missing its required basis link")
        if table == "control":
            capability = values.get("event_role") is None and quality and all(
                column in {"manual_control_enabled", "gesture_control_available"}
                and item["context"].get("capability_scope") in {"runtime_capability", "stored_setting"}
                for column, item in quality.items())
            require(capability or values.get("event_role") in {"request", "response", "command_state", "control_input", "action", "mixed"}, "A control row needs its confirmed event role or explicit capability scope")
    for item in norm["issues"]:
        require(isinstance(item, dict) and ISSUE_KEYS <= item.keys() and item["stage"] in {"normalization", "normalization_input"}, "Invalid normalization issue")
        UUID(item["issue_id"])
        require(item["issue_id"] not in existing_issues and item["code"] in REASON_CODES
                and item["severity"] == REASON_CODES[item["code"]], "Invalid normalization issue identity or code")
        require(item["record_id"] == row["record_ref"]["record_id"], "An issue refers to another original record")
        existing_issues.add(item["issue_id"])
        observation = item.get("observation_id")
        if observation is not None:
            require(observation in observed_ids, "An issue refers to an invented observation")
            accounted.add(observation)
        if item.get("result_id") is not None:
            require(item["result_id"] in result_ids, "An issue refers to an invented result row")
    for item in norm["issues"]:
        require(all(ref in existing_issues and ref != item["issue_id"] for ref in item["cause_issue_ids"]), "An issue cause is unresolved")
    require(observed_ids <= accounted, "An input observation disappeared without a result or an exclusion reason")
    require(used_bases == set(bases), "Unused bases must not be published as applied evidence")
    if norm["status"] == "completed":
        require(not norm["issues"] and all(q["status"] != "unavailable" for result in norm["records"] for q in result["quality"].values()), "Completed normalization contains unresolved problems")
    elif norm["status"] == "failed":
        require(not norm["records"] and not norm["bases"] and norm["issues"], "Failed records must not publish usable results")
    else:
        require(norm["issues"], "Partial normalization needs actual unavailable or excluded observations")
    canonical(row if _mapped_validation is None else norm)
    return observation_validator


def validate_normalized_record(row, input_row=None):
    """Validate the complete standalone normalization result."""
    _validate_normalized_record(row, input_row)


def _validate_routed_record(row, *, expected_row, common_records, common_bases, _mapped_fingerprint=None):
    """Check a router-recompiled result and its complete Common projection."""
    require(isinstance(row, dict) and isinstance(expected_row, dict), "Routed records must be objects")
    require(canonical(row) == canonical(expected_row), "The routed artifact differs from its recompiled source plan")
    records, bases = native(common_records), native(common_bases)
    require(isinstance(records, list) and isinstance(bases, list), "Common projection collections must be arrays")
    mapped = {**expected_row, "normalization": None}
    combined = {**row, "normalization": {**row["normalization"], "records": records, "bases": bases}}
    if _mapped_fingerprint is None:
        observation_validator = _validate_normalized_record(combined, mapped)
    else:
        require(canonical({**row, "normalization": None}) == _mapped_fingerprint,
                "Normalization changed the original mapped record")
        observation_validator = _observation_validator(row)
        _validate_normalized_record(combined, mapped,
                                    _mapped_validation=(combined, observation_validator))

    # Only the complete, strictly validated projection may account for direct values.
    accounted = {ref["observation_id"] for result in records for quality in result["quality"].values()
                 for ref in quality["source_refs"] if ref["observation_id"] is not None}
    # Both views share their exact mapped objects. No callback or validation
    # receipt leaves this synchronous check; each quality reference is checked.
    _validate_normalized_record(row, mapped, _accounted=accounted,
                                _mapped_validation=(combined, observation_validator))
    by_result = {result["result_id"]: result for result in records}
    by_basis = {basis["basis_ref"]: basis for basis in bases}
    for result in row["normalization"]["records"]:
        common = by_result.get(result["result_id"])
        require(common is not None, "A normalized result is missing from the complete Common projection")
        require(all(result[name] == common[name] for name in ("table", "occurrence", "observation_role")),
                "Normalized and Common result identities disagree")
        require(all(name in common["values"] and canonical(value) == canonical(common["values"][name])
                    for name, value in result["values"].items()), "A normalized value differs from its Common value")
        require(all(name in common["quality"] and canonical(value) == canonical(common["quality"][name])
                    for name, value in result["quality"].items()), "Normalized and Common quality disagree")
        require(all(value is None or common["links"].get(name) == value for name, value in result["links"].items()),
                "A normalized link differs from its Common link")
        location, common_location = result["source_location"], common["source_location"]
        require(location.get("locator") == common_location.get("locator")
                and all(field in common_location.get("fields", ()) for field in location.get("fields", ())),
                "A normalized source location differs from its Common location")
    for basis in row["normalization"]["bases"]:
        require(basis["basis_ref"] in by_basis and canonical(basis) == canonical(by_basis[basis["basis_ref"]]),
                "A normalized basis differs from its Common basis")
