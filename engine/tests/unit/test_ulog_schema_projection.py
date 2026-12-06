"""Keep decoder output and raw-schema fallback stable with early projection."""
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

import numpy as np

from cerberus_engine.parsing.errors import ParserError
from cerberus_engine.parsing.models import MISSING
from cerberus_engine.parsing.readers.source import ReaderSource
from cerberus_engine.parsing.readers.ulog_reader import ULogReader
from cerberus_engine.plugin_runtime.decoder import DecoderContext
from plugins.hover_x1_pro.parsing.aircraft import ULOG_FIELDS, _ulog_bundle


class ULogSchemaProjectionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "sample.ulg"
        self.path.write_bytes(b"ULog\x01\x12\x35\x01" + bytes(8))
        self.name = "control_captain"
        self.schema = ULOG_FIELDS[self.name]
        self.data = {name: np.array([2**53+1, 3], dtype=dtype) if dtype == "uint64"
                     else np.array([-0.0, 1.25], dtype=dtype) if dtype.startswith("float")
                     else np.array([0, 1], dtype=dtype) for name, dtype in self.schema.items()}
        self.data["extra_raw"] = np.array([91, 92], dtype="int32")
        self.context = DecoderContext(*(uuid4() for _ in range(4)), "primary", "sample.ulg",
                                      "hover.x1_pro.aircraft.ffc_log", "1", "source_file")

    def read(self, *, project):
        data, name = self.data, self.name
        class FakeULog:
            HEADER_BYTES = b"ULog\x01\x12\x35"
            def __init__(self, *args, **kwargs):
                self.file_corruption = False
                self.data_list = [SimpleNamespace(name=name, multi_id=2, data=data)]
        options = {"field_schemas": {name: self.schema}} if project else {}
        with patch("pyulog.ULog", FakeULog):
            return list(ULogReader().read_source(ReaderSource(self.path), options))

    @staticmethod
    def projection(row):
        fields = []
        for field in row.fields:
            value = field.value
            if type(value) is float:
                value = struct.pack(">d", value).hex()
            elif value is MISSING:
                value = "MISSING"
            diagnostic = field.diagnostic
            fields.append((field.field_path, value, field.data_type, field.value_state,
                           dict(field.locator), dict(field.context), field.origin,
                           None if diagnostic is None else (diagnostic.code, diagnostic.message,
                           dict(diagnostic.locator), diagnostic.scope, diagnostic.severity)))
        return row.record_kind, dict(row.locator), row.source_sequence, dict(row.context), fields

    def decoded(self, project):
        return [self.projection(_ulog_bundle(row, self.context)) for row in self.read(project=project)]

    def test_supported_decoder_output_is_identical_without_discarded_allocations(self):
        self.assertEqual(self.decoded(True), self.decoded(False))
        self.assertTrue(all(len(row.fields) == len(self.schema) for row in self.read(project=True)))
        self.assertTrue(all(len(row.fields) == len(self.schema)+1 for row in self.read(project=False)))

    def test_unknown_dtype_keeps_all_raw_fields_and_exact_warning(self):
        self.data["timestamp"] = self.data["timestamp"].astype("int64")
        self.assertEqual(self.decoded(True), self.decoded(False))
        self.assertEqual(len(self.read(project=True)[0].fields), len(self.data))

    def test_missing_required_field_keeps_all_remaining_raw_fields(self):
        del self.data["timestamp"]
        self.assertEqual(self.decoded(True), self.decoded(False))
        self.assertEqual(len(self.read(project=True)[0].fields), len(self.data))

    def test_unselected_array_length_error_is_still_detected(self):
        self.data["extra_raw"] = np.array([91], dtype="int32")
        for project in (False, True):
            with self.subTest(project=project), self.assertRaises(ParserError) as caught:
                self.read(project=project)
            self.assertEqual(caught.exception.diagnostic.code, "PARSE_INVALID_RECORD")

    def test_nan_payloads_and_signed_zero_keep_float64_bits(self):
        self.data["x"] = np.array([0x7fc12345, 0x80000000], dtype="uint32").view("float32")
        self.assertEqual(self.decoded(True), self.decoded(False))

    def test_unsupported_extra_column_keeps_original_conversion_failure(self):
        self.data["extra_raw"] = np.array([1j, 2j], dtype="complex64")
        for project in (False, True):
            with self.subTest(project=project), self.assertRaises(TypeError):
                self.read(project=project)


if __name__ == "__main__":
    unittest.main()
