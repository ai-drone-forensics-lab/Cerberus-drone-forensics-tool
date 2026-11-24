"""HOVER profile helpers and ordered protobuf-text syntax parsing."""

import ast
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
import json
import math
import re

from cerberus_engine.parsing.errors import fail
from cerberus_engine.parsing.models import ParsedField
from cerberus_engine.plugin_runtime.contracts import DetectionBinding, PluginSpec


PLUGIN_VERSION = "0.2.0"
RULESET_VERSION = "hover-raw-v1"
OUTPUT_CONTRACT = "cerberus-parsed-record-draft-v1"
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_ADJACENT_ENUM = re.compile(r"([A-Z][A-Z0-9_]*)([a-z][A-Za-z0-9_]*)(?=\s*[:{])")


def profile(platform, name, definitions, *, artifact_key=None, format_version=None, companions=()):
    bindings = () if artifact_key is None else (DetectionBinding(
        artifact_key, format_version, aircraft_model="Hover X1 Pro", manufacturer="Hover",
        companions=tuple(companions)),)
    return PluginSpec("hover_x1_pro", PLUGIN_VERSION, f"hover.x1_pro.{platform}.{name}", "1",
                      RULESET_VERSION, OUTPUT_CONTRACT, tuple(definitions), detection_bindings=bindings)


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
            while True:
                self.skip()
                if self.position >= len(self.text):
                    self.error("A HOVER array is truncated.")
                if self.text[self.position] == "]":
                    self.position += 1
                    return Node("array", start, self.position, items=tuple(items))
                items.append(self.node(depth + 1))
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
                        value = json.loads(token) if quote == '"' else ast.literal_eval(token)
                    except (ValueError, SyntaxError):
                        self.error("A HOVER quoted string is invalid.")
                    return Node("string", start, self.position, value)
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
            return Node("float" if type(value) is float else "int", start, self.position, value)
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
            if counts[key] > 1 or key in repeated or name in repeated:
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


def parse_message(text, locator, prefix="", *, byte_offset=None, repeated=(), include_containers=False):
    node = parse_proto(text)
    result = []
    for path, item in walk_nodes(node, prefix, repeated=repeated):
        if item.kind in {"object", "array"} and (item.members or item.items) and not include_containers:
            continue
        metadata = {"raw_text": text[item.start:item.end], "source_semantics": {}}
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
