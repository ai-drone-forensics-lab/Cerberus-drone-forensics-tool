"""Bounded structure checks for metadata, settings, and caption files."""

import json
import plistlib
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO
from xml.parsers.expat import ExpatError

from .models import DetectionContext, FormatProbe

if TYPE_CHECKING:
    from ..persistence.detection_store import DetectionInventory


_LIMIT = 1024 * 1024
_NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
_CUE_TIME = r"[0-9]{2}:[0-5][0-9]:[0-5][0-9],[0-9]{3}"
_CUE_LINE = re.compile(rf"^({_CUE_TIME})[ \t]+-->[ \t]+({_CUE_TIME})$")
_PLIST_XML_HEADER = re.compile(
    rb"(?:\xef\xbb\xbf|\xff\xfe|\xfe\xff)?\s*(?:<\?xml[^>]*\?>\s*)?"
    rb"(?:<!DOCTYPE\s+plist\b[^>]*>\s*)?<plist(?=[\s/>])"
)
_MALFORMED_PLIST = object()
_PROTO_TOKEN = re.compile(
    r"\s+|\#[^\r\n]*|[A-Za-z_]\w*|(?:[-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)|"
    r"\"(?:[^\"\\\r\n]|\\.)*\"|'(?:[^'\\\r\n]|\\.)*'|[{}<>:\[\],;.]|."
)
_PROTO_IDENTIFIER = re.compile(r"[A-Za-z_]\w*")


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON key.")
    return result


def _load_json(data: bytes) -> object:
    try:
        return json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique_json_object)
    except (UnicodeError, ValueError, RecursionError):
        return None


def _key_value_lines(text: str, delimiter: str, required: tuple[str, ...]) -> dict | None:
    keys: set[str] = set()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, found, value = stripped.partition(delimiter)
        key = key.strip()
        if not found or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_. -]*", key) or not value.strip():
            return None
        if key in keys:
            return None
        keys.add(key)
    return {"matched_keys": list(required), "delimiter": delimiter} if set(required) <= keys else None


def _prototxt_fields(text: str, required: tuple[tuple[str, ...], ...]) -> dict | None:
    stack: list[tuple[str, str]] = []
    remaining = set(required)
    max_depth = max(map(len, required), default=0)
    name_before_previous = previous = ""
    for match in _PROTO_TOKEN.finditer(text):
        token = match[0]
        if token[0].isspace() or token[0] == "#":
            continue
        if token in ("{", "<"):
            name = name_before_previous if previous == ":" else previous
            if not _PROTO_IDENTIFIER.fullmatch(name):
                return None
            stack.append((name, "}" if token == "{" else ">"))
            if remaining and len(stack) <= max_depth:
                remaining.discard(tuple(field for field, _ in stack))
        elif token in ("}", ">"):
            if not stack or stack.pop()[1] != token:
                return None
        elif (remaining and previous == ":" and len(stack) < max_depth and token not in (":", ";", ",")
              and _PROTO_IDENTIFIER.fullmatch(name_before_previous)):
            remaining.discard((*[field for field, _ in stack], name_before_previous))
        name_before_previous, previous = previous, token
    if stack or remaining:
        return None
    return {"matched_paths": [".".join(field) for field in required]}


def settings_check(
    *, key_delimiter: str, required_keys: tuple[str, ...], prototxt_paths: tuple[tuple[str, ...], ...] = (),
) -> Callable[[BinaryIO, Path], FormatProbe]:
    def check(stream: BinaryIO, _path: Path) -> FormatProbe:
        data = stream.read(_LIMIT + 1)
        if len(data) <= _LIMIT:
            try:
                text = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = ""
            key_values = _key_value_lines(text, key_delimiter, required_keys)
            if key_values:
                return FormatProbe("text", None, "identified", "The required key-value properties match.", details=key_values)
            if prototxt_paths and (fields := _prototxt_fields(text, prototxt_paths)):
                return FormatProbe("prototxt", None, "identified", "The required nested settings fields match.", details=fields)
        return FormatProbe(None, None, "unknown", "No complete, supported settings structure was observed.")

    return check


