"""Read ISO BMFF box extents without reading media payloads."""

import struct

from cerberus_engine.parsing.errors import fail
from cerberus_engine.parsing.models import ParsedField, ReadRecord


MODULE = "parser.readers.isobmff"


def _types(value):
    if not isinstance(value, (tuple, list)):
        raise fail("READER_INVALID_OPTIONS", "Box types must be a sequence of four-byte names.", MODULE)
    result = set()
    for item in value:
        try:
            raw = item.encode("latin-1") if isinstance(item, str) else item
        except UnicodeEncodeError:
            raw = None
        if not isinstance(raw, bytes) or len(raw) != 4:
            raise fail("READER_INVALID_OPTIONS", "Box types must contain exactly four bytes.", MODULE)
        result.add(raw)
    return result


def _metadata(name, value, offset):
    return ParsedField(name, value, data_type="uint64", origin="reader_metadata",
                       locator={"kind": "isobmff", "box_offset": offset, "attribute": name})


class IsoBmffReader:
    reader_version = "isobmff-structure-v1"

    def read_source(self, source, options):
        containers = _types(options.get("container_types", ()))
        selected = _types(options["types"]) if "types" in options else None
        max_depth = options.get("max_depth", 32)
        max_boxes = options.get("max_boxes", 100000)
        begin = options.get("offset", 0)
        length = options.get("length")
        if (type(max_depth) is not int or not 0 <= max_depth <= 128 or
                type(max_boxes) is not int or max_boxes < 1 or type(begin) is not int or begin < 0 or
                (length is not None and (type(length) is not int or length < 0))):
            raise fail("READER_INVALID_OPTIONS", "Box limits or input range are invalid.", MODULE)
        end = source.size if length is None else begin + length
        if begin > source.size or end > source.size:
            raise fail("PARSE_TRUNCATED_RECORD", "The requested box range exceeds the source file.", MODULE)
        visited = 0
        emitted = 0

        with source.open_binary() as stream:
            def walk(start, parent_end, depth, parent_locator):
                nonlocal visited, emitted
                if depth > max_depth:
                    raise fail("PARSE_DEPTH_LIMIT", "The box nesting depth exceeds its configured limit.", MODULE)
                position = start
                while position < parent_end:
                    source.check_cancel()
                    if parent_end - position < 8:
                        raise fail("PARSE_TRUNCATED_RECORD", "An ISO BMFF box header is incomplete.", MODULE,
                                   locator={"kind": "isobmff", "byte_offset": position,
                                            "byte_length": parent_end - position})
                    stream.seek(position)
                    header = stream.read(8)
                    if len(header) != 8:
                        raise fail("PARSE_TRUNCATED_RECORD", "An ISO BMFF box header could not be read.", MODULE)
                    size_raw, box_type = struct.unpack(">I4s", header)
                    header_size = 8
                    large_size = None
                    encoding = "uint32"
                    if size_raw == 1:
                        source.check_cancel()
                        if parent_end - position < 16:
                            raise fail("PARSE_TRUNCATED_RECORD", "The extended box size is incomplete.", MODULE)
                        extra = stream.read(8)
                        if len(extra) != 8:
                            raise fail("PARSE_TRUNCATED_RECORD", "The extended box size could not be read.", MODULE)
                        header += extra
                        header_size += 8
                        large_size = struct.unpack(">Q", extra)[0]
                        size = large_size
                        encoding = "uint64"
                    elif size_raw == 0:
                        size = parent_end - position
                        encoding = "to-parent-end"
                    else:
                        size = size_raw
                    if size < header_size:
                        raise fail("PARSE_INVALID_BOX_SIZE", "The declared box size is smaller than its header.", MODULE)
                    extended_type = None
                    uuid_offset = position + header_size
                    if box_type == b"uuid":
                        source.check_cancel()
                        if size < header_size + 16:
                            raise fail("PARSE_INVALID_BOX_SIZE", "The declared UUID box cannot contain its extended type.", MODULE)
                        if parent_end - position < header_size + 16:
                            raise fail("PARSE_TRUNCATED_RECORD", "The box extended type is incomplete.", MODULE)
                        extended_type = stream.read(16)
                        if len(extended_type) != 16:
                            raise fail("PARSE_TRUNCATED_RECORD", "The box extended type could not be read.", MODULE)
                        header += extended_type
                        header_size += 16
                    if size < header_size:
                        raise fail("PARSE_INVALID_BOX_SIZE", "The declared box size is smaller than its header.", MODULE,
                                   locator={"kind": "isobmff", "byte_offset": position, "byte_length": header_size},
                                   details={"declared_size": size, "header_size": header_size})
                    if size > parent_end - position:
                        raise fail("PARSE_TRUNCATED_RECORD", "The box extends beyond its parent or source boundary.", MODULE,
                                   locator={"kind": "isobmff", "byte_offset": position,
                                            "byte_length": parent_end - position}, details={"declared_size": size})
                    visited += 1
                    if visited > max_boxes:
                        raise fail("PARSE_BOX_LIMIT", "The configured box count limit was exceeded.", MODULE)
                    locator = {"kind": "isobmff", "byte_offset": position,
                               "byte_length": size, "box_index": visited - 1}
                    if selected is None or box_type in selected:
                        fields = [
                            ParsedField("type", box_type, data_type="bytes", value_encoding="base64",
                                        locator={"kind": "isobmff", "byte_offset": position + 4, "byte_length": 4}),
                            ParsedField("size_raw", size_raw, data_type="uint32",
                                        locator={"kind": "isobmff", "byte_offset": position, "byte_length": 4}),
                            _metadata("size", size, position), _metadata("header_size", header_size, position),
                            _metadata("payload_offset", position + header_size, position),
                            _metadata("payload_length", size - header_size, position),
                        ]
                        if large_size is not None:
                            fields.append(ParsedField("large_size_raw", large_size, data_type="uint64",
                                                      locator={"kind": "isobmff", "byte_offset": position + 8,
                                                               "byte_length": 8}))
                        if extended_type is not None:
                            fields.append(ParsedField("extended_type", extended_type, data_type="bytes",
                                                      value_encoding="base64", locator={"kind": "isobmff",
                                                      "byte_offset": uuid_offset, "byte_length": 16}))
                        yield ReadRecord(tuple(fields), locator, emitted, "isobmff-box-v1", parent_locator,
                                         context={"box_type": box_type.decode("latin-1"), "depth": depth,
                                                  "size_encoding": encoding, "raw_header": header,
                                                  "payload_read": False})
                        emitted += 1
                    if box_type in containers and size > header_size:
                        yield from walk(position + header_size, position + size, depth + 1, locator)
                    position += size
                    stream.seek(position)

            yield from walk(begin, end, 0, None)


BoxReader = IsoBmffReader
