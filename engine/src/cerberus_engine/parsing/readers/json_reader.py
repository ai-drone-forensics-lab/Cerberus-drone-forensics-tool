"""Read JSON values while retaining duplicate members and number lexemes."""

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime
import json
import math
import plistlib

from cerberus_engine.parsing.errors import fail
from cerberus_engine.parsing.models import ParsedField, ReadRecord


class ObjectPairs(list):
    """Distinguish JSON objects from arrays without discarding duplicate keys."""


@dataclass(frozen=True, slots=True)
class NumberToken:
    value: int | float
    lexeme: str


def _pointer(tokens):
    return "".join("/" + str(token).replace("~", "~0").replace("/", "~1") for token in tokens)


def _tokens(value):
    if value in (None, "", "$"):
        return ()
    if isinstance(value, str):
        if not value.startswith("/"):
            raise fail("READER_INVALID_OPTIONS", "Paths must use JSON Pointer syntax.", "parser.readers.json")
        result = []
        for token in value[1:].split("/"):
            index = 0
            while index < len(token):
                if token[index] == "~":
                    if index + 1 == len(token) or token[index + 1] not in "01":
                        raise fail("READER_INVALID_OPTIONS", "A JSON Pointer escape is invalid.", "parser.readers.json")
                    index += 1
                index += 1
            result.append(token.replace("~1", "/").replace("~0", "~"))
        return tuple(result)
    if isinstance(value, (list, tuple)) and all(type(item) in {str, int} for item in value):
        return tuple(value)
    raise fail("READER_INVALID_OPTIONS", "A path must be a JSON Pointer or token sequence.", "parser.readers.json")


def _items(value):
    if isinstance(value, ObjectPairs):
        return iter(value)
    if isinstance(value, Mapping):
        return iter(value.items())
    return None


def _is_array(value):
    return isinstance(value, (list, tuple)) and not isinstance(value, ObjectPairs)


def _select(value, tokens, path=(), ancestry=()):
    if not tokens:
        yield value, path, ancestry
        return
    token, *remaining = tokens
    items = _items(value)
    if items is not None:
        counts = Counter()
        for key, child in items:
            occurrence = counts[key]
            counts[key] += 1
            if key == token:
                child_path = path + (key,)
                marker = {"path": _pointer(child_path), "occurrence": occurrence}
                yield from _select(child, remaining, child_path, ancestry + (marker,))
    elif _is_array(value):
        if type(token) is int:
            index = token
        elif isinstance(token, str) and token.isascii() and token.isdigit() and (token == "0" or not token.startswith("0")):
            index = int(token)
        else:
            return
        if 0 <= index < len(value):
            yield from _select(value[index], remaining, path + (index,), ancestry)


def _leaves(value, path, ancestry, check_cancel, depth, max_depth):
    check_cancel()
    if depth > max_depth:
        raise fail("PARSE_DEPTH_LIMIT", "The structured value exceeds the depth limit.", "parser.readers.json")
    items = _items(value)
    if items is not None:
        pairs = list(items)
        if not pairs:
            yield {}, path, ancestry
        else:
            counts = Counter()
            for key, child in pairs:
                occurrence = counts[key]
                counts[key] += 1
                child_path = path + (key,)
                marker = {"path": _pointer(child_path), "occurrence": occurrence}
                yield from _leaves(child, child_path, ancestry + (marker,), check_cancel, depth + 1, max_depth)
    elif _is_array(value):
        if not value:
            yield [], path, ancestry
        else:
            for index, child in enumerate(value):
                yield from _leaves(child, path + (index,), ancestry, check_cancel, depth + 1, max_depth)
    else:
        yield value, path, ancestry


def _field(value, path, occurrence, locator, context):
    if isinstance(value, NumberToken):
        context = {**context, "raw_number_lexeme": value.lexeme}
        if isinstance(value.value, float) and not math.isfinite(value.value):
            return ParsedField(_pointer(path) or "/", value.lexeme, data_type="number",
                               value_encoding="json-number-lexeme", locator=locator,
                               occurrence=occurrence, context=context)
        value = value.value
    if value is None:
        data_type, state = "null", "null"
    elif type(value) is bool:
        data_type, state = "bool", "present"
    elif isinstance(value, int):
        data_type, state = "integer", "present"
    elif isinstance(value, float):
        data_type, state = "float", "present"
    elif isinstance(value, str):
        data_type, state = "string", "present"
    elif isinstance(value, bytes):
        data_type, state = "bytes", "present"
    elif isinstance(value, datetime):
        data_type, state = "datetime", "present"
    elif isinstance(value, date):
        data_type, state = "date", "present"
    elif isinstance(value, plistlib.UID):
        data_type, state = "plist_uid", "present"
        context = {**context, "plist_type": "UID"}
        value = value.data
    elif isinstance(value, Mapping):
        data_type, state = "object", "present"
    elif _is_array(value):
        data_type, state = "array", "present"
    else:
        raise fail("PARSE_UNSUPPORTED_VALUE", "The structured value type is not supported.", "parser.readers.json")
    return ParsedField(_pointer(path) or "/", value, data_type=data_type, value_state=state,
                       locator=locator, occurrence=occurrence, context=context)


