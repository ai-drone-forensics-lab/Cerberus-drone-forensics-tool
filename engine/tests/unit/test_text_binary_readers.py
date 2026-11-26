"""Text, subtitle, fixed-range binary, and plain MMKV behavior."""

from contextlib import contextmanager
import codecs
from pathlib import Path
import struct
import tempfile
import threading
import unittest

from cerberus_engine.parsing.errors import ParserError, fail
from cerberus_engine.parsing.readers.binary_reader import BinaryReader
from cerberus_engine.parsing.readers.mmkv_reader import MmkvReader
from cerberus_engine.parsing.readers.source import ReaderSource
from cerberus_engine.parsing.readers.srt_reader import SrtReader
from cerberus_engine.parsing.readers.text_reader import TextReader


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "source.bin"

    def source(self, payload, **kwargs):
        self.path.write_bytes(payload)
        return ReaderSource(self.path, **kwargs)

    def assert_code(self, code, action):
        with self.assertRaises(ParserError) as caught:
            action()
        self.assertEqual(caught.exception.diagnostic.code, code)

    def assert_byte_fields(self, payload, record, encoding="utf-8"):
        start = record.locator["byte_offset"]
        end = start + record.locator["byte_length"]
        for field in record.fields:
            if field.value_state == "absent":
                continue
            offset, length = field.locator["byte_offset"], field.locator["byte_length"]
            self.assertGreaterEqual(offset, start)
            self.assertLessEqual(offset + length, end)
            if field.value_state == "present" and field.data_type == "string":
                self.assertEqual(payload[offset:offset + length].decode(encoding), field.value)


class TextTests(SourceTests):
    def test_unicode_lines_and_byte_locations(self):
        payload = "한글 첫째\r\nsecond\n".encode()
        records = list(TextReader().read_source(self.source(payload), {}))
        self.assertEqual([item.fields[0].value for item in records], ["한글 첫째", "second"])
        self.assertEqual([item.source_sequence for item in records], [0, 1])
        for item in records:
            self.assert_byte_fields(payload, item)

    def test_multiple_messages_and_named_captures(self):
        payload = "앞 [RPC one] [RPC two]\n".encode()
        records = list(TextReader().read_source(self.source(payload), {
            "mode": "finditer", "pattern": r"\[RPC (?P<method>\w+)\]"}))
        self.assertEqual([item.fields[0].value for item in records], ["one", "two"])
        for item in records:
            self.assert_byte_fields(payload, item)

    def test_multiline_message_boundary_preserves_raw_text(self):
        payload = b"ignored prefix\nBEGIN first\n  continuation\nBEGIN second\n"
        records = list(TextReader().read_source(self.source(payload), {
            "mode": "block", "block_start": r"^BEGIN"}))
        self.assertEqual([item.fields[0].value for item in records],
                         ["BEGIN first\n  continuation", "BEGIN second"])
        self.assertEqual((records[0].locator["line_start"], records[0].locator["line_end"]), (2, 3))
        for item in records:
            self.assert_byte_fields(payload, item)

    def test_decode_failure_preserves_other_lines(self):
        records = list(TextReader().read_source(self.source(b"good\n\xff\nretained\n"), {}))
        self.assertEqual(records[0].fields[0].value, "good")
        broken = records[1].fields[0]
        self.assertEqual(broken.value_state, "unreadable")
        self.assertEqual(broken.context["raw_value_hex"], "ff")
        self.assertEqual(records[2].fields[0].value, "retained")

    def test_utf16_bom_and_capture_byte_ranges(self):
        payload = codecs.BOM_UTF16_LE + "이름:두번째\r\n".encode("utf-16-le")
        records = list(TextReader().read_source(self.source(payload), {
            "encoding": "utf-16", "pattern": r"이름:(?P<value>.+)"}))
        self.assertEqual(records[0].fields[0].value, "두번째")
        self.assert_byte_fields(payload, records[0], "utf-16-le")

    def test_optional_capture_is_absent(self):
        records = list(TextReader().read_source(self.source(b"name\n"), {
            "pattern": r"(?P<name>name)(?::(?P<value>.+))?"}))
        self.assertEqual(records[0].fields[1].value_state, "absent")

    def test_empty_selection_and_empty_file_are_normal(self):
        self.assertEqual(list(TextReader().read_source(self.source(b""), {})), [])
        self.assertEqual(list(TextReader().read_source(self.source(b"present\n"), {"pattern": "absent"})), [])

    def test_line_and_block_limits(self):
        source = self.source(b"BEGIN\nlong continuation\n")
        self.assert_code("INPUT_SIZE_LIMIT", lambda: list(TextReader().read_source(source, {"max_line_bytes": 5})))
        self.assert_code("INPUT_SIZE_LIMIT", lambda: list(TextReader().read_source(source, {
            "mode": "block", "block_start": "^BEGIN", "max_block_bytes": 8})))

    def test_cancel_during_iteration(self):
        event = threading.Event()
        def check():
            if event.is_set():
                raise fail("PARSE_CANCELLED", "Cancelled.")
        source = self.source(b"first\nsecond\n", check_cancel=check)
        iterator = TextReader().read_source(source, {})
        self.assertEqual(next(iterator).fields[0].value, "first")
        event.set()
        self.assert_code("PARSE_CANCELLED", lambda: next(iterator))
        iterator.close()

    def test_cancel_between_matches_of_one_line(self):
        event = threading.Event()
        def check():
            if event.is_set():
                raise fail("PARSE_CANCELLED", "Cancelled.")
        iterator = TextReader().read_source(self.source(b"one two\n", check_cancel=check), {
            "mode": "finditer", "pattern": r"\w+"})
        self.assertEqual(next(iterator).fields[0].value, "one")
        event.set()
        self.assert_code("PARSE_CANCELLED", lambda: next(iterator))

    def test_early_close_releases_text_source(self):
        source = self.source(b"first\nsecond\n")
        opened = []
        class TrackedSource:
            max_document_bytes = source.max_document_bytes
            check_cancel = staticmethod(source.check_cancel)
            @contextmanager
            def open_binary(self):
                with source.path.open("rb") as stream:
                    opened.append(stream)
                    yield stream
        iterator = TextReader().read_source(TrackedSource(), {})
        next(iterator)
        self.assertFalse(opened[0].closed)
        iterator.close()
        self.assertTrue(opened[0].closed)


