"""Validate explicit normalization settings against their actual input scope."""

from collections.abc import Mapping
import hashlib
import json
from math import isfinite
import re
from types import MappingProxyType
from uuid import UUID

from cerberus_engine.mapping.records import canonical
from .columns import SOURCE_REF_KEYS


def _same_native_tree(left, right):
    """Compare exact JSON builtins without coercing types or signed zero."""
    kind = type(left)
    if kind is not type(right):
        return False
    if kind is dict:
        return (all(type(key) is str for key in left)
                and all(type(key) is str for key in right)
                and left.keys() == right.keys()
                and all(_same_native_tree(value, right[key]) for key, value in left.items()))
    if kind is list:
        return len(left) == len(right) and all(_same_native_tree(a, b) for a, b in zip(left, right))
    if kind is float:
        return isfinite(left) and isfinite(right) and left.hex() == right.hex()
    return (kind is str or kind is int or kind is bool or left is None) and left == right


def _owned_native_copy(original, copied):
    try:
        return _same_native_tree(original, copied)
    except RecursionError:
        return False


class _NonJsonTree(Exception):
    pass


def _copy_json_tree(value, memo=None):
    """Copy exact JSON builtins without invoking user-defined copy hooks."""
    kind = type(value)
    if kind in (str, int, bool) or value is None:
        return value
    if kind is float and isfinite(value):
        return value
    if kind not in (dict, list):
        raise _NonJsonTree
    memo = {} if memo is None else memo
    key = id(value)
    if key in memo:
        original, copied = memo[key]
        if original is value:
            if copied is None:
                raise _NonJsonTree
            return copied
    memo[key] = (value, None)
    if kind is dict:
        if any(type(key) is not str for key in value):
            raise _NonJsonTree
        copied = {key: _copy_json_tree(item, memo) for key, item in value.items()}
    else:
        copied = [_copy_json_tree(item, memo) for item in value]
    memo[key] = (value, copied)
    return copied


