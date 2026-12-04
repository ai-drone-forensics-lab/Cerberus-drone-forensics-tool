"""Versioned, manufacturer-independent observation metadata for Common rows."""

import json
from math import isfinite
from pathlib import Path
from uuid import UUID

VERSION = "common.observations.v1"
KEY = "common_observations"
AXES = ("control_aileron", "control_elevator", "control_throttle", "control_rudder")
SEMANTICS = frozenset(
    ["flight.mode." + v for v in ("normal", "follow", "return", "auto_takeoff", "auto_land")]
    + [
        "flight.phase." + v
        for v in ("preflight", "takeoff", "airborne", "landing", "landed", "ground")
    ]
    + ["tracking." + v for v in ("enabled", "disabled", "target_present", "target_absent")]
)
SCHEMA = json.loads(
    Path(__file__).with_name("observations-v1.schema.json").read_text(encoding="utf8")
)


def _check(value, schema, path):
    if "$ref" in schema:
        return _check(value, SCHEMA["$defs"][schema["$ref"].split("/")[-1]], path)
    expected = schema.get("type")
    types = expected if isinstance(expected, list) else [expected]
    matches = {
        "object": isinstance(value, dict),
        "array": isinstance(value, list),
        "string": isinstance(value, str),
        "null": value is None,
        "number": type(value) in (int, float) and isfinite(value),
        "integer": type(value) is int,
        "boolean": type(value) is bool,
    }
    if expected is not None and not any(matches.get(t, False) for t in types):
        raise ValueError(f"{path}: expected {expected}")
    if "const" in schema and value != schema["const"]:
        raise ValueError(f"{path}: unsupported constant")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{path}: unsupported value")
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        if set(schema.get("required", ())) - value.keys():
            raise ValueError(f"{path}: missing required fields")
        if schema.get("additionalProperties") is False and value.keys() - properties.keys():
            raise ValueError(f"{path}: unknown fields")
        if len(value) < schema.get("minProperties", 0):
            raise ValueError(f"{path}: empty object")
        for key, item in value.items():
            if key in properties:
                _check(item, properties[key], path + "." + key)
    elif isinstance(value, list):
        if not schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", float("inf")):
            raise ValueError(f"{path}: invalid array length")
        if schema.get("uniqueItems") and len({json.dumps(v, sort_keys=True) for v in value}) != len(
            value
        ):
            raise ValueError(f"{path}: duplicate entries")
        for index, item in enumerate(value):
            _check(item, schema.get("items", {}), f"{path}[{index}]")
    elif isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            raise ValueError(f"{path}: empty string")
        if schema.get("format") == "uuid":
            try:
                valid = str(UUID(value)) == value
            except ValueError:
                valid = False
            if not valid:
                raise ValueError(f"{path}: invalid UUID")
    if type(value) in (int, float) and "minimum" in schema and value < schema["minimum"]:
        raise ValueError(f"{path}: below minimum")


