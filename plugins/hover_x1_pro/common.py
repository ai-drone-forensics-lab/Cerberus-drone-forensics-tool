"""HOVER profile helpers and ordered protobuf-text syntax parsing."""

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, replace
import base64
import math
import re

from cerberus_engine.parsing.errors import ParserError, fail
from cerberus_engine.parsing.models import ParsedField
from cerberus_engine.parsing.readers.text_boundaries import balanced_span
from cerberus_engine.plugin_runtime.contracts import DetectionBinding, PluginSpec
from .profile_ids import PROFILE_BINDINGS, PROFILE_REVISION, SQLITE_COMPANIONS


PLUGIN_VERSION = "0.2.2"
RULESET_VERSION = "hover-raw-v3"
OUTPUT_CONTRACT = "cerberus-parsed-record-draft-v1"
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_ADJACENT_ENUM = re.compile(r"([A-Z][A-Z0-9_]*)([a-z][A-Za-z0-9_]*)(?=\s*[:{])")


def _quoted_value(token):
    """Decode protobuf C escapes as UTF-8, including escaped apostrophes."""
    text = token[1:-1]
    output = bytearray()
    index = 0
    simple = {"a": b"\a", "b": b"\b", "f": b"\f", "n": b"\n", "r": b"\r",
              "t": b"\t", "v": b"\v", "\\": b"\\", "'": b"'", '"': b'"', "/": b"/"}
    while index < len(text):
        char = text[index]
        index += 1
        if char != "\\":
            output.extend(char.encode("utf-8"))
            continue
        if index == len(text):
            raise ValueError("Truncated escape")
        code = text[index]
        index += 1
        if code in simple:
            output.extend(simple[code])
        elif code in "01234567":
            start = index - 1
            while index < min(start + 3, len(text)) and text[index] in "01234567":
                index += 1
            value = int(text[start:index], 8)
            if value > 255:
                raise ValueError("Octal escape exceeds one byte")
            output.append(value)
        elif code in "xX":
            start = index
            while index < min(start + 2, len(text)) and text[index] in "0123456789abcdefABCDEF":
                index += 1
            if index == start:
                raise ValueError("Hex escape has no digits")
            output.append(int(text[start:index], 16))
        elif code in "uU":
            length = 4 if code == "u" else 8
            digits = text[index:index + length]
            if len(digits) != length or re.fullmatch(r"[0-9a-fA-F]+", digits) is None:
                raise ValueError("Invalid Unicode escape")
            value = int(digits, 16)
            index += length
            if 0xD800 <= value <= 0xDBFF and text[index:index + 2] == "\\u":
                low = text[index + 2:index + 6]
                if len(low) != 4 or re.fullmatch(r"[0-9a-fA-F]{4}", low) is None or not 0xDC00 <= int(low, 16) <= 0xDFFF:
                    raise ValueError("Invalid surrogate pair")
                value = 0x10000 + (value - 0xD800) * 0x400 + int(low, 16) - 0xDC00
                index += 6
            output.extend(chr(value).encode("utf-8"))
        else:
            raise ValueError("Unsupported string escape")
    try:
        return output.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return bytes(output)


SQLITE_OPTIONS = {"companions": {"wal": "wal", "shm": "shm"}}


def profile(platform, name, definitions, *, artifact_key=None, format_version=None, companions=(),
            data_format=None, format_variant=None):
    bindings = () if artifact_key is None else (DetectionBinding(
        artifact_key, format_version, aircraft_model="Hover X1 Pro", manufacturer="Hover",
        companions=tuple(companions), data_format=data_format, format_variant=format_variant),)
    identity = f"hover.x1_pro.{platform}.{name}"
    bindings = PROFILE_BINDINGS.get(identity, bindings)
    extractions = tuple(replace(item, options={**item.options, "fail_on_field_errors": True}) for item in definitions)
    return PluginSpec("hover_x1_pro", PLUGIN_VERSION, identity, PROFILE_REVISION,
                      RULESET_VERSION, OUTPUT_CONTRACT, extractions, detection_bindings=bindings)


