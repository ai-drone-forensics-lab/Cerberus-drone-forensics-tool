"""Map a FIMI record to cerberus.mapped.v4."""

from base64 import b64encode
from collections import defaultdict
from collections.abc import Mapping
from datetime import date, datetime
from functools import lru_cache
from hashlib import sha256
import json
from math import isfinite
from pathlib import PurePosixPath
import re

from cerberus_engine.parsing.models import ParsedRecord

from plugins.fimi_x8_se.mapping.rules import BOX_LAYOUTS, HELD_FIELDS, MAPPING_VERSION, MOBILE_LAYOUTS, PROFILE_PREFIX, RECORD_KINDS, RULES


SCHEMA_VERSION = "cerberus.mapped.v4"
_SAFE_INTEGER = 2**53 - 1
_SOURCE_FIELDS = (
    "source_file", "source_sha256", "container_path", "container_sha256", "member_path", "member_sha256",
)
_NATIVE_UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_EXIF_CAPTURE_TIME = re.compile(r"[0-9]{4}:[0-9]{2}:[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}")
_PLAYBACK_PROFILES = {"playback", "playback_mapped", "playback_encrypted"}
_IOS_SDK_PROFILES = {
    ".setting": {"setting", "setting_json", "setting_encrypted"},
    ".fc": {"additional_log", "additional_log_encrypted"},
    ".relay": {"additional_log", "additional_log_encrypted"},
    ".ar1002": {"additional_log", "additional_log_encrypted"},
}
_STATES = {"present": "present", "null": "explicit_null", "absent": "missing", "unreadable": "missing"}
_BYTE_ORDERS = {" le": "little", " be": "big"}
_TYPE_ALIASES = {
    "str": "string", "text": "string", "ascii": "string", "utf8": "string", "utf-8": "string",
    "f32": "float32", "f64": "float64", "rational[]": "rational_array", "rational[3]": "rational_array",
    "tuple": "array", "list": "array",
    "uint32 rational[3]": "rational_array", "uint32 rational": "rational",
    **{f"i{size}": f"int{size}" for size in (8, 16, 32, 64)},
    **{f"u{size}": f"uint{size}" for size in (8, 16, 32, 64)},
}
_RULE_PREFIXES = {
    (profile, row): f"{MAPPING_VERSION}.{profile}.{sha256(row.encode('utf-8')).hexdigest()[:12]}"
    for profile, layouts in RULES.items() for row in layouts
}


class UnavailableFloatBits(ValueError):
    """A non-finite value without verified source bits."""


def _raw_bytes(context):
    raw = context.get("raw_bytes")
    if isinstance(raw, bytes):
        return raw
    raw_hex = context.get("raw_hex")
    if isinstance(raw_hex, str):
        try:
            return bytes.fromhex(raw_hex)
        except ValueError:
            return None
    return None


def _encode(value, *, bits=None, byte_order=None):
    """Encode values that JSON cannot represent natively."""
    kind = type(value)
    if kind is str or kind is bool or value is None:
        return "native", value
    if kind is int:
        return ("int_decimal", str(value)) if abs(value) > _SAFE_INTEGER else ("native", value)
    if kind is float:
        if isfinite(value):
            return "native", value
        if not isinstance(bits, bytes) or len(bits) not in (4, 8):
            raise UnavailableFloatBits("Non-finite float has no original IEEE 754 bits.")
        return "ieee754_bits", {"hex": bits.hex(), "byte_order": byte_order}
    if isinstance(value, bytes):
        return "binary_base64", b64encode(value).decode("ascii")
    if isinstance(value, date):
        return "native", value.isoformat()
    if isinstance(value, Mapping):
        encoded = {key: _encode(item) for key, item in value.items()}
        if all(kind == "native" for kind, _ in encoded.values()):
            return "native", {key: item for key, (_, item) in encoded.items()}
        return "component_object", {key: _component(kind, item) for key, (kind, item) in encoded.items()}
    if isinstance(value, (tuple, list)):
        encoded = [_encode(item) for item in value]
        if all(kind == "native" for kind, _ in encoded):
            return "native", [item for _, item in encoded]
        return "component_object", [_component(kind, item) for kind, item in encoded]
    return "native", value