def json_member_array_check(field: str) -> Callable[[BinaryIO, Path], FormatProbe]:
    def check(stream: BinaryIO, _path: Path) -> FormatProbe:
        data = stream.read(_LIMIT + 1)
        if len(data) <= _LIMIT:
            members = _load_json(b"{" + data.removeprefix(b"\xef\xbb\xbf") + b"}")
            if (isinstance(members, dict) and set(members) == {field} and isinstance(members[field], list)
                    and all(type(value) is int for value in members[field])):
                return FormatProbe(
                    "json-member", None, "identified", "The JSON member contains the required integer array.",
                    details={"matched_keys": [field]},
                )
        return FormatProbe(None, None, "unknown", "No matching JSON integer-array member was observed.")

    return check


def typed_xml_leaf_check(root_name: str, *, required_types: Mapping[str, str]) -> Callable[[BinaryIO, Path], FormatProbe]:
    def check(stream: BinaryIO, _path: Path) -> FormatProbe:
        data = stream.read(_LIMIT + 1)
        if len(data) <= _LIMIT and b"<!DOCTYPE" not in data.replace(b"\0", b"").upper():
            try:
                root = ET.fromstring(data)
            except ET.ParseError:
                root = None
            if root is not None and root.tag == root_name:
                fields = [node for node in root if node.tag in required_types]
                matched = {node.tag for node in fields if not len(node) and node.get("type") == required_types[node.tag]}
                details = {"root": root_name, "matched_fields": sorted(matched),
                           "missing_fields": sorted(required_types.keys() - matched)}
                if len(fields) == len(matched) == len(required_types):
                    return FormatProbe(
                        "xml", None, "identified", "The XML root contains the expected typed settings fields.",
                        details=details,
                    )
                return FormatProbe(
                    "xml", None, "pending", "The XML root matched but the expected typed settings fields did not.",
                    details={**details, "condition_structure_match": False, "hold_kind": "condition_unspecified"},
                )
        return FormatProbe(None, None, "unknown", "No matching XML root with typed leaf elements was observed.")

    return check


def _has_types(value: object, fields: Mapping[str, type | tuple[type, ...]]) -> bool:
    return isinstance(value, dict) and all(
        type(value.get(key)) in (expected if isinstance(expected, tuple) else (expected,))
        for key, expected in fields.items()
    )


def decode_plist(data: bytes, *, dict_type: type[dict] = dict) -> object:
    """Report malformed plist data as a parse error."""
    try:
        return plistlib.loads(data, dict_type=dict_type)
    except (ValueError, ExpatError, IndexError, AttributeError, OverflowError, RecursionError) as error:
        raise plistlib.InvalidFileException() from error


def _load_plist(stream: BinaryIO) -> object:
    data = stream.read(_LIMIT + 1)
    if len(data) > _LIMIT or not data:
        return None
    xml = data.replace(b"\0", b"")
    if b"<!ENTITY" in xml.upper():
        return None
    try:
        return decode_plist(data)
    except plistlib.InvalidFileException:
        if data.startswith(b"bplist00") or _PLIST_XML_HEADER.match(xml[:4096]):
            return _MALFORMED_PLIST
        return None


def _malformed_plist_probe() -> FormatProbe:
    return FormatProbe("plist", None, "invalid", "The plist header is present, but its contents could not be decoded.",
                       details={"condition_structure_match": False})


def plist_preferences_check(
    *, embedded_key: str, embedded_fields: Mapping[str, type], preference_groups: tuple[Mapping[str, type], ...],
    container_identifier: str, integer_list: str | None = None, identify_variant: bool = False,
) -> Callable[[BinaryIO, Path], FormatProbe]:
    def check(stream: BinaryIO, _path: Path) -> FormatProbe:
        value = _load_plist(stream)
        if value is _MALFORMED_PLIST:
            return _malformed_plist_probe()
        if not isinstance(value, dict):
            return FormatProbe(None, None, "unknown", "No bounded plist dictionary was observed.")
        matched: list[str] = []
        embedded = value.get(embedded_key)
        if isinstance(embedded, bytes):
            if _has_types(_load_json(embedded), embedded_fields):
                matched.append(embedded_key)
        for group in preference_groups:
            if _has_types(value, group):
                matched.extend(group)
        if integer_list is not None:
            items = value.get(integer_list)
            if isinstance(items, list) and all(type(item) is int for item in items):
                matched.append(integer_list)
        has_preferences = bool(matched)
        has_container_identifier = value.get("MCMMetadataIdentifier") == container_identifier
        if has_container_identifier:
            matched.append("MCMMetadataIdentifier")
        if matched:
            details: dict[str, object] = {"matched_keys": sorted(set(matched))}
            if identify_variant and has_preferences != has_container_identifier:
                details["format_variant"] = "preferences" if has_preferences else "container_metadata"
            return FormatProbe(
                "plist", None, "identified", "The plist contains supported properties of the expected type.",
                details=details,
            )
        return FormatProbe(None, None, "unknown", "The plist has no matching typed property or container identifier.")

    return check