def field(path, value, locator, *, kind=None, context=None, origin="source_value"):
    if kind is None:
        kind = ("null" if value is None else "bool" if type(value) is bool else
                "int" if type(value) is int else "float" if type(value) is float else
                "bytes" if isinstance(value, bytes) else "object" if isinstance(value, Mapping) else
                "array" if isinstance(value, (list, tuple)) else "string")
    metadata = dict(context or {})
    if path.startswith("__parsed."):
        origin = "syntactic_auxiliary"
        metadata.setdefault("section", "auxiliary")
    return ParsedField(path, value, data_type=kind, value_state="null" if value is None else "present",
                       locator=locator, context=metadata, origin=origin)


@dataclass(frozen=True, slots=True)
class Node:
    kind: str
    start: int
    end: int
    value: object = None
    members: tuple = ()
    items: tuple = ()
    annotation: str | None = None

    def get_all(self, name):
        return tuple(value for key, value in self.members if key == name)

    def get(self, name):
        return next((value for key, value in self.members if key == name), None)

    def to_value(self):
        if self.kind == "array":
            return [item.to_value() for item in self.items]
        if self.kind == "object":
            pairs = tuple((key, value.to_value()) for key, value in self.members)
            return dict(pairs) if len({key for key, _ in pairs}) == len(pairs) else pairs
        return self.value


class _Parser:
    def __init__(self, text):
        self.text, self.position, self.nodes = text, 0, 0

    def error(self, message):
        raise fail("PARSE_INVALID_RECORD", message, "plugin.hover.syntax",
                   locator={"char_offset": self.position})

    def skip(self):
        while self.position < len(self.text):
            if self.text[self.position].isspace() or self.text[self.position] in ",;":
                self.position += 1
            elif self.text.startswith("#", self.position):
                end = self.text.find("\n", self.position)
                self.position = len(self.text) if end < 0 else end + 1
            else:
                break

    def spaces(self):
        while self.position < len(self.text):
            if self.text[self.position].isspace():
                self.position += 1
            elif self.text.startswith("#", self.position):
                end = self.text.find("\n", self.position)
                self.position = len(self.text) if end < 0 else end + 1
            else:
                break

    def node(self, depth=0):
        self.skip()
        if depth > 64 or self.nodes > 200_000:
            self.error("The HOVER message exceeds its structural limit.")
        self.nodes += 1
        start = self.position
        if start >= len(self.text):
            self.error("A HOVER field value is missing.")
        char = self.text[start]
        if char == "{":
            self.position += 1
            return self.object(start, depth + 1, closing=True)
        if char == "[":
            self.position += 1
            items = []
            self.spaces()
            while True:
                if self.position >= len(self.text):
                    self.error("A HOVER array is truncated.")
                if self.text[self.position] == "]":
                    self.position += 1
                    return Node("array", start, self.position, items=tuple(items))
                if self.text[self.position] in ",;":
                    self.error("A HOVER array has an empty element.")
                items.append(self.node(depth + 1))
                end = self.position
                self.spaces()
                if self.position < len(self.text) and self.text[self.position] == ",":
                    self.position += 1
                    self.spaces()
                elif self.position < len(self.text) and self.text[self.position] != "]" and self.position == end:
                    self.error("A HOVER array element separator is missing.")
        if char in "\"'":
            quote = char
            self.position += 1
            escaped = False
            while self.position < len(self.text):
                current = self.text[self.position]
                self.position += 1
                if current == quote and not escaped:
                    token = self.text[start:self.position]
                    try:
                        value = _quoted_value(token)
                    except (ValueError, UnicodeError):
                        self.error("A HOVER quoted string is invalid.")
                    return Node("bytes" if isinstance(value, bytes) else "string", start, self.position, value)
                escaped = current == "\\" and not escaped
            self.error("A HOVER quoted string is truncated.")
        for literal, value, kind in (("false", False, "bool"), ("true", True, "bool"),
                                     ("null", None, "null")):
            if self.text.startswith(literal, start):
                after = start + len(literal)
                if after == len(self.text) or not self.text[after].isalnum() or re.match(
                        r"[A-Za-z_][A-Za-z0-9_]*\s*[:{]", self.text[after:]):
                    self.position = after
                    return Node(kind, start, after, value)
        match = _NUMBER.match(self.text, start)
        if match:
            self.position = match.end()
            token = match.group()
            try:
                value = float(token) if any(char in token for char in ".eE") else int(token)
            except ValueError:
                self.error("A HOVER numeric value is invalid.")
            annotation = None
            following = re.match(r"[ \t]*\(", self.text[self.position:])
            if following:
                opening = self.position + following.end() - 1
                _, ending = balanced_span(self.text, opening, max_depth=64)
                annotation = self.text[opening:ending]
                self.position = ending
            return Node("float" if type(value) is float else "int", start, self.position, value,
                        annotation=annotation)
        adjacent = _ADJACENT_ENUM.match(self.text, start)
        if adjacent:
            self.position = start + len(adjacent.group(1))
            return Node("enum", start, self.position, adjacent.group(1))
        end = start
        while end < len(self.text) and not self.text[end].isspace() and self.text[end] not in ",;:{}[]":
            end += 1
        if end == start:
            self.error("A HOVER field value has an invalid boundary.")
        self.position = end
        token = self.text[start:end]
        if token.casefold() in {"nan", "inf", "+inf", "-inf", "infinity", "+infinity", "-infinity"}:
            return Node("float", start, end, float(token))
        return Node("enum", start, end, token)

    def object(self, start, depth, *, closing):
        members = []
        while True:
            self.skip()
            if self.position >= len(self.text):
                if closing:
                    self.error("A HOVER object is truncated.")
                return Node("object", start, self.position, members=tuple(members))
            if self.text[self.position] == "}":
                if not closing:
                    self.error("A HOVER object has an unexpected closing brace.")
                self.position += 1
                return Node("object", start, self.position, members=tuple(members))
            if self.text[self.position] in "\"'":
                name = self.node(depth)
                if name.kind != "string":
                    self.error("A HOVER object key is invalid.")
                if not isinstance(name.value, str):
                    self.error("A HOVER object key is not valid text.")
                key = name.value
            else:
                match = _IDENTIFIER.match(self.text, self.position)
                if not match:
                    self.error("A HOVER object key is invalid.")
                key, self.position = match.group(), match.end()
            self.skip()
            if self.position < len(self.text) and self.text[self.position] in ":=":
                self.position += 1
            elif self.position >= len(self.text) or self.text[self.position] != "{":
                self.error("A HOVER field separator is missing.")
            members.append((key, self.node(depth + 1)))


