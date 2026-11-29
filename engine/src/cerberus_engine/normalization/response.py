"""Serialize approved compound responses without transport metadata."""

import json

from cerberus_engine.mapping.value_codec import FORMAT_VERSION, codec_limits, final_value_node
from cerberus_engine.mapping.contracts import component_envelope, final_group_node


RESULT_FORMAT = "cerberus.request_result.v1"
PARAMETERS_FORMAT = "cerberus.request_parameters.v1"


def value_limits(row):
    markers = [item for item in row["parsed_snapshot"]["context_inputs"]
               if item.get("name") == "value_codec_limits"]
    if len(markers) > 1:
        raise ValueError("Duplicate component resource policy")
    return codec_limits(markers[0]["value"] if markers else None)


def compound_response(observation, *, limits=None):
    """Return canonical TEXT and its actual value basis."""
    if observation["presence"] != "present":
        raise ValueError("A compound response needs a present original value")
    encoding, payload = observation["raw_value_encoding"], observation["raw_value"]
    grouped = encoding == "component_object" and not component_envelope(payload)
    if not grouped and len(observation["source_fields"]) != 1:
        raise ValueError("A compound response needs one original field or a named source group")
    node = (final_group_node(observation, limits=limits) if grouped else
            final_value_node(encoding, payload, value_type=observation["raw_type"], limits=limits))
    if node["node_kind"] not in {"object", "array"}:
        raise ValueError("The response representation requires an object or array")
    basis = payload["root"]["type_basis"] if encoding == "component_object" and not grouped else "parsed_snapshot"
    result = json.dumps({"format_version": RESULT_FORMAT, "payload": node},
                        ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return result, {"result_representation": RESULT_FORMAT, "component_format": FORMAT_VERSION,
                    "value_basis": basis, "semantic_role": "response_payload"}


def typed_parameters(observation, *, limits=None):
    """Preserve non-native JSON request values and duplicate object members."""
    if observation["presence"] != "present":
        raise ValueError("Typed parameters need a present original value")
    encoding, payload = observation["raw_value_encoding"], observation["raw_value"]
    grouped = encoding == "component_object" and not component_envelope(payload)
    if not grouped and len(observation["source_fields"]) != 1:
        raise ValueError("Typed parameters need one original field or a named source group")
    node = (final_group_node(observation, limits=limits) if grouped else
            final_value_node(encoding, payload, value_type=observation["raw_type"], limits=limits))
    basis = payload["root"]["type_basis"] if encoding == "component_object" and not grouped else "parsed_snapshot"
    return {"format_version": PARAMETERS_FORMAT, "payload": node}, {
        "parameters_representation": PARAMETERS_FORMAT, "component_format": FORMAT_VERSION,
        "value_basis": basis, "semantic_role": "request_payload"}
