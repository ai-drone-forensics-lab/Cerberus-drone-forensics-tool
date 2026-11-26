"""Subtitle blocks with source timestamps kept as strings."""

import re
from contextlib import closing

from cerberus_engine.parsing.errors import Diagnostic, fail
from cerberus_engine.parsing.models import ParsedField, ReadRecord
from .text_reader import iter_text_lines


MODULE = "parser.readers.srt"
TIMING = re.compile(r"^(?P<start>\d{2,}:[0-5]\d:[0-5]\d[,.]\d{3})[ \t]+-->[ \t]+"
                    r"(?P<end>\d{2,}:[0-5]\d:[0-5]\d[,.]\d{3})(?P<settings>.*)$")


class SrtReader:
    reader_version = "srt-v1"

    def read_source(self, source, options):
        pending = []
        length = 0
        sequence = 0
        maximum = options.get("max_block_bytes", source.max_document_bytes)
        if type(maximum) is not int or maximum <= 0:
            raise fail("READER_INVALID_OPTIONS", "max_block_bytes must be positive.", MODULE)
        with closing(iter_text_lines(source, options)) as lines:
            for line in lines:
                source.check_cancel()
                if line.text == "":
                    if pending:
                        yield self._record(tuple(pending), sequence)
                        sequence += 1
                        pending = []
                        length = 0
                else:
                    pending.append(line)
                    length += len(line.raw)
                    if length > maximum:
                        raise fail("INPUT_SIZE_LIMIT", "A subtitle block exceeds the configured size limit.", MODULE)
            if pending:
                yield self._record(tuple(pending), sequence)

    @staticmethod
    def _record(lines, sequence):
        first, last = lines[0], lines[-1]
        locator = {"kind": "srt", "byte_offset": first.offset,
                   "byte_length": last.offset + len(last.raw) - first.offset,
                   "line_start": first.number, "line_end": last.number}
        raw = b"".join(line.raw for line in lines)
        valid = len(lines) >= 2 and all(line.text is not None for line in lines)
        match = TIMING.fullmatch(lines[1].text) if valid else None
        valid = valid and lines[0].text.isdecimal() and match is not None
        if not valid:
            diagnostic = Diagnostic("PARSE_INVALID_SRT", "A subtitle block is malformed.", MODULE,
                                    scope="record", locator=locator)
            if any(line.text is None for line in lines):
                item = ParsedField("raw_block", value_state="unreadable", locator=locator,
                                   diagnostic=diagnostic, value_encoding="hex", context={"raw_value_hex": raw.hex()})
            else:
                item = ParsedField("raw_block", raw.decode(first.encoding), locator=locator, diagnostic=diagnostic)
            return ReadRecord((item,), locator, source_sequence=sequence, locator_schema_version="srt-block-v1")
        fields = [ParsedField("index", first.text,
                              locator={"kind": "srt", "byte_offset": first.offset, "byte_length": len(first.content),
                                       "line_number": first.number})]
        timing = lines[1]
        for name in ("start", "end", "settings"):
            value = match.group(name)
            if name == "settings" and not value:
                continue
            offset = timing.offset + len(timing.text[:match.start(name)].encode(timing.encoding))
            fields.append(ParsedField(name + "_raw" if name in {"start", "end"} else name, value,
                                      locator={"kind": "srt", "byte_offset": offset,
                                               "byte_length": len(value.encode(timing.encoding)),
                                               "line_number": timing.number}))
        if len(lines) > 2:
            body_start = lines[2].offset
            body_end = last.offset + len(last.content)
            body = raw[body_start - first.offset:body_end - first.offset]
            fields.append(ParsedField("text", body.decode(first.encoding),
                                      locator={"kind": "srt", "byte_offset": body_start,
                                               "byte_length": len(body), "line_start": lines[2].number,
                                               "line_end": last.number}))
        else:
            fields.append(ParsedField("text", "", locator={"kind": "srt",
                                      "byte_offset": timing.offset + len(timing.content), "byte_length": 0}))
        return ReadRecord(tuple(fields), locator, source_sequence=sequence, locator_schema_version="srt-block-v1")