def parse_proto(text):
    """Parse one explicit or implicit object without discarding duplicate members."""
    if not isinstance(text, str):
        raise TypeError("HOVER message text must be a string")
    parser = _Parser(text)
    parser.skip()
    result = parser.node() if parser.position < len(text) and text[parser.position] in "{[" else parser.object(0, 0, closing=False)
    parser.skip()
    if parser.position != len(text):
        parser.error("A HOVER message has trailing content.")
    return result


def walk_nodes(node, prefix="", *, repeated=()):
    if prefix:
        yield prefix, node
    if node.kind == "object":
        counts = Counter(key for key, _ in node.members)
        seen = Counter()
        for key, child in node.members:
            name = f"{prefix}.{key}" if prefix else key
            if counts[key] > 1 or (child.kind != "array" and (key in repeated or name in repeated)):
                name += f"[{seen[key]}]"
            seen[key] += 1
            yield from walk_nodes(child, name, repeated=repeated)
    elif node.kind == "array":
        for index, child in enumerate(node.items):
            yield from walk_nodes(child, f"{prefix}[{index}]", repeated=repeated)


def node_locator(text, node, locator, *, byte_offset=None):
    result = dict(locator)
    base = byte_offset if byte_offset is not None else locator.get("byte_offset")
    if type(base) is int:
        result.update(byte_offset=base + len(text[:node.start].encode("utf-8")),
                      byte_length=len(text[node.start:node.end].encode("utf-8")))
    else:
        result.update(char_start=node.start, char_end=node.end)
    if type(locator.get("line_start")) is int:
        result["line_start"] = locator["line_start"] + text[:node.start].count("\n")
        result["line_end"] = locator["line_start"] + text[:node.end].count("\n")
    return result


