"""Structured reader checks for values, locations, safety, and stream lifetime."""

from datetime import datetime
from pathlib import Path
import plistlib
import tempfile
import threading
import unittest

from cerberus_engine.parsing.errors import ParserError, fail
from cerberus_engine.parsing.readers.json_reader import JsonReader
from cerberus_engine.parsing.readers.plist_reader import PlistReader
from cerberus_engine.parsing.readers.source import ReaderSource
from cerberus_engine.parsing.readers.xml_reader import XmlReader


class StructuredReaderTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "input.data"

    def source(self, data, **kwargs):
        self.path.write_bytes(data)
        return ReaderSource(self.path, **kwargs)

    def assert_code(self, code, operation):
        with self.assertRaises(ParserError) as caught:
            operation()
        self.assertEqual(caught.exception.diagnostic.code, code)
        return caught.exception.diagnostic

    def test_json_distinguishes_null_false_zero_and_empty_values(self):
        data = b'{"null":null,"text":"null","zero":0,"false":false,"empty":"","array":[],"object":{}}'
        record, = JsonReader().read_source(self.source(data), {})
        fields = {item.field_path: item for item in record.fields}
        self.assertEqual(fields["/null"].value_state, "null")
        self.assertIsNone(fields["/null"].value)
        self.assertEqual(fields["/text"].value, "null")
        self.assertEqual(fields["/zero"].value, 0)
        self.assertIs(fields["/false"].value, False)
        self.assertEqual(fields["/empty"].value, "")
        self.assertEqual(fields["/array"].value, ())
        self.assertEqual(fields["/object"].value, {})
        self.assertEqual(record.locator["kind"], "json")
        self.assertEqual(record.locator_schema_version, "json-path-v1")

    def test_json_duplicate_members_survive_at_every_depth(self):
        data = b'{"part":{"x":1,"x":2},"part":{"x":3},"arr":[{"x":4,"x":5}]}'
        record, = JsonReader().read_source(self.source(data), {})
        parts = [item for item in record.fields if item.field_path == "/part/x"]
        self.assertEqual([item.value for item in parts], [1, 2, 3])
        self.assertEqual([item.occurrence for item in parts], [0, 1, 2])
        self.assertEqual(parts[2].locator["member_occurrences"][0]["occurrence"], 1)
        array = [item for item in record.fields if item.field_path == "/arr/0/x"]
        self.assertEqual([item.value for item in array], [4, 5])
        self.assertEqual([item.occurrence for item in array], [0, 1])

    def test_json_preserves_number_lexemes_and_large_integers(self):
        data = b'{"int":9223372036854775808,"negative_zero":-0,"decimal":1.2300,"huge":1e400}'
        record, = JsonReader().read_source(self.source(data), {})
        fields = {item.field_path: item for item in record.fields}
        self.assertEqual(fields["/int"].value, 9223372036854775808)
        self.assertEqual(fields["/negative_zero"].context["raw_number_lexeme"], "-0")
        self.assertEqual(fields["/decimal"].context["raw_number_lexeme"], "1.2300")
        self.assertEqual(fields["/huge"].value, "1e400")
        self.assertEqual(fields["/huge"].value_encoding, "json-number-lexeme")

    def test_json_path_array_parent_and_requested_absent_fields(self):
        data = b'{"records":[{"value":1},{"value":2,"empty":[]}],"ignored":9}'
        records = list(JsonReader().read_source(self.source(data), {
            "path": "/records", "iterate": True, "fields": ("/value", "/missing"),
        }))
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0].locator["path"], "/records/0")
        self.assertEqual(records[1].element_index, 1)
        self.assertEqual(records[1].parent_locator["path"], "/records")
        self.assertEqual(records[1].fields[0].value, 2)
        self.assertEqual(records[1].fields[1].value_state, "absent")
        self.assertNotIn("value", records[1].fields[1].to_dict())

    def test_json_pointer_escapes_and_token_paths(self):
        data = b'{"a/b":{"~key":["first","second"]}}'
        record, = JsonReader().read_source(self.source(data), {"path": "/a~1b/~0key/1"})
        self.assertEqual(record.fields[0].value, "second")
        self.assertEqual(record.locator["path"], "/a~1b/~0key/1")
        record, = JsonReader().read_source(self.source(data), {"path": ("a/b", "~key", 0)})
        self.assertEqual(record.fields[0].value, "first")

    def test_duplicate_selected_objects_do_not_collapse(self):
        records = list(JsonReader().read_source(self.source(b'{"a":{"x":1},"a":{"x":2}}'), {"path": "/a"}))
        self.assertEqual([record.fields[0].value for record in records], [1, 2])
        self.assertEqual(records[1].locator["member_occurrences"][0]["occurrence"], 1)

    def test_empty_array_selection_retains_the_container_without_fake_elements(self):
        record, = JsonReader().read_source(self.source(b'{"a":[]}'), {"path": "/a", "iterate": True})
        self.assertEqual(record.locator["path"], "/a")
        self.assertIsNone(record.element_index)
        self.assertEqual(record.fields[0].value, ())

    def test_embedded_json_requires_explicit_helper_and_retains_raw_source(self):
        raw = '{"email":"synthetic@example.invalid","n":1.00}'
        record, = JsonReader().parse_value(raw, parent_locator={"kind": "sqlite", "table": "events", "column": "content"})
        self.assertEqual(record.fields[0].context["embedded_source_value"], raw)
        self.assertTrue(record.locator["embedded"])
        self.assertEqual(record.locator["container_locator"]["column"], "content")
        record, = JsonReader().read_source(self.source(b'{"json":"{\\"x\\":1}"}'), {})
        self.assertEqual(record.fields[0].value, '{"x":1}')

    def test_jsonl_yields_lines_with_original_locations_and_closes_early(self):
        source = self.source(b'{"a":1}\r\n{"a":2}\n')
        stream = JsonReader("jsonl").read_source(source, {})
        first = next(stream)
        self.assertEqual(first.locator["line_number"], 1)
        second = next(stream)
        self.assertEqual(second.locator["line_number"], 2)
        self.assertEqual(second.locator["line_byte_offset"], 9)
        self.assertEqual(second.source_sequence, 1)
        self.assertEqual(second.locator_schema_version, "jsonl-path-v1")
        stream.close()
        moved = self.path.with_suffix(".closed")
        self.path.rename(moved)
        self.assertTrue(moved.is_file())

    def test_jsonl_blank_and_malformed_lines_have_explicit_failures(self):
        self.assert_code("PARSE_JSONL_EMPTY_LINE", lambda: list(JsonReader("jsonl").read_source(self.source(b'{"x":1}\n\n'), {})))
        diagnostic = self.assert_code("PARSE_INVALID_JSON", lambda: list(JsonReader("jsonl").read_source(self.source(b'{"x":1}\n{'), {})))
        self.assertEqual(diagnostic.locator["line_number"], 2)
        records = list(JsonReader("jsonl").read_source(self.source(b'\n{"x":1}\n'), {"skip_blank_lines": True}))
        self.assertEqual(records[0].locator["line_number"], 2)

    def test_json_refuses_nonstandard_numbers_bad_encoding_and_oversized_documents(self):
        self.assert_code("PARSE_INVALID_JSON", lambda: list(JsonReader().read_source(self.source(b'{"x":NaN}'), {})))
        self.assert_code("PARSE_DECODE_FAILED", lambda: list(JsonReader().read_source(self.source(b'"\xff"'), {})))
        self.assert_code("INPUT_DOCUMENT_LIMIT", lambda: list(JsonReader().read_source(self.source(b'{"x":1234}', max_document_bytes=4), {})))
        self.assert_code("INPUT_SIZE_LIMIT", lambda: list(JsonReader("jsonl").read_source(self.source(b'{"x":1234}\n', max_document_bytes=4), {})))

    def test_json_structural_limits_are_explicit(self):
        self.assert_code("PARSE_DEPTH_LIMIT", lambda: list(JsonReader().read_source(self.source(b'{"a":{"b":{"c":1}}}'), {"max_depth": 1})))
        self.assert_code("PARSE_FIELD_LIMIT", lambda: list(JsonReader().read_source(self.source(b'{"a":1,"b":2}'), {"max_fields": 1})))
        self.assert_code("PARSE_PATH_NOT_FOUND", lambda: list(JsonReader().read_source(self.source(b'{"x":1}'), {"path": "/absent"})))

    def test_jsonl_cancellation_stops_iteration_and_closes_the_file(self):
        cancel = threading.Event()
        def check_cancel():
            if cancel.is_set():
                raise fail("PARSE_CANCELLED", "Cancelled.")
        source = self.source(b'{"x":1}\n{"x":2}\n', check_cancel=check_cancel)
        stream = JsonReader("jsonl").read_source(source, {})
        next(stream)
        cancel.set()
        self.assert_code("PARSE_CANCELLED", lambda: next(stream))
        self.path.rename(self.path.with_suffix(".cancelled"))

    def test_plist_xml_and_binary_keep_bytes_date_and_false_values(self):
        value = {"date": datetime(2026, 1, 2, 3, 4, 5), "data": b'\x00\xff', "false": False, "zero": 0}
        for fmt in (plistlib.FMT_XML, plistlib.FMT_BINARY):
            with self.subTest(format=fmt):
                record, = PlistReader().read_source(self.source(plistlib.dumps(value, fmt=fmt)), {})
                fields = {item.field_path: item for item in record.fields}
                self.assertEqual(fields["/date"].value, value["date"])
                self.assertEqual(fields["/date"].data_type, "datetime")
                self.assertEqual(fields["/data"].value, value["data"])
                self.assertEqual(fields["/data"].data_type, "bytes")
                self.assertIs(fields["/false"].value, False)
                self.assertEqual(fields["/zero"].value, 0)
                self.assertEqual(record.locator["kind"], "plist")

    def test_binary_plist_uid_and_array_locations_are_retained(self):
        value = {"records": [{"uid": plistlib.UID(42)}, {"empty": []}]}
        records = list(PlistReader().read_source(self.source(plistlib.dumps(value, fmt=plistlib.FMT_BINARY)), {"path": "/records", "iterate": True}))
        self.assertEqual(records[0].fields[0].value, 42)
        self.assertEqual(records[0].fields[0].data_type, "plist_uid")
        self.assertEqual(records[1].element_index, 1)
        self.assertEqual(records[1].parent_locator["path"], "/records")
        self.assertEqual(records[1].fields[0].value, ())

    def test_plist_data_json_stays_raw_until_explicitly_decoded(self):
        raw = b'{"email":"synthetic@example.invalid"}'
        record, = PlistReader().read_source(self.source(plistlib.dumps({"UserInfoModel": raw})), {})
        self.assertEqual(record.fields[0].value, raw)
        embedded, = JsonReader().parse_value(record.fields[0].value, parent_locator=record.fields[0].locator)
        self.assertEqual(embedded.fields[0].value, "synthetic@example.invalid")
        self.assertEqual(embedded.locator["container_locator"]["path"], "/UserInfoModel")

    def test_malformed_or_duplicate_plist_keys_fail(self):
        self.assert_code("PARSE_INVALID_PLIST", lambda: list(PlistReader().read_source(self.source(b'<?xml version="1.0"?><plist><dict>'), {})))
        duplicate = b'<plist><dict><key>x</key><integer>1</integer><key>x</key><integer>2</integer></dict></plist>'
        self.assert_code("PARSE_INVALID_PLIST", lambda: list(PlistReader().read_source(self.source(duplicate), {})))

    def test_plist_entities_are_not_expanded(self):
        unsafe = b'<!DOCTYPE plist [<!ENTITY x "secret">]><plist><string>&x;</string></plist>'
        self.assert_code("PARSE_INVALID_PLIST", lambda: list(PlistReader().read_source(self.source(unsafe), {})))

    def test_xml_attributes_text_empty_nodes_and_sibling_indexes(self):
        data = b'<root><item id="a">first</item><item id="b"><empty/></item></root>'
        records = list(XmlReader().read_source(self.source(data), {"path": "./item"}))
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0].locator["path"], "/root[1]/item[1]")
        self.assertEqual(records[1].locator["path"], "/root[1]/item[2]")
        self.assertEqual(records[1].element_index, 1)
        self.assertEqual(records[0].fields[0].value, "a")
        self.assertTrue(records[0].fields[0].field_path.endswith("/@id"))
        self.assertEqual(records[0].fields[1].value, "first")
        self.assertEqual(records[1].fields[1].value, "")
        self.assertTrue(records[1].fields[1].context["xml_empty_element"])

    def test_xml_namespace_selection_and_mixed_text_are_preserved(self):
        data = b'<root xmlns="urn:test"><item a="0">before<b>inside</b>after</item></root>'
        record, = XmlReader().read_source(self.source(data), {"path": "./n:item", "namespaces": {"n": "urn:test"}})
        self.assertEqual([item.value for item in record.fields], ["0", "before", "inside", "after"])
        self.assertEqual(record.locator_schema_version, "xml-path-v1")

    def test_xml_dtd_external_entities_and_malformed_documents_fail(self):
        for data in (b'<!DOCTYPE root [<!ENTITY x "secret">]><root>&x;</root>',
                     b'<!DOCTYPE root SYSTEM "file:///not-read"><root/>'):
            self.assert_code("PARSE_UNSAFE_XML", lambda data=data: list(XmlReader().read_source(self.source(data), {})))
        self.assert_code("PARSE_INVALID_XML", lambda: list(XmlReader().read_source(self.source(b'<root>'), {})))

    def test_xml_limits_and_missing_selection_have_explicit_failures(self):
        self.assert_code("PARSE_DEPTH_LIMIT", lambda: list(XmlReader().read_source(self.source(b'<a><b><c/></b></a>'), {"max_depth": 1})))
        self.assert_code("PARSE_FIELD_LIMIT", lambda: list(XmlReader().read_source(self.source(b'<a><b>x</b><c>y</c></a>'), {"max_fields": 1})))
        self.assert_code("PARSE_PATH_NOT_FOUND", lambda: list(XmlReader().read_source(self.source(b'<a/>'), {"path": "./missing"})))

    def test_all_structured_readers_check_cancellation(self):
        def check_cancel():
            raise fail("PARSE_CANCELLED", "Cancelled.")
        for reader, data in ((JsonReader(), b'{}'), (PlistReader(), plistlib.dumps({})), (XmlReader(), b'<root/>')):
            with self.subTest(reader=reader.reader_version):
                self.assert_code("PARSE_CANCELLED", lambda: list(reader.read_source(self.source(data, check_cancel=check_cancel), {})))


if __name__ == "__main__":
    unittest.main()