def _whole_field(value, path, occurrence, locator, context, check_cancel, max_depth, max_nodes):
    """Keep selected containers intact without losing duplicate object members."""
    if _items(value) is None and not _is_array(value):
        return _field(value, path, occurrence, locator, context)
    metadata = []
    visited = 0
    active = set()

    def convert(node, current, ancestry, depth):
        nonlocal visited
        check_cancel()
        visited += 1
        if visited > max_nodes:
            raise fail("PARSE_COMPONENT_LIMIT", "The selected value exceeds its component limit.", "parser.readers.json")
        if depth > max_depth:
            raise fail("PARSE_DEPTH_LIMIT", "The structured value exceeds the depth limit.", "parser.readers.json")
        pairs = _items(node)
        is_array = _is_array(node)
        if pairs is not None or is_array:
            identity = id(node)
            if identity in active:
                raise fail("PARSE_CYCLIC_VALUE", "Cyclic values cannot form a source record.", "parser.readers.json")
            active.add(identity)
            try:
                if pairs is not None:
                    native, members, counts = {}, [], Counter()
                    tagged = False
                    for key, child in pairs:
                        if not isinstance(key, str):
                            raise fail("PARSE_UNSUPPORTED_VALUE", "Structured object keys must be strings.", "parser.readers.json")
                        index = counts[key]
                        counts[key] += 1
                        child_path = current + (key,)
                        marker = {"path": _pointer(child_path), "occurrence": index}
                        child_native, child_tree, child_tagged = convert(child, child_path, ancestry + (marker,), depth + 1)
                        tagged = tagged or child_tagged or index > 0
                        native[key] = child_native
                        members.append({"key": key, "occurrence": index, "value": child_tree})
                    return native, {"type": "object", "members": members}, tagged
                native, children, tagged = [], [], False
                for index, child in enumerate(node):
                    child_native, child_tree, child_tagged = convert(child, current + (index,), ancestry, depth + 1)
                    native.append(child_native)
                    children.append(child_tree)
                    tagged = tagged or child_tagged
                return native, {"type": "array", "items": children}, tagged
            finally:
                active.remove(identity)
        raw_number = node if isinstance(node, NumberToken) else None
        if raw_number is not None:
            node = raw_number.value
        tagged = raw_number is not None and isinstance(node, float) and not math.isfinite(node)
        if tagged:
            kind, native = "number", raw_number.lexeme
            tree = {"type": kind, "raw_number_lexeme": raw_number.lexeme}
        else:
            if node is None:
                kind = "null"
            elif type(node) is bool:
                kind = "bool"
            elif isinstance(node, int):
                kind = "integer"
            elif isinstance(node, float):
                kind = "float"
            elif isinstance(node, str):
                kind = "string"
            elif isinstance(node, bytes):
                kind = "bytes"
            elif isinstance(node, datetime):
                kind = "datetime"
            elif isinstance(node, date):
                kind = "date"
            elif isinstance(node, plistlib.UID):
                kind, node = "plist_uid", node.data
            else:
                raise fail("PARSE_UNSUPPORTED_VALUE", "The structured value type is not supported.", "parser.readers.json")
            native = node
            tree = {"type": kind, "value": native}
        if raw_number is not None:
            tree["raw_number_lexeme"] = raw_number.lexeme
        if raw_number is not None or kind == "plist_uid":
            item = {"path": _pointer(current), "data_type": kind, "member_occurrences": ancestry}
            if raw_number is not None:
                item["raw_number_lexeme"] = raw_number.lexeme
            metadata.append(item)
        return native, tree, tagged

    native, tree, tagged = convert(value, path, (), 0)
    encoding = "structured-components-v1" if tagged else "json"
    combined_context = {**context, "component_metadata": metadata}
    if tagged:
        combined_context["component_representation"] = "typed object members, arrays, and scalar nodes"
    return ParsedField(_pointer(path) or "/", tree if tagged else native,
                       data_type="object" if _items(value) is not None else "array",
                       value_encoding=encoding, locator=locator, occurrence=occurrence,
                       context=combined_context)


