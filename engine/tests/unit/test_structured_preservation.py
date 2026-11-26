"""Preserve selected containers and explicit XML attribute ancestry."""

from contextlib import closing
from datetime import date, datetime
import json
from pathlib import Path
import plistlib
import sqlite3
import tempfile
import unittest

from cerberus_engine.parsing.errors import ParserError, fail
from cerberus_engine.parsing.readers.embedded import expand_record
from cerberus_engine.parsing.readers.json_reader import JsonReader, iter_value_records
from cerberus_engine.parsing.readers.plist_reader import PlistReader
from cerberus_engine.parsing.readers.source import ReaderSource
from cerberus_engine.parsing.readers.sqlite_reader import SqliteReader
from cerberus_engine.parsing.readers.xml_reader import XmlReader


class WholeValueTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "input.data"

    def source(self, data):
        self.path.write_bytes(data)
        return ReaderSource(self.path)

    def test_selected_objects_and_arrays_remain_native_containers(self):
        source = self.source(b'{"payload":{"values":[0,false,"",null]},"list":[{"x":1},{"x":2}]}')
        record, = JsonReader().read_source(source, {"flatten": False, "fields": ["/payload", "/list"]})
        payload, array = record.fields
        self.assertEqual((payload.data_type, payload.value_encoding), ("object", "json"))
        self.assertEqual(payload.value["values"], (0, False, "", None))
        self.assertEqual(array.data_type, "array")
        self.assertEqual([item["x"] for item in array.value], [1, 2])
        self.assertEqual(payload.locator["path"], "/payload")
        with self.assertRaises(TypeError):
            payload.value["values"] = ()

    def test_whole_values_distinguish_empty_null_and_absent(self):
        source = self.source(b'{"object":{},"array":[],"flag":false,"nil":null}')
        record, = JsonReader().read_source(source, {"flatten": False,
            "fields": ["/object", "/array", "/flag", "/nil", "/missing"]})
        fields = {item.field_path: item for item in record.fields}
        self.assertEqual(fields["/object"].value, {})
        self.assertEqual(fields["/array"].value, ())
        self.assertIs(fields["/flag"].value, False)
        self.assertEqual(fields["/nil"].value_state, "null")
        self.assertEqual(fields["/missing"].value_state, "absent")
        self.assertNotIn("value", fields["/missing"].to_dict())

    def test_nested_duplicate_members_use_a_collision_free_typed_tree(self):
        data = b'{"payload":{"type":"object","items":[{"n":1,"n":2}],"n":3,"n":4}}'
        record, = JsonReader().read_source(self.source(data), {"flatten": False, "fields": ["/payload"]})
        field, = record.fields
        self.assertEqual(field.data_type, "object")
        self.assertEqual(field.value_encoding, "structured-components-v1")
        members = field.value["members"]
        self.assertEqual([item["key"] for item in members], ["type", "items", "n", "n"])
        self.assertEqual([item["occurrence"] for item in members[-2:]], [0, 1])
        nested = members[1]["value"]["items"][0]["members"]
        self.assertEqual([item["value"]["value"] for item in nested], [1, 2])
        self.assertEqual(members[0]["value"], {"type": "string", "value": "object"})

    def test_whole_numbers_keep_large_integer_and_number_lexemes(self):
        data = b'{"payload":{"integer":9223372036854775808,"minus":-0,"float":1.2300}}'
        record, = JsonReader().read_source(self.source(data), {"flatten": False, "fields": ["/payload"]})
        field, = record.fields
        self.assertEqual(field.value["integer"], 9223372036854775808)
        self.assertEqual(field.value["float"], 1.23)
        metadata = {item["path"]: item for item in field.context["component_metadata"]}
        self.assertEqual(metadata["/payload/minus"]["raw_number_lexeme"], "-0")
        self.assertEqual(metadata["/payload/float"]["raw_number_lexeme"], "1.2300")
        self.assertEqual(field.to_dict()["value"]["integer"]["data"], "9223372036854775808")

    def test_overflow_number_inside_container_does_not_become_infinity(self):
        record, = JsonReader().read_source(self.source(b'{"payload":[1e400]}'),
                                           {"flatten": False, "fields": ["/payload"]})
        field, = record.fields
        self.assertEqual(field.value_encoding, "structured-components-v1")
        number = field.value["items"][0]
        self.assertEqual(number, {"type": "number", "raw_number_lexeme": "1e400"})
        json.dumps(field.to_dict(), allow_nan=False)

    def test_plist_containers_keep_data_date_uid_and_component_types(self):
        value = {"payload": {"data": b"\x00\xff", "date": datetime(2026, 1, 2), "uid": plistlib.UID(7)}}
        record, = PlistReader().read_source(self.source(plistlib.dumps(value, fmt=plistlib.FMT_BINARY)),
                                            {"flatten": False, "fields": ["/payload"]})
        field, = record.fields
        self.assertEqual(field.value["data"], b"\x00\xff")
        self.assertEqual(field.value["date"], value["payload"]["date"])
        self.assertEqual(field.value["uid"], 7)
        self.assertEqual(field.context["component_metadata"][0]["data_type"], "plist_uid")

    def test_array_iteration_still_identifies_parent_and_element_index(self):
        records = list(JsonReader().read_source(self.source(b'{"rows":[{"x":1},{"x":2}]}'),
                                                {"path": "/rows", "iterate": True, "flatten": False}))
        self.assertEqual([record.fields[0].value["x"] for record in records], [1, 2])
        self.assertEqual(records[1].parent_locator["path"], "/rows")
        self.assertEqual(records[1].element_index, 1)

    def test_structure_limits_options_and_cancellation_are_enforced(self):
        source = self.source(b'{"payload":{"a":{"b":1}}}')
        for options, code in (({"flatten": "false"}, "READER_INVALID_OPTIONS"),
                              ({"flatten": False, "max_depth": 1}, "PARSE_DEPTH_LIMIT"),
                              ({"flatten": False, "max_component_nodes": 1}, "PARSE_COMPONENT_LIMIT")):
            with self.subTest(options=options), self.assertRaises(ParserError) as caught:
                list(JsonReader().read_source(source, options))
            self.assertEqual(caught.exception.diagnostic.code, code)
        def cancelled():
            raise fail("PARSE_CANCELLED", "Cancelled.")
        with self.assertRaises(ParserError):
            list(iter_value_records({"a": [1]}, {"flatten": False}, kind="yaml", check_cancel=cancelled))

    def test_shared_selector_keeps_generic_yaml_and_msgpack_values(self):
        value = {"payload": [True, {"bytes": b"\x00", "n": 2}]}
        for kind in ("yaml", "msgpack"):
            record, = iter_value_records(value, {"flatten": False, "fields": ["/payload"]},
                                         kind=kind, check_cancel=lambda: None)
            self.assertEqual(record.locator["kind"], kind)
            self.assertEqual(record.fields[0].value[1]["bytes"], b"\x00")

    def test_generic_yaml_dates_keep_their_native_type(self):
        value = {"date": date(2026, 1, 2), "timestamp": datetime(2026, 1, 2, 3, 4, 5)}
        record, = iter_value_records(value, {}, kind="yaml", check_cancel=lambda: None)
        self.assertEqual([field.data_type for field in record.fields], ["date", "datetime"])
        record, = iter_value_records(value, {"flatten": False}, kind="yaml", check_cancel=lambda: None)
        self.assertEqual(record.fields[0].value["date"], value["date"])
        self.assertEqual(record.fields[0].to_dict()["value"]["date"]["encoding"], "date-iso8601")

    def test_sqlite_embedded_json_preserves_selected_object_and_original_text(self):
        source_db = Path(self.temp.name) / "analytics.sqlite"
        raw = '{"payload":{"numbers":[1,2]}}'
        with closing(sqlite3.connect(source_db)) as db, db:
            db.execute("CREATE TABLE sample(id INTEGER PRIMARY KEY, content TEXT)")
            db.execute("INSERT INTO sample VALUES(1, ?)", (raw,))
        row, = SqliteReader().read_source(ReaderSource(source_db), {"table": "sample"})
        records = list(expand_record(row, {"embedded_json_fields": {
            "content": {"flatten": False, "fields": ["/payload"]}}}, lambda: None))
        self.assertEqual(len(records), 2)
        self.assertEqual(next(field.value for field in records[0].fields if field.field_path == "content"), raw)
        self.assertEqual(records[1].fields[0].value["numbers"], (1, 2))
        self.assertEqual(records[1].parent_locator["field_path"], "content")


class XmlAncestryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "input.xml"
        self.path.write_bytes(b'<root type="frame"><item id="a" type="group"><leaf type="uint32">0</leaf></item></root>')

    def test_attributes_are_explicit_context_with_paths_not_guessed_values(self):
        record, = XmlReader().read_source(ReaderSource(self.path),
                                          {"path": "./item/leaf", "ancestor_attributes": True})
        chain = record.context["xml_attribute_chain"]
        self.assertEqual([item["path"] for item in chain],
                         ["/root[1]", "/root[1]/item[1]", "/root[1]/item[1]/leaf[1]"])
        self.assertEqual([item["scope"] for item in chain], ["ancestor", "ancestor", "self"])
        self.assertEqual([item["attributes"]["type"] for item in chain], ["frame", "group", "uint32"])
        self.assertEqual(record.context["xml_element_type"], "leaf")
        self.assertEqual(record.fields[-1].value, "0")
        self.assertEqual(record.fields[-1].data_type, "string")
        with self.assertRaises(TypeError):
            chain[0]["attributes"]["type"] = "changed"

    def test_ancestor_context_is_opt_in(self):
        record, = XmlReader().read_source(ReaderSource(self.path), {"path": "./item/leaf"})
        self.assertEqual(record.context, {})
        with self.assertRaises(ParserError) as caught:
            list(XmlReader().read_source(ReaderSource(self.path), {"ancestor_attributes": "yes"}))
        self.assertEqual(caught.exception.diagnostic.code, "READER_INVALID_OPTIONS")


if __name__ == "__main__":
    unittest.main()
