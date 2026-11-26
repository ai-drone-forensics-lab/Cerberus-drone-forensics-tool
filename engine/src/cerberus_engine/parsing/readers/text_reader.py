"""Sequential text lines and plugin-defined message boundaries."""

import codecs
from contextlib import closing
from dataclasses import dataclass
import re

from cerberus_engine.parsing.errors import Diagnostic, fail
from cerberus_engine.parsing.models import ParsedField, ReadRecord
from .text_boundaries import balanced_span, iter_balanced_spans


MODULE = "parser.readers.text"


@dataclass(frozen=True, slots=True)
class TextLine:
    number: int
    offset: int
    raw: bytes
    content: bytes
    text: str | None
    encoding: str


def _positive(value, name):
    if type(value) is not int or value <= 0:
        raise fail("READER_INVALID_OPTIONS", f"{name} must be a positive integer.", MODULE)
    return value


def _encoding(beginning, requested):
    try:
        encoding = codecs.lookup(requested).name
    except (LookupError, TypeError):
        raise fail("READER_INVALID_OPTIONS", "The text encoding is not supported.", MODULE) from None
    prefix = 0
    if encoding == "utf-16":
        if beginning.startswith(codecs.BOM_UTF16_LE):
            encoding, prefix = "utf-16-le", 2
        elif beginning.startswith(codecs.BOM_UTF16_BE):
            encoding, prefix = "utf-16-be", 2
        else:
            raise fail("PARSE_INVALID_HEADER", "UTF-16 text needs a byte-order marker.", MODULE)
    elif encoding == "utf-8-sig":
        encoding = "utf-8"
        prefix = 3 if beginning.startswith(codecs.BOM_UTF8) else 0
    if encoding.startswith("iso2022") or encoding in {"utf-32", "utf-32-le", "utf-32-be", "utf-7", "hz"}:
        raise fail("UNSUPPORTED_FORMAT", "The text reader does not support the selected encoding.", MODULE)
    return encoding, prefix


def _line_ending(options):
    policy = options.get("line_ending", "crlf")
    if not isinstance(policy, str) or policy not in {"lf", "crlf"}:
        raise fail("READER_INVALID_OPTIONS", "line_ending must be lf or crlf.", MODULE)
    return policy


def _trim_newline(raw, newline, carriage, policy):
    if not raw.endswith(newline):
        return raw
    content = raw[:-len(newline)]
    if policy == "crlf" and content.endswith(carriage):
        content = content[:-len(carriage)]
    return content


def iter_text_lines(source, options):
    """Keep byte ranges while supporting common explicit text encodings."""
    policy = _line_ending(options)
    maximum = _positive(options.get("max_line_bytes", 1024 * 1024), "max_line_bytes")
    with source.open_binary() as stream:
        source.check_cancel()
        beginning = stream.read(4)
        stream.seek(0)
        encoding, prefix = _encoding(beginning, options.get("encoding", "utf-8"))
        unit = 2 if encoding in {"utf-16-le", "utf-16-be"} else 1
        newline = "\n".encode(encoding)
        carriage = "\r".encode(encoding)
        stream.seek(prefix)
        number = 0
        while True:
            source.check_cancel()
            offset = stream.tell()
            if unit == 1:
                raw = stream.readline(maximum + 1)
            else:
                parts = bytearray()
                while True:
                    source.check_cancel()
                    part = stream.read(unit)
                    if not part:
                        break
                    parts.extend(part)
                    if len(parts) > maximum or part == newline:
                        break
                raw = bytes(parts)
            if not raw:
                return
            if len(raw) > maximum:
                raise fail("INPUT_SIZE_LIMIT", "A text line exceeds the configured size limit.", MODULE,
                           locator={"byte_offset": offset, "line_number": number + 1})
            number += 1
            content = _trim_newline(raw, newline, carriage, policy)
            try:
                text = content.decode(encoding, errors="strict")
            except UnicodeDecodeError:
                text = None
            yield TextLine(number, offset, raw, content, text, encoding)


def _locator(start, length, first, last):
    return {"kind": "text", "byte_offset": start, "byte_length": length,
            "line_start": first, "line_end": last}