def component_node(node, locator_for, *, path="", parent=None):
    """Export source AST kinds and spans without guessing child metadata."""
    kinds = {"object": "object", "array": "array", "string": "string", "enum": "enum",
             "bool": "boolean", "int": "integer", "float": "float", "bytes": "bytes", "null": "null"}
    if node.kind not in kinds:
        raise ValueError("The source node has no registered component kind")
    location = locator_for(node)
    result = {"node_kind": kinds[node.kind], "value_type": node.kind, "type_basis": "source_ast",
              "field_status": "ok", "presence": "explicit_null" if node.kind == "null" else "present",
              "locator": dict(location) if location is not None else None,
              "component_path": path, "parent_path": parent}
    if node.kind == "object":
        counts = Counter()
        members = []
        for index, (name, child) in enumerate(node.members):
            members.append({"name": name, "occurrence": counts[name], "name_locator": None,
                            "node": component_node(child, locator_for,
                                path=path + f"/members/{index}/node", parent=path)})
            counts[name] += 1
        result.update(member_order="source", members=members, missing_members=[])
    elif node.kind == "array":
        result["items"] = [component_node(child, locator_for, path=path + f"/items/{index}", parent=path)
                           for index, child in enumerate(node.items)]
    elif node.kind == "bytes":
        result.update(value_encoding="binary_base64", value=base64.b64encode(node.value).decode("ascii"))
    elif node.kind == "int" and abs(node.value) > 2**53 - 1:
        result.update(value_encoding="int_decimal", value=str(node.value))
    else:
        if node.kind == "float" and not math.isfinite(node.value):
            raise ValueError("A textual non-finite value has no verified source IEEE bits")
        result.update(value_encoding="native", value=node.value)
    return result


def component_metadata(node, locator_for):
    """Attach an AST only when its original typed values can be exported."""
    if node.kind not in {"object", "array"}:
        return {}
    try:
        return {"component": component_node(node, locator_for)}
    except ValueError as error:
        return {"component_export_limit": str(error)}


def parse_message(text, locator, prefix="", *, byte_offset=None, repeated=(), include_containers=False):
    try:
        node = parse_proto(text)
    except ParserError as error:
        position = error.diagnostic.locator.get("char_offset")
        location = dict(locator)
        base = byte_offset if byte_offset is not None else locator.get("byte_offset")
        if type(position) is int and type(base) is int:
            location.update(byte_offset=base + len(text[:position].encode("utf-8")), byte_length=0)
        else:
            location.update(error.diagnostic.locator)
        raise ParserError(replace(error.diagnostic, locator=location,
                                  details={**error.diagnostic.details, "parent_locator": dict(locator)})) from error
    result = []
    for path, item in walk_nodes(node, prefix, repeated=repeated):
        if item.kind in {"object", "array"} and (item.members or item.items) and not include_containers:
            continue
        metadata = {"raw_text": text[item.start:item.end], "source_semantics": {}}
        metadata.update(component_metadata(item,
            lambda child: node_locator(text, child, locator, byte_offset=byte_offset)))
        if item.annotation is not None:
            metadata["numeric_annotation"] = item.annotation
        if item.kind == "object" and len({key for key, _ in item.members}) != len(item.members):
            metadata["object_pairs"] = True
        parent = path.rsplit(".", 1)[0] if "." in path else None
        if parent:
            metadata["parent_ref"] = parent
        index = re.search(r"\[([0-9]+)\](?:\.[^.]+)?$", path)
        if index:
            metadata["array_index"] = int(index.group(1))
        result.append(field(path, item.to_value(), node_locator(text, item, locator, byte_offset=byte_offset),
                            kind="string" if item.kind == "enum" else item.kind, context=metadata))
    return tuple(result)
