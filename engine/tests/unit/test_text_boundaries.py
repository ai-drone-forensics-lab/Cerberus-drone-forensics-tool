"""Text newline policies, document values, and generic balanced spans."""

import codecs
from pathlib import Path
import tempfile
import threading
import unittest

from cerberus_engine.parsing.errors import ParserError, fail
from cerberus_engine.parsing.readers.key_value import KeyValueReader
from cerberus_engine.parsing.readers.source import ReaderSource
from cerberus_engine.parsing.readers.text_boundaries import balanced_span, iter_balanced_spans
from cerberus_engine.parsing.readers.text_reader import TextReader


class TextBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "input.txt"

    def source(self, payload, **kwargs):
        self.path.write_bytes(payload)
        return ReaderSource(self.path, **kwargs)

    def assert_code(self, code, action):
        with self.assertRaises(ParserError) as caught:
            action()
        self.assertEqual(caught.exception.diagnostic.code, code)
        return caught.exception.diagnostic

    def assert_ranges(self, payload, records, encoding="utf-8"):
        for record in records:
            start, length = record.locator["byte_offset"], record.locator["byte_length"]
            for field in record.fields:
                offset, size = field.locator["byte_offset"], field.locator["byte_length"]
                self.assertGreaterEqual(offset, start)
                self.assertLessEqual(offset + size, start + length)
                if field.value_state == "present":
                    self.assertEqual(payload[offset:offset + size].decode(encoding), field.value)

    def test_default_crlf_trims_only_an_actual_crlf_ending(self):
        payload = b"first\r\nsecond\rthird\r"
        records = list(TextReader().read_source(self.source(payload), {}))
        self.assertEqual([row.fields[0].value for row in records], ["first", "second\rthird\r"])
        self.assertEqual([row.locator["line_start"] for row in records], [1, 2])
        self.assert_ranges(payload, records)

    def test_lf_policy_preserves_carriage_returns_as_original_text(self):
        payload = b"first\r\nsecond\r"
        records = list(TextReader().read_source(self.source(payload), {"line_ending": "lf"}))
        self.assertEqual([row.fields[0].value for row in records], ["first\r", "second\r"])
        self.assert_ranges(payload, records)

    def test_utf16_lf_policy_keeps_cr_and_exact_byte_positions(self):
        payload = codecs.BOM_UTF16_LE + "이름:값\r\n다음\r".encode("utf-16-le")
        records = list(TextReader().read_source(self.source(payload), {"encoding": "utf-16", "line_ending": "lf"}))
        self.assertEqual([row.fields[0].value for row in records], ["이름:값\r", "다음\r"])
        self.assertEqual(records[0].fields[0].locator["byte_offset"], 2)
        self.assert_ranges(payload, records, "utf-16-le")

    def test_key_value_is_split_on_lf_never_on_bare_cr(self):
        payload = b"a:one\rb:two\nc:three\r"
        record, = KeyValueReader().read(payload, {}, lambda: None)
        self.assertEqual([field.field_path for field in record.fields], ["a", "c"])
        self.assertEqual([field.value for field in record.fields], ["one\rb:two", "three\r"])
        self.assertEqual([field.locator["line_number"] for field in record.fields], [1, 2])
        self.assert_ranges(payload, [record])

    def test_key_value_newline_policy_and_terminal_cr(self):
        payload = b"a:first\r\nb:last\r"
        default, = KeyValueReader().read(payload, {}, lambda: None)
        literal, = KeyValueReader().read(payload, {"line_ending": "lf"}, lambda: None)
        self.assertEqual([field.value for field in default.fields], ["first", "last\r"])
        self.assertEqual([field.value for field in literal.fields], ["first\r", "last\r"])
        self.assert_ranges(payload, [default])
        self.assert_ranges(payload, [literal])

    def test_invalid_newline_options_are_structured_errors(self):
        source = self.source(b"a:b\n")
        self.assert_code("READER_INVALID_OPTIONS", lambda: list(TextReader().read_source(source, {"line_ending": []})))
        self.assert_code("READER_INVALID_OPTIONS", lambda: KeyValueReader().read(b"a:b", {"line_ending": []}, lambda: None))
        self.assert_code("READER_INVALID_OPTIONS", lambda: KeyValueReader().read(b"a:b", {"delimiter": "한"}, lambda: None))

    def test_document_mode_retains_all_whitespace_and_raw_bytes(self):
        payload = b"  first\r\nsecond\n\n"
        record, = TextReader().read_source(self.source(payload), {"mode": "document"})
        self.assertEqual(record.fields[0].value, payload.decode())
        self.assertEqual(record.fields[0].context["raw_bytes"], payload)
        self.assertEqual(record.locator["line_end"], 3)
        self.assert_ranges(payload, [record])

    def test_document_removes_exactly_one_requested_line_ending(self):
        for payload, policy, expected in ((b"first\r\n", "crlf", "first"),
                                           (b"first\r\n", "lf", "first\r"),
                                           (b"first\r", "crlf", "first\r"),
                                           (b"first\n\n", "crlf", "first\n")):
            with self.subTest(payload=payload, policy=policy):
                record, = TextReader().read_source(self.source(payload), {
                    "mode": "document", "trim_final_newline": True, "line_ending": policy})
                self.assertEqual(record.fields[0].value, expected)
                self.assert_ranges(payload, [record])

    def test_utf16_document_retains_original_bom_and_string_content(self):
        payload = codecs.BOM_UTF16_BE + "첫째\r\n둘째\n".encode("utf-16-be")
        record, = TextReader().read_source(self.source(payload), {"mode": "document", "encoding": "utf-16"})
        self.assertEqual(record.fields[0].value, "첫째\r\n둘째\n")
        self.assertEqual(record.fields[0].context["raw_bytes"], payload)
        self.assertEqual(record.locator["byte_offset"], 0)
        self.assertEqual(record.fields[0].locator["byte_offset"], 2)
        self.assertEqual(record.locator["line_end"], 2)
        self.assert_ranges(payload, [record], "utf-16-be")

    def test_empty_document_is_an_explicit_empty_string(self):
        record, = TextReader().read_source(self.source(b""), {"mode": "document"})
        self.assertEqual(record.fields[0].value, "")
        self.assertEqual(record.fields[0].value_state, "present")

    def test_document_decoding_failure_and_limits_are_preserved(self):
        record, = TextReader().read_source(self.source(b"bad\xff"), {"mode": "document"})
        self.assertEqual(record.fields[0].value_state, "unreadable")
        self.assertEqual(record.fields[0].context["raw_bytes"], b"bad\xff")
        self.assertNotIn("value", record.fields[0].to_dict())
        self.assert_code("INPUT_DOCUMENT_LIMIT", lambda: list(TextReader().read_source(
            self.source(b"abc", max_document_bytes=2), {"mode": "document"})))
        self.assert_code("PARSE_DECODE_FAILED", lambda: list(TextReader().read_source(
            self.source(b'{"value":"\xff"}'), {"mode": "balanced"})))

    def test_balanced_mode_returns_only_spans_with_exact_unicode_byte_locations(self):
        text = '앞 "{ignore}"\n {"values":[1,\n2]} 뒤 {"value":"x}"}'
        payload = text.encode()
        records = list(TextReader().read_source(self.source(payload), {"mode": "balanced"}))
        self.assertEqual([row.fields[0].value for row in records], ['{"values":[1,\n2]}', '{"value":"x}"}'])
        self.assertEqual([row.source_sequence for row in records], [0, 1])
        self.assertEqual((records[0].locator["line_start"], records[0].locator["line_end"]), (2, 3))
        self.assert_ranges(payload, records)

    def test_balanced_mode_uses_explicit_pattern_group_to_choose_opening(self):
        payload = '접두 payload={"nested": [{"v":0}]} suffix'.encode()
        records = list(TextReader().read_source(self.source(payload), {
            "mode": "balanced", "pattern": r"payload=(?P<opening>\{)", "balanced_start_group": "opening"}))
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].fields[0].value, '{"nested": [{"v":0}]}')
        self.assert_ranges(payload, records)

    def test_balanced_utf16_ranges_and_source_are_closed_before_yield(self):
        payload = codecs.BOM_UTF16_LE + '앞 {"a": [1]} 뒤'.encode("utf-16-le")
        stream = TextReader().read_source(self.source(payload), {"mode": "balanced", "encoding": "utf-16"})
        record = next(stream)
        self.assert_ranges(payload, [record], "utf-16-le")
        self.path.rename(self.path.with_suffix(".closed"))
        stream.close()

    def test_balanced_reader_cancel_between_records(self):
        cancel = threading.Event()
        def check():
            if cancel.is_set():
                raise fail("PARSE_CANCELLED", "Cancelled.")
        stream = TextReader().read_source(self.source(b"{first}{second}", check_cancel=check), {"mode": "balanced"})
        next(stream)
        cancel.set()
        self.assert_code("PARSE_CANCELLED", lambda: next(stream))