def _unreadable(line, *, occurrence=0):
    locator = _locator(line.offset, len(line.content), line.number, line.number)
    diagnostic = Diagnostic("PARSE_DECODE_FAILED", "A text value could not be decoded.", MODULE,
                            scope="field", locator=locator)
    return ParsedField("text", value_state="unreadable", locator=locator,
                       occurrence=occurrence, diagnostic=diagnostic, value_encoding="hex",
                       context={"raw_value_hex": line.content.hex(), "encoding": line.encoding})


class TextReader:
    reader_version = "text-v1"

    def read_source(self, source, options):
        pattern = options.get("pattern")
        block_start = options.get("block_start")
        try:
            flags = options.get("flags", 0)
            if type(flags) is not int:
                raise ValueError("Invalid flags")
            matcher = re.compile(pattern, flags) if pattern is not None else None
            starter = re.compile(block_start, flags) if block_start is not None else None
        except (TypeError, ValueError, re.error):
            raise fail("READER_INVALID_OPTIONS", "A text pattern or its flags are invalid.", MODULE) from None
        mode = options.get("mode", "line")
        if mode not in {"line", "finditer", "block", "document", "balanced"}:
            raise fail("READER_INVALID_OPTIONS", "The selected text mode is not supported.", MODULE)
        _line_ending(options)
        if mode in {"document", "balanced"}:
            if starter is not None or (mode == "document" and matcher is not None):
                raise fail("READER_INVALID_OPTIONS", "Whole-document modes do not accept block boundaries.", MODULE)
            yield from self._document(source, options, matcher, balanced=mode == "balanced")
            return
        if mode == "block" and starter is None:
            raise fail("READER_INVALID_OPTIONS", "Block mode needs a block_start pattern.", MODULE)
        maximum = _positive(options.get("max_block_bytes", source.max_document_bytes), "max_block_bytes")
        sequence = 0
        pending = []
        pending_size = 0
        with closing(iter_text_lines(source, options)) as lines:
            for line in lines:
                source.check_cancel()
                if starter is None:
                    for record in self._records((line,), matcher, mode == "finditer", sequence, source.check_cancel):
                        yield record
                        sequence += 1
                    continue
                is_start = line.text is not None and starter.search(line.text) is not None
                if is_start and pending:
                    for record in self._records(tuple(pending), matcher, False, sequence, source.check_cancel):
                        yield record
                        sequence += 1
                    pending = []
                    pending_size = 0
                if is_start or pending or options.get("include_preamble", False):
                    pending.append(line)
                    pending_size += len(line.raw)
                    if pending_size > maximum:
                        raise fail("INPUT_SIZE_LIMIT", "A text block exceeds the configured size limit.", MODULE,
                                   locator={"line_start": pending[0].number, "line_end": line.number})
            if pending:
                yield from self._records(tuple(pending), matcher, False, sequence, source.check_cancel)

    @staticmethod
    def _document(source, options, matcher, *, balanced):
        data = source.read_document()
        encoding, prefix = _encoding(data[:4], options.get("encoding", "utf-8"))
        policy = _line_ending(options)
        payload = data[prefix:]
        trim = options.get("trim_final_newline", False)
        if type(trim) is not bool:
            raise fail("READER_INVALID_OPTIONS", "trim_final_newline must be boolean.", MODULE)
        if trim and not balanced:
            payload = _trim_newline(payload, "\n".encode(encoding), "\r".encode(encoding), policy)
        original_text = data[prefix:].decode(encoding, errors="replace")
        payload_text = payload.decode(encoding, errors="replace")
        line_end = max(1, original_text.count("\n") + int(not original_text.endswith("\n")))
        field_end = max(1, payload_text.count("\n") + int(not payload_text.endswith("\n")))
        locator = _locator(0, len(data), 1, line_end)
        field_locator = _locator(prefix, len(payload), 1, field_end)
        context = {"encoding": encoding, "line_ending": policy, "raw_bytes": data}
        try:
            text = payload.decode(encoding, errors="strict")
        except UnicodeDecodeError:
            if balanced:
                raise fail("PARSE_DECODE_FAILED", "Balanced boundaries require decodable source text.",
                           MODULE, locator=field_locator) from None
            diagnostic = Diagnostic("PARSE_DECODE_FAILED", "The document could not be decoded.", MODULE,
                                    scope="field", locator=field_locator)
            field = ParsedField("text", value_state="unreadable", locator=field_locator,
                                diagnostic=diagnostic, context=context)
            yield ReadRecord((field,), locator, locator_schema_version="text-document-v1")
            return
        if not balanced:
            source.check_cancel()
            field = ParsedField("text", text, locator=field_locator, context=context)
            yield ReadRecord((field,), locator, locator_schema_version="text-document-v1",
                             context={"text_mode": "document", "encoding": encoding, "line_ending": policy})
            return
        if text.encode(encoding) != payload:
            raise fail("PARSE_OFFSET_UNAVAILABLE", "This encoding cannot provide exact span byte ranges.", MODULE)
        max_depth = options.get("max_depth", 128)
        quote_chars = options.get("quote_chars", "\"'")
        if matcher is None:
            spans = iter_balanced_spans(text, opener=options.get("opener", "{"), max_depth=max_depth,
                                        quote_chars=quote_chars, check_cancel=source.check_cancel)
        else:
            def matched_spans():
                after = 0
                for match in matcher.finditer(text):
                    source.check_cancel()
                    try:
                        start = match.start(options.get("balanced_start_group", 0))
                    except (IndexError, TypeError):
                        raise fail("READER_INVALID_OPTIONS", "The balanced start group is invalid.", MODULE) from None
                    if start < after or start < 0:
                        continue
                    selected = balanced_span(text, start, max_depth=max_depth,
                                             quote_chars=quote_chars, check_cancel=source.check_cancel)
                    after = selected[1]
                    yield selected
            spans = matched_spans()
        try:
            for sequence, (start, end) in enumerate(spans):
                source.check_cancel()
                byte_start = prefix + len(text[:start].encode(encoding))
                byte_end = prefix + len(text[:end].encode(encoding))
                span_locator = _locator(byte_start, byte_end - byte_start,
                                        text[:start].count("\n") + 1, text[:end].count("\n") + 1)
                field = ParsedField("text", text[start:end], locator=span_locator,
                                    context={"encoding": encoding, "boundary": "balanced",
                                             "char_start": start, "char_end": end})
                yield ReadRecord((field,), span_locator, source_sequence=sequence,
                                 locator_schema_version="text-balanced-v1",
                                 context={"text_mode": "balanced", "encoding": encoding,
                                          "char_start": start, "char_end": end})
        finally:
            spans.close()

    @staticmethod
    def _records(lines, matcher, all_matches, sequence, check_cancel):
        check_cancel()
        first, last = lines[0], lines[-1]
        start = first.offset
        raw = b"".join(line.raw for line in lines)
        end = last.offset + len(last.content)
        body = raw[:end - start]
        locator = _locator(start, len(raw), first.number, last.number)
        if any(line.text is None for line in lines):
            fields = []
            for occurrence, line in enumerate(lines):
                if line.text is None:
                    fields.append(_unreadable(line, occurrence=occurrence))
                else:
                    fields.append(ParsedField("text", line.text, occurrence=occurrence,
                                              locator=_locator(line.offset, len(line.content), line.number, line.number),
                                              context={"encoding": line.encoding}))
            yield ReadRecord(tuple(fields), locator, source_sequence=sequence,
                             locator_schema_version="text-lines-v1")
            return
        text = body.decode(first.encoding)
        if matcher is None:
            field = ParsedField("text", text, locator=_locator(start, len(body), first.number, last.number),
                                context={"encoding": first.encoding})
            yield ReadRecord((field,), locator, source_sequence=sequence, locator_schema_version="text-lines-v1")
            return
        matches = matcher.finditer(text) if all_matches else iter(filter(None, (matcher.search(text),)))
        for match in matches:
            check_cancel()
            record_start = start + len(text[:match.start()].encode(first.encoding))
            record_end = start + len(text[:match.end()].encode(first.encoding))
            record_locator = _locator(record_start, record_end - record_start, first.number, last.number)
            fields = []
            names = matcher.groupindex or {"match": 0}
            for name, index in names.items():
                if match.start(index) < 0:
                    fields.append(ParsedField(name, value_state="absent"))
                    continue
                field_start = start + len(text[:match.start(index)].encode(first.encoding))
                field_end = start + len(text[:match.end(index)].encode(first.encoding))
                fields.append(ParsedField(name, match.group(index),
                                          locator=_locator(field_start, field_end - field_start, first.number, last.number),
                                          context={"encoding": first.encoding}))
            yield ReadRecord(tuple(fields), record_locator, source_sequence=sequence,
                             locator_schema_version="text-lines-v1")
            sequence += 1
