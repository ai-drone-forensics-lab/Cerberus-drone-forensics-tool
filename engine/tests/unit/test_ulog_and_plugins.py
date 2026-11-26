"""Exercise a real synthetic ULog and package-based profile dispatch."""

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest

from cerberus_engine.parsing.errors import ParserError, fail
from cerberus_engine.parsing.readers.source import ReaderSource
from cerberus_engine.parsing.readers.ulog_reader import ULogReader
from cerberus_engine.plugin_runtime import PluginRegistry


def ulog_message(kind, payload):
    return struct.pack("<H", len(payload)) + kind.encode("ascii") + payload


def synthetic_ulog():
    return (b"ULog\x01\x12\x35\x01" + struct.pack("<Q", 100) +
            ulog_message("F", b"sample:uint64_t timestamp;float value;") +
            ulog_message("A", struct.pack("<BH", 0, 7) + b"sample") +
            ulog_message("D", struct.pack("<HQf", 7, 100, 1.5)) +
            ulog_message("D", struct.pack("<HQf", 7, 100, -0.0)))


class ULogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "synthetic.ulg"
        self.path.write_bytes(synthetic_ulog())

    def test_dataset_samples_keep_duplicate_timestamps_and_types(self):
        rows = list(ULogReader().read_source(ReaderSource(self.path), {"dataset": "sample"}))
        self.assertEqual(len(rows), 2)
        self.assertEqual([row.locator["row_index"] for row in rows], [0, 1])
        self.assertEqual([row.fields[0].value for row in rows], [100, 100])
        self.assertEqual(rows[0].fields[1].value, 1.5)
        self.assertEqual(rows[0].fields[0].data_type, "uint64")
        self.assertNotIn("byte_offset", rows[0].locator)

    def test_dataset_selection_can_be_empty(self):
        self.assertEqual(list(ULogReader().read_source(ReaderSource(self.path), {"dataset": "missing"})), [])

    def test_required_dataset_is_not_reported_as_a_successful_empty_selection(self):
        with self.assertRaises(ParserError) as caught:
            list(ULogReader().read_source(ReaderSource(self.path), {
                "dataset": "missing", "required_datasets": ("missing",)}))
        self.assertEqual(caught.exception.diagnostic.code, "PARSE_MISSING_DATASET")

    def test_cancel_and_invalid_header_are_explicit(self):
        def cancelled():
            raise fail("PARSE_CANCELLED", "Cancelled.")
        with self.assertRaises(ParserError):
            list(ULogReader().read_source(ReaderSource(self.path, cancelled), {}))
        self.path.write_bytes(b"truncated")
        with self.assertRaises(ParserError) as caught:
            list(ULogReader().read_source(ReaderSource(self.path), {}))
        self.assertEqual(caught.exception.diagnostic.code, "PARSE_INVALID_HEADER")


class PluginPackageTests(unittest.TestCase):
    def test_directory_dispatch_relative_imports_and_multiple_profiles(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            package = root / "synthetic_package"
            package.mkdir()
            (root / "empty_team_package").mkdir()
            (package / "rules.py").write_text("LABEL = 'synthetic'\n", encoding="utf-8")
            (package / "plugin.py").write_text(
                "from __future__ import annotations\n"
                "from dataclasses import dataclass\n"
                "from .rules import LABEL\n"
                "from cerberus_engine.plugin_runtime.contracts import PluginSpec, ExtractionDefinition\n"
                "@dataclass\nclass Metadata:\n    label: str = LABEL\n"
                "def get_plugins():\n"
                "    return [PluginSpec(LABEL, '1', p, '1', 'rules-1', 'cerberus-parsed-record-draft-v1',\n"
                "        (ExtractionDefinition('primary', 'csv-v1', 'synthetic'),)) for p in ('demo.fixture.aircraft.a', 'demo.fixture.aircraft.b')]\n",
                encoding="utf-8")
            registry = PluginRegistry()
            profiles = registry.load_directory(root)
            self.assertEqual(len(profiles), 2)
            self.assertEqual(registry.resolve("demo.fixture.aircraft.b", "1").plugin_id, "synthetic")
            self.assertEqual(len(registry.available()), 2)
            with self.assertRaises(ParserError) as caught:
                registry.resolve("missing", "1")
            self.assertEqual(caught.exception.diagnostic.code, "PARSER_PROFILE_NOT_FOUND")

    def test_cli_lists_explicit_fixture_profiles(self):
        from cerberus_engine.__main__ import main
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(["--list-plugins", "--plugin", str(Path(__file__).resolve().parents[3] / "engine/tests/fixtures/plugins/hover_x1_pro/plugin.py")])
        self.assertEqual(code, 0)
        plugins = json.loads(output.getvalue())["plugins"]
        self.assertTrue(any(item["profile_key"] == "hover.x1_pro.aircraft.package_info" for item in plugins))


if __name__ == "__main__":
    unittest.main()
