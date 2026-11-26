"""Read UTF-8 key/value fields without changing their values."""

from collections import Counter

from cerberus_engine.parsing.errors import Diagnostic, fail
from cerberus_engine.parsing.models import ParsedField, ReadRecord


def _lf_lines(data):
    offset = 0
    while offset < len(data):
        newline = data.find(b"\n", offset)
        end = len(data) if newline < 0 else newline + 1
        yield data[offset:end]
        offset = end


class KeyValueReader:
    reader_version = "text-key-value-v1"

    def read_source(self, source, options):
        yield from self.read(source.read_document(), options, source.check_cancel)

    def read(self, data: bytes, options, check_cancel):
        separator_text = options.get("delimiter", ":")
        if not isinstance(separator_text, str) or len(separator_text) != 1 or not separator_text.isascii():
            raise fail("READER_INVALID_OPTIONS", "Delimiter must be one ASCII byte.", "parser.readers.key_value")
        delimiter = separator_text.encode("ascii")
        policy = options.get("line_ending", "crlf")
        if not isinstance(policy, str) or policy not in {"lf", "crlf"}:
            raise fail("READER_INVALID_OPTIONS", "line_ending must be lf or crlf.", "parser.readers.key_value")
        fields = []
        counts = Counter()
        offset = 0
        for line_number, raw_line in enumerate(_lf_lines(data), 1):
            check_cancel()
            line = raw_line
            if line.endswith(b"\n"):
                line = line[:-1]
                if policy == "crlf" and line.endswith(b"\r"):
                    line = line[:-1]
            if not line:
                offset += len(raw_line)
                continue
            key_bytes, separator, raw_value = line.partition(delimiter)
            line_locator = {"line_number": line_number, "line_byte_offset": offset,
                            "line_byte_length": len(raw_line)}
            if not separator or not key_bytes or b"\x00" in line:
                raise fail("PARSE_INVALID_HEADER", "A key/value record is malformed.",
                           "parser.readers.key_value", locator=line_locator)
            try:
                key = key_bytes.decode("utf-8", errors="strict")
            except UnicodeDecodeError:
                raise fail("PARSE_INVALID_HEADER", "A field name is not valid UTF-8.",
                           "parser.readers.key_value", locator=line_locator) from None
            locator = {**line_locator, "byte_offset": offset + len(key_bytes) + 1,
                       "byte_length": len(raw_value), "key_byte_offset": offset}
            occurrence = counts[key]
            counts[key] += 1
            try:
                value = raw_value.decode("utf-8", errors="strict")
                item = ParsedField(key, value, locator=locator, occurrence=occurrence)
            except UnicodeDecodeError:
                diagnostic = Diagnostic("PARSE_DECODE_FAILED", "A field value is not valid UTF-8.",
                                        "parser.readers.key_value", scope="field", locator=locator)
                item = ParsedField(key, value_state="unreadable", locator=locator,
                                   occurrence=occurrence, diagnostic=diagnostic,
                                   value_encoding="hex", context={"raw_value_hex": raw_value.hex()})
            fields.append(item)
            offset += len(raw_line)
        if not fields:
            raise fail("PARSE_EMPTY_RECORD", "The file contains no key/value fields.", "parser.readers.key_value")
        return (ReadRecord(tuple(fields), {"byte_offset": 0, "byte_length": len(data)}),)
