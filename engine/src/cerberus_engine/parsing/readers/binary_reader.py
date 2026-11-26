"""Bounded binary fields described by a plugin, without format guessing."""

import struct

from cerberus_engine.parsing.errors import fail
from cerberus_engine.parsing.models import ParsedField, ReadRecord


MODULE = "parser.readers.binary"


def _integer(value, name, *, positive=False):
    if type(value) is not int or value < (1 if positive else 0):
        raise fail("READER_INVALID_OPTIONS", f"{name} has an invalid integer value.", MODULE)
    return value


def _type(value, specification):
    if isinstance(value, bytes):
        return "bytes"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, float):
        return "float32" if specification.endswith("f") else "float64"
    if isinstance(value, int):
        width = struct.calcsize(specification) * 8
        return ("uint" if specification[-1:] in "BHILQ" else "int") + str(width)
    return "array"


class BinaryReader:
    reader_version = "binary-v1"

    def read_source(self, source, options):
        fields = options.get("fields")
        if not isinstance(fields, (tuple, list)) or not fields:
            raise fail("READER_INVALID_OPTIONS", "Binary reading needs field definitions.", MODULE)
        definitions = []
        names = set()
        for field in fields:
            try:
                name = field["name"]
                offset = _integer(field.get("offset", 0), "field offset")
                if not isinstance(name, str) or not name or name in names:
                    raise ValueError("Invalid field name")
                names.add(name)
                specification = field.get("format")
                if specification is not None:
                    if not isinstance(specification, str) or specification[:1] not in {"<", ">", "!"}:
                        raise ValueError("An explicit byte order is required")
                    parser = struct.Struct(specification)
                    length = parser.size
                    if length <= 0:
                        raise ValueError("A field must consume bytes")
                else:
                    parser = None
                    length = _integer(field["length"], "field length", positive=True)
            except (KeyError, TypeError, ValueError, struct.error):
                raise fail("READER_INVALID_OPTIONS", "A binary field definition is invalid.", MODULE) from None
            definitions.append((name, offset, length, parser, specification))
        offset = _integer(options.get("offset", 0), "offset")
        extent = max(item[1] + item[2] for item in definitions)
        record_size = _integer(options.get("record_size", extent), "record_size", positive=True)
        if record_size < extent:
            raise fail("READER_INVALID_OPTIONS", "A binary field extends beyond record_size.", MODULE)
        count = options.get("count")
        if count is not None:
            count = _integer(count, "count")
        if offset > source.size:
            raise fail("PARSE_TRUNCATED_RECORD", "The binary start is beyond the file.", MODULE)
        if record_size > source.max_document_bytes:
            raise fail("INPUT_SIZE_LIMIT", "A binary record exceeds the configured size limit.", MODULE)
        with source.open_binary() as stream:
            stream.seek(offset)
            sequence = 0
            while count is None or sequence < count:
                source.check_cancel()
                position = stream.tell()
                raw = stream.read(record_size)
                if not raw and count is None:
                    return
                if len(raw) != record_size:
                    raise fail("PARSE_TRUNCATED_RECORD", "A binary record is incomplete.", MODULE,
                               locator={"kind": "binary", "byte_offset": position,
                                        "byte_length": len(raw), "record_index": sequence})
                values = []
                for name, field_offset, length, parser, specification in definitions:
                    source.check_cancel()
                    payload = raw[field_offset:field_offset + length]
                    if parser:
                        unpacked = parser.unpack(payload)
                        value = unpacked[0] if len(unpacked) == 1 else unpacked
                    else:
                        value = payload
                    values.append(ParsedField(name, value, data_type=_type(value, specification or ""),
                                              locator={"kind": "binary", "byte_offset": position + field_offset,
                                                       "byte_length": length, "record_index": sequence},
                                              value_encoding="base64" if isinstance(value, bytes) else "json",
                                              context={"struct_format": specification, "raw_bytes": payload}))
                yield ReadRecord(tuple(values), {"kind": "binary", "byte_offset": position,
                                 "byte_length": record_size, "record_index": sequence},
                                 source_sequence=sequence, locator_schema_version="binary-range-v1")
                sequence += 1
