"""Lossless typed compound values for the approved mapped-v4 contract."""

import base64
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
import json
import math
import re
import struct


FORMAT_VERSION = "cerberus.component_object.v1"
DEFAULT_LIMITS = {"max_depth": 64, "max_nodes": 100000, "max_bytes": 16 * 1024 * 1024}
_COMMON = {"node_kind", "value_type", "type_basis", "field_status", "locator", "component_path", "parent_path"}
_KINDS = {"object", "array", "string", "enum", "boolean", "integer", "float", "bytes", "null", "unknown"}
_INTEGER = re.compile(r"(u?int)(8|16|32|64)?$")


@dataclass(frozen=True, slots=True)
class OrderedObject:
    """Retain object members without conflating them with array elements."""

    members: tuple


def _plain(value):
    if isinstance(value, Mapping):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_plain(item) for item in value]
    return value


def _canonical(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)


def codec_limits(limits=None):
    result = dict(DEFAULT_LIMITS)
    if limits is not None:
        if not isinstance(limits, Mapping) or set(limits) - set(result):
            raise ValueError("Invalid component codec limits")
        result.update(limits)
    if any(type(item) is not int or item <= 0 for item in result.values()) or result["max_depth"] > 256:
        raise ValueError("Component limits must be positive integers within supported recursion depth")
    return result


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _kind(value, value_type=None):
    if value is None:
        return "null"
    aliases = {"dict": "object", "object": "object", "array": "array", "list": "array", "tuple": "array",
               "str": "string", "string": "string", "enum": "enum", "bool": "boolean", "boolean": "boolean",
               "bytes": "bytes", "bytearray": "bytes", "null": "null", "float": "float", "float32": "float",
               "float64": "float", "double": "float", "integer": "integer"}
    if isinstance(value_type, str) and (_INTEGER.fullmatch(value_type) or value_type == "integer"):
        return "integer"
    if value_type in aliases:
        return aliases[value_type]
    if type(value) is bool:
        return "boolean"
    if type(value) is int:
        return "integer"
    if type(value) is float:
        return "float"
    if isinstance(value, bytes):
        return "bytes"
    if isinstance(value, str):
        return "string"
    if isinstance(value, (Mapping, OrderedObject)):
        return "object"
    if isinstance(value, (tuple, list)):
        return "array"
    raise ValueError("The original value kind is not available")


def _integer_range(value, value_type):
    match = _INTEGER.fullmatch(value_type)
    if match and match[2]:
        bits = int(match[2])
        lower, upper = (0, 2**bits - 1) if match[1] == "uint" else (-(2**(bits - 1)), 2**(bits - 1) - 1)
        _require(lower <= value <= upper, "Integer exceeds its declared original type")


def _declared_kind(value_type):
    if _INTEGER.fullmatch(value_type) or value_type == "integer":
        return "integer"
    return {"object": "object", "dict": "object", "array": "array", "list": "array", "tuple": "array",
            "string": "string", "str": "string", "enum": "enum", "boolean": "boolean", "bool": "boolean",
            "float": "float", "float32": "float", "float64": "float", "double": "float", "bytes": "bytes",
            "null": "null"}.get(value_type)


def _leaf(kind, value, value_type):
    if kind in {"string", "enum"}:
        _require(isinstance(value, str), "A string or enum must retain its original text")
        return "native", value
    if kind == "boolean":
        _require(type(value) is bool, "A boolean must not become an integer")
        return "native", value
    if kind == "integer":
        _require(type(value) is int, "An integer must retain its exact original type")
        _integer_range(value, value_type)
        return ("native", value) if abs(value) <= 2**53 - 1 else ("int_decimal", str(value))
    if kind == "float":
        _require(type(value) is float and math.isfinite(value), "A nonfinite float needs verified original IEEE bits")
        if value_type == "float32":
            try:
                restored = struct.unpack(">f", struct.pack(">f", value))[0]
            except OverflowError:
                raise ValueError("Float exceeds its declared original width") from None
            _require(restored == value, "Float does not round-trip through its declared original width")
        _require(struct.pack(">d", json.loads(_canonical(value))) == struct.pack(">d", value), "Float does not round-trip through JSON")
        return "native", value
    if kind == "bytes":
        _require(isinstance(value, bytes), "Bytes must retain their decoded original bytes")
        return "binary_base64", base64.b64encode(value).decode("ascii")
    if kind == "null":
        _require(value is None, "Explicit null must retain null")
        return "native", None
    raise ValueError("Unknown scalar kind")


