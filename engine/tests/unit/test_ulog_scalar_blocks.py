"""Keep scalar values, metadata and cancellation stable across ULog blocks."""
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from cerberus_engine.parsing.errors import ParserError, fail
from cerberus_engine.parsing.readers.source import ReaderSource
from cerberus_engine.parsing.readers.ulog_reader import ULogReader, _numeric_columns


class ULogScalarBlockTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name)/'sample.ulg'
        self.path.write_bytes(b'ULog\x01\x12\x35\x01'+bytes(8))
        bits = np.array([0x80000000, 0x7f800000, 0xff800000, 0x7f812345, 0x7fc12345,
                         0xffc54321, 0x00000001, 0x3f800000], dtype=np.uint32).view(np.float32)
        self.data = {'float': np.resize(bits, 300), 'int': np.arange(300, dtype=np.int64),
                     'uint': np.resize(np.array([0, 2**64-1], dtype=np.uint64), 300),
                     'bool': np.resize(np.array([True, False], dtype=np.bool_), 300)}

    def reader(self, reader=None, selected=None, check=lambda: None):
        data = self.data
        class FakeULog:
            HEADER_BYTES = b'ULog\x01\x12\x35'
            def __init__(self, *args, **kwargs):
                self.file_corruption = False
                self.data_list = [SimpleNamespace(name='sample', multi_id=2, data=data)]
        options = {} if selected is None else {'fields': selected}
        with patch('pyulog.ULog', FakeULog):
            yield from (reader or ULogReader()).read_source(ReaderSource(self.path, check), options)

    @staticmethod
    def projection(row):
        fields = []
        for field in row.fields:
            value = field.value if field.value_state == 'present' else None
            if type(value) is float:
                value = struct.pack('>d', value).hex()
            fields.append((field.field_path, field.data_type, field.value_state,
                           type(field.value).__name__ if field.value_state == 'present' else None,
                           value, dict(field.locator), dict(field.context)))
        return row.source_sequence, dict(row.locator), row.locator_schema_version, fields

    def test_scalar_bits_and_metadata_match_scalar_reference(self):
        # A mutable list intentionally selects the original scalar path.
        baseline = [self.projection(row) for row in self.reader(selected=list(self.data))]
        candidate = [self.projection(row) for row in self.reader()]
        self.assertEqual(candidate, baseline)

    def test_float64_payloads_and_non_native_byte_order_match(self):
        bits = np.array([0x8000000000000000, 0x7ff0000000000000, 0xfff0000000000000,
                         0x7ff812345678abcd, 0xfff8abcdeffedcba, 0x0000000000000001], dtype=np.uint64)
        self.data = {'float': np.resize(bits.view(np.float64), 300),
                     'big_endian_float': np.resize(np.array([-0.0, 1.25]), 300).astype('>f4'),
                     'big_endian_uint': np.arange(300, dtype='>u8')}
        self.assertEqual(self.data['big_endian_float'].dtype.byteorder, '>')
        self.assertEqual(self.data['big_endian_uint'].dtype.byteorder, '>')
        baseline = [self.projection(row) for row in self.reader(selected=list(self.data))]
        candidate = [self.projection(row) for row in self.reader()]
        self.assertEqual(candidate, baseline)

    def test_missing_and_duplicate_selected_fields_match(self):
        names = ('uint', 'missing', 'float', 'uint')
        baseline = [self.projection(row) for row in self.reader(selected=list(names))]
        candidate = [self.projection(row) for row in self.reader(selected=names)]
        self.assertEqual(candidate, baseline)

    def test_mutable_and_iterator_selectors_keep_scalar_behavior(self):
        self.assertIsNone(_numeric_columns(self.data, ['float']))
        self.assertIsNone(_numeric_columns(self.data, iter(['float'])))
        self.assertIsNone(_numeric_columns({'x': np.array(['text'])}, None))
        self.assertIsNone(_numeric_columns({'x': np.array([[1, 2]])}, None))

    def test_cancel_between_rows_stops_despite_prefetched_values(self):
        cancelled = False
        def check():
            if cancelled:
                raise fail('PARSE_CANCELLED', 'Cancelled')
        rows = self.reader(check=check)
        next(rows)
        cancelled = True
        with self.assertRaises(ParserError) as caught:
            next(rows)
        self.assertEqual(caught.exception.diagnostic.code, 'PARSE_CANCELLED')


if __name__ == '__main__':
    unittest.main()
