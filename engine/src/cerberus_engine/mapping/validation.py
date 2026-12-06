"""Validate mapped v4 records and closed JSONL before publication."""

import base64
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import re
import sys
from uuid import UUID

from .records import COMMON_FIELDS, SCHEMA_VERSION, canonical
from .value_codec import codec_limits, decode, validate_component
from .contracts import component_envelope, grouped_sources


TOP_KEYS = frozenset(("schema_version", "run_id", "record_seq", "manufacturer", "model", "platform",
    "profile_id", "profile_revision", "parser_version", "mapping_version", "record_ref", "parsed_snapshot",
    "observations", "analysis_observations", "mapping_status", "issues", "normalization"))
REF_KEYS = frozenset(("record_id", "source_sequence", "parent_record_id", "record_kind", "structure", "source",
    "decoded", "decoder", "locator_space", "locator", "session_id", "boot_id", "schema_hash", "snapshot_id", "snapshot"))
SOURCE_KEYS = frozenset(("source_file", "source_sha256", "container_path", "container_sha256", "member_path", "member_sha256"))
ISSUE_KEYS = frozenset(("issue_id", "stage", "code", "severity", "message", "record_id", "field_path", "locator", "rule_id", "cause_issue_ids"))
MAPPING_CODES = {"MAPPING_ON_HOLD": {"info"}, "MAPPING_CONDITION_NOT_MET": {"info", "warning"},
    "MAPPING_SOURCE_MISSING": {"info"}, "MAPPING_SOURCE_NULL": {"info"},
    "MAPPING_UPSTREAM_ERROR": {"warning"}, "MAPPING_NO_RULE": {"info"}, "INTERNAL_UNEXPECTED": {"error"}}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def uuid(value):
    require(isinstance(value, str), "An ID must be a string")
    UUID(value)


def logical_id(value):
    """Record, observation and issue identities are opaque v4 strings."""
    require(isinstance(value, str) and 0 < len(value) <= 1024
            and all(ord(char) >= 32 and ord(char) != 127 for char in value),
            "A logical identity must be a nonempty printable string")


