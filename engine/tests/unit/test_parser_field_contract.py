"""Keep duplicate named members while rejecting malformed field contracts."""

import unittest
from uuid import uuid4

from cerberus_engine.parsing.models import ParsedField
from cerberus_engine.plugin_runtime.decoder import DecoderContext


class ParserFieldContractTests(unittest.TestCase):
    def test_ordered_members_keep_duplicate_names_and_original_values(self):
        members = (("mode", "HOVER"), ("mode", "FOLLOW"), ("enabled", False))
        field = ParsedField("request", members, data_type="object",
                            value_encoding="object-pairs-v1", context={"object_pairs": True})
        field.validate()
        self.assertEqual(field.value, members)
        self.assertEqual(field.to_dict()["value"], [["mode", "HOVER"], ["mode", "FOLLOW"], ["enabled", False]])

    def test_ordered_member_encoding_requires_a_named_pair_shape(self):
        for value, kind, context in (({"mode": 1}, "object", {"object_pairs": True}),
                ((1, 2), "object", {"object_pairs": True}),
                ((("mode", 1),), "array", {"object_pairs": True}),
                ((("mode", 1),), "object", {})):
            with self.subTest(value=value, kind=kind, context=context):
                with self.assertRaises(ValueError):
                    ParsedField("request", value, data_type=kind,
                                value_encoding="object-pairs-v1", context=context)

    def test_decoder_context_exposes_verified_size_and_immutable_options(self):
        values = [uuid4() for _ in range(4)]
        context = DecoderContext(*values, "primary", "original.log", "test.fixture.aircraft.raw", "1",
                                 "source_file", read_options={"eof_policy": "known"}, source_size=128)
        self.assertEqual(context.source_size, 128)
        with self.assertRaises(TypeError):
            context.read_options["eof_policy"] = "changed"
        with self.assertRaises(ValueError):
            DecoderContext(*values, "primary", "original.log", "test.fixture.aircraft.raw", "1",
                           "source_file", source_size=-1)