def _component(encoding, value):
    return value if encoding == "native" else {"value_encoding": encoding, "value": value}


def _metadata(value):
    kind = type(value)
    if kind is str or kind is bool or value is None:
        return value
    if kind is int and abs(value) <= _SAFE_INTEGER:
        return value
    if isinstance(value, Mapping):
        return {key: _metadata(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_metadata(item) for item in value]
    return _component(*_encode(value))


def _copy_json(value):
    """Copy JSON containers and reuse immutable values."""
    kind = type(value)
    if kind is dict:
        return {key: _copy_json(item) for key, item in value.items()}
    if kind is list:
        return [_copy_json(item) for item in value]
    return value


def _locator(value):
    location = _metadata(value)
    for name in ("offset", "length"):
        if f"byte_{name}" in location:
            location.setdefault(name, location[f"byte_{name}"])
    return location


def _linked_original(provenance, context, source, location):
    file_ref = source.get("file_entry_id") or provenance.get("original_file_ref")
    input_ref = source.get("input_source_id") or provenance.get("original_input_ref")
    path = source.get("source_file")

    def matches_source(original):
        if (not isinstance(original, Mapping) or not file_ref or not path or original.get("file_entry_id") != file_ref
                or original.get("path") != path or (input_ref and original.get("source_input_ref", input_ref) != input_ref)):
            return False
        offset, length = original.get("offset"), original.get("length")
        entry_name, occurrence = original.get("entry_name"), original.get("entry_occurrence")
        return ((type(offset) is int and offset >= 0 and type(length) is int and length > 0)
                or (isinstance(entry_name, str) and bool(entry_name) and type(occurrence) is int and occurrence >= 0))

    original = context.get("original_locator")
    if matches_source(original):
        return original
    if not all(type(location.get(key)) is int for key in ("offset", "length")):
        return None
    candidates = [
        item["original"] for item in provenance.get("record_locations", ())
        if isinstance(item, Mapping) and item.get("offset") == location["offset"]
        and item.get("length") == location["length"] and matches_source(item.get("original"))
    ]
    return candidates[0] if len(candidates) == 1 else None


def _reference(record):
    provenance = record.provenance
    context = record.context
    registered = provenance.get("registered_file", {})
    from_decoded = record.locator_space in {"decoded", "decoded_output"}
    origin = provenance.get("source", {})
    source = {key: _metadata(origin.get(key)) for key in _SOURCE_FIELDS}
    location_file_ref = str(record.file_ref)
    location_input_ref = str(record.input_source_id)
    location = {**_locator(record.locator), "file_entry_id": location_file_ref,
                "source_input_ref": location_input_ref}
    decoded = None
    decoder = None
    locator_space = "source"
    local_sequence = record.source_sequence
    structure = _metadata(context.get("structure", {}))

    if from_decoded:
        locator_space = "decoded"
        derived = provenance.get("decoded", {})
        decoded = {
            "output_file": derived.get("output_file") or registered.get("path"),
            "output_sha256": derived.get("output_sha256") or registered.get("sha256"),
            "locator": location,
        }
        if provenance.get("internal_decoding") is True:
            decoded["locator"] = {
                key: value for key, value in location.items() if key != "file_entry_id"
            }
            decoded["locator"].update(source_file_ref=location_file_ref,
                                      derived_stream_id=decoded["output_sha256"])
        tool = provenance.get("decoder", {})
        name = tool.get("name") or tool.get("tool") or provenance.get("tool_id")
        version = tool.get("version") or provenance.get("tool_version")
        if name is not None or version is not None:
            decoder = {"name": name, "version": version}
        structure["decoded_source_sequence"] = record.source_sequence
        original_locator = _linked_original(provenance, context, origin, location)
        original_sequence = context.get("original_record_index")
        if original_sequence is None and original_locator:
            original_sequence = original_locator.get("source_sequence")
        if isinstance(original_locator, Mapping) and original_locator and source["source_file"] and source["source_sha256"]:
            original_file_ref = origin.get("file_entry_id") or provenance.get("original_file_ref")
            original_input_ref = origin.get("input_source_id") or provenance.get("original_input_ref")
            location = _locator(original_locator)
            if original_file_ref:
                location.setdefault("file_entry_id", original_file_ref)
            if original_input_ref:
                location.setdefault("source_input_ref", original_input_ref)
            locator_space = "source"
        if locator_space == "source" and type(original_sequence) is int and original_sequence >= 0:
            local_sequence = original_sequence
        else:
            local_sequence = None
            structure["source_sequence_space"] = "decoded"
    else:
        source["source_file"] = source["source_file"] or registered.get("path")
        source["source_sha256"] = source["source_sha256"] or registered.get("sha256")

    if locator_space == "source" and source["source_file"] and source["source_sha256"]:
        identity_source = {
            "source": source["source_file"], "sha256": source["source_sha256"],
            "container": source["container_sha256"], "member": source["member_path"],
        }
    else:
        identity_source = {
            "source": decoded["output_file"] if decoded else source["source_file"],
            "sha256": decoded["output_sha256"] if decoded else source["source_sha256"],
            "file_entry_id": location_file_ref,
        }
    record_id = _record_id(identity_source, location)
    parent_id = None
    if record.parent_record_id is not None and record.parent_locator and not from_decoded:
        parent_location = {**_locator(record.parent_locator), "file_entry_id": location_file_ref,
                           "source_input_ref": location_input_ref}
        parent_id = _record_id(identity_source, parent_location)
    return {
        "record_id": record_id, "source_sequence": local_sequence, "parent_record_id": parent_id,
        "record_kind": record.record_kind, "structure": structure, "source": source,
        "decoded": decoded, "decoder": decoder, "locator_space": locator_space, "locator": location,
        "session_id": context.get("session_id"), "boot_id": context.get("boot_id"),
        "schema_hash": context.get("schema_hash"), "snapshot_id": context.get("snapshot_id"),
        "snapshot": _metadata(context.get("snapshot")),
    }


def _original_file_path(reference):
    source = reference["source"]
    path = source["source_file"]
    if reference["locator_space"] == "source" and path and source["source_sha256"]:
        return PurePosixPath(path.replace("\\", "/"))
    return None


@lru_cache(maxsize=1024)
def _path_session_id(source_path, profile):
    path = PurePosixPath(source_path.replace("\\", "/"))
    if not _NATIVE_UUID.fullmatch(path.parent.name):
        return None
    platform, kind = profile.split(".", 1)
    if kind in _PLAYBACK_PROFILES and path.suffix.casefold() == ".playback":
        if (platform == "android" and path.parts[-6:-3] == ("cache", "FimiLogger", "X8SE2022")
                and path.parts[-3].startswith("flightPlayback-") and path.parts[-3] != "flightPlayback-"):
            return path.parent.name
        if platform == "ios" and path.parts[-6:-3] == ("Documents", "UAVX8", "FlightRecord"):
            return path.parent.name
    if (platform == "ios" and kind in _IOS_SDK_PROFILES.get(path.suffix.casefold(), ())
            and path.parts[-6:-3] == ("Documents", "UAVX8SDK", "FlightLog")
            and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", path.parts[-3])):
        return path.parent.name
    return None


def _record_id(source, locator):
    scope = (locator.get("source_input_ref"), locator.get("file_entry_id"))
    offset, length = locator.get("offset"), locator.get("length")
    entry_name, entry_occurrence = locator.get("entry_name"), locator.get("entry_occurrence")
    if type(offset) is int and type(length) is int:
        position = ("byte_range", offset, length)
    elif isinstance(entry_name, str) and type(entry_occurrence) is int:
        position = ("xml_entry", entry_name, entry_occurrence)
    else:
        position = locator
    key = json.dumps([source, scope, position], sort_keys=True, ensure_ascii=False,
                     separators=(",", ":"), allow_nan=False)
    return "fimi.record." + sha256(key.encode("utf-8")).hexdigest()


def _issue(record_id, stage, code, severity, message, *, field=None, rule_id=None, causes=(), index=0):
    field = field or {}
    problem = {
        "issue_id": f"{record_id}.{stage}.{index}", "stage": stage, "code": code, "severity": severity,
        "message": message, "record_id": record_id, "field_path": field.get("field_path"),
        "locator": _copy_json(field.get("locator")), "rule_id": rule_id, "cause_issue_ids": list(causes),
    }
    for key in ("parent_ref", "array_index"):
        if key in field:
            problem[key] = _copy_json(field[key])
    return problem


def _field_snapshot(field, errors, record_id, locator_space):
    context = field.context
    locator = _locator(field.locator)
    if locator and locator_space in {"decoded", "decoded_output"}:
        locator["locator_space"] = "decoded"
    semantics = _metadata(context["source_semantics"]) if "source_semantics" in context else {}
    if field.occurrence:
        locator.setdefault("occurrence", field.occurrence)
    raw = _raw_bytes(context)
    byte_order = context.get("byte_order")
    if raw is not None:
        if byte_order is None:
            byte_order = _BYTE_ORDERS.get(field.data_type[-3:].casefold())
        semantics["raw_bytes_base64"] = b64encode(raw).decode("ascii")
        if byte_order:
            semantics.setdefault("byte_order", byte_order)
    result = {
        "field_path": field.field_path, "value_type": field.data_type, "field_status": "ok",
        "presence": _STATES[field.value_state], "locator": locator or None, "source_semantics": semantics,
    }
    for key in ("parent_ref", "array_index"):
        if key in context or key in locator:
            result[key] = _metadata(context.get(key, locator.get(key)))
    if "parent_ref" not in result and context.get("parent_locator"):
        result["parent_ref"] = _metadata(context["parent_locator"])
    if "array_index" not in result and type(context.get("element_index")) is int:
        result["array_index"] = context["element_index"]

    if "raw_number_lexeme" in context:
        semantics["raw_number_lexeme"] = context["raw_number_lexeme"]
    if "unreadable_value" in context:
        semantics["unreadable_source"] = _metadata(context["unreadable_value"])

    diagnostic = field.diagnostic
    reported_duplicate = diagnostic is not None and diagnostic.code == "duplicate_key"
    duplicate = context.get("duplicate_key") or reported_duplicate
    if duplicate and not reported_duplicate:
        errors.append(_issue(record_id, "parsing", "duplicate_key", "error",
                             "The raw object contains repeated occurrences of this key.",
                             field=result, index=len(errors)))
        result.update(field_status="error", error_refs=[errors[-1]["issue_id"]])
    elif not duplicate and field.value_state in {"present", "null"}:
        try:
            if field.value_encoding == "external_ref" and field.value_state == "present":
                encoding, value = "external_ref", _metadata(field.value)
            else:
                encoding, value = _encode(field.value, bits=raw, byte_order=byte_order)
        except UnavailableFloatBits as exc:
            errors.append(_issue(record_id, "parsing", "FLOAT_BITS_UNAVAILABLE", "error", str(exc),
                                 field=result, index=len(errors)))
            result.update(field_status="error", error_refs=[errors[-1]["issue_id"]])
        else:
            result.update(value_encoding=encoding, value=value)
    if diagnostic is not None:
        error = _issue(record_id, "parsing", diagnostic.code, diagnostic.severity, diagnostic.message,
                       field=result, index=len(errors))
        if diagnostic.locator:
            error["locator"] = _locator(diagnostic.locator)
            if locator_space in {"decoded", "decoded_output"}:
                error["locator"]["locator_space"] = "decoded"
        errors.append(error)
        if field.value_state == "unreadable" or duplicate:
            result["field_status"] = "error"
            result.setdefault("error_refs", []).append(error["issue_id"])
    return result


def _snapshot(record, record_id):
    context = record.context
    parse_status = context.get("parse_status", "ok")
    snapshot = {
        "fields": [], "captures": [], "auxiliary": [], "parse_status": parse_status, "errors": [],
        "context_inputs": _metadata(context.get("context_inputs", ())),
    }
    errors = snapshot["errors"]
    for field in record.fields:
        section = field.context.get("snapshot_section", "fields")
        if section not in {"fields", "captures", "auxiliary"}:
            raise ValueError(f"Unknown FIMI snapshot section {section!r}.")
        snapshot[section].append(_field_snapshot(field, errors, record_id, record.locator_space))
    for diagnostic in context.get("parse_errors", context.get("issues", ())):
        if not isinstance(diagnostic, Mapping):
            raise ValueError("FIMI record diagnostics must be mappings.")
        locator = _locator(diagnostic.get("locator") or record.locator)
        if record.locator_space in {"decoded", "decoded_output"}:
            locator["locator_space"] = "decoded"
        errors.append(_issue(
            record_id, "parsing", diagnostic.get("code", "PARSE_DIAGNOSTIC"),
            diagnostic.get("severity", "error"), diagnostic.get("message", "FIMI parser diagnostic."),
            field={"field_path": diagnostic.get("field_path"), "locator": locator},
            index=len(errors),
        ))
    if parse_status not in {"ok", "partial", "error", "unsupported"}:
        raise ValueError(f"Unknown FIMI parse status {parse_status!r}.")
    if parse_status == "ok" and any(error["severity"] == "error" for error in errors):
        snapshot["parse_status"] = "partial"
    return snapshot


@lru_cache(maxsize=128)
def _value_kind(label):
    normalized = re.sub(r"(?:\s*(?:le|be|little endian|big endian))$", "", label.strip().casefold())
    return _TYPE_ALIASES.get(normalized, normalized)


def _valid_type(field, expected):
    value = field.get("value")
    kind = _value_kind(field["value_type"])
    if expected == "string":
        return kind == "string" and isinstance(value, str)
    if expected == "rational_array":
        return kind in {"rational_array", "array"} and isinstance(value, list)
    if expected == "rational":
        return kind == "rational" and isinstance(value, dict)
    if expected.startswith("float"):
        return kind == expected and (type(value) is float or field["value_encoding"] == "ieee754_bits")
    return kind == expected and type(value) is int


def _group_key(field):
    parent, index = field.get("parent_ref"), field.get("array_index")
    if parent is None and index is None:
        return None
    return json.dumps([parent, index],
                      sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _components(fields, rule):
    if len(rule.inputs) == 1:
        name, kind = rule.inputs[0]
        return ((kind, (field,)) for field in fields.get(name, ()))
    groups = defaultdict(lambda: defaultdict(list))
    for name, _ in rule.inputs:
        for field in fields.get(name, ()):
            groups[_group_key(field)][name].append(field)
    return ((None, tuple(members.get(name, []) for name, _ in rule.inputs)) for members in groups.values())


def _layout_evidence_matches(structure, profile, platform, fields):
    """Check the parser metadata against the profile's layout."""
    expected_profile = f"{PROFILE_PREFIX}.{profile}"
    if (structure.get("platform", platform) != platform
            or structure.get("format_profile", expected_profile) != expected_profile):
        return False
    row = structure["record_structure"]
    if row in BOX_LAYOUTS:
        frame_type, frame_length = BOX_LAYOUTS[row]
        return (structure.get("frame_type", frame_type) == frame_type
                and structure.get("frame_length", frame_length) == frame_length
                and structure.get("checksum_status", "verified") == "verified")
    if row not in MOBILE_LAYOUTS:
        return True
    group, message, body_length = MOBILE_LAYOUTS[row]
    for name, expected in (("group", group), ("message", message)):
        parsed = fields.get(name, ())
        if parsed and (len(parsed) != 1 or parsed[0]["field_status"] != "ok"
                       or not _valid_type(parsed[0], "uint8") or parsed[0]["value"] != expected):
            return False
    if body_length is not None and "body_locator" in structure:
        locator = structure["body_locator"]
        if not isinstance(locator, Mapping):
            return False
        length = locator.get("length", locator.get("byte_length", locator.get("relative_byte_length")))
        if length != body_length:
            return False
    return True


def _valid_mode_source(value, read_file_ref):
    return (
        isinstance(value, Mapping) and value.get("file_entry_id") == read_file_ref
        and isinstance(value.get("path"), str) and bool(value["path"])
        and type(value.get("offset")) is int and value["offset"] >= 0
        and type(value.get("length")) is int and value["length"] > 0
        and value.get("field") == "mode"
    )


def _condition(rule, record_ref, platform, fields):
    if rule.condition == 'email_address':
        values = fields.get(rule.inputs[0][0], ())
        if len(values) != 1:
            return False
        value = values[0].get('value')
        return (isinstance(value, str) and value.count('@') == 1 and all(value.split('@'))
                and not any(c.isspace() for c in value))
    if rule.condition == "positive_install_version":
        versions = fields.get("install_version_code", ())
        if len(versions) != 1:
            return False
        field, = versions
        value = field.get("value")
        return (field["field_status"] == "ok" and field.get("value_encoding") == "native"
                and type(value) is int and 0 < value < 2**31)
    if rule.condition == "mode1":
        structure = record_ref["structure"]
        sources = structure.get("rc_mode_sources")
        read_location = record_ref["decoded"]["locator"] if record_ref["decoded"] else record_ref["locator"]
        read_file_ref = read_location.get("file_entry_id", read_location.get("source_file_ref"))
        return (
            structure.get("rc_axis_profile") == f"{platform}-mode1" and isinstance(sources, list)
            and bool(sources) and isinstance(read_file_ref, str) and bool(read_file_ref)
            and all(_valid_mode_source(source, read_file_ref) for source in sources)
        )
    if rule.condition in ("jpeg", "original_still_jpeg"):
        formats = fields.get("형식", ())
        if (len(formats) != 1 or formats[0]["field_status"] != "ok"
                or formats[0].get("value") not in ("JPEG", "jpeg")):
            return False
        if rule.condition == "original_still_jpeg":
            extensions = fields.get("확장자", ())
            if (record_ref["structure"].get("auxiliary_role") or len(extensions) != 1
                    or extensions[0]["field_status"] != "ok"
                    or not isinstance(extensions[0].get("value"), str)
                    or extensions[0]["value"].casefold() not in (".jpg", ".jpeg")):
                return False
            dates = fields.get("Exif.DateTimeOriginal", ())
            if len(dates) != 1 or dates[0]["field_status"] != "ok":
                return False
            value = dates[0].get("value")
            if not isinstance(value, str) or not _EXIF_CAPTURE_TIME.fullmatch(value):
                return False
            try:
                datetime.strptime(value, "%Y:%m:%d %H:%M:%S")
            except ValueError:
                return False
    return True


def _observation(record_ref, rule, rule_id, fields, index, context_refs):
    first = fields[0]
    multiple = len(fields) > 1
    if not multiple:
        encoding, value, value_type = first["value_encoding"], first["value"], first["value_type"]
        semantics = _copy_json(first["source_semantics"])
    else:
        encodings = [(field["value_encoding"], field["value"]) for field in fields]
        encoding = "native" if all(kind == "native" for kind, _ in encodings) else "component_object"
        value = [_component(kind, item) for kind, item in encodings]
        value_type = "array"
        semantics = {}
    return {
        "observation_id": f"{record_ref['record_id']}.obs.{index}", "common_field": rule.common_field,
        "role": rule.role or f"{record_ref['record_kind']}.{rule.common_field}", "mapping_rule_id": rule_id,
        "mapping_condition_id": f"{rule_id}.{rule.condition or 'verified_structure'}", "mapping_status": "mapped",
        "presence": first["presence"], "raw_type": value_type, "raw_value_encoding": encoding,
        "raw_value": _copy_json(value), "source_fields": [_copy_json(field) for field in fields],
        "source_semantics": semantics,
        "context_refs": list(context_refs),
    }


def _map_fields(record_ref, snapshot, profile, platform):
    indexed = defaultdict(list)
    for section in ("fields", "captures", "auxiliary"):
        for field in snapshot[section]:
            indexed[field["field_path"]].append(field)
    record_id = record_ref["record_id"]
    structure = record_ref["structure"]
    rules = RULES.get(profile, {}).get(structure.get("record_structure"), ())
    observations = []
    issues = []

    def add_issue(code, severity, message, *, field=None, rule_id=None, causes=()):
        issues.append(_issue(record_id, "mapping", code, severity, message, field=field, rule_id=rule_id,
                             causes=causes, index=len(issues)))

    for field_path, message in HELD_FIELDS.items():
        for field in indexed.get(field_path, ()):
            add_issue("MAPPING_HELD", "info", message, field=field)

    row = structure.get("record_structure")
    if rules and record_ref["record_kind"] != RECORD_KINDS[row]:
        add_issue("RECORD_KIND_MISMATCH", "warning", "The record kind does not match the selected layout.")
        return observations, issues

    if not rules:
        return observations, issues
    if not _layout_evidence_matches(structure, profile, platform, indexed):
        add_issue("RECORD_LAYOUT_MISMATCH", "warning", "The parsed structure contradicts the selected layout.",
                  field={"locator": record_ref["locator"]})
        return observations, issues

    rule_prefix = _RULE_PREFIXES[profile, row]
    rc_context_refs = ()
    if structure.get("rc_mode_sources"):
        rc_context_refs = tuple(item["context_id"] for item in snapshot["context_inputs"]
                                if isinstance(item, Mapping) and item.get("kind") == "rc_axis_profile"
                                and isinstance(item.get("context_id"), str) and item["context_id"]
                                and item.get("evidence_refs") == structure["rc_mode_sources"])
    conditions = {}
    for rule in rules:
        rule_id = f"{rule_prefix}.{rule.common_field}"
        condition = rule.condition
        # Email predicates depend on the rule's input, unlike the shared mode-1 proof.
        condition_key = (condition, rule.inputs) if condition == 'email_address' else condition
        if condition is not None and condition_key not in conditions:
            conditions[condition_key] = _condition(rule, record_ref, platform, indexed)
        if condition is not None and not conditions[condition_key]:
            if rule.condition == "mode1":
                for field in indexed.get(rule.inputs[0][0], ()):
                    add_issue("RC_MODE_UNCONFIRMED", "warning", "No verified mode-1 axis evidence for this field.",
                              field=field, rule_id=rule_id)
            elif rule.condition == "positive_install_version":
                for field in indexed.get("install_version_code", ()):
                    add_issue("INSTALL_VERSION_CODE_UNCONFIRMED", "info",
                              "The cached version code is not a unique positive Android versionCode.",
                              field=field, rule_id=rule_id)
            continue
        for scalar_type, candidates in _components(indexed, rule):
            if scalar_type is not None:
                fields = list(candidates)
            elif any(len(items) != 1 for items in candidates):
                group_member = next(items[0] for items in candidates if items)
                for (name, _), items in zip(rule.inputs, candidates, strict=True):
                    if len(items) != 1:
                        missing = {"field_path": name, **{
                            key: group_member[key] for key in ("parent_ref", "array_index") if key in group_member
                        }}
                        add_issue("COMPONENT_MISSING" if not items else "COMPONENT_AMBIGUOUS", "warning",
                                  f"The mapped group needs one {name} from the same source object.",
                                  field=items[0] if items else missing, rule_id=rule_id)
                continue
            else:
                fields = [items[0] for items in candidates]
            invalid = False
            for field, (_, expected) in zip(fields, rule.inputs, strict=True):
                if field["field_status"] == "error":
                    add_issue("SOURCE_FIELD_UNREADABLE", "warning", "The selected source field could not be read.",
                              field=field, rule_id=rule_id, causes=field.get("error_refs", ()))
                elif field["presence"] == "missing":
                    add_issue("SOURCE_FIELD_MISSING", "warning", "The source field was absent.",
                              field=field, rule_id=rule_id)
                elif field["presence"] == "explicit_null":
                    add_issue("SOURCE_NULL_UNMAPPED", "warning",
                              "The original null is preserved but this rule requires a typed source value.",
                              field=field, rule_id=rule_id)
                elif field["value_encoding"] == "ieee754_bits":
                    add_issue("SOURCE_NONFINITE", "warning", "The original bits encode a non-finite number.",
                              field=field, rule_id=rule_id)
                elif field["value_encoding"] == "external_ref" or not _valid_type(field, expected):
                    add_issue("SOURCE_TYPE_MISMATCH", "warning", f"The mapping requires {expected}.",
                              field=field, rule_id=rule_id)
                else:
                    continue
                invalid = True
            if not invalid:
                context_refs = rc_context_refs if condition == "mode1" else ()
                observations.append(_observation(record_ref, rule, rule_id, fields, len(observations), context_refs))
    return observations, issues


def map_record(record: ParsedRecord, *, run_id: str, record_seq: int) -> dict:
    """Snapshot the parser record and map fields from a verified layout."""
    if not isinstance(run_id, str) or not run_id or type(record_seq) is not int or record_seq < 0:
        raise ValueError("A mapping run ID and a nonnegative record sequence are required.")
    execution = record.execution
    prefix = PROFILE_PREFIX + "."
    if execution is None or not execution.profile_id.startswith(prefix):
        raise ValueError("A verified FIMI parser execution is required.")
    profile = execution.profile_id.removeprefix(prefix)
    registered_platform = profile.partition(".")[0]
    platform = record.platform or registered_platform
    if platform not in {"aircraft", "android", "ios"} or platform != registered_platform:
        raise ValueError("The source platform must match the selected FIMI profile.")
    if type(record.source_sequence) is not int or record.source_sequence < 0:
        raise ValueError("A nonnegative original record sequence is required.")

    reference = _reference(record)
    source = reference["source"]
    if (platform != "aircraft" and reference["session_id"] is None and execution.profile_revision == "1"
            and profile in RULES and reference["locator_space"] == "source"
            and source["source_file"] and source["source_sha256"]):
        reference["session_id"] = _path_session_id(source["source_file"], profile)
    record_id = reference["record_id"]
    snapshot = _snapshot(record, record_id)
    observations = []
    issues = []
    if snapshot["parse_status"] in {"error", "unsupported"}:
        status = "upstream_error"
        issues.append(_issue(record_id, "mapping", "PARSING_BLOCKED_MAPPING", "info",
                             "The parser did not confirm this record layout.",
                             causes=[item["issue_id"] for item in snapshot["errors"]]))
    elif execution.profile_revision != "1" or profile not in RULES:
        status = "unmapped"
        issues.append(_issue(record_id, "mapping", "PROFILE_UNMAPPED", "info",
                             "No mapping definition is registered for this profile revision."))
    else:
        observations, issues = _map_fields(reference, snapshot, profile, platform)
        if observations:
            status = ("partial" if snapshot["parse_status"] == "partial"
                      or any(issue["severity"] != "info" for issue in issues) else "mapped")
        else:
            status = "unmapped"
    if reference["source_sequence"] is None:
        issues.append(_issue(
            record_id, "mapping", "SOURCE_SEQUENCE_UNCONFIRMED", "warning",
            "The record number is scoped to the decoded representation. The original record order is unconfirmed.",
            field={"locator": reference["decoded"]["locator"]}, index=len(issues),
        ))
        if status == "mapped":
            status = "partial"

    return {
        "schema_version": SCHEMA_VERSION, "run_id": run_id, "record_seq": record_seq,
        "manufacturer": execution.manufacturer or "FIMI", "model": execution.model, "platform": platform,
        "profile_id": execution.profile_id, "profile_revision": execution.profile_revision,
        "parser_version": execution.parser_ruleset_version, "mapping_version": MAPPING_VERSION,
        "record_ref": reference, "parsed_snapshot": snapshot, "observations": observations,
        "analysis_observations": [], "mapping_status": status, "issues": issues, "normalization": None,
    }