def _native(value):
    if value is None or isinstance(value, (str, bool)):
        return
    if type(value) is int:
        require(abs(value) <= 2**53 - 1, "A large integer requires int_decimal")
    elif type(value) is float:
        require(math.isfinite(value), "Non-finite native values are forbidden")
    elif isinstance(value, list):
        for item in value:
            _native(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            require(isinstance(key, str), "Object keys must be strings")
            _native(item)
    else:
        raise ValueError("Invalid native JSON value")


def _value(encoding, value, *, value_type=None, errors=(), field_ref=None, locator=None, limits=None):
    if encoding == "native":
        _native(value)
    elif encoding == "int_decimal":
        decode(encoding, value, value_type=value_type, limits=limits)
    elif encoding == "binary_base64":
        require(isinstance(value, str), "binary_base64 needs a string")
        decoded = base64.b64decode(value, validate=True)
        require(base64.b64encode(decoded).decode("ascii") == value, "Noncanonical Base64")
    elif encoding == "ieee754_bits":
        decode(encoding, value, value_type=value_type, limits=limits)
    elif encoding == "component_object":
        component = validate_component(value, errors=errors, source_field_ref=field_ref,
                                       parent_locator=locator, limits=limits)
        require(value_type is None or component["root"]["value_type"] == value_type,
                "The component original type disagrees with its actual parent field")
    else:
        raise ValueError("This implementation cannot validate the unspecified encoding payload")


def _field(field, errors, *, field_ref=None, limits=None):
    require(isinstance(field, dict) and {"field_path", "value_type", "field_status", "locator", "source_semantics"} <= field.keys(),
            "A snapshot field is missing required metadata")
    require(isinstance(field["field_path"], str) and field["field_path"] and isinstance(field["value_type"], str),
            "Invalid field identity or original type")
    require(isinstance(field["locator"], dict) and isinstance(field["source_semantics"], dict), "Invalid field source metadata")
    for name in ("occurrence", "array_index"):
        if name in field:
            require(type(field[name]) is int and field[name] >= 0, "Invalid repeated-field index")
    if "parent_ref" in field:
        require(isinstance(field["parent_ref"], str), "Field parent_ref must be a source path")
    require(field["field_status"] in {"ok", "error"}, "Invalid field read status")
    if field["field_status"] == "error":
        require("value" not in field and "value_encoding" not in field, "Unreadable values cannot become null")
        refs = field.get("error_refs")
        require(isinstance(refs, list) and refs and all(ref in errors for ref in refs), "A field error must resolve to a real error")
        return
    require("error_refs" not in field, "A readable field cannot reference read errors")
    presence = field.get("presence")
    require(presence in {"present", "explicit_null", "missing"}, "Invalid field presence")
    if presence == "missing":
        require("value" not in field and "value_encoding" not in field, "Missing values must be omitted")
    else:
        require("value" in field and "value_encoding" in field, "A present value needs its encoding")
        require((field["value"] is None) == (presence == "explicit_null"), "NULL and presence disagree")
        if presence == "explicit_null":
            require(field["value_encoding"] == "native", "NULL must use native encoding")
        _value(field["value_encoding"], field["value"], value_type=field["value_type"], errors=errors,
               field_ref=field_ref, locator=field["locator"], limits=limits)


def _context(entry):
    require(isinstance(entry, dict), "A context input must be an object")
    require((isinstance(entry.get("name"), str) and entry["name"]) or
            (isinstance(entry.get("field_path"), str) and isinstance(entry.get("locator"), dict)), "A context input needs its actual source anchor")
    path = entry.get("component_path", [])
    require(isinstance(path, list) and all(isinstance(item, str) or type(item) is int and item >= 0 for item in path), "Invalid context component path")
    kind = entry.get("container_kind")
    if kind is not None:
        require("value" not in entry and "value_encoding" not in entry, "A context container cannot masquerade as a scalar")
        if kind == "object":
            keys = entry.get("keys")
            require(isinstance(keys, list) and all(isinstance(key, str) for key in keys) and len(keys) == len(set(keys)), "Invalid context object layout")
        else:
            require(kind == "array" and type(entry.get("length")) is int and entry["length"] >= 0, "Invalid context array layout")
    else:
        require("value" in entry and "value_encoding" in entry, "A context value requires its encoding")
        _value(entry["value_encoding"], entry["value"])


def _validate_record(row, *, _json_decoded=False):
    require(isinstance(row, dict) and set(row) == TOP_KEYS, "Mapped v4 requires its exact 17 top-level fields")
    require(row["schema_version"] == SCHEMA_VERSION, "Unsupported mapped schema")
    uuid(row["run_id"])
    require(type(row["record_seq"]) is int and row["record_seq"] >= 0, "Invalid output sequence")
    for key in ("manufacturer", "profile_id", "profile_revision", "parser_version", "mapping_version"):
        require(isinstance(row[key], str) and row[key], "Missing mapping execution metadata")
    require(re.fullmatch(r"[1-9][0-9]*", row["profile_revision"]) is not None, "Invalid profile revision")
    require(len(row["profile_id"].split(".")) >= 4, "Invalid canonical profile ID")
    require(row["model"] is None or isinstance(row["model"], str), "Invalid aircraft model")
    require(row["platform"] in {"aircraft", "android", "ios"}, "Invalid platform")
    require(row["profile_id"].split(".")[2] == row["platform"], "The profile and source platform disagree")
    require(row["mapping_status"] in {"mapped", "partial", "unmapped", "error", "upstream_error"}, "Invalid mapping status")
    require(row["normalization"] is None, "This writer accepts mapping output before normalization")
    require(row["analysis_observations"] == [], "No analysis key catalog is registered")
    ref = row["record_ref"]
    require(isinstance(ref, dict) and set(ref) == REF_KEYS, "Invalid record reference")
    logical_id(ref["record_id"])
    require(type(ref["source_sequence"]) is int and ref["source_sequence"] >= 0, "Invalid source sequence")
    if ref["parent_record_id"] is not None:
        logical_id(ref["parent_record_id"])
        require(ref["parent_record_id"] != ref["record_id"], "A record cannot be its own parent")
    require(isinstance(ref["record_kind"], str) and ref["record_kind"], "Missing record kind")
    require(isinstance(ref["structure"], dict) and isinstance(ref["locator"], dict), "Invalid record structure or locator")
    require(ref["locator_space"] == "source" and ref["decoded"] is None and ref["decoder"] is None,
            "A verified external-decoder payload contract is required for decoded records")
    source = ref["source"]
    require(isinstance(source, dict) and set(source) == SOURCE_KEYS, "Invalid source reference")
    require(isinstance(source["source_file"], str) and source["source_file"], "Missing original source path")
    for name in ("source_sha256", "container_sha256", "member_sha256"):
        digest = source[name]
        require((digest is None and name != "source_sha256") or
                (isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest) is not None), "Invalid source SHA-256")
    for prefix in ("container", "member"):
        require((source[prefix + "_path"] is None) == (source[prefix + "_sha256"] is None), "Incomplete container/member provenance")
    snapshot = row["parsed_snapshot"]
    require(isinstance(snapshot, dict) and set(snapshot) == {"fields", "captures", "auxiliary", "context_inputs", "parse_status", "errors"},
            "Invalid complete parsed snapshot")
    require(snapshot["parse_status"] in {"ok", "partial", "error", "unsupported"}, "Invalid parse status")
    require(isinstance(snapshot["context_inputs"], list), "Context inputs must be an array")
    for entry in snapshot["context_inputs"]:
        _context(entry)
    markers = [entry for entry in snapshot["context_inputs"] if entry.get("name") == "value_codec_limits"]
    require(len(markers) <= 1, "Duplicate component limit declarations")
    limits = codec_limits(markers[0]["value"]) if markers else codec_limits()
    errors, all_issues = {}, {}
    for collection in (snapshot["errors"], row["issues"]):
        require(isinstance(collection, list), "Issues must be arrays")
        for item in collection:
            require(isinstance(item, dict) and ISSUE_KEYS <= item.keys(), "Invalid issue structure")
            logical_id(item["issue_id"])
            require(item["issue_id"] not in all_issues, "Duplicate issue ID")
            require(item["record_id"] == ref["record_id"], "An issue references a different record")
            require(item["severity"] in {"info", "warning", "error"} and isinstance(item["cause_issue_ids"], list), "Invalid issue severity or causes")
            if collection is row["issues"]:
                require(item["stage"] == "mapping" and item["code"] in MAPPING_CODES and
                        item["severity"] in MAPPING_CODES[item["code"]], "Unsupported mapping issue code, stage, or severity")
            all_issues[item["issue_id"]] = item
            if collection is snapshot["errors"]:
                errors[item["issue_id"]] = item
    for item in all_issues.values():
        require(all(cause in all_issues and cause != item["issue_id"] for cause in item["cause_issue_ids"]), "Unresolved issue cause")
    require((not errors and snapshot["parse_status"] == "ok") or
            (errors and snapshot["parse_status"] in {"partial", "error", "unsupported"}), "Parse status disagrees with the actual field errors")
    field_objects = set()
    for section in ("fields", "captures", "auxiliary"):
        require(isinstance(snapshot[section], list), "Snapshot sections must be arrays")
        for index, item in enumerate(snapshot[section]):
            _field(item, errors, field_ref=f"/parsed_snapshot/{section}/{index}", limits=limits)
            field_objects.add(id(item))
    uses_components = any(field.get("value_encoding") == "component_object"
                          for section in ("fields", "captures", "auxiliary") for field in snapshot[section])
    require(not uses_components or len(markers) == 1, "Component values require their execution limit declaration")
    _validate_observations(row, field_objects=field_objects, _json_decoded=_json_decoded)