class SubtitleTests(SourceTests):
    def test_subtitle_keeps_raw_relative_time_and_multiline_body(self):
        payload = "1\r\n00:00:01,002 --> 00:00:03,004\r\n첫 줄\r\nsecond\r\n\r\n".encode()
        record, = SrtReader().read_source(self.source(payload), {})
        fields = {item.field_path: item.value for item in record.fields}
        self.assertEqual(fields, {"index": "1", "start_raw": "00:00:01,002",
                                  "end_raw": "00:00:03,004", "text": "첫 줄\r\nsecond"})
        self.assert_byte_fields(payload, record)

    def test_malformed_block_remains_visible_then_next_valid_block(self):
        payload = b"bad\ninvalid\ntext\n\n2\n00:00:04,000 --> 00:00:05,000\nvalid\n"
        records = list(SrtReader().read_source(self.source(payload), {}))
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0].fields[0].diagnostic.code, "PARSE_INVALID_SRT")
        self.assertEqual(records[1].fields[-1].value, "valid")

    def test_empty_subtitle_file(self):
        self.assertEqual(list(SrtReader().read_source(self.source(b"\n\n"), {})), [])


class BinaryTests(SourceTests):
    OPTIONS = {"record_size": 10, "fields": [
        {"name": "counter", "offset": 0, "format": "<I"},
        {"name": "height_raw", "offset": 4, "format": ">f"},
        {"name": "flags_raw", "offset": 8, "length": 2},
    ]}

    def test_struct_values_raw_bytes_and_record_order(self):
        one = struct.pack("<I", 0) + struct.pack(">f", -0.0) + b"\x00\xff"
        records = list(BinaryReader().read_source(self.source(one + one), self.OPTIONS))
        self.assertEqual([item.source_sequence for item in records], [0, 1])
        self.assertEqual(records[0].fields[0].value, 0)
        self.assertEqual(records[0].fields[0].data_type, "uint32")
        self.assertEqual(records[0].fields[1].data_type, "float32")
        self.assertEqual(records[0].fields[1].context["raw_bytes"], b"\x80\x00\x00\x00")
        self.assertEqual(records[1].fields[2].value, b"\x00\xff")
        self.assertEqual(records[1].fields[2].locator["byte_offset"], 18)

    def test_truncated_tail_is_not_silently_discarded(self):
        source = self.source(b"\x00" * 11)
        iterator = BinaryReader().read_source(source, self.OPTIONS)
        next(iterator)
        self.assert_code("PARSE_TRUNCATED_RECORD", lambda: next(iterator))

    def test_native_byte_order_is_not_guessed(self):
        self.assert_code("READER_INVALID_OPTIONS", lambda: list(BinaryReader().read_source(
            self.source(b"\x00" * 4), {"fields": [{"name": "raw", "format": "I"}]})))

    def test_count_zero_and_empty_file(self):
        self.assertEqual(list(BinaryReader().read_source(self.source(b""), self.OPTIONS)), [])
        self.assertEqual(list(BinaryReader().read_source(self.source(b""), {**self.OPTIONS, "count": 0})), [])

    def test_field_cannot_cross_record_boundary(self):
        self.assert_code("READER_INVALID_OPTIONS", lambda: list(BinaryReader().read_source(
            self.source(b"\x00" * 10), {**self.OPTIONS, "record_size": 5})))

    def test_early_generator_close_releases_file(self):
        source = self.source(b"\x00" * 20)
        opened = []
        class TrackedSource:
            size = source.size
            max_document_bytes = source.max_document_bytes
            check_cancel = staticmethod(source.check_cancel)
            @contextmanager
            def open_binary(self):
                with source.path.open("rb") as stream:
                    opened.append(stream)
                    yield stream
        iterator = BinaryReader().read_source(TrackedSource(), self.OPTIONS)
        next(iterator)
        self.assertFalse(opened[0].closed)
        iterator.close()
        self.assertTrue(opened[0].closed)


