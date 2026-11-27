"""Check HOVER text syntax against source spans and repeated structures."""

import unittest

from cerberus_engine.parsing.errors import ParserError
from plugins.hover_x1_pro.parsing.common import parse_message, parse_proto, walk_nodes


class HoverSyntaxTests(unittest.TestCase):
    def test_ios_schema_adjacency_and_number_tokens_keep_original_values(self):
        text = "{gps_status:FC_GPS_GOODposition_e { x:0y:-0z:2.48944e-05 } enabled:falsemotors_rpm:[0,1]}"
        parsed = parse_proto(text)
        self.assertEqual(parsed.get("gps_status").value, "FC_GPS_GOOD")
        self.assertEqual(parsed.get("position_e").get("y").value, 0)
        self.assertEqual(parsed.get("position_e").get("z").value, 2.48944e-05)
        self.assertIs(parsed.get("enabled").value, False)
        self.assertEqual(parsed.get("motors_rpm").to_value(), [0, 1])
        fields = parse_message(text, {"kind": "text", "byte_offset": 0, "byte_length": len(text)}, "wrapper")
        selected = next(item for item in fields if item.field_path == "wrapper.position_e.y")
        self.assertEqual(text[selected.locator["byte_offset"]:selected.locator["byte_offset"] + selected.locator["byte_length"]], "-0")
        self.assertNotIn("raw_text", selected.context)

    def test_implicit_root_and_duplicate_members_are_not_overwritten(self):
        parsed = parse_proto('a:1 a:2 empty:{} list:[] text:"" nullable:null')
        self.assertEqual([item.value for item in parsed.get_all("a")], [1, 2])
        self.assertIsInstance(parsed.to_value(), tuple)
        fields = parse_message('a:1 a:2 empty:{} list:[] text:"" nullable:null', {"kind": "text"}, "root")
        values = {item.field_path: item for item in fields}
        self.assertEqual(values["root.a[0]"].value, 1)
        self.assertEqual(values["root.a[1]"].value, 2)
        self.assertEqual(dict(values["root.empty"].value), {})
        self.assertEqual(values["root.list"].value, ())
        self.assertEqual(values["root.text"].value, "")
        self.assertEqual(values["root.nullable"].value_state, "null")
        self.assertIsNone(parsed.get("missing"))

    def test_explicit_arrays_and_repeated_members_have_single_indices(self):
        for text in ('realtime_info:[{x:1},{x:2}]', 'realtime_info{x:1} realtime_info{x:2}'):
            with self.subTest(text=text):
                paths = [path for path, _ in walk_nodes(parse_proto(text), repeated=("realtime_info",))]
                self.assertIn("realtime_info[0].x", paths)
                self.assertIn("realtime_info[1].x", paths)
                self.assertFalse(any("[0][0]" in path for path in paths))
        paths = [path for path, _ in walk_nodes(parse_proto("realtime_info:[]"), repeated=("realtime_info",))]
        self.assertEqual(paths, ["realtime_info"])

    def test_utf8_spans_reference_actual_tokens(self):
        text = '{name:"호버"\n nested { count:12 }}'
        source = b"prefix " + text.encode("utf-8")
        fields = parse_message(text, {"kind": "text", "byte_offset": 7,
                                      "byte_length": len(source) - 7, "line_start": 5}, "message")
        for item, token in zip(fields, ('"호버"', '12'), strict=True):
            start, length = item.locator["byte_offset"], item.locator["byte_length"]
            self.assertEqual(source[start:start + length].decode("utf-8"), token)
            self.assertNotIn("raw_text", item.context)
        self.assertEqual(fields[-1].locator["line_start"], 6)

    def test_quoted_strings_are_data_and_invalid_boundaries_fail(self):
        parsed = parse_proto('payload:"{not a message}" name:"a\\\"b"')
        self.assertEqual(parsed.get("payload").value, "{not a message}")
        self.assertEqual(parsed.get("name").value, 'a"b')
        for text in ('x:{y:1', 'x:[1,2', 'x:"broken', 'x:1.2.3', 'x:', '{x:1} trailing',
                     'motors_rpm:[1.2.3]', 'x:[1,,2]', 'x:[,1]'):
            with self.subTest(text=text), self.assertRaises(ParserError):
                parse_proto(text)

    def test_depth_limit_is_not_a_successful_empty_record(self):
        with self.assertRaises(ParserError):
            parse_proto("x{" * 80 + "v:1" + "}" * 80)

    def test_protobuf_c_escapes_do_not_require_json_string_grammar(self):
        text = r'''message:"don\'t \/ normalize" utf8:"\344\275\240" emoji:"\uD83D\uDE00" hex:"\x41"'''
        parsed = parse_proto(text)
        self.assertEqual(parsed.get("message").value, "don't / normalize")
        self.assertEqual(parsed.get("utf8").value, "你")
        self.assertEqual(parsed.get("emoji").value, "😀")
        self.assertEqual(parsed.get("hex").value, "A")
        binary = parse_proto(r'''payload:"\377\000"''').get("payload")
        self.assertEqual((binary.kind, binary.value), ("bytes", b"\xff\x00"))
        for invalid in (r'''s:"\x"''', r'''s:"\777"''', r'''s:"\uD800"''', r'''s:"\q"'''):
            with self.subTest(invalid=invalid), self.assertRaises(ParserError):
                parse_proto(invalid)

    def test_numeric_annotations_keep_code_and_original_annotation_separate(self):
        text = "error_code:131521(0x201c1 MODULE_ID_FC VNS_DATA_NOT_UPDATE) domains:DOMAIN_TAKEOFF"
        fields = parse_message(text, {"kind": "text", "byte_offset": 0, "byte_length": len(text)})
        code, domain = fields
        self.assertEqual(code.value, 131521)
        self.assertEqual(code.data_type, "int")
        self.assertEqual(code.context["numeric_annotation"], "(0x201c1 MODULE_ID_FC VNS_DATA_NOT_UPDATE)")
        self.assertEqual(text[code.locator["byte_offset"]:code.locator["byte_offset"] + code.locator["byte_length"]],
                         "131521(0x201c1 MODULE_ID_FC VNS_DATA_NOT_UPDATE)")
        self.assertEqual(domain.value, "DOMAIN_TAKEOFF")
        with self.assertRaises(ParserError):
            parse_proto("error_code:131521(unclosed")


if __name__ == "__main__":
    unittest.main()