def validate_record(row):
    _validate_record(row)


_BUILTIN_RECORD_VALIDATOR = validate_record
_BUILTIN_JSON_LOADS = json.loads
_BUILTIN_JSON_DECODER = json.JSONDecoder
_BUILTIN_JSON_INIT = json.JSONDecoder.__init__
_BUILTIN_JSON_DECODE = json.JSONDecoder.decode
_BUILTIN_JSON_RAW_DECODE = json.JSONDecoder.raw_decode
_BUILTIN_JSON_SCANNER = json.scanner.make_scanner
_BUILTIN_JSON_SCANSTRING = json.decoder.scanstring
_BUILTIN_JSON_OBJECT = json.decoder.JSONObject
_BUILTIN_JSON_ARRAY = json.decoder.JSONArray


def _validate_observations(row, *, field_objects, serialized_fields=None,
                           _validated_base=False, _json_decoded=False):
    """Check observations against this call's already verified snapshot objects."""
    ref, snapshot = row["record_ref"], row["parsed_snapshot"]
    require(isinstance(row["observations"], list), "Observations must be an array")
    seen = set()
    for item in row["observations"]:
        require(isinstance(item, dict) and {"observation_id", "common_field", "role", "mapping_condition_id", "mapping_rule_id",
            "mapping_status", "presence", "raw_type", "raw_value_encoding", "raw_value", "source_fields", "source_semantics", "context_refs"} <= item.keys(),
                "Incomplete mapping observation")
        logical_id(item["observation_id"])
        require(item["observation_id"] not in seen, "Duplicate observation ID")
        seen.add(item["observation_id"])
        require(item["common_field"] in COMMON_FIELDS, "Unregistered common key")
        require(item["mapping_status"] in {"mapped", "partial"}, "Invalid observation mapping status")
        require(isinstance(item["source_fields"], list) and item["source_fields"], "An observation needs actual source fields")
        require(isinstance(item["context_refs"], list), "Invalid condition references")
        for field in (*item["source_fields"], *item["context_refs"]):
            # In-memory observations reference the already validated snapshot objects.
            if id(field) not in field_objects:
                if serialized_fields is None:
                    serialized_fields = {canonical(source) for section in ("fields", "captures", "auxiliary")
                                         for source in snapshot[section]}
                require(canonical(field) in serialized_fields, "Observation source differs from the pre-mapping snapshot")
            require(field["field_status"] == "ok" and field.get("presence") in {"present", "explicit_null"}, "Unreadable or missing observation source")
        field = item["source_fields"][0]
        if item["raw_value_encoding"] == "component_object" and not component_envelope(item["raw_value"]):
            grouped_sources(item)
        else:
            require(canonical([item["presence"], item["raw_type"], item["raw_value_encoding"], item["raw_value"]]) ==
                    canonical([field["presence"], field["value_type"], field["value_encoding"], field["value"]]), "Observation changed the raw value or original type")
        require(isinstance(item["role"], str) and item["role"] and isinstance(item["source_semantics"], dict), "Invalid observation role or semantics")
        parts = row["profile_id"].split(".", 2)
        kind = ref["structure"].get("message_kind") or ref["record_kind"]
        condition = f"{parts[1]}.{parts[2]}.{kind}"
        require(item["mapping_condition_id"] == condition and
                (item["mapping_rule_id"] == condition + "." + item["common_field"] or
                 item["mapping_rule_id"].startswith(condition + "." + item["common_field"] + ".")), "Invalid mapping rule identity")
    require(bool(row["observations"]) == (row["mapping_status"] in {"mapped", "partial"}) or row["mapping_status"] == "error",
            "Observations and mapping status disagree")
    if not _json_decoded:
        # Only a caller-owned base verified in this synchronous call may be shared.
        canonical(row["observations"] if _validated_base else row)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "Duplicate JSON object key")
        result[key] = value
    return result


