"""Generic ISO BMFF structure checks without manufacturer interpretation."""

from contextlib import contextmanager
from pathlib import Path
import struct
import tempfile
import unittest

from cerberus_engine.parsing.errors import ParserError, fail
from cerberus_engine.parsing.readers.box_reader import IsoBmffReader
from cerberus_engine.parsing.readers.source import ReaderSource


def box(name, payload=b""):
    return struct.pack(">I", len(payload) + 8) + name + payload


class BoxReaderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "generic.mp4"

    def read(self, raw, options=None):
        self.path.write_bytes(raw)
        return list(IsoBmffReader().read_source(ReaderSource(self.path), options or {}))

    def field(self, row, name):
        return next(item for item in row.fields if item.field_path == name)

    def assert_code(self, raw, code, options=None):
        with self.assertRaises(ParserError) as caught:
            self.read(raw, options)
        self.assertEqual(caught.exception.diagnostic.code, code)

    def test_top_level_headers_and_media_payload_skipping(self):
        data = box(b"ftyp", b"isom") + box(b"mdat", b"not decoded")
        rows = self.read(data)
        self.assertEqual([self.field(row, "type").value for row in rows], [b"ftyp", b"mdat"])
        self.assertEqual(self.field(rows[1], "payload_length").value, 11)
        self.assertFalse(rows[1].context["payload_read"])
        self.assertEqual(self.field(rows[1], "size").origin, "reader_metadata")

    def test_only_declared_containers_are_traversed_and_parent_is_preserved(self):
        data = box(b"moov", box(b"trak", box(b"free")))
        self.assertEqual(len(self.read(data)), 1)
        rows = self.read(data, {"container_types": ["moov", "trak"]})
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[1].parent_locator["byte_offset"], 0)
        self.assertEqual(rows[2].parent_locator["byte_offset"], 8)
        self.assertEqual(rows[2].locator["byte_offset"], 16)

    def test_type_filter_does_not_prevent_container_navigation(self):
        rows = self.read(box(b"moov", box(b"free")), {"container_types": ["moov"], "types": [b"free"]})
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].source_sequence, 0)
        self.assertEqual(rows[0].locator["box_index"], 1)

    def test_uint64_size_and_uuid_header(self):
        raw = struct.pack(">I4sQ", 1, b"uuid", 34) + bytes(range(16)) + b"ab"
        row = self.read(raw)[0]
        self.assertEqual(self.field(row, "size_raw").value, 1)
        self.assertEqual(self.field(row, "large_size_raw").value, 34)
        self.assertEqual(self.field(row, "header_size").value, 32)
        self.assertEqual(self.field(row, "extended_type").value, bytes(range(16)))
        self.assertEqual(self.field(row, "extended_type").locator["byte_offset"], 16)

    def test_zero_size_resolves_to_parent_end_not_file_end(self):
        inner = struct.pack(">I4s", 0, b"mdat") + b"payload"
        data = box(b"moov", inner) + box(b"free")
        rows = self.read(data, {"container_types": ["moov"]})
        self.assertEqual(self.field(rows[1], "size").value, len(inner))
        self.assertEqual(self.field(rows[2], "type").value, b"free")

    def test_invalid_sizes_partial_headers_and_parent_crossing_fail(self):
        self.assert_code(b"short", "PARSE_TRUNCATED_RECORD")
        self.assert_code(struct.pack(">I4s", 4, b"free"), "PARSE_INVALID_BOX_SIZE")
        self.assert_code(struct.pack(">I4s", 1, b"free"), "PARSE_TRUNCATED_RECORD")
        self.assert_code(struct.pack(">I4s", 24, b"uuid") + b"short", "PARSE_TRUNCATED_RECORD")
        self.assert_code(struct.pack(">I4sQ", 1, b"free", 2**64 - 1), "PARSE_TRUNCATED_RECORD")
        self.assert_code(box(b"moov", struct.pack(">I4s", 100, b"free")),
                         "PARSE_TRUNCATED_RECORD", {"container_types": ["moov"]})

    def test_empty_file_limits_and_invalid_options(self):
        self.assertEqual(self.read(b""), [])
        self.assert_code(box(b"aabc") + box(b"bcde"), "PARSE_BOX_LIMIT", {"max_boxes": 1})
        self.assert_code(box(b"moov", box(b"free")), "PARSE_DEPTH_LIMIT",
                         {"container_types": ["moov"], "max_depth": 0})
        self.assert_code(b"", "READER_INVALID_OPTIONS", {"container_types": "moov"})

    def test_early_close_releases_file_and_does_not_read_payload(self):
        self.path.write_bytes(box(b"mdat", b"x" * 4096))
        files = []
        reads = []
        delegate = ReaderSource(self.path)
        class TrackedFile:
            def __init__(self, stream):
                self.stream = stream
            def read(self, length):
                reads.append(length)
                return self.stream.read(length)
            def seek(self, position):
                return self.stream.seek(position)
        class TrackedSource:
            size = delegate.size
            check_cancel = staticmethod(lambda: None)
            @contextmanager
            def open_binary(self):
                with delegate.open_binary() as stream:
                    files.append(stream)
                    yield TrackedFile(stream)
        iterator = IsoBmffReader().read_source(TrackedSource(), {})
        next(iterator)
        iterator.close()
        self.assertTrue(files[0].closed)
        self.assertEqual(reads, [8])

    def test_cancellation_between_boxes(self):
        self.path.write_bytes(box(b"free") * 2)
        cancelled = False
        def check():
            if cancelled:
                raise fail("PARSE_CANCELLED", "Cancelled.")
        iterator = IsoBmffReader().read_source(ReaderSource(self.path, check), {})
        next(iterator)
        cancelled = True
        with self.assertRaises(ParserError) as caught:
            next(iterator)
        self.assertEqual(caught.exception.diagnostic.code, "PARSE_CANCELLED")


if __name__ == "__main__":
    unittest.main()
