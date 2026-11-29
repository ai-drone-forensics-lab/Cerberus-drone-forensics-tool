"""Shared mapped.v4 conventions and explicit common-runtime extensions."""

from collections import Counter
from collections.abc import Mapping
import json

from .value_codec import FORMAT_VERSION, decode


SOURCE_INDEX_VERSION = "cerberus.source_index.v1"
TARGET_ATTEMPT_VERSION = "cerberus.target_attempt.v1"


def component_envelope(value):
    return (isinstance(value, Mapping) and {"format_version", "source_field_ref", "root"} <= value.keys()
            and isinstance(value["format_version"], str)
            and value["format_version"].startswith("cerberus.component_object."))


def extensions():
    return {"source_index": SOURCE_INDEX_VERSION, "target_attempt": TARGET_ATTEMPT_VERSION,
            "component_object": FORMAT_VERSION, "logical_ids": "opaque"}


def validate_extensions(manifest):
    declared = manifest.get("contract_extensions", {})
    if not isinstance(declared, dict):
        raise ValueError("Mapped contract extensions must be an object")
    supported = extensions()
    for key, value in declared.items():
        if not isinstance(key, str) or not key or not isinstance(value, str) or not value:
            raise ValueError("Mapped contract extensions need named version strings")
        if key in supported and supported[key] != value:
            raise ValueError("Unsupported mapped contract extension: " + str(key))


def manifest_reader(manifest):
    """Select the common extension reader without redefining the base v4 schema."""
    if (manifest.get("manifest_version") != "cerberus.mapped_manifest.v1"
            or manifest.get("schema_version") != "cerberus.mapped.v4"):
        raise ValueError("Unsupported mapped manifest contract")
    validate_extensions(manifest)
    declared = manifest.get("contract_extensions", {})
    if declared.get("source_index") == SOURCE_INDEX_VERSION:
        if "source_index" not in manifest:
            raise ValueError("The declared source-index extension is missing its file metadata")
        if declared.get("target_attempt") != TARGET_ATTEMPT_VERSION:
            raise ValueError("The common source-index reader requires target attempt metadata")
        return "common_source_index"
    if "source_index" in manifest:
        if declared:
            raise ValueError("A source index needs its source-index contract extension declaration")
        return "legacy_common_source_index"
    return "plugin_base_v4"


def require_common_reader(manifest):
    reader = manifest_reader(manifest)
    if reader == "plugin_base_v4":
        raise ValueError("This mapped.v4 bundle uses the base contract. Select its plugin reader or provide a registered-source adapter for cerberus.source_index.v1; the base schema itself does not require a source index.")
    return reader


def grouped_sources(observation):
    """Resolve base-v4 named groups without discarding member encodings."""
    payload, sources = observation.get("raw_value"), observation.get("source_fields", ())
    if (observation.get("raw_value_encoding") != "component_object" or component_envelope(payload)
            or not isinstance(payload, Mapping) or len(sources) < 2 or len(payload) != len(sources)
            or observation.get("raw_type") not in {"object", "dict"}
            or observation.get("presence") != "present"):
        raise ValueError("A base-v4 group needs named members and all original source fields")
    canonical = lambda value: json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)
    if Counter(canonical(value) for value in payload.values()) != Counter(canonical(item.get("value")) for item in sources):
        raise ValueError("Grouped values differ from their original source members")
    remaining, result = list(sources), []
    for name, value in payload.items():
        if not isinstance(name, str) or not name:
            raise ValueError("Grouped member names must be nonempty strings")
        candidates = [item for item in remaining if canonical(item.get("value")) == canonical(value)]
        named = [item for item in candidates if item["field_path"] == name or item["field_path"].endswith("." + name)]
        if len(named) == 1:
            selected = named[0]
        elif candidates and len({(item["value_type"], item["value_encoding"]) for item in candidates}) == 1:
            selected = candidates[0]
        else:
            raise ValueError("A grouped member has an ambiguous original type or source")
        remaining.remove(selected)
        result.append((name, selected))
    return result


def decode_group(observation, *, limits=None):
    return {name: decode(source["value_encoding"], source["value"],
                         value_type=source["value_type"], limits=limits)
            for name, source in grouped_sources(observation)}


def final_group_node(observation, *, limits=None):
    """Represent base named groups with the same lossless typed final nodes."""
    from .value_codec import codec_limits, final_value_node

    policy = codec_limits(limits)
    original = json.dumps(observation["raw_value"], ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    if len(original.encode("utf-8")) > policy["max_bytes"]:
        raise ValueError("Grouped value exceeds its component byte limit")
    members = []
    for name, source in sorted(grouped_sources(observation), key=lambda item: item[0]):
        if source["value_encoding"] == "ieee754_bits" and isinstance(source["value"], str):
            decode("ieee754_bits", source["value"], value_type=source["value_type"], limits=policy)
            node = {"node_kind": "float", "value_type": source["value_type"],
                    "value_encoding": "ieee754_bits", "value": source["value"]}
        else:
            node = final_value_node(source["value_encoding"], source["value"],
                                    value_type=source["value_type"], limits=policy)
        members.append({"name": name, "occurrence": 0, "node": node})
    result = {"node_kind": "object", "value_type": observation["raw_type"],
              "member_order": "canonical", "members": members}
    visited = 0
    def check(node, depth):
        nonlocal visited
        visited += 1
        if depth > policy["max_depth"] or visited > policy["max_nodes"]:
            raise ValueError("Grouped value exceeds its component complexity limit")
        if node["node_kind"] == "object":
            for member in node["members"]:
                check(member["node"], depth + 1)
        elif node["node_kind"] == "array":
            for item in node["items"]:
                check(item, depth + 1)
    check(result, 0)
    return result
