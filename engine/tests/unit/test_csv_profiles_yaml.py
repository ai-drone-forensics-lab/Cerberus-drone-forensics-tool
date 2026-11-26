"""Shared CSV profiles and safe YAML syntax without manufacturer rules."""

import codecs
import csv
from datetime import date
from pathlib import Path
import tempfile
import unittest

from cerberus_engine.parsing.errors import ParserError, fail
from cerberus_engine.parsing.readers.csv_reader import CsvReader, parse_numeric_lexeme
from cerberus_engine.parsing.readers.source import ReaderSource
from cerberus_engine.parsing.readers.yaml_reader import YamlReader


class CsvProfileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "sample.csv"

    def read(self, raw, options=None):
        self.path.write_bytes(raw)
        return list(CsvReader().read_source(ReaderSource(self.path), options or {}))

    def assert_code(self, code, raw, options):
        with self.assertRaises(ParserError) as caught:
            self.read(raw, options)
        self.assertEqual(caught.exception.diagnostic.code, code)

    def test_bom_header_and_quoted_multiline_raw_text_are_preserved(self):
        rows = self.read(codecs.BOM_UTF8 + b'a,b\r\n"x,y","first\r\nsecond"\r\n',
                         {"required_headers": ["a", "b"], "row_width_policy": "error"})
        self.assertEqual([field.field_path for field in rows[0].fields], ["a", "b"])
        self.assertEqual(rows[0].fields[1].value, "first\r\nsecond")
        self.assertEqual(rows[0].context["raw_text"], '"x,y","first\r\nsecond"\r\n')
        self.assertEqual(rows[0].context["header"], ("a", "b"))
        self.assertEqual(rows[0].locator["line_end"], 3)

    def test_required_headers_apply_to_physical_header_not_declared_aliases(self):
        self.assert_code("PARSE_CSV_REQUIRED_HEADER", b'wrong,b\n1,2\n',
                         {"required_headers": ["a"], "fieldnames": ["a", "b"]})
        self.assert_code("READER_INVALID_OPTIONS", b'1,2\n',
                         {"header": False, "required_headers": ["a"]})

    def test_strict_duplicate_and_width_failures_are_distinct(self):
        self.assert_code("PARSE_CSV_DUPLICATE_HEADER", b'a,a\n1,2\n', {"duplicate_header_policy": "error"})
        self.assert_code("PARSE_CSV_ROW_WIDTH", b'a,b\n1\n', {"row_width_policy": "error"})
        self.assert_code("PARSE_CSV_ROW_WIDTH", b'a,b\n1,2,3\n', {"row_width_policy": "error"})

    def test_default_preservation_and_headerless_strict_width(self):
        row = self.read(b'a,a,c\n01,2\n')[0]
        self.assertEqual([item.occurrence for item in row.fields], [0, 1, 0])
        self.assertEqual(row.fields[0].value, "01")
        self.assertEqual(row.fields[-1].value_state, "absent")
        self.assert_code("PARSE_CSV_ROW_WIDTH", b'1,2\n3\n', {"header": False, "row_width_policy": "error"})

    def test_empty_header_required_and_preamble_record_skipping(self):
        self.assert_code("PARSE_CSV_REQUIRED_HEADER", b'', {"required_headers": ["a"]})
        row = self.read(b'"pre\nface"\na;b\n1;2\n', {"skip_rows": 1, "delimiter": ";"})[0]
        self.assertEqual(row.context["raw_text"], "1;2\n")
        self.assertEqual(row.locator["line_start"], 4)

    def test_invalid_dialect_is_not_malformed_input(self):
        for options in ({"quotechar": ""}, {"escapechar": "xx"}, {"doublequote": 1},
                        {"quoting": csv.QUOTE_NONNUMERIC}, {"delimiter": "\n"}, {"quoting": True}):
            self.assert_code("READER_INVALID_OPTIONS", b'a\n1\n', options)
        self.assert_code("PARSE_INVALID_RECORD", b'a\n"unclosed\n', {})

    def test_cp949_and_quoting_none_are_explicit_conditions(self):
        row = self.read('항목|값\n가|001\n'.encode("cp949"),
                        {"encoding": "cp949", "delimiter": "|", "quoting": csv.QUOTE_NONE, "quotechar": None})[0]
        self.assertEqual([field.value for field in row.fields], ["가", "001"])

    def test_numeric_helper_is_explicit_finite_and_ascii_only(self):
        self.assertEqual(parse_numeric_lexeme("\t-001 ", "int"), -1)
        self.assertEqual(parse_numeric_lexeme("+1.5e2", "float"), 150.0)
        for token in ("nan", "inf", "1e9999", "12m", "\n12", "１２", "1_000", True):
            with self.assertRaises(ValueError):
                parse_numeric_lexeme(token, "float")

    def test_raw_record_capture_has_an_explicit_bound(self):
        self.assert_code("INPUT_SIZE_LIMIT", b'a\n"first\nsecond"\n', {"max_record_chars": 10})
        self.assert_code("INPUT_SIZE_LIMIT", b'a\n' + b'x' * 20, {"max_record_chars": 10})


class YamlReaderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "sample.yaml"

    def read(self, raw, options=None):
        self.path.write_bytes(raw)
        return list(YamlReader().read_source(ReaderSource(self.path), options or {}))

    def test_safe_scalars_dates_bytes_and_source_lexemes(self):
        rows = self.read(b'date: 2026-11-23\nblob: !!binary AP8=\nflag: false\ncode: "001"\nempty: []\n')
        fields = {field.field_path: field for field in rows[0].fields}
        self.assertEqual(fields["/date"].value, date(2026, 11, 23))
        self.assertEqual(fields["/blob"].value, b"\x00\xff")
        self.assertIs(fields["/flag"].value, False)
        self.assertEqual(fields["/code"].value, "001")
        self.assertEqual(fields["/code"].context["raw_yaml_lexeme"], '"001"')
        self.assertEqual(fields["/empty"].value, ())

    def test_multiple_documents_keep_document_index_and_raw_source(self):
        rows = self.read(b'# first\na: 1\n---\na: 2\n')
        self.assertEqual([row.locator["document_index"] for row in rows], [0, 1])
        self.assertEqual(rows[0].context["raw_text"], "# first\na: 1\n")
        self.assertEqual(rows[1].context["raw_text"], "---\na: 2\n")
        self.assertEqual([row.source_sequence for row in rows], [0, 1])

    def test_path_array_selection_and_parent_locations(self):
        rows = self.read(b'items:\n  - value: 0\n  - value: 1\n', {"path": "/items", "iterate": True})
        self.assertEqual([row.element_index for row in rows], [0, 1])
        self.assertEqual(rows[0].parent_locator["path"], "/items")

    def test_duplicate_keys_and_arbitrary_python_tags_are_rejected(self):
        for raw, code in ((b'a: 1\na: 2\n', "PARSE_YAML_DUPLICATE_KEY"),
                          (b'!!python/object/apply:os.system ["never execute"]', "PARSE_UNSAFE_YAML")):
            with self.assertRaises(ParserError) as caught:
                self.read(raw)
            self.assertEqual(caught.exception.diagnostic.code, code)

    def test_alias_cycles_and_bombs_are_rejected_before_construction(self):
        for raw in (b'a: &a [*a]\n', b'a: &a [1,2]\nb: [*a,*a,*a]\n'):
            with self.assertRaises(ParserError) as caught:
                self.read(raw)
            self.assertEqual(caught.exception.diagnostic.code, "PARSE_YAML_ALIAS_UNSUPPORTED")

    def test_limits_bad_yaml_empty_input_and_cancellation(self):
        self.assertEqual(self.read(b''), [])
        for raw, options, code in ((b'a: [1,2,3]\n', {"max_nodes": 2}, "PARSE_YAML_NODE_LIMIT"),
                                   (b'a: [[[0]]]\n', {"max_depth": 2}, "PARSE_DEPTH_LIMIT"),
                                   (b'a: [broken\n', {}, "PARSE_INVALID_YAML")):
            with self.assertRaises(ParserError) as caught:
                self.read(raw, options)
            self.assertEqual(caught.exception.diagnostic.code, code)
        self.path.write_bytes(b'a: 1\n')
        def cancelled():
            raise fail("PARSE_CANCELLED", "Cancelled.")
        with self.assertRaises(ParserError):
            list(YamlReader().read_source(ReaderSource(self.path, cancelled), {}))


if __name__ == "__main__":
    unittest.main()