def varint(value):
    result = bytearray()
    while value >= 128:
        result.append((value & 127) | 128)
        value >>= 7
    result.append(value)
    return bytes(result)


def mmkv(records, padding=b""):
    payload = varint(0x81)
    for key, value in records:
        payload += varint(len(key)) + key + varint(len(value)) + value
    return struct.pack("<I", len(payload)) + payload + padding


class MmkvTests(SourceTests):
    def test_declared_valid_end_ignores_padding_and_keeps_duplicates(self):
        payload = mmkv([(b"same", b"\x00"), (b"same", b"")], padding=b"FORGED_PADDING_ACCOUNT")
        records = list(MmkvReader().read_source(self.source(payload), {}))
        self.assertEqual(len(records), 2)
        self.assertEqual([item.fields[0].value for item in records], ["same", "same"])
        self.assertEqual(records[1].fields[1].value, b"")
        self.assertEqual(records[-1].locator["byte_offset"] + records[-1].locator["byte_length"],
                         records[-1].locator["valid_end"])
        self.assertEqual(records[0].fields[1].context["prefix_metadata"], 0x81)
        self.assertFalse(records[0].fields[1].context["crc_verified"])

    def test_selection_keeps_original_sequence(self):
        records = list(MmkvReader().read_source(self.source(mmkv([(b"a", b"1"), (b"b", b"2")])), {"keys": ["b"]}))
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].source_sequence, 1)

    def test_invalid_key_encoding_preserves_value(self):
        record, = MmkvReader().read_source(self.source(mmkv([(b"\xff", b"value")])), {})
        self.assertEqual(record.fields[0].value_state, "unreadable")
        self.assertEqual(record.fields[1].value, b"value")

    def test_valid_end_not_file_padding_bounds_the_record(self):
        payload = struct.pack("<I", 3) + b"\x00\x05x" + b"padding"
        self.assert_code("PARSE_TRUNCATED_RECORD", lambda: list(MmkvReader().read_source(self.source(payload), {})))

    def test_overlong_varint_is_rejected(self):
        payload = struct.pack("<I", 10) + b"\x80" * 10
        self.assert_code("PARSE_INVALID_VARINT", lambda: list(MmkvReader().read_source(self.source(payload), {})))

    def test_zero_length_and_explicit_unsupported_features(self):
        source = self.source(struct.pack("<I", 0))
        self.assertEqual(list(MmkvReader().read_source(source, {})), [])
        for option in ("encrypted", "verify_crc", "recover_deleted"):
            self.assert_code("UNSUPPORTED_PROTECTION", lambda: list(MmkvReader().read_source(source, {option: True})))


if __name__ == "__main__":
    unittest.main()
