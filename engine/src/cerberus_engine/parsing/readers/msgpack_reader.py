"""Bounded MessagePack values with typed keys and duplicate entries."""

from collections import Counter
from collections.abc import Mapping

from cerberus_engine.parsing.errors import Diagnostic, ParserError, fail
from cerberus_engine.parsing.models import ParsedField, ReadRecord
from .json_reader import _pointer, _tokens


MODULE = "parser.readers.msgpack"


class _Pairs(list):
    pass


def _bad_text(value):
    return isinstance(value, str) and any(0xDC80 <= ord(char) <= 0xDCFF for char in value)


def _key(value, depth=0):
    import msgpack
    if depth > 128:
        raise fail("PARSE_DEPTH_LIMIT", "The MessagePack map key exceeds its depth limit.", MODULE)
    if isinstance(value, _Pairs):
        return {"type": "map", "pairs": [[_key(k, depth + 1), _key(v, depth + 1)] for k, v in value]}
    if isinstance(value, list):
        return {"type": "array", "items": [_key(item, depth + 1) for item in value]}
    if isinstance(value, msgpack.ExtType):
        return {"type": "extension", "code": value.code, "data": value.data}
    if isinstance(value, msgpack.Timestamp):
        return {"type": "timestamp", "seconds": value.seconds, "nanoseconds": value.nanoseconds}
    if _bad_text(value):
        return {"type": "string", "encoding": "invalid-utf8", "data": value.encode("utf-8", "surrogateescape")}
    return {"type": type(value).__name__, "value": value}


def _display(value, ordinal):
    return value if isinstance(value, str) and not _bad_text(value) else f"@key[{ordinal}]"


def _select(value, tokens, path=(), key_path=()):
    if not tokens:
        yield value, path, key_path
        return
    token, *remaining = tokens
    if isinstance(value, _Pairs):
        for ordinal, (key, child) in enumerate(value):
            if type(key) is type(token) and key == token:
                marker = {"entry_index": ordinal, "key": _key(key)}
                yield from _select(child, remaining, path + (_display(key, ordinal),), key_path + (marker,))
    elif isinstance(value, list):
        if type(token) is int:
            index = token
        elif isinstance(token, str) and token.isascii() and token.isdigit() and (token == "0" or not token.startswith("0")):
            index = int(token)
        else:
            return
        if 0 <= index < len(value):
            yield from _select(value[index], remaining, path + (index,), key_path)


def _leaves(value, path, key_path, check, depth, maximum):
    check()
    if depth > maximum:
        raise fail("PARSE_DEPTH_LIMIT", "The MessagePack value exceeds its depth limit.", MODULE)
    if isinstance(value, _Pairs):
        if not value:
            yield {}, path, key_path
        for ordinal, (key, child) in enumerate(value):
            marker = {"entry_index": ordinal, "key": _key(key)}
            yield from _leaves(child, path + (_display(key, ordinal),), key_path + (marker,), check, depth + 1, maximum)
    elif isinstance(value, list):
        if not value:
            yield [], path, key_path
        for index, child in enumerate(value):
            yield from _leaves(child, path + (index,), key_path, check, depth + 1, maximum)
    else:
        yield value, path, key_path


def _field(value, path, occurrence, locator, context):
    import msgpack
    if isinstance(value, msgpack.ExtType):
        value, data_type = value.data, "msgpack_extension"
        context = {**context, "extension_code": locator["extension_code"]}
    elif isinstance(value, msgpack.Timestamp):
        value = {"seconds": value.seconds, "nanoseconds": value.nanoseconds}
        data_type = "msgpack_timestamp"
        context = {**context, "extension_code": -1}
    elif value is None:
        data_type = "null"
    elif type(value) is bool:
        data_type = "bool"
    elif isinstance(value, int):
        data_type = "integer"
    elif isinstance(value, float):
        data_type = "float"
    elif isinstance(value, str):
        data_type = "string"
    elif isinstance(value, bytes):
        data_type = "bytes"
    elif isinstance(value, dict):
        data_type = "map"
    else:
        data_type = "array"
    if _bad_text(value):
        diagnostic = Diagnostic("PARSE_DECODE_FAILED", "MessagePack string is not valid UTF-8.", MODULE,
                                scope="field", locator=locator)
        return ParsedField(_pointer(path) or "/", value_state="unreadable", data_type="string",
                           occurrence=occurrence, locator=locator, diagnostic=diagnostic,
                           value_encoding="hex", context={**context, "raw_value_hex": value.encode("utf-8", "surrogateescape").hex()})
    return ParsedField(_pointer(path) or "/", value, data_type=data_type,
                       value_state="null" if value is None else "present", locator=locator,
                       occurrence=occurrence, context=context,
                       value_encoding="base64" if isinstance(value, bytes) else "json")