def validate_envelope(value, *, owner=None, record_exists=None, basis_exists=None):
    """Validate shape, dimensions, scope and optional resolved Common references."""
    _check(value, SCHEMA, KEY)
    ids = set()
    refs = []
    for measurement in value["measurements"]:
        identity = measurement["measurement_id"]
        if identity in ids:
            raise ValueError("Duplicate measurement identity")
        ids.add(identity)
        quantity, unit = measurement["quantity"], measurement["unit"]
        if unit not in (("g", "m/s2") if quantity == "acceleration_norm" else ("m",)):
            raise ValueError("Measurement unit does not match quantity")
        if quantity != "height" and measurement["value"] < 0:
            raise ValueError("Distance and acceleration norms cannot be negative")
        reference = measurement["reference"]
        allowed_references = {
            "distance_from_home": ("home", "unknown"),
            "travelled_distance": ("local", "unknown"),
            "height": ("takeoff", "msl", "local", "unknown"),
            "acceleration_norm": ("sensor", "unknown"),
        }
        if reference["kind"] not in allowed_references[quantity]:
            raise ValueError("Reference kind does not match measurement quantity")
        if reference["status"] == "supported" and (
            reference["kind"] == "unknown" or reference["key"] is None
        ):
            raise ValueError("A supported reference needs its identity")
        if measurement["value_kind"] == "derived":
            calculation = measurement.get("derivation")
            if not calculation or calculation["algorithm"] != "euclidean_norm.v1":
                raise ValueError("A derived value needs an approved derivation")
            if quantity != "acceleration_norm" or len(measurement["source_refs"]) != 3:
                raise ValueError("An acceleration norm needs three source components")
            if len({r["field_path"] for r in measurement["source_refs"]}) != 3:
                raise ValueError("Acceleration components must be distinct")
            if calculation["parameters"].get("components") != [
                r["field_path"] for r in measurement["source_refs"]
            ]:
                raise ValueError("Derivation components must match source references")
        elif "derivation" in measurement:
            raise ValueError("A reported value cannot claim a derivation")
        refs += measurement["source_refs"]
        time = measurement["time_ref"]
        if time["status"] == "available" and time["time_basis_id"] is None:
            raise ValueError("Available time needs a Common time basis")
        if time["status"] != "available" and time["time_basis_id"] is not None:
            raise ValueError("Unresolved time cannot name a selected basis")
        if owner and (time["common_run_id"], time["source_record_id"]) != (
            owner["common_run_id"],
            owner["source_record_id"],
        ):
            raise ValueError("Measurement time is outside its owner")
        if time["status"] != "available" and not time["reason"]:
            raise ValueError("Unavailable time needs a reason")
        if (
            time["time_basis_id"] is not None
            and basis_exists
            and not basis_exists(time["common_run_id"], time["time_basis_id"])
        ):
            raise ValueError("Measurement names a missing time basis")
    axes = value["control_axes"]
    for axis, definition in axes["definitions"].items():
        if axis not in axes["required_axes"]:
            raise ValueError("Axis definition is outside the declared axis set")
        low, high, band = definition["minimum"], definition["maximum"], definition["neutral_band"]
        if (low is None) != (high is None) or (low is not None and low > high):
            raise ValueError("Invalid control range")
        if band is not None and (low is None or not low <= band[0] <= band[1] <= high):
            raise ValueError("Neutral band is outside the control range")
        for field, item in (
            ("unit", definition["unit"]),
            ("range", low),
            ("neutral_band", band),
            ("direction", definition["direction"]),
        ):
            if definition["basis"][field]["kind"] == "unconfirmed" and item is not None:
                raise ValueError("Unconfirmed control calibration must be null")
        scope = definition["scope"]
        if (
            scope["until_sequence"] is not None
            and scope["until_sequence"] <= scope["from_sequence"]
        ):
            raise ValueError("Invalid control validity span")
        if owner and (scope["source_input_ref"], scope["source_file_ref"]) != (
            owner["source_input_ref"],
            owner["source_file_ref"],
        ):
            raise ValueError("Control scope is outside its owner file")
        refs += definition["source_refs"]
    for diagnostic in value["diagnostics"]:
        refs += diagnostic["source_refs"]
    for ref in refs:
        if owner and (ref["common_run_id"], ref["source_record_id"], ref["source_file_ref"]) != (
            owner["common_run_id"],
            owner["source_record_id"],
            owner["source_file_ref"],
        ):
            raise ValueError("Source reference is outside its owner")
        if record_exists and not record_exists(
            ref["common_run_id"], ref["source_record_id"], ref["source_file_ref"]
        ):
            raise ValueError("Source reference does not resolve in Common")
    return value


def read_envelope(quality, **context):
    """Older or invalid metadata cannot change the legacy observation."""
    if KEY not in quality:
        return None, []
    value = quality[KEY]
    if not isinstance(value, dict) or value.get("schema_version") != VERSION:
        return None, ["unsupported_common_observations_version"]
    try:
        validate_envelope(value, **context)
    except (ValueError, TypeError, KeyError, OverflowError) as error:
        return None, ["invalid_common_observations: " + str(error)]
    return value, []


def validate_semantic(meaning, raw_value):
    """A semantic key describes the reported state, never physical ground truth."""
    if (
        type(meaning.get("semantic_version")) is not int
        or meaning["semantic_version"] != 1
        or meaning.get("semantic_key") not in SEMANTICS
        or type(meaning.get("code")) not in (str, int)
        or str(meaning["code"]) != str(raw_value)
        or meaning.get("basis")
        not in ("reference_sdk_verified", "reference_app_supported", "cross_source_supported")
        or not meaning.get("evidence")
        or not meaning.get("scope")
        or not meaning.get("codebook")
    ):
        raise ValueError("Invalid common state semantic")
