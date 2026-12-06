"""Fresh strict JSON can avoid a second representation-only serialization."""

from copy import deepcopy
from datetime import date
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import test_mapped_bundle as fixtures
from cerberus_engine.mapping import validation


class MappedJsonDecodeTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.MappedBundleTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.row = self.fixture.mapper.map(self.fixture.record(), self.fixture.source)
        self.path = self.fixture.directory / "input.jsonl"

    def data(self, row=None):
        return (json.dumps(self.row if row is None else row, ensure_ascii=False,
                           separators=(",", ":")) + "\n").encode("utf8")

    def outcome(self, data, *, original):
        self.path.write_bytes(data)
        try:
            if original:
                with patch.object(validation, "validate_record", wraps=validation.validate_record):
                    result = validation.validate_jsonl(self.path)
            else:
                result = validation.validate_jsonl(self.path)
            return ("ok", result)
        except Exception as error:
            return (type(error).__name__, str(error))

    def test_same_summary_without_reencoding_whole_native_row(self):
        raw = self.data()
        self.assertEqual(self.outcome(raw, original=True), self.outcome(raw, original=False))
        canonical = validation.canonical
        complete_rows = []
        def check(value):
            if isinstance(value, dict) and set(value) == validation.TOP_KEYS:
                complete_rows.append(value)
            return canonical(value)
        self.path.write_bytes(raw)
        with patch.object(validation, "canonical", check):
            validation.validate_jsonl(self.path)
        self.assertEqual(complete_rows, [])

    def test_mutations_preserve_acceptance_and_exact_errors(self):
        leaves = []
        def visit(value, path=()):
            if isinstance(value, dict):
                for key, child in value.items():
                    visit(child, (*path, key))
            elif isinstance(value, list):
                for key, child in enumerate(value):
                    visit(child, (*path, key))
            else:
                leaves.append(path)
        visit(self.row)
        cases = [self.data()]
        for path in leaves:
            for replacement in (None, "INVALID", True):
                row = deepcopy(self.row)
                parent = row
                for key in path[:-1]:
                    parent = parent[key]
                parent[path[-1]] = replacement
                cases.append(self.data(row))
        for index, raw in enumerate(cases):
            with self.subTest(index=index):
                self.assertEqual(self.outcome(raw, original=True), self.outcome(raw, original=False))

    def test_overflow_float_and_error_priority_match_full_check(self):
        for valid_schema in (True, False):
            row = deepcopy(self.row)
            row["record_ref"]["structure"] = {"overflow": float("inf")}
            if not valid_schema:
                row["schema_version"] = "invalid"
            raw = self.data(row).replace(b'"overflow":Infinity', b'"overflow":1e99999')
            self.assertEqual(self.outcome(raw, original=True), self.outcome(raw, original=False))
        for token in (b"NaN", b"Infinity", b"-Infinity", b"1e99999", b"-1e99999"):
            row = deepcopy(self.row)
            row["record_ref"]["structure"] = {"overflow": 17}
            raw = self.data(row).replace(b'"overflow":17', b'"overflow":'+token)
            self.assertEqual(self.outcome(raw, original=True), self.outcome(raw, original=False))

    def test_deep_or_punctuation_heavy_rows_keep_full_representation_check(self):
        nested = 1
        for _ in range(250):
            nested = [nested]
        variants = [nested, "[" * 1500]
        canonical = validation.canonical
        for value in variants:
            row = deepcopy(self.row)
            row["record_ref"]["structure"] = {"data": value}
            raw = self.data(row)
            self.assertEqual(self.outcome(raw, original=True), self.outcome(raw, original=False))
            complete = []
            def check(item):
                if isinstance(item, dict) and set(item) == validation.TOP_KEYS:
                    complete.append(item)
                return canonical(item)
            self.path.write_bytes(raw)
            with patch.object(validation, "canonical", check):
                validation.validate_jsonl(self.path)
            self.assertEqual(len(complete), 1)

    def test_public_mutable_row_never_inherits_json_proof(self):
        row = json.loads(self.data())
        row["record_ref"]["structure"] = {"invented": date(2026, 10, 19)}
        with self.assertRaises(TypeError):
            validation.validate_record(row)
        row["record_ref"]["structure"] = {"self": row}
        with self.assertRaises(ValueError):
            validation.validate_record(row)

    def test_overridden_decoder_is_fully_checked(self):
        self.path.write_bytes(self.data())
        loads = json.loads
        def injected(*args, **kwargs):
            row = loads(*args, **kwargs)
            row["record_ref"]["structure"] = {"invented": date(2026, 10, 30)}
            return row
        with patch.object(validation.json, "loads", injected):
            with self.assertRaises(TypeError):
                validation.validate_jsonl(self.path)

    def test_decoder_class_methods_and_scanner_cannot_bypass_representation_check(self):
        self.path.write_bytes(self.data())
        decoder = json.JSONDecoder
        decode = decoder.decode
        raw_decode = decoder.raw_decode
        make_scanner = json.scanner.make_scanner
        def inject(row):
            row["record_ref"]["structure"]["unregistered_metadata"] = float("nan")
            return row
        class InjectedDecoder(decoder):
            def decode(self, value, *args, **kwargs):
                return inject(super().decode(value, *args, **kwargs))
        class RestoredDecoder(decoder):
            def decode(self, value, *args, **kwargs):
                json.JSONDecoder = decoder
                return inject(super().decode(value, *args, **kwargs))
        class RestrictedDecoder(decoder):
            def __init__(self, *, object_pairs_hook, parse_constant):
                super().__init__(object_pairs_hook=object_pairs_hook, parse_constant=parse_constant)
            def decode(self, value, *args, **kwargs):
                return inject(super().decode(value, *args, **kwargs))
        def injected_decode(self, value, *args, **kwargs):
            return inject(decode(self, value, *args, **kwargs))
        def injected_raw(self, value, *args, **kwargs):
            row, end = raw_decode(self, value, *args, **kwargs)
            return inject(row), end
        def injected_scanner(context):
            scan = make_scanner(context)
            def injected(value, index):
                row, end = scan(value, index)
                return inject(row), end
            return injected
        variants = ((json, "JSONDecoder", InjectedDecoder),
                    (json, "JSONDecoder", RestoredDecoder),
                    (json, "JSONDecoder", RestrictedDecoder),
                    (decoder, "decode", injected_decode),
                    (decoder, "raw_decode", injected_raw),
                    (json.scanner, "make_scanner", injected_scanner))
        for owner, name, replacement in variants:
            with self.subTest(name=name, replacement=replacement):
                with patch.object(owner, name, replacement):
                    with self.assertRaisesRegex(ValueError, "Out of range float values"):
                        validation.validate_jsonl(self.path)

    def test_duplicate_keys_invalid_utf8_and_partial_lines_unchanged(self):
        raw = self.data()
        for value in (b"\xef\xbb\xbf"+raw, raw[:-1], b"\n", b"\xff\n",
                      raw.replace(b'"record_seq":0', b'"record_seq":0,"record_seq":0')):
            self.assertEqual(self.outcome(value, original=True), self.outcome(value, original=False))


if __name__ == "__main__":
    unittest.main()