def iter_value_records(value, options, *, kind, check_cancel, base_locator=None, raw_context=None):
    """Select values and flatten leaves with exact logical locations."""
    path_tokens = _tokens(options.get("path", ""))
    iterate = options.get("iterate", False)
    flatten = options.get("flatten", True)
    if type(iterate) is not bool or type(flatten) is not bool:
        raise fail("READER_INVALID_OPTIONS", "The iterate and flatten options must be boolean.", "parser.readers.json")
    max_depth = options.get("max_depth", 128)
    max_fields = options.get("max_fields", 100000)
    max_nodes = options.get("max_component_nodes", 100000)
    if type(max_depth) is not int or not 1 <= max_depth <= 256 or type(max_fields) is not int or max_fields < 1:
        raise fail("READER_INVALID_OPTIONS", "Structured reader limits are invalid.", "parser.readers.json")
    if type(max_nodes) is not int or max_nodes < 1:
        raise fail("READER_INVALID_OPTIONS", "The component limit must be a positive integer.", "parser.readers.json")
    selected_fields = options.get("fields")
    if selected_fields is not None:
        if not isinstance(selected_fields, (list, tuple)) or not selected_fields:
            raise fail("READER_INVALID_OPTIONS", "Fields must be a nonempty sequence of paths.", "parser.readers.json")
        selected_fields = tuple(_tokens(item) for item in selected_fields)
    found = False
    sequence = 0
    for selected, selected_path, selected_ancestry in _select(value, path_tokens):
        found = True
        check_cancel()
        if iterate:
            if not _is_array(selected):
                raise fail("PARSE_EXPECTED_ARRAY", "The selected value is not an array.", "parser.readers.json")
            elements = (((item, selected_path + (index,), index) for index, item in enumerate(selected))
                        if selected else ((selected, selected_path, None),))
        else:
            elements = ((selected, selected_path, selected_path[-1] if selected_path and type(selected_path[-1]) is int else None),)
        for node, record_path, element_index in elements:
            check_cancel()
            locator = {**(base_locator or {}), "kind": kind, "path": _pointer(record_path),
                       "member_occurrences": selected_ancestry}
            fields = []
            counts = Counter()
            seen_locations = set()
            selections = [None] if selected_fields is None else selected_fields
            for field_selection in selections:
                if field_selection is None:
                    parts = ((node, record_path, selected_ancestry),)
                else:
                    parts = _select(node, field_selection, record_path, selected_ancestry)
                matched = False
                for part, part_path, part_ancestry in parts:
                    matched = True
                    values = (_leaves(part, part_path, part_ancestry, check_cancel, 0, max_depth)
                              if flatten else ((part, part_path, part_ancestry),))
                    for leaf, leaf_path, ancestry in values:
                        identity = (leaf_path, tuple((item["path"], item["occurrence"]) for item in ancestry))
                        if identity in seen_locations:
                            continue
                        seen_locations.add(identity)
                        field_path = _pointer(leaf_path) or "/"
                        occurrence = counts[field_path]
                        counts[field_path] += 1
                        field_locator = {**(base_locator or {}), "kind": kind,
                                         "path": _pointer(leaf_path), "member_occurrences": ancestry}
                        fields.append(_field(leaf, leaf_path, occurrence, field_locator, raw_context or {})
                                      if flatten else _whole_field(leaf, leaf_path, occurrence, field_locator,
                                                                 raw_context or {}, check_cancel, max_depth, max_nodes))
                        if len(fields) > max_fields:
                            raise fail("PARSE_FIELD_LIMIT", "The record exceeds its field limit.", "parser.readers.json")
                if not matched:
                    missing_path = record_path + field_selection
                    field_path = _pointer(missing_path) or "/"
                    fields.append(ParsedField(field_path, value_state="absent", occurrence=counts[field_path],
                                              locator={"kind": kind, "path": _pointer(missing_path)}))
                    counts[field_path] += 1
                    if len(fields) > max_fields:
                        raise fail("PARSE_FIELD_LIMIT", "The record exceeds its field limit.", "parser.readers.json")
            parent_locator = None
            if element_index is not None:
                parent_locator = {**(base_locator or {}), "kind": kind, "path": _pointer(record_path[:-1])}
            yield ReadRecord(tuple(fields), locator, source_sequence=sequence,
                             locator_schema_version=f"{kind}-path-v1",
                             parent_locator=parent_locator, element_index=element_index)
            sequence += 1
    if not found:
        raise fail("PARSE_PATH_NOT_FOUND", "The selected structured path was not found.", "parser.readers.json")


