"""Common MessagePack and JPEG metadata behavior without manufacturer rules."""

import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import msgpack
from PIL import Image
from PIL.TiffImagePlugin import IFDRational

from cerberus_engine.parsing.errors import ParserError, fail
from cerberus_engine.parsing.readers.exif_reader import ExifReader
from cerberus_engine.parsing.readers.msgpack_reader import MsgpackReader
from cerberus_engine.parsing.readers.source import ReaderSource


class MessagePackTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "input.msgpack"

    def read(self, payload, options=None):
        self.path.write_bytes(payload)
        return list(MsgpackReader().read_source(ReaderSource(self.path), options or {}))

    def assert_code(self, code, action):
        with self.assertRaises(ParserError) as caught:
            action()
        self.assertEqual(caught.exception.diagnostic.code, code)

    def test_scalar_types_and_empty_containers_are_not_coerced(self):
        payload = msgpack.packb({"none": None, "zero": 0, "flag": False, "text": "null",
                                "empty": "", "array": [], "map": {}, "bin": b"\x00\xff",
                                "large": 2**64 - 1, "float": -0.0}, use_bin_type=True)
        record, = self.read(payload)
        fields = {item.field_path: item for item in record.fields}
        self.assertEqual(fields["/none"].value_state, "null")
        self.assertIsNone(fields["/none"].value)
        self.assertIs(fields["/flag"].value, False)
        self.assertEqual(fields["/text"].value, "null")
        self.assertEqual(fields["/empty"].value, "")
        self.assertEqual(fields["/array"].value, ())
        self.assertEqual(fields["/map"].value, {})
        self.assertEqual(fields["/bin"].value, b"\x00\xff")
        self.assertEqual(fields["/large"].value, 2**64 - 1)
        self.assertEqual(fields["/float"].to_dict()["value"]["data"], "8000000000000000")

    def test_duplicate_and_non_string_map_keys_keep_original_identity(self):
        payload = (b"\x85" + msgpack.packb("dup") + msgpack.packb(1) +
                   msgpack.packb("dup") + msgpack.packb(2) +
                   msgpack.packb(b"bin", use_bin_type=True) + msgpack.packb(3) +
                   msgpack.packb(1) + msgpack.packb(4) + msgpack.packb("1") + msgpack.packb(5))
        record, = self.read(payload)
        duplicate = [field for field in record.fields if field.field_path == "/dup"]
        self.assertEqual([field.value for field in duplicate], [1, 2])
        self.assertEqual([field.occurrence for field in duplicate], [0, 1])
        self.assertEqual(record.fields[2].locator["key_path"][0]["key"]["type"], "bytes")
        self.assertEqual(record.fields[2].locator["key_path"][0]["key"]["value"], b"bin")
        self.assertEqual(record.fields[3].locator["key_path"][0]["key"]["type"], "int")
        self.assertEqual(record.fields[4].field_path, "/1")
        self.assertEqual(len(record.fields), 5)

    def test_nested_duplicate_keys_and_overlapping_selections(self):
        payload = b"\x81\xa1a\x82\xa1x\x01\xa1x\x02"
        record, = self.read(payload, {"fields": ["/a", "/a/x"]})
        self.assertEqual([item.value for item in record.fields], [1, 2])
        self.assertNotEqual(record.fields[0].locator["key_path"], record.fields[1].locator["key_path"])

    def test_selection_arrays_parents_and_absent_fields(self):
        payload = msgpack.packb({"items": [{"x": 0}, {"x": 1}]})
        rows = self.read(payload, {"path": "/items", "iterate": True, "fields": ["/x", "/missing"]})
        self.assertEqual([row.element_index for row in rows], [0, 1])
        self.assertEqual(rows[1].parent_locator["path"], "/items")
        self.assertEqual(rows[0].fields[1].value_state, "absent")
        self.assertNotIn("value", rows[0].fields[1].to_dict())

    def test_extensions_and_timestamp_preserve_code_and_components(self):
        payload = msgpack.packb({"extension": msgpack.ExtType(7, b"\x00\xff"),
                                "time": msgpack.Timestamp(42, 123)}, use_bin_type=True)
        record, = self.read(payload)
        fields = {item.field_path: item for item in record.fields}
        self.assertEqual(fields["/extension"].data_type, "msgpack_extension")
        self.assertEqual(fields["/extension"].context["extension_code"], 7)
        self.assertEqual(fields["/extension"].value, b"\x00\xff")
        self.assertEqual(fields["/time"].value, {"seconds": 42, "nanoseconds": 123})
        self.assertEqual(fields["/time"].context["extension_code"], -1)

    def test_invalid_utf8_value_preserves_other_fields_and_raw_string_bytes(self):
        payload = b"\x82\xa3bad\xa1\xff\xa4good\x01"
        record, = self.read(payload)
        self.assertEqual(record.fields[0].value_state, "unreadable")
        self.assertEqual(record.fields[0].context["raw_value_hex"], "ff")
        self.assertEqual(record.fields[1].value, 1)

    def test_explicit_multi_object_sequence_and_truncated_tail(self):
        payload = msgpack.packb({"x": 0}) + msgpack.packb({"x": 1})
        self.assert_code("PARSE_MESSAGEPACK_EXTRA_DATA", lambda: self.read(payload))
        rows = self.read(payload, {"stream_objects": True})
        self.assertEqual([row.source_sequence for row in rows], [0, 1])
        self.assertEqual(rows[1].locator["container_byte_offset"], len(msgpack.packb({"x": 0})))
        self.assert_code("PARSE_TRUNCATED_RECORD", lambda: self.read(payload + b"\xd9\x04a", {"stream_objects": True}))
        self.assertEqual(self.read(b"", {"stream_objects": True}), [])

    def test_embedded_bytes_are_retained_and_json_is_not_guessed(self):
        payload = msgpack.packb({"value": 1})
        record, = MsgpackReader().parse_value(payload, parent_locator={"column": "payload"})
        self.assertEqual(record.fields[0].context["embedded_source_value"], payload)
        self.assertEqual(record.locator["container_locator"]["column"], "payload")
        self.assert_code("PARSE_EXPECTED_MESSAGEPACK_BYTES", lambda: list(MsgpackReader().parse_value('{"value":1}')))

    def test_cancel_limits_and_source_file_are_preserved(self):
        payload = msgpack.packb({"value": 1})
        self.path.write_bytes(payload)
        digest = hashlib.sha256(payload).hexdigest()
        def cancel():
            raise fail("PARSE_CANCELLED", "Cancelled.")
        self.assert_code("PARSE_CANCELLED", lambda: list(MsgpackReader().read_source(ReaderSource(self.path, cancel), {})))
        self.assert_code("INPUT_DOCUMENT_LIMIT", lambda: list(MsgpackReader().parse_value(payload, {"max_document_bytes": 1})))
        self.assert_code("PARSE_FIELD_LIMIT", lambda: self.read(payload, {"fields": ["/a", "/b"], "max_fields": 1}))
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), digest)

    def test_map_key_depth_is_bounded(self):
        nested_key = 0
        for _ in range(140):
            nested_key = [nested_key]
        payload = b"\x81" + msgpack.packb(nested_key) + msgpack.packb(1)
        self.assert_code("PARSE_DEPTH_LIMIT", lambda: self.read(payload))

    def test_explicit_single_malformed_value_is_a_format_error(self):
        self.assert_code("PARSE_INVALID_MESSAGEPACK", lambda: self.read(b"\xc1"))


class ExifTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "image.jpg"

    def image(self, metadata=True):
        image = Image.new("RGB", (3, 2), "white")
        try:
            if metadata:
                exif = Image.Exif()
                exif[271] = "Synthetic manufacturer"
                exif[274] = 6
                exif[34665] = {36867: "2026:01:02 03:04:05", 33434: IFDRational(1, 125), 37510: b"\x00\xffraw"}
                exif[34853] = {1: "N", 2: (IFDRational(1, 1), IFDRational(2, 1), IFDRational(3, 2))}
                image.save(self.path, exif=exif)
            else:
                image.save(self.path)
        finally:
            image.close()

    def test_selected_original_datetime_tag_and_ifd_locator(self):
        self.image()
        rows = list(ExifReader().read_source(ReaderSource(self.path), {"tag_ids": [36867]}))
        self.assertEqual(len(rows), 1)
        field, = rows[0].fields
        self.assertEqual(field.value, "2026:01:02 03:04:05")
        self.assertEqual(field.data_type, "string")
        self.assertEqual(field.locator["ifd"], "Exif")
        self.assertEqual(field.locator["tag_id"], 36867)
        self.assertNotIn("byte_offset", field.locator)

    def test_rational_gps_and_binary_payload_are_not_normalized(self):
        self.image()
        rows = list(ExifReader().read_source(ReaderSource(self.path), {"tag_ids": [33434, 37510, 2]}))
        fields = {field.locator["tag_id"]: field for row in rows for field in row.fields}
        self.assertEqual(fields[33434].value, {"numerator": 1, "denominator": 125})
        self.assertEqual(fields[33434].data_type, "rational")
        self.assertEqual(fields[37510].value, b"\x00\xffraw")
        self.assertEqual(fields[2].value[2]["value"], {"numerator": 3, "denominator": 2})

    def test_metadata_only_does_not_load_pixels_or_modify_file(self):
        self.image()
        before = hashlib.sha256(self.path.read_bytes()).hexdigest()
        with patch.object(Image.Image, "load", side_effect=AssertionError("Pixel loading is forbidden")):
            rows = list(ExifReader().read_source(ReaderSource(self.path), {}))
        self.assertTrue(rows)
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), before)
        with Image.open(self.path) as image:
            self.assertEqual(image.size, (3, 2))

    def test_no_metadata_or_missing_selection_is_normal_zero(self):
        self.image(metadata=False)
        self.assertEqual(list(ExifReader().read_source(ReaderSource(self.path), {})), [])
        self.image()
        self.assertEqual(list(ExifReader().read_source(ReaderSource(self.path), {"tag_ids": [65535]})), [])

    def test_cancellation_and_early_close_release_resources(self):
        self.image()
        iterator = ExifReader().read_source(ReaderSource(self.path), {})
        next(iterator)
        iterator.close()
        moved = self.path.with_suffix(".moved")
        self.path.rename(moved)
        moved.rename(self.path)
        def cancel():
            raise fail("PARSE_CANCELLED", "Cancelled.")
        with self.assertRaises(ParserError) as caught:
            list(ExifReader().read_source(ReaderSource(self.path, cancel), {}))
        self.assertEqual(caught.exception.diagnostic.code, "PARSE_CANCELLED")

    def test_malformed_and_non_jpeg_inputs_are_explicit_failures(self):
        self.path.write_bytes(b"not an image")
        with self.assertRaises(ParserError) as caught:
            list(ExifReader().read_source(ReaderSource(self.path), {}))
        self.assertEqual(caught.exception.diagnostic.code, "PARSE_INVALID_EXIF")
        image = Image.new("RGB", (1, 1))
        image.save(self.path, format="PNG")
        image.close()
        with self.assertRaises(ParserError) as caught:
            list(ExifReader().read_source(ReaderSource(self.path), {}))
        self.assertEqual(caught.exception.diagnostic.code, "UNSUPPORTED_FORMAT")


if __name__ == "__main__":
    unittest.main()
