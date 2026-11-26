"""Plain length-delimited MMKV records; CRC and recovery are not inferred."""

import struct

from cerberus_engine.parsing.errors import Diagnostic, fail
from cerberus_engine.parsing.models import ParsedField, ReadRecord


MODULE = "parser.readers.mmkv"


def _read(stream, count, end):
    if count < 0 or stream.tell() + count > end:
        raise fail("PARSE_TRUNCATED_RECORD", "An MMKV field crosses the declared valid end.", MODULE,
                   locator={"byte_offset": stream.tell(), "byte_length": count})
    result = stream.read(count)
    if len(result) != count:
        raise fail("PARSE_TRUNCATED_RECORD", "An MMKV field is incomplete.", MODULE)
    return result


def _varint(stream, end):
    start = stream.tell()
    result = 0
    raw = bytearray()
    for shift in range(0, 70, 7):
        value = _read(stream, 1, end)[0]
        raw.append(value)
        if shift == 63 and value > 1:
            raise fail("PARSE_INVALID_VARINT", "An MMKV length exceeds uint64.", MODULE,
                       locator={"byte_offset": start, "byte_length": len(raw)})
        result |= (value & 127) << shift
        if value < 128:
            return result, start, bytes(raw)
    raise fail("PARSE_INVALID_VARINT", "An MMKV length does not terminate.", MODULE)


class MmkvReader:
    reader_version = "mmkv-v1"

    def read_source(self, source, options):
        if options.get("encrypted") or options.get("verify_crc") or options.get("recover_deleted"):
            raise fail("UNSUPPORTED_PROTECTION", "Encrypted MMKV, CRC verification, and recovery are not supported.", MODULE)
        selected = options.get("keys")
        if selected is not None:
            if not isinstance(selected, (tuple, list)) or any(not isinstance(key, str) for key in selected):
                raise fail("READER_INVALID_OPTIONS", "MMKV keys must be a sequence of strings.", MODULE)
            selected = set(selected)
        maximum = options.get("max_value_bytes", source.max_document_bytes)
        if type(maximum) is not int or maximum <= 0:
            raise fail("READER_INVALID_OPTIONS", "max_value_bytes must be positive.", MODULE)
        with source.open_binary() as stream:
            source.check_cancel()
            header = stream.read(4)
            if len(header) != 4:
                raise fail("PARSE_TRUNCATED_RECORD", "The MMKV length header is incomplete.", MODULE)
            valid_end = 4 + struct.unpack("<I", header)[0]
            if valid_end > source.size:
                raise fail("PARSE_TRUNCATED_RECORD", "The MMKV valid range extends beyond the file.", MODULE)
            if valid_end == 4:
                return
            metadata, metadata_offset, metadata_bytes = _varint(stream, valid_end)
            sequence = 0
            while stream.tell() < valid_end:
                source.check_cancel()
                record_start = stream.tell()
                key_length, key_prefix, key_prefix_bytes = _varint(stream, valid_end)
                if key_length > maximum:
                    raise fail("INPUT_SIZE_LIMIT", "An MMKV key exceeds the configured size limit.", MODULE)
                key_start = stream.tell()
                key_bytes = _read(stream, key_length, valid_end)
                value_length, value_prefix, value_prefix_bytes = _varint(stream, valid_end)
                if value_length > maximum:
                    raise fail("INPUT_SIZE_LIMIT", "An MMKV value exceeds the configured size limit.", MODULE)
                value_start = stream.tell()
                value_bytes = _read(stream, value_length, valid_end)
                locator = {"kind": "mmkv", "byte_offset": record_start,
                           "byte_length": stream.tell() - record_start, "record_index": sequence,
                           "valid_end": valid_end}
                key_locator = {"kind": "mmkv", "byte_offset": key_start, "byte_length": key_length,
                               "length_prefix_offset": key_prefix, "length_prefix_hex": key_prefix_bytes.hex()}
                try:
                    key = key_bytes.decode("utf-8", errors="strict")
                    key_field = ParsedField("key", key, locator=key_locator)
                except UnicodeDecodeError:
                    key = None
                    diagnostic = Diagnostic("PARSE_DECODE_FAILED", "An MMKV key is not valid UTF-8.", MODULE,
                                            scope="field", locator=key_locator)
                    key_field = ParsedField("key", value_state="unreadable", locator=key_locator,
                                            diagnostic=diagnostic, value_encoding="hex",
                                            context={"raw_value_hex": key_bytes.hex()})
                context = {"prefix_metadata": metadata, "prefix_offset": metadata_offset,
                           "prefix_hex": metadata_bytes.hex(), "crc_provided": "crc" in source.companions,
                           "crc_verified": False, "deletion_state": "not_interpreted"}
                value_field = ParsedField("value", value_bytes, data_type="bytes", value_encoding="base64",
                                          locator={"kind": "mmkv", "byte_offset": value_start,
                                                   "byte_length": value_length, "length_prefix_offset": value_prefix,
                                                   "length_prefix_hex": value_prefix_bytes.hex()}, context=context)
                if selected is None or key is None or key in selected:
                    yield ReadRecord((key_field, value_field), locator, source_sequence=sequence,
                                     locator_schema_version="mmkv-range-v1")
                sequence += 1