def native(value):
    value_type = type(value)
    if (value_type is str or value_type is int or value_type is float
            or value_type is bool or value_type is bytes or value is None):
        return value
    if value_type is dict or value_type is MappingProxyType:
        return {key: native(item) for key, item in value.items()}
    if value_type is tuple or value_type is list:
        return [native(item) for item in value]
    if isinstance(value, Mapping):
        return {key: native(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [native(item) for item in value]
    return value


def pointer(value, path):
    if path == "":
        return value
    if not isinstance(path, str) or not path.startswith("/"):
        raise ValueError("Evidence paths must be JSON Pointers")
    for token in path[1:].split("/"):
        token = token.replace("~1", "/").replace("~0", "~")
        if isinstance(value, (list, tuple)):
            if not token.isascii() or not token.isdecimal() or (token != "0" and token.startswith("0")):
                raise ValueError("Invalid array pointer")
            value = value[int(token)]
        else:
            value = value[token]
    return value


def same_id(first, second):
    try:
        return UUID(str(first)) == UUID(str(second))
    except (ValueError, TypeError):
        return False


def _source_key(value):
    return (UUID(value["source_file_ref"]).hex, value["profile_id"], value["profile_revision"])


def _timezone_scope(item):
    proof = item.get("evidence_scope")
    if proof is None:
        return None
    keys = {"kind", "target_source_sha256", "recording_key", "evidence_sources"}
    if not isinstance(proof, dict) or set(proof) != keys or proof["kind"] != "recording_timezone":
        raise ValueError("Only the explicit recording-timezone evidence scope is supported")
    if (item["common_field"] not in {"media_starttime", "media_endtime"}
            or set(item["parameters"]) != {"timezone"}
            or not isinstance(item["parameters"]["timezone"], str) or not item["parameters"]["timezone"]
            or not isinstance(item.get("source_field"), str) or not item["source_field"]):
        raise ValueError("Cross-file evidence only confirms one named media calendar timezone")
    scope = item.get("scope")
    if (not isinstance(scope, dict) or not isinstance(scope.get("segment_key"), str) or not scope["segment_key"]
            or not {"record_seq_first", "record_seq_last"} <= scope.keys()):
        raise ValueError("Recording timezone evidence needs exact target-record bounds and a confirmed segment")
    if (not isinstance(proof["target_source_sha256"], str)
            or re.fullmatch(r"[0-9a-fA-F]{64}", proof["target_source_sha256"]) is None
            or not isinstance(proof["recording_key"], str) or not proof["recording_key"]):
        raise ValueError("Recording timezone evidence needs a target hash and confirmed recording annotation")
    sources = proof["evidence_sources"]
    if not isinstance(sources, list) or not sources:
        raise ValueError("Recording timezone evidence needs its actual source files")
    seen = set()
    for source in sources:
        if (not isinstance(source, dict)
                or set(source) != {"source_file_ref", "profile_id", "profile_revision", "source_sha256"}
                or not isinstance(source["profile_id"], str) or not source["profile_id"]
                or not isinstance(source["profile_revision"], str)
                or re.fullmatch(r"[1-9][0-9]*", source["profile_revision"]) is None
                or not isinstance(source["source_sha256"], str)
                or re.fullmatch(r"[0-9a-fA-F]{64}", source["source_sha256"]) is None):
            raise ValueError("Invalid recording-timezone source declaration")
        key = _source_key(source)
        if key in seen:
            raise ValueError("Recording-timezone source declarations must be unique")
        seen.add(key)
    return proof


class NormalizationContext:
    """Keep only explicitly referenced evidence; never infer anchors or origins."""

    def __init__(self, config=None):
        self.config = json.loads(canonical(native(config or {})))
        if not isinstance(self.config, dict) or set(self.config) - {"overrides"}:
            raise ValueError("Only explicit scoped normalization overrides are supported")
        self.config_hash = hashlib.sha256(canonical(self.config).encode()).hexdigest()
        self.overrides = self.config.get("overrides", [])
        if not isinstance(self.overrides, list) or len(self.overrides) > 10000:
            raise ValueError("Normalization overrides must be a bounded array")
        self.references, self.evidence = [], {}
        self.recording_scopes = []
        for item in self.overrides:
            required = {"profile_id", "profile_revision", "source_input_ref", "source_file_ref", "common_field", "confirmed", "parameters", "evidence_refs"}
            if not isinstance(item, dict) or not required <= item.keys() or item["confirmed"] is not True:
                raise ValueError("Overrides require explicit confirmation, scope, and evidence")
            if not isinstance(item["parameters"], dict) or not isinstance(item["evidence_refs"], list) or not item["evidence_refs"]:
                raise ValueError("Confirmed parameters require actual evidence references")
            UUID(item["source_input_ref"])
            UUID(item["source_file_ref"])
            if "source_sha256" in item and (not isinstance(item["source_sha256"], str)
                    or re.fullmatch(r"[0-9a-fA-F]{64}", item["source_sha256"]) is None):
                raise ValueError("A source-scoped definition needs its exact target file hash")
            recording = _timezone_scope(item)
            for ref in item["evidence_refs"]:
                if not isinstance(ref, dict) or set(ref) != SOURCE_REF_KEYS or not (ref["observation_id"] or ref["path"]):
                    raise ValueError("An override needs complete source references")
                if not same_id(ref["source_input_ref"], item["source_input_ref"]):
                    raise ValueError("An override cannot borrow another input")
                if recording:
                    if same_id(ref["source_file_ref"], item["source_file_ref"]):
                        raise ValueError("Recording-timezone evidence must identify its separate source file")
                    if ref["observation_id"] is None and not (
                            isinstance(ref["path"], str)
                            and re.match(r"^/parsed_snapshot/(?:fields|captures|auxiliary)/(?:0|[1-9][0-9]*)(?:/|$)", ref["path"])):
                        raise ValueError("Recording-timezone evidence needs an actual readable field or observation")
                elif (not same_id(ref["source_file_ref"], item["source_file_ref"]) or
                        ref["profile_id"] != item["profile_id"] or ref["profile_revision"] != item["profile_revision"]):
                    raise ValueError("An override cannot borrow another input, file, or profile")
                self.references.append(ref)
            if recording:
                if {_source_key(ref) for ref in item["evidence_refs"]} != {
                        _source_key(source) for source in recording["evidence_sources"]}:
                    raise ValueError("Declared timezone sources must exactly match the referenced files and profiles")
                self.recording_scopes.append(item)
            scope = item.get("scope", {})
            if not isinstance(scope, dict):
                raise ValueError("An override scope must be an object")
            for name in ("record_seq_first", "record_seq_last"):
                if name in scope and (type(scope[name]) is not int or scope[name] < 0):
                    raise ValueError("Invalid confirmed segment range")
            if scope.get("record_seq_last", 0) < scope.get("record_seq_first", 0):
                raise ValueError("Invalid confirmed segment range")
            parameters = item["parameters"]
            definition_keys = {"definition_evidence_seq_first", "definition_evidence_seq_last"}
            if definition_keys & scope.keys():
                if (not definition_keys <= scope.keys()
                        or any(type(scope[name]) is not int or scope[name] < 0 for name in definition_keys)
                        or scope["definition_evidence_seq_last"] < scope["definition_evidence_seq_first"]):
                    raise ValueError("Definition evidence needs a complete ordered nonnegative record range")
                if recording or isinstance(parameters.get("origin"), dict) or any(
                        name in parameters for name in ("takeoff_height", "anchor")):
                    raise ValueError("Separate definition evidence bounds cannot weaken dynamic clock or origin scopes")
            if (isinstance(parameters.get("origin"), dict) or any(key in parameters for key in ("takeoff_height", "anchor"))) and not (
                    scope.get("segment_key") and "record_seq_first" in scope and "record_seq_last" in scope):
                raise ValueError("Anchors and takeoff origins require an explicit segment and bounds")
        self.needed_ids = {ref["record_id"] for ref in self.references}
        self._by_field_scope = {}
        for item in self.overrides:
            key = (item["profile_id"], item["profile_revision"], item["common_field"],
                   UUID(item["source_input_ref"]).hex, UUID(item["source_file_ref"]).hex)
            self._by_field_scope.setdefault(key, []).append(item)
        self.sealed = False

    def register_evidence(self, row, source_ref, *, target_status="parsed"):
        if target_status != "parsed":
            return
        if row["record_ref"]["record_id"] not in self.needed_ids:
            return
        key = row["record_ref"]["record_id"]
        if not isinstance(source_ref, Mapping) or set(source_ref) != SOURCE_REF_KEYS:
            raise ValueError("Registered normalization evidence needs its complete verified source scope")
        if key in self.evidence:
            raise ValueError("Referenced evidence record is duplicated")
        self.evidence[key] = (native(row), native(source_ref))

    def seal_evidence(self):
        for ref in self.references:
            pair = self.evidence.get(ref["record_id"])
            if pair is None:
                raise ValueError("Configured evidence was not found in the verified mapped input")
            row, actual = pair
            for name in ("source_input_ref", "source_file_ref"):
                if not same_id(ref[name], actual[name]):
                    raise ValueError("Configured evidence belongs to another input or file")
            if actual["record_id"] != ref["record_id"]:
                raise ValueError("Configured evidence differs from the actual source-index record")
            for name in ("run_id", "profile_id", "profile_revision", "snapshot_id"):
                value = row["record_ref"].get(name) if name == "snapshot_id" else row[name]
                if ref[name] != value or actual[name] != value:
                    raise ValueError("Configured evidence belongs to another execution or snapshot")
            if ref["observation_id"] and not any(item["observation_id"] == ref["observation_id"] for item in row["observations"]):
                raise ValueError("Configured evidence observation does not exist")
            if ref["observation_id"]:
                from .validation import validate_observation
                validate_observation(row, next(item for item in row["observations"] if item["observation_id"] == ref["observation_id"]))
            if ref["path"] is not None:
                parts = ref["path"].split("/")
                if len(parts) >= 4 and parts[1] == "parsed_snapshot" and parts[2] in {"fields", "captures", "auxiliary"}:
                    source_field = pointer(row, "/".join(parts[:4]))
                    if source_field.get("field_status") != "ok" or source_field.get("presence") != "present":
                        raise ValueError("Unreadable or absent fields cannot confirm a normalization basis")
                    errors = {item["issue_id"] for item in row["parsed_snapshot"]["errors"] if item["severity"] == "error"}
                    if any(item.get("name") == "field_diagnostic" and item.get("field_path") == source_field["field_path"]
                           and item.get("locator") == source_field["locator"] and isinstance(item.get("value"), dict)
                           and item["value"].get("issue_id") in errors for item in row["parsed_snapshot"]["context_inputs"]):
                        raise ValueError("A field with an actual read error cannot confirm a normalization basis")
                if ref["path"].startswith(("/parsed_snapshot/errors", "/issues", "/normalization")):
                    raise ValueError("An error or previous output cannot confirm a normalization basis")
                pointer(row, ref["path"])
        for item in self.recording_scopes:
            sources = {_source_key(source): source for source in item["evidence_scope"]["evidence_sources"]}
            for ref in item["evidence_refs"]:
                row, actual = self.evidence[ref["record_id"]]
                declared = sources[_source_key(ref)]
                if (not same_id(actual["source_input_ref"], item["source_input_ref"])
                        or row["record_ref"]["source"]["source_sha256"].lower() != declared["source_sha256"].lower()):
                    raise ValueError("Recording-timezone evidence differs from its verified source file hash")
        self.sealed = True

    def select(self, row, observation, source_ref):
        matches = []
        try:
            key = (row["profile_id"], row["profile_revision"], observation["common_field"],
                   UUID(str(source_ref["source_input_ref"])).hex, UUID(str(source_ref["source_file_ref"])).hex)
        except (ValueError, TypeError):
            return None
        for item in self._by_field_scope.get(key, ()):
            if (item["profile_id"] != row["profile_id"] or item["profile_revision"] != row["profile_revision"]
                    or item["common_field"] != observation["common_field"]
                    or not same_id(item["source_input_ref"], source_ref["source_input_ref"])
                    or not same_id(item["source_file_ref"], source_ref["source_file_ref"])):
                continue
            if item.get("source_field") and item["source_field"] not in {field["field_path"] for field in observation["source_fields"]}:
                continue
            scope = item.get("scope", {})
            if any(row["record_ref"].get(key) != scope[key] for key in ("session_id", "boot_id") if key in scope):
                continue
            if not scope.get("record_seq_first", 0) <= row["record_seq"] <= scope.get("record_seq_last", row["record_seq"]):
                continue
            if not self.sealed:
                raise ValueError("Referenced normalization evidence has not been verified")
            if "source_sha256" in item and row["record_ref"]["source"]["source_sha256"].lower() != item["source_sha256"].lower():
                raise ValueError("The normalization target differs from its confirmed source file hash")
            recording = item.get("evidence_scope")
            if recording and row["record_ref"]["source"]["source_sha256"].lower() != recording["target_source_sha256"].lower():
                raise ValueError("The recording timezone target differs from its confirmed source hash")
            for ref in item["evidence_refs"]:
                evidence_row, _ = self.evidence[ref["record_id"]]
                if recording:
                    if any(evidence_row["record_ref"].get(key) is not None and row["record_ref"].get(key) is not None
                           and evidence_row["record_ref"][key] != row["record_ref"][key] for key in ("session_id", "boot_id")):
                        raise ValueError("Recording-timezone evidence has a conflicting known session or boot")
                elif any(evidence_row["record_ref"].get(key) != row["record_ref"].get(key) for key in ("session_id", "boot_id")):
                    raise ValueError("An anchor or origin belongs to another session or boot")
                if not recording:
                    first = scope.get("definition_evidence_seq_first", scope.get("record_seq_first", 0))
                    last = scope.get("definition_evidence_seq_last", scope.get("record_seq_last", evidence_row["record_seq"]))
                    if not first <= evidence_row["record_seq"] <= last:
                        raise ValueError("The definition, anchor, or origin belongs to another confirmed evidence range")
            matches.append(item)
        if len(matches) > 1:
            raise ValueError("Several confirmed normalization overrides conflict")
        return matches[0] if matches else None