def application_session_check(package: str) -> Callable[[BinaryIO, Path], FormatProbe]:
    version_fields = {"version_name": str, "version_code": (str, int)}

    def check(stream: BinaryIO, _path: Path) -> FormatProbe:
        data = stream.read(_LIMIT + 1)
        value = _load_json(data) if len(data) <= _LIMIT else None
        app = isinstance(value, dict) and value.get("app_identifier") == package
        device = _has_types(value, {"build_model": str})
        if app and device:
            return FormatProbe("json", None, "pending", "The JSON matches both app and device session metadata.",
                               details={"condition_structure_match": True})
        if app:
            matched = [key for key, expected in version_fields.items() if _has_types(value, {key: expected})]
            return FormatProbe(
                "json", None, "identified", "Typed app session metadata has the expected package identifier.",
                details={"metadata_role": "stored_app_session_metadata", "matched_keys": ["app_identifier", *matched]},
            )
        if device and "app_identifier" not in value:
            return FormatProbe(
                "json", None, "identified", "The JSON contains a typed session device property.",
                details={"metadata_role": "stored_crash_session_device", "matched_keys": ["build_model"]},
            )
        return FormatProbe(None, None, "unknown", "No supported app or device session metadata matched.")

    return check


def _path_parts(path: str) -> tuple[str, ...]:
    return tuple(part.casefold() for part in path.replace("\\", "/").replace("!", "/").split("/") if part)


def session_device_context(package: str) -> Callable[[DetectionContext, FormatProbe], FormatProbe]:
    check_app = application_session_check(package)

    def confirm(context: DetectionContext, probe: FormatProbe) -> FormatProbe:
        if probe.details.get("metadata_role") != "stored_crash_session_device":
            return probe
        parts = _path_parts(context.original_path)
        directory = parts[:-1]
        if len(parts) >= 4 and parts[-4] == "open-sessions" and parts[-2:] == ("native", "device.json"):
            current = context.inventory.files[context.file_id]
            siblings = [
                item for item in context.inventory.files.values()
                if item.entry_type == "file" and item.file_id != context.file_id and item.parent_id == current.parent_id
                and _path_parts(item.original_path) == (*directory, "app.json")
            ]
            if len(siblings) == 1:
                sibling = siblings[0]
                path = context.resolve_related(sibling.file_id)
                with path.open("rb") as stream:
                    sibling_probe = check_app(stream, path)
                if sibling_probe.details.get("metadata_role") == "stored_app_session_metadata":
                    return replace(
                        probe, basis="The device property is linked to a verified app.json from the same crash session.",
                        details={**probe.details, "companion_app_file_id": str(sibling.file_id)},
                    )
        return replace(probe, status="pending", basis="A verified app.json from the same crash session is required.")

    return confirm


def app_container_context(package: str, *, require_metadata: bool = False) -> Callable[[DetectionContext, FormatProbe], FormatProbe]:
    def confirm(context: DetectionContext, probe: FormatProbe) -> FormatProbe:
        path = _path_parts(context.original_path)
        if not require_metadata and (package.casefold() in path or "MCMMetadataIdentifier" in probe.details.get("matched_keys", ())):
            return probe
        current = context.inventory.files[context.file_id]
        ancestors: set = {current.file_id}
        allow_root_metadata = True
        while current.parent_id is not None and current.parent_id not in ancestors:
            if (parent := context.inventory.files.get(current.parent_id)) is None:
                break
            ancestors.add(parent.file_id)
            if require_metadata and parent.entry_type == "file":
                allow_root_metadata = False
                break
            current = parent
        for anchor in ("library", "documents"):
            if anchor not in path:
                continue
            prefix = path[:path.index(anchor)]
            metadata_path = (*prefix, ".com.apple.mobile_container_manager.metadata.plist")
            matches = [
                item for item in context.inventory.files.values()
                if item.entry_type == "file" and (item.parent_id in ancestors or allow_root_metadata and item.parent_id is None)
                and _path_parts(item.original_path) == metadata_path
            ]
            if len(matches) != 1:
                continue
            file_id = matches[0].file_id
            metadata = context.resolve_related(file_id)
            with metadata.open("rb") as stream:
                value = _load_plist(stream)
            if isinstance(value, dict) and value.get("MCMMetadataIdentifier") == package:
                return replace(probe, confirmed_platform="ios" if require_metadata else probe.confirmed_platform,
                               details={**probe.details, "container_metadata_file_id": str(file_id)})
        return replace(probe, status="pending", basis="The structure matches, but the input has no verified app-container link.")

    return confirm


