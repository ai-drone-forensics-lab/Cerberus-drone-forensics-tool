"""Malformed public options stay structured instead of becoming internal errors."""

from pathlib import Path
import tempfile
import unittest

from cerberus_engine.parsing.errors import ParserError
from cerberus_engine.parsing.readers.csv_reader import CsvReader, parse_numeric_lexeme
from cerberus_engine.parsing.readers.source import ReaderSource
from cerberus_engine.parsing.readers.yaml_reader import YamlReader


class ConfigurationErrorTests(unittest.TestCase):
    def test_unhashable_csv_policy_options_are_contract_errors(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "input.csv"
            source.write_text("column\nvalue\n", encoding="utf-8")
            for options in ({"duplicate_header_policy": []}, {"row_width_policy": {}}):
                with self.subTest(options=options), self.assertRaises(ParserError) as caught:
                    list(CsvReader().read_source(ReaderSource(source), options))
                self.assertEqual(caught.exception.diagnostic.code, "READER_INVALID_OPTIONS")
        with self.assertRaises(ValueError):
            parse_numeric_lexeme("1", [])

    def test_invalid_yaml_date_has_a_format_diagnostic(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "input.yaml"
            source.write_text("value: !!timestamp 2026-99-99\n", encoding="utf-8")
            with self.assertRaises(ParserError) as caught:
                list(YamlReader().read_source(ReaderSource(source), {}))
            self.assertEqual(caught.exception.diagnostic.code, "PARSE_INVALID_YAML")