def _records(value, options, check, base, raw_context):
    import msgpack
    path_tokens = _tokens(options.get("path", ""))
    iterate = options.get("iterate", False)
    maximum = options.get("max_depth", 128)
    max_fields = options.get("max_fields", 100000)
    if type(iterate) is not bool or type(maximum) is not int or not 1 <= maximum <= 256 or type(max_fields) is not int or max_fields < 1:
        raise fail("READER_INVALID_OPTIONS", "MessagePack selection limits are invalid.", MODULE)
    requested = options.get("fields")
    if requested is not None:
        if not isinstance(requested, (tuple, list)) or not requested:
            raise fail("READER_INVALID_OPTIONS", "MessagePack fields must be a nonempty path sequence.", MODULE)
        requested = tuple(_tokens(item) for item in requested)
    found, sequence = False, 0
    for node, path, keys in _select(value, path_tokens):
        found = True
        if iterate:
            if not isinstance(node, list) or isinstance(node, _Pairs):
                raise fail("PARSE_EXPECTED_ARRAY", "The selected MessagePack value is not an array.", MODULE)
            elements = ((item, path + (index,), index) for index, item in enumerate(node)) if node else ((node, path, None),)
        else:
            elements = ((node, path, path[-1] if path and type(path[-1]) is int else None),)
        for element, position, array_index in elements:
            check()
            locator = {**base, "kind": "msgpack", "path": _pointer(position), "key_path": keys}
            fields, counts, seen = [], Counter(), set()
            for selection in ([None] if requested is None else requested):
                matched = False
                selections = ((element, position, keys),) if selection is None else _select(element, selection, position, keys)
                for part, selected_path, selected_keys in selections:
                    matched = True
                    for leaf, leaf_path, leaf_keys in _leaves(part, selected_path, selected_keys, check, 0, maximum):
                        identity = (leaf_path, tuple(marker["entry_index"] for marker in leaf_keys))
                        if identity in seen:
                            continue
                        seen.add(identity)
                        label = _pointer(leaf_path) or "/"
                        field_locator = {**base, "kind": "msgpack", "path": _pointer(leaf_path), "key_path": leaf_keys}
                        if isinstance(leaf, msgpack.ExtType):
                            field_locator["extension_code"] = leaf.code
                        fields.append(_field(leaf, leaf_path, counts[label], field_locator, raw_context))
                        counts[label] += 1
                        if len(fields) > max_fields:
                            raise fail("PARSE_FIELD_LIMIT", "The MessagePack record exceeds its field limit.", MODULE)
                if not matched:
                    absent_path = position + selection
                    label = _pointer(absent_path) or "/"
                    fields.append(ParsedField(label, value_state="absent", locator={"kind": "msgpack", "path": _pointer(absent_path)}, occurrence=counts[label]))
                    counts[label] += 1
                    if len(fields) > max_fields:
                        raise fail("PARSE_FIELD_LIMIT", "The MessagePack record exceeds its field limit.", MODULE)
            parent = {**base, "kind": "msgpack", "path": _pointer(position[:-1])} if array_index is not None else None
            yield ReadRecord(tuple(fields), locator, sequence, "msgpack-path-v1", parent, array_index)
            sequence += 1
    if not found:
        raise fail("PARSE_PATH_NOT_FOUND", "The selected MessagePack path was not found.", MODULE)


def _unpacker(stream=None, *, limit):
    import msgpack
    return msgpack.Unpacker(stream, raw=False, unicode_errors="surrogateescape", strict_map_key=False,
                            object_pairs_hook=_Pairs, max_buffer_size=limit,
                            max_str_len=limit, max_bin_len=limit, max_array_len=limit,
                            max_map_len=limit, max_ext_len=limit)


class MsgpackReader:
    reader_version = "msgpack-v1"

    def parse_value(self, value, options=None, check_cancel=None, parent_locator=None):
        options, check = options or {}, check_cancel or (lambda: None)
        if not isinstance(value, bytes):
            raise fail("PARSE_EXPECTED_MESSAGEPACK_BYTES", "MessagePack values must be original bytes.", MODULE)
        limit = options.get("max_document_bytes", 8 * 1024 * 1024)
        if type(limit) is not int or limit < 1:
            raise fail("READER_INVALID_OPTIONS", "The MessagePack document limit is invalid.", MODULE)
        if len(value) > limit:
            raise fail("INPUT_DOCUMENT_LIMIT", "The MessagePack value exceeds its document limit.", MODULE)
        base = {"embedded": True}
        if parent_locator is not None:
            base["container_locator"] = parent_locator
        yield from self._decode(value, options, check, limit, base, {"embedded_source_value": value})

    def _decode(self, data, options, check, limit, base, raw_context):
        import msgpack
        if type(options.get("stream_objects", False)) is not bool:
            raise fail("READER_INVALID_OPTIONS", "stream_objects must be boolean.", MODULE)
        unpacker = _unpacker(limit=limit)
        unpacker.feed(data)
        end, objects, sequence = 0, 0, 0
        try:
            for value in unpacker:
                check()
                position = unpacker.tell()
                if objects and not options.get("stream_objects", False):
                    raise fail("PARSE_MESSAGEPACK_EXTRA_DATA", "A single MessagePack value was expected.", MODULE)
                for record in _records(value, options, check, {**base, "object_index": objects,
                                       "container_byte_offset": end, "container_byte_length": position - end}, raw_context):
                    from dataclasses import replace
                    yield replace(record, source_sequence=sequence)
                    sequence += 1
                end, objects = position, objects + 1
        except ParserError:
            raise
        except (ValueError, OverflowError, msgpack.exceptions.UnpackException) as error:
            raise fail("PARSE_INVALID_MESSAGEPACK", "The MessagePack value could not be decoded.", MODULE) from error
        if end != len(data) or not objects and not options.get("stream_objects", False):
            raise fail("PARSE_TRUNCATED_RECORD", "The MessagePack value is incomplete.", MODULE)

    def read_source(self, source, options):
        data = source.read_document()
        yield from self._decode(data, options, source.check_cancel, source.max_document_bytes, {}, {})