def inventory_namespaces(*known_paths: str) -> Callable[["DetectionInventory", Iterable[DetectionContext]], dict]:
    suffixes = tuple(_path_parts(path) for path in known_paths)

    def check(inventory: "DetectionInventory", _contexts: Iterable[DetectionContext]) -> dict:
        matches = []
        for entry in inventory.files.values():
            if entry.entry_type != "directory":
                continue
            path = _path_parts(entry.original_path)
            if any(path[-len(suffix):] == suffix for suffix in suffixes):
                matches.append({"file_id": str(entry.file_id), "original_path": entry.original_path})
        if matches:
            return {"status": "observed", "metadata_role": "extraction_namespace",
                    "directories": sorted(matches, key=lambda item: (item["original_path"], item["file_id"]))}
        return {"status": "unknown", "basis": "No registered directory matched the known extraction namespace."}

    return check


def plist_array_check(
    *, required: Mapping[str, type], optional: Mapping[str, type],
) -> Callable[[BinaryIO, Path], FormatProbe]:
    def check(stream: BinaryIO, _path: Path) -> FormatProbe:
        array = _load_plist(stream)
        if array is _MALFORMED_PLIST:
            return _malformed_plist_probe()
        if not isinstance(array, list) or not array:
            return FormatProbe(None, None, "unknown", "No nonempty top-level plist array was observed.")
        matched = sum(
            _has_types(item, required) and _has_types(item, {key: item_type for key, item_type in optional.items() if key in item})
            for item in array
        )
        if matched:
            return FormatProbe(
                "plist", None, "identified", "A top-level plist array contains typed media dictionaries.",
                details={"matched_keys": list(required), "matching_items": matched, "total_items": len(array)},
            )
        return FormatProbe(None, None, "unknown", "No array item has the required typed media fields.")

    return check


def timed_caption_check(
    *, measurements: tuple[tuple[str, str], ...], coordinate_key: str, allow_surrounding_text: bool = False,
) -> Callable[[BinaryIO, Path], FormatProbe]:
    measurements_re = "[ \t]+".join(rf"{re.escape(key)}:[ \t]*{_NUMBER}[ \t]*{re.escape(unit)}" for key, unit in measurements)
    telemetry = rf"{measurements_re}[ \t]+{re.escape(coordinate_key)}:[ \t]*\({_NUMBER},[ \t]*{_NUMBER}\)"
    if allow_surrounding_text:
        matches_body = re.compile(rf"(?<!\S){telemetry}(?!\S)").search
    else:
        matches_body = re.compile(telemetry).fullmatch

    def check(stream: BinaryIO, _path: Path) -> FormatProbe:
        sample = stream.read(_LIMIT + 1)
        limited = len(sample) > _LIMIT
        data = sample[:_LIMIT]
        if limited:
            data = data[:data.rfind(b"\n") + 1]
        try:
            text = data.decode("utf-8-sig").replace("\r\n", "\n")
        except UnicodeError:
            text = ""
        for block in re.split(r"\n[ \t]*\n", text):
            lines = block.strip().splitlines()
            if lines and lines[0].isdigit():
                lines = lines[1:]
            if len(lines) < 2 or not (time := _CUE_LINE.fullmatch(lines[0])) or time[1] > time[2]:
                continue
            if any(matches_body(line.strip()) for line in lines[1:]):
                return FormatProbe(
                    "srt", None, "identified", "A timed caption contains all required telemetry tokens in one cue.",
                    details={"sample_limited": limited},
                )
        return FormatProbe(None, None, "unknown", "No complete cue with the required telemetry fields was observed.")

    return check