class BalancedSpanTests(unittest.TestCase):
    def assert_code(self, code, action):
        with self.assertRaises(ParserError) as caught:
            action()
        self.assertEqual(caught.exception.diagnostic.code, code)
        return caught.exception.diagnostic

    def test_nested_mixed_brackets_ignore_quoted_delimiters(self):
        text = 'prefix {"a": [1, {"x": "} ] )"}], "b": "(text)"} suffix'
        start = text.index("{")
        left, right = balanced_span(text, start)
        self.assertEqual(text[left:right], '{"a": [1, {"x": "} ] )"}], "b": "(text)"}')
        self.assertEqual(left, start)

    def test_single_quote_escape_does_not_close_early(self):
        text = "{'x': 'it\\'s }', 'a': [(1)]}"
        self.assertEqual(balanced_span(text, 0), (0, len(text)))

    def test_iterator_ignores_quoted_prefix_and_does_not_repeat_nested_spans(self):
        text = '"{ignore}" prefix {outer:[{inner:1}]} {second:2}'
        spans = list(iter_balanced_spans(text))
        self.assertEqual([text[left:right] for left, right in spans], ["{outer:[{inner:1}]}", "{second:2}"])
        self.assertEqual(list(iter_balanced_spans("")), [])

    def test_mismatched_unclosed_and_depth_have_character_locations(self):
        diagnostic = self.assert_code("PARSE_MISMATCHED_BRACKET", lambda: balanced_span("{[)]}", 0))
        self.assertEqual(diagnostic.locator["char_offset"], 2)
        self.assertNotIn("byte_offset", diagnostic.locator)
        self.assert_code("PARSE_UNCLOSED_STRUCTURE", lambda: balanced_span("{[1]", 0))
        self.assert_code("PARSE_UNCLOSED_QUOTE", lambda: balanced_span("{'open}", 0))
        self.assert_code("PARSE_DEPTH_LIMIT", lambda: balanced_span("{[]}", 0, max_depth=1))

    def test_helper_checks_cancellation_and_options(self):
        def cancel():
            raise fail("PARSE_CANCELLED", "Cancelled.")
        self.assert_code("PARSE_CANCELLED", lambda: balanced_span("{}", 0, check_cancel=cancel))
        self.assert_code("READER_INVALID_OPTIONS", lambda: list(iter_balanced_spans("{}", opener=[])))
        self.assert_code("PARSE_BALANCED_START", lambda: balanced_span("abc", 0))


if __name__ == "__main__":
    unittest.main()
