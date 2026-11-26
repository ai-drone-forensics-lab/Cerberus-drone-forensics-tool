"""Read CSV syntax and preserve lexical rows without numeric coercion."""

from collections import Counter
import codecs
import csv
import math
import re

from cerberus_engine.parsing.errors import fail
from cerberus_engine.parsing.models import ParsedField, ReadRecord


MODULE = "parser.readers.csv"


def parse_numeric_lexeme(value, kind):
    """Parse only a caller-selected numeric token; never choose CSV columns."""
    if not isinstance(value, str) or not isinstance(kind, str) or kind not in {"int", "float"}:
        raise ValueError("A string and an explicit numeric kind are required")
    token = value.strip(" \t")
    pattern = r"[+-]?[0-9]+" if kind == "int" else r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
    if re.fullmatch(pattern, token) is None:
        raise ValueError("The complete token is not a supported numeric literal")
    result = int(token) if kind == "int" else float(token)
    if isinstance(result, float) and not math.isfinite(result):
        raise ValueError("The numeric literal is not finite")
    return result


def _character(value, *, nullable=False):
    return (value is None and nullable) or (
        isinstance(value, str) and len(value) == 1 and value not in "\r\n\x00")


class CsvReader:
    reader_version = "csv-v1"

    def read_source(self, source, options):
        encoding = options.get("encoding", "utf-8-sig")
        delimiter = options.get("delimiter", ",")
        header = options.get("header", True)
        skip_rows = options.get("skip_rows", 0)
        names = options.get("fieldnames")
        required = options.get("required_headers")
        duplicate_policy = options.get("duplicate_header_policy", "preserve")
        width_policy = options.get("row_width_policy", "preserve")
        quotechar = options.get("quotechar", '"')
        escapechar = options.get("escapechar")
        doublequote = options.get("doublequote", True)
        quoting = options.get("quoting", csv.QUOTE_NONE if quotechar is None else csv.QUOTE_MINIMAL)
        max_record_chars = options.get("max_record_chars", source.max_document_bytes)
        if (not isinstance(encoding, str) or not _character(delimiter) or
                type(header) is not bool or type(skip_rows) is not int or skip_rows < 0 or
                (names is not None and (not isinstance(names, (tuple, list)) or
                                        any(not isinstance(item, str) for item in names))) or
                (required is not None and (not header or not isinstance(required, (tuple, list)) or
                                           any(not isinstance(item, str) for item in required))) or
                not isinstance(duplicate_policy, str) or duplicate_policy not in {"preserve", "error"} or
                not isinstance(width_policy, str) or width_policy not in {"preserve", "error"} or
                not _character(quotechar, nullable=True) or not _character(escapechar, nullable=True) or
                type(doublequote) is not bool or type(quoting) is not int or
                type(max_record_chars) is not int or max_record_chars < 1 or
                quoting not in {csv.QUOTE_MINIMAL, csv.QUOTE_ALL, csv.QUOTE_NONE} or
                (quotechar is None and quoting != csv.QUOTE_NONE)):
            raise fail("READER_INVALID_OPTIONS", "CSV read options are invalid or would coerce raw values.", MODULE)
        try:
            codecs.lookup(encoding)
        except LookupError:
            raise fail("READER_INVALID_OPTIONS", "The selected CSV encoding is not available.", MODULE) from None
        names = tuple(names) if names is not None else None
        if not header and duplicate_policy == "error" and names is not None and len(names) != len(set(names)):
            raise fail("READER_INVALID_OPTIONS", "Declared field names must be unique in strict mode.", MODULE)
        captured = []
        captured_chars = 0
        raw_header = None
        header_text = None
        reader = None
        try:
            with source.open_text(encoding=encoding, newline="") as stream:
                def lines():
                    nonlocal captured_chars
                    while True:
                        source.check_cancel()
                        line = stream.readline(max_record_chars + 1)
                        if not line:
                            return
                        captured_chars += len(line)
                        if captured_chars > max_record_chars:
                            raise fail("INPUT_SIZE_LIMIT", "A CSV record exceeds the configured text limit.", MODULE)
                        captured.append(line)
                        yield line

                try:
                    reader = csv.reader(lines(), delimiter=delimiter, quotechar=quotechar,
                                        escapechar=escapechar, doublequote=doublequote,
                                        quoting=quoting, strict=True)
                except (csv.Error, TypeError, ValueError):
                    raise fail("READER_INVALID_OPTIONS", "CSV dialect options are invalid.", MODULE) from None
                for _ in range(skip_rows):
                    if next(reader, None) is None:
                        return
                    captured.clear()
                    captured_chars = 0
                if header:
                    row = next(reader, None)
                    header_text = "".join(captured)
                    captured.clear()
                    captured_chars = 0
                    if row is None:
                        if required:
                            raise fail("PARSE_CSV_REQUIRED_HEADER", "The required CSV header is missing.", MODULE)
                        return
                    raw_header = tuple(row)
                    if duplicate_policy == "error" and len(raw_header) != len(set(raw_header)):
                        raise fail("PARSE_CSV_DUPLICATE_HEADER", "The CSV header contains duplicate columns.", MODULE,
                                   locator={"kind": "csv", "line_end": reader.line_num})
                    if required is not None and not set(required).issubset(raw_header):
                        raise fail("PARSE_CSV_REQUIRED_HEADER", "The CSV header does not contain the required columns.", MODULE,
                                   details={"missing_headers": [name for name in required if name not in raw_header]},
                                   locator={"kind": "csv", "line_end": reader.line_num})
                    if names is None:
                        names = raw_header
                    elif width_policy == "error" and len(names) != len(raw_header):
                        raise fail("PARSE_CSV_HEADER_WIDTH", "Declared columns do not match the CSV header width.", MODULE)
                    if duplicate_policy == "error" and len(names) != len(set(names)):
                        raise fail("PARSE_CSV_DUPLICATE_HEADER", "Effective CSV header names are duplicated.", MODULE)
                expected_width = len(names) if names is not None else None
                previous_end = reader.line_num
                for row_index, row in enumerate(reader):
                    source.check_cancel()
                    raw_text = "".join(captured)
                    captured.clear()
                    captured_chars = 0
                    line_start, line_end = previous_end + 1, reader.line_num
                    previous_end = line_end
                    if not row:
                        continue
                    locator = {"kind": "csv", "row_index": row_index,
                               "line_start": line_start, "line_end": line_end}
                    if width_policy == "error":
                        if expected_width is None:
                            expected_width = len(row)
                        if len(row) != expected_width:
                            raise fail("PARSE_CSV_ROW_WIDTH", "The CSV record has an unexpected number of columns.", MODULE,
                                       locator=locator, details={"expected_columns": expected_width, "actual_columns": len(row)})
                    count = max(len(row), len(names) if names is not None else 0)
                    fields = []
                    occurrences = Counter()
                    for column in range(count):
                        name = names[column] if names is not None and column < len(names) else None
                        path = name if name else f"column[{column}]"
                        occurrence = occurrences[path]
                        occurrences[path] += 1
                        field_locator = {**locator, "column_index": column, "column_name": name}
                        context = {"encoding": encoding, "original_header": name,
                                   "extra_column": names is not None and column >= len(names)}
                        if column >= len(row):
                            item = ParsedField(path, value_state="absent", locator=field_locator,
                                               occurrence=occurrence, context=context)
                        else:
                            item = ParsedField(path, row[column], data_type="string", locator=field_locator,
                                               occurrence=occurrence, context=context)
                        fields.append(item)
                    yield ReadRecord(tuple(fields), locator, source_sequence=row_index,
                                     locator_schema_version="csv-logical-v1",
                                     context={"raw_text": raw_text, "header": raw_header,
                                              "header_raw_text": header_text, "encoding": encoding,
                                              "delimiter": delimiter, "quoting": quoting})
        except UnicodeDecodeError:
            raise fail("PARSE_DECODE_FAILED", "CSV text could not be decoded using the selected encoding.", MODULE) from None
        except csv.Error as error:
            raise fail("PARSE_INVALID_RECORD", "CSV structure is malformed.", MODULE,
                       locator={"kind": "csv", "line_end": reader.line_num if reader is not None else 0}) from error