_BUILTIN_UNIQUE = _unique


def _builtin_decoder():
    return (json.loads is _BUILTIN_JSON_LOADS and json.JSONDecoder is _BUILTIN_JSON_DECODER
            and json.JSONDecoder.__init__ is _BUILTIN_JSON_INIT
            and json.JSONDecoder.decode is _BUILTIN_JSON_DECODE
            and json.JSONDecoder.raw_decode is _BUILTIN_JSON_RAW_DECODE
            and json.scanner.make_scanner is _BUILTIN_JSON_SCANNER
            and json.decoder.scanstring is _BUILTIN_JSON_SCANSTRING
            and json.decoder.JSONObject is _BUILTIN_JSON_OBJECT
            and json.decoder.JSONArray is _BUILTIN_JSON_ARRAY
            and _unique is _BUILTIN_UNIQUE)


def _decode_and_validate(line, stack_depth):
    """Validate fresh JSON within this call; no mutable-row receipt escapes."""
    finite = True
    builtin_decoder = _builtin_decoder()
    def number(token):
        nonlocal finite
        value = float(token)
        finite &= math.isfinite(value)
        return value
    options = {"parse_float": number} if builtin_decoder else {}
    row = json.loads(line.decode("utf-8"), object_pairs_hook=_unique, **options,
                     parse_constant=lambda value: (_ for _ in ()).throw(ValueError("Non-finite JSON token")))
    # Count punctuation even inside strings: this overestimates nesting safely.
    # Deep/custom decodes retain canonical's original resource/error behavior.
    shallow = line.count(b"{") + line.count(b"[") < max(
        0, (sys.getrecursionlimit() - stack_depth - 64) // 4)
    if (finite and shallow and builtin_decoder and _builtin_decoder()
            and validate_record is _BUILTIN_RECORD_VALIDATOR):
        _validate_record(row, _json_decoded=True)
    else:
        validate_record(row)
    return row


def validate_jsonl(path, *, _on_record=None):
    digest, size, count = hashlib.sha256(), 0, 0
    mapping, parsing, identities = Counter(), Counter(), {}
    execution = None
    frame, stack_depth = sys._getframe(), 0
    while frame is not None:
        stack_depth += 1
        frame = frame.f_back
    with Path(path).open("rb") as stream:
        for line in stream:
            require(line.endswith(b"\n") and not line.startswith(b"\xef\xbb\xbf"), "A JSONL record must be complete UTF-8 without BOM")
            require(line.strip(), "Empty JSONL lines are forbidden")
            row = _decode_and_validate(line, stack_depth)
            require(row["record_seq"] == count, "Output record sequence must be contiguous from zero")
            current = tuple(row[key] for key in ("run_id", "manufacturer", "platform", "parser_version", "mapping_version"))
            require(execution is None or execution == current, "A mapped bundle cannot mix output executions")
            execution = current
            ref = row["record_ref"]
            require(ref["record_id"] not in identities, "Duplicate record identity")
            scope = canonical([ref["source"], ref["snapshot_id"], ref["snapshot"]])
            if ref["parent_record_id"]:
                require(identities.get(ref["parent_record_id"]) == scope, "Parent is missing or belongs to another source/snapshot")
            identities[ref["record_id"]] = scope
            mapping[row["mapping_status"]] += 1
            parsing[row["parsed_snapshot"]["parse_status"]] += 1
            digest.update(line)
            size += len(line)
            if _on_record is not None:
                _on_record(count, ref["record_id"])
            count += 1
    return {"sha256": digest.hexdigest(), "size_bytes": size, "record_count": count,
            "record_seq_first": 0 if count else None, "record_seq_last": count - 1 if count else None,
            "mapping_status_counts": dict(mapping), "parse_status_counts": dict(parsing)}