def _native(value):
    if value is None or isinstance(value, (str, bool)):
        return value
    if type(value) is int:
        _require(abs(value) <= 2**53 - 1, "A large integer needs int_decimal")
        return value
    if type(value) is float:
        _require(math.isfinite(value), "Nonfinite native values are forbidden")
        return value
    if isinstance(value, Mapping):
        _require(all(isinstance(key, str) for key in value), "Object keys must be strings")
        return {key: _native(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_native(item) for item in value]
    raise ValueError("The value is not native JSON")


def _object_members(value):
    if isinstance(value, Mapping):
        return list(value.items()), "canonical"
    if isinstance(value, OrderedObject):
        return list(value.members), "source"
    _require(isinstance(value, (tuple, list)), "An object needs a map or an explicitly typed member sequence")
    pairs = []
    for item in value:
        _require(isinstance(item, (tuple, list)) and len(item) == 2 and isinstance(item[0], str),
                 "An explicitly typed object member must have a name and a value")
        pairs.append((item[0], item[1]))
    return pairs, "source"


def _build(value, *, value_type=None, locator=None, path="", parent=None, limits=None, budget=None, depth=0):
    limits = codec_limits(limits)
    budget = [0] if budget is None else budget
    budget[0] += 1
    _require(depth <= limits["max_depth"] and budget[0] <= limits["max_nodes"], "Component complexity limit exceeded")
    kind = _kind(value, value_type)
    value_type = value_type or {"boolean": "bool", "integer": "int"}.get(kind, kind)
    result = {"node_kind": kind, "value_type": value_type, "type_basis": "parsed_snapshot", "field_status": "ok",
              "locator": _plain(locator), "component_path": path, "parent_path": parent,
              "presence": "explicit_null" if value is None else "present"}
    if kind == "object":
        members, order = _object_members(value)
        if order == "canonical":
            members.sort(key=lambda pair: pair[0])
        occurrences = Counter()
        result.update(member_order=order, members=[], missing_members=[])
        for index, (name, item) in enumerate(members):
            _require(isinstance(name, str), "Object names must be strings")
            result["members"].append({"name": name, "occurrence": occurrences[name], "name_locator": None,
                "node": _build(item, path=path + f"/members/{index}/node", parent=path,
                               limits=limits, budget=budget, depth=depth + 1)})
            occurrences[name] += 1
    elif kind == "array":
        _require(isinstance(value, (list, tuple)), "An array must retain its original array kind")
        result["items"] = [_build(item, path=path + f"/items/{index}", parent=path,
                                  limits=limits, budget=budget, depth=depth + 1) for index, item in enumerate(value)]
    else:
        result["value_encoding"], result["value"] = _leaf(kind, value, value_type)
    return result


def _locator(locator, parent=None, *, child=False):
    _require(locator is None or isinstance(locator, dict), "A component locator must be an object or null")
    if locator is None:
        return
    _native(locator)
    for key in ("byte_offset", "byte_length"):
        if key in locator:
            _require(type(locator[key]) is int and locator[key] >= 0, "Invalid physical component range")
    if isinstance(parent, Mapping) and all(key in parent and key in locator for key in ("byte_offset", "byte_length")):
        start, length = locator["byte_offset"], locator["byte_length"]
        outer, size = parent["byte_offset"], parent["byte_length"]
        _require(outer <= start and start + length <= outer + size, "A component range escapes its actual parent")
        if child:
            _require((start, length) != (outer, size), "A child cannot borrow its parent's complete physical range")


def _scalar(node):
    kind, encoding, value, value_type = node["node_kind"], node["value_encoding"], node["value"], node["value_type"]
    if encoding == "native":
        if kind == "null":
            _require(value is None, "Explicit null must be null")
        else:
            actual_encoding, actual = _leaf(kind, value, value_type)
            _require(actual_encoding == "native" and _canonical(actual) == _canonical(value), "Invalid typed native scalar")
        return value
    if encoding == "int_decimal":
        _require(kind == "integer" and isinstance(value, str) and re.fullmatch(r"0|-?[1-9][0-9]*", value),
                 "An integer decimal must be an exact canonical decimal string")
        decoded = int(value)
        _integer_range(decoded, value_type)
        return decoded
    if encoding == "binary_base64":
        _require(kind == "bytes" and isinstance(value, str), "Only bytes use binary_base64")
        try:
            decoded = base64.b64decode(value, validate=True)
        except (ValueError, TypeError):
            raise ValueError("Invalid binary Base64") from None
        _require(base64.b64encode(decoded).decode("ascii") == value, "Noncanonical binary Base64")
        return decoded
    if encoding == "ieee754_bits":
        _require(kind == "float" and isinstance(value, dict) and set(value) == {"format", "bits"}, "Invalid IEEE scalar payload")
        _require(isinstance(value["format"], str), "Invalid IEEE format")
        width = {"binary32": 8, "binary64": 16}.get(value["format"])
        _require(width is not None and isinstance(value["bits"], str)
                 and re.fullmatch("[0-9a-f]{" + str(width) + "}", value["bits"]), "Invalid IEEE word")
        _require(value_type not in {"float32", "float64", "double"} or value["format"] == (
            "binary32" if value_type == "float32" else "binary64"), "IEEE width disagrees with the declared type")
        return struct.unpack(">f" if width == 8 else ">d", bytes.fromhex(value["bits"]))[0]
    raise ValueError("Unsupported component scalar encoding")


def validate_component(payload, *, errors=(), source_field_ref=None, parent_locator=None, limits=None):
    limits = codec_limits(limits)
    _require(isinstance(payload, Mapping) and set(payload) == {"format_version", "source_field_ref", "root"}, "Invalid component envelope")
    try:
        payload = _plain(payload)
    except RecursionError:
        raise ValueError("Component complexity limit exceeded") from None
    _require(payload["format_version"] == FORMAT_VERSION, "Unsupported component format version")
    ref = payload["source_field_ref"]
    _require(isinstance(ref, str) and re.fullmatch(r"/parsed_snapshot/(?:fields|captures|auxiliary)/(?:0|[1-9][0-9]*)", ref),
             "A component must reference its actual parsed snapshot parent")
    if source_field_ref is not None:
        _require(ref == source_field_ref, "The component parent field reference changed")
    error_ids, count = set(errors), 0

    def visit(node, path, parent, parent_location, depth, *, missing=False):
        nonlocal count
        count += 1
        _require(depth <= limits["max_depth"] and count <= limits["max_nodes"], "Component complexity limit exceeded")
        _require(isinstance(node, dict) and _COMMON <= node.keys(), "A component node lacks required metadata")
        kind = node["node_kind"]
        _require(isinstance(kind, str) and kind in _KINDS and isinstance(node["value_type"], str) and node["value_type"], "Invalid component original type")
        _require(isinstance(node["type_basis"], str) and node["type_basis"] in {"source_ast", "parsed_snapshot"}, "Invalid component type basis")
        _require(node["component_path"] == path and node["parent_path"] == parent, "Component path or parent relationship changed")
        _locator(node["locator"], parent_location, child=parent is not None)
        if node["field_status"] == "error":
            _require(set(node) == _COMMON | {"error_refs"} and isinstance(node["error_refs"], list) and node["error_refs"]
                     and all(isinstance(ref, str) and ref in error_ids for ref in node["error_refs"]), "A component read error must resolve to actual snapshot errors")
            return
        _require(node["field_status"] == "ok", "Invalid component read status")
        presence = node.get("presence")
        if presence == "missing":
            _require(missing and set(node) == _COMMON | {"presence"} and node["locator"] is None,
                     "Missing members cannot become source values or array elements")
            return
        _require(not missing and isinstance(presence, str) and presence in {"present", "explicit_null"}, "Invalid component presence")
        if presence == "explicit_null":
            _require(kind == "null" and set(node) == _COMMON | {"presence", "value_encoding", "value"}
                     and node["value_encoding"] == "native" and node["value"] is None, "Invalid explicit component null")
            return
        _require(kind not in {"null", "unknown"}, "An unknown or null component cannot masquerade as a present value")
        declared = _declared_kind(node["value_type"])
        _require(declared is None or declared == kind, "The component kind contradicts its declared original type")
        if kind == "object":
            _require(set(node) == _COMMON | {"presence", "member_order", "members", "missing_members"}
                     and isinstance(node["member_order"], str) and node["member_order"] in {"source", "canonical"}, "Invalid component object layout")
            actual, absent = node["members"], node["missing_members"]
            _require(isinstance(actual, list) and isinstance(absent, list), "Object members must be ordered arrays")
            seen = Counter()
            for index, member in enumerate(actual):
                _require(isinstance(member, dict) and set(member) == {"name", "occurrence", "name_locator", "node"}
                         and isinstance(member["name"], str), "Invalid object member")
                name = member["name"]
                _require(type(member["occurrence"]) is int and member["occurrence"] == seen[name], "Object occurrence changed")
                seen[name] += 1
                _locator(member["name_locator"], node["locator"], child=True)
                visit(member["node"], path + f"/members/{index}/node", path, node["locator"], depth + 1)
            if node["member_order"] == "canonical":
                names = [member["name"] for member in actual]
                _require(len(names) == len(set(names)) and names == sorted(names), "Canonical objects need unique sorted names")
                _require(node["type_basis"] == "parsed_snapshot", "Canonical legacy order cannot become source AST order")
            absent_names = set()
            for index, member in enumerate(absent):
                _require(isinstance(member, dict) and set(member) == {"name", "occurrence", "name_locator", "node"}
                         and isinstance(member["name"], str) and member["name"] not in seen
                         and member["name"] not in absent_names and type(member["occurrence"]) is int
                         and member["occurrence"] == 0 and member["name_locator"] is None, "Invalid expected missing member")
                absent_names.add(member["name"])
                visit(member["node"], path + f"/missing_members/{index}/node", path, node["locator"], depth + 1, missing=True)
        elif kind == "array":
            _require(set(node) == _COMMON | {"presence", "items"} and isinstance(node["items"], list), "Invalid component array")
            for index, item in enumerate(node["items"]):
                visit(item, path + f"/items/{index}", path, node["locator"], depth + 1)
        else:
            _require(set(node) == _COMMON | {"presence", "value_encoding", "value"}, "Invalid typed scalar shape")
            _scalar(node)

    visit(payload["root"], "", None, parent_locator, 0)
    _require(len(_canonical(payload).encode("ascii")) <= limits["max_bytes"], "Component serialization size limit exceeded")
    return payload


def _decoded_node(node):
    _require(node["field_status"] == "ok" and node.get("presence") != "missing", "An unreadable component is not a value")
    if node["node_kind"] == "object":
        return OrderedObject(tuple((item["name"], _decoded_node(item["node"])) for item in node["members"]))
    if node["node_kind"] == "array":
        return [_decoded_node(item) for item in node["items"]]
    return _scalar(node)


def _equivalent(node, value, value_type=None):
    if node["field_status"] == "error":
        return True
    if node.get("presence") == "missing":
        return False
    kind = node["node_kind"]
    if kind != _kind(value, value_type):
        return False
    if kind == "object":
        pairs, order = _object_members(value)
        if node["member_order"] == "canonical":
            pairs.sort(key=lambda item: item[0])
        members = node["members"]
        return len(pairs) == len(members) and all(
            name == member["name"] and _equivalent(member["node"], item, member["node"]["value_type"])
            for (name, item), member in zip(pairs, members))
    if kind == "array":
        return len(value) == len(node["items"]) and all(_equivalent(item, raw, item["value_type"]) for item, raw in zip(node["items"], value))
    actual = _scalar(node)
    if kind == "float":
        width = ">f" if node.get("value_encoding") == "ieee754_bits" and node["value"]["format"] == "binary32" else ">d"
        try:
            return struct.pack(width, actual) == struct.pack(width, value)
        except (OverflowError, struct.error):
            return False
    return type(actual) is type(value) and actual == value


def encode(value, *, value_type=None, source_field_ref=None, locator=None, component=None, limits=None, errors=()):
    """Encode one field; a supplied component is its actual parser-exported root."""
    _require(value_type is None or isinstance(value_type, str) and value_type, "Invalid original field type")
    if component is None:
        compound_type = value_type if value_type in {"object", "dict", "array", "list", "tuple"} else None
        kind = _kind(value, compound_type)
        if kind not in {"object", "array"}:
            return _leaf(kind, value, value_type or kind)
        try:
            if not (kind == "object" and not isinstance(value, Mapping)):
                return "native", _native(value)
        except (ValueError, RecursionError):
            pass
        component = _build(value, value_type=value_type, locator=locator, limits=limits)
    _require(source_field_ref is not None, "A compound value requires its actual snapshot parent reference")
    try:
        component = _plain(component)
    except RecursionError:
        raise ValueError("Component complexity limit exceeded") from None
    payload = {"format_version": FORMAT_VERSION, "source_field_ref": source_field_ref, "root": component}
    checked = validate_component(payload, errors=errors, source_field_ref=source_field_ref, parent_locator=locator, limits=limits)
    _require(checked["root"]["field_status"] == "ok"
             and checked["root"]["value_type"] == (value_type or checked["root"]["value_type"])
             and _equivalent(checked["root"], value, value_type), "The component AST disagrees with its actual parsed value or type")
    return "component_object", checked


def decode(encoding, payload, *, value_type=None, limits=None):
    _require(isinstance(encoding, str) and (value_type is None or isinstance(value_type, str) and value_type),
             "Invalid original encoding or type")
    if encoding == "component_object":
        checked = validate_component(payload, limits=limits)
        return _decoded_node(checked["root"])
    if encoding == "ieee754_bits" and isinstance(payload, str):
        _require(value_type is None or value_type in {"float", "float32", "float64", "double"},
                 "Legacy IEEE words require an original float type")
        _require(re.fullmatch(r"(?:[0-9a-f]{8}|[0-9a-f]{16})", payload) is not None,
                 "A legacy IEEE word must have an explicit binary32 or binary64 width")
        return struct.unpack(">f" if len(payload) == 8 else ">d", bytes.fromhex(payload))[0]
    if encoding == "native":
        _native(payload)
        kind = _kind(payload, value_type)
        if value_type in {"object", "dict"} and isinstance(payload, (tuple, list)):
            pairs, _ = _object_members(payload)
            return OrderedObject(tuple(pairs))
        if kind == "object":
            _require(isinstance(payload, Mapping), "The original object kind changed")
        elif kind == "array":
            _require(isinstance(payload, (tuple, list)), "The original array kind changed")
        else:
            encoding, _ = _leaf(kind, payload, value_type or kind)
            _require(encoding == "native", "A native scalar needs its exact original encoding")
        return _plain(payload)
    kind = {"int_decimal": "integer", "binary_base64": "bytes", "ieee754_bits": "float"}.get(encoding)
    _require(kind is not None, "Unsupported original value encoding")
    return _scalar({"node_kind": kind, "value_type": value_type or kind,
                    "value_encoding": encoding, "value": _plain(payload)})


def component_to_final(payload, *, limits=None, optional_missing_paths=()):
    checked = validate_component(payload, limits=limits)
    _require(isinstance(optional_missing_paths, (tuple, list, set, frozenset))
             and all(isinstance(path, str) for path in optional_missing_paths), "Invalid optional component policy")
    optional = set(optional_missing_paths)
    used_optional = set()

    def project(node):
        _require(node["field_status"] == "ok" and node.get("presence") in {"present", "explicit_null"},
                 "An unreadable actual response component cannot become a complete final value")
        result = {"node_kind": node["node_kind"], "value_type": node["value_type"]}
        if node["node_kind"] == "object":
            for member in node["missing_members"]:
                path = member["node"]["component_path"]
                _require(path in optional, "A missing component needs an explicit profile-confirmed optional policy")
                used_optional.add(path)
            result.update(member_order=node["member_order"], members=[
                {"name": item["name"], "occurrence": item["occurrence"], "node": project(item["node"])} for item in node["members"]])
        elif node["node_kind"] == "array":
            result["items"] = [project(item) for item in node["items"]]
        else:
            result.update(value_encoding=node["value_encoding"], value=node["value"])
        return result

    result = project(checked["root"])
    _require(used_optional == optional, "An optional component policy refers to no actual missing member")
    return result


def final_value_node(encoding, payload, *, value_type, limits=None, optional_missing_paths=()):
    """Project the actual typed value without copying transport provenance."""
    if encoding == "component_object":
        result = component_to_final(payload, limits=limits, optional_missing_paths=optional_missing_paths)
        _require(result["value_type"] == value_type, "The final value type changed")
        return result
    if encoding == "native":
        value = _plain(payload)
        _native(value)
    else:
        value = decode(encoding, payload, value_type=value_type, limits=limits)
    root = _build(value, value_type=value_type, limits=limits)
    return component_to_final({"format_version": FORMAT_VERSION,
        "source_field_ref": "/parsed_snapshot/fields/0", "root": root}, limits=limits,
        optional_missing_paths=optional_missing_paths)