def _loads(text, check_cancel):
    check_cancel()
    def reject_constant(_value):
        raise ValueError("Non-JSON numeric constant")
    try:
        value = json.loads(text, object_pairs_hook=ObjectPairs,
                           parse_int=lambda raw: NumberToken(int(raw), raw),
                           parse_float=lambda raw: NumberToken(float(raw), raw),
                           parse_constant=reject_constant)
    except (ValueError, UnicodeDecodeError):
        raise fail("PARSE_INVALID_JSON", "The JSON value could not be decoded.", "parser.readers.json") from None
    except RecursionError:
        raise fail("PARSE_DEPTH_LIMIT", "The JSON value exceeds the depth limit.", "parser.readers.json") from None
    check_cancel()
    return value


class JsonReader:
    reader_version = "json-v1"

    def __init__(self, mode="json"):
        if mode not in {"json", "jsonl"}:
            raise ValueError("Unsupported JSON reader mode")
        self.mode = mode
        self.reader_version = "jsonl-v1" if mode == "jsonl" else "json-v1"

    def parse_value(self, value, options=None, check_cancel=None, parent_locator=None):
        """Decode only an explicitly selected string or bytes value."""
        options = options or {}
        check_cancel = check_cancel or (lambda: None)
        if not isinstance(value, (str, bytes)):
            raise fail("PARSE_EXPECTED_JSON_TEXT", "Embedded JSON must be text or bytes.", "parser.readers.json")
        limit = options.get("max_document_bytes", 8 * 1024 * 1024)
        if type(limit) is not int or limit < 1:
            raise fail("READER_INVALID_OPTIONS", "The document size limit is invalid.", "parser.readers.json")
        if len(value.encode("utf-8") if isinstance(value, str) else value) > limit:
            raise fail("INPUT_SIZE_LIMIT", "The embedded JSON exceeds the document limit.", "parser.readers.json")
        parsed = _loads(value, check_cancel)
        base = {"embedded": True}
        if parent_locator is not None:
            base["container_locator"] = parent_locator
        yield from iter_value_records(parsed, options, kind="json", check_cancel=check_cancel,
                                      base_locator=base, raw_context={"embedded_source_value": value})

    def read_source(self, source, options):
        mode = options.get("mode", self.mode)
        encoding = options.get("encoding", "utf-8-sig")
        if not isinstance(encoding, str) or mode not in {"json", "jsonl"}:
            raise fail("READER_INVALID_OPTIONS", "JSON reader options are invalid.", "parser.readers.json")
        if mode == "json":
            data = source.read_document()
            try:
                text = data.decode(encoding, errors="strict")
            except (UnicodeDecodeError, LookupError):
                raise fail("PARSE_DECODE_FAILED", "The JSON text encoding is invalid.", "parser.readers.json") from None
            parsed = _loads(text, source.check_cancel)
            yield from iter_value_records(parsed, options, kind="json", check_cancel=source.check_cancel)
            return
        skip_blank = options.get("skip_blank_lines", False)
        if type(skip_blank) is not bool:
            raise fail("READER_INVALID_OPTIONS", "The blank-line option must be boolean.", "parser.readers.json")
        offset, line_number, sequence = 0, 0, 0
        with source.open_binary() as stream:
            while True:
                source.check_cancel()
                line = stream.readline(source.max_document_bytes + 1)
                if not line:
                    break
                line_number += 1
                if len(line) > source.max_document_bytes:
                    raise fail("INPUT_SIZE_LIMIT", "A JSONL line exceeds the document limit.", "parser.readers.json")
                if not line.strip():
                    if not skip_blank:
                        raise fail("PARSE_JSONL_EMPTY_LINE", "A JSONL record is empty.", "parser.readers.json",
                                   locator={"kind": "jsonl", "line_number": line_number})
                    offset += len(line)
                    continue
                try:
                    text = line.decode(encoding, errors="strict")
                except (UnicodeDecodeError, LookupError):
                    raise fail("PARSE_DECODE_FAILED", "The JSONL text encoding is invalid.", "parser.readers.json",
                               locator={"kind": "jsonl", "line_number": line_number}) from None
                try:
                    parsed = _loads(text, source.check_cancel)
                except Exception as error:
                    from cerberus_engine.parsing.errors import ParserError
                    if isinstance(error, ParserError):
                        raise ParserError(replace(error.diagnostic, locator={"kind": "jsonl", "line_number": line_number})) from error
                    raise
                base = {"line_number": line_number, "line_byte_offset": offset, "line_byte_length": len(line)}
                for record in iter_value_records(parsed, options, kind="jsonl", check_cancel=source.check_cancel,
                                                 base_locator=base):
                    yield replace(record, source_sequence=sequence)
                    sequence += 1
                offset += len(line)
