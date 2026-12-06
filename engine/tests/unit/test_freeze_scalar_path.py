"""Fast scalar freezing must still isolate mutable mappings and sequences."""
from datetime import date, datetime, timezone
from types import MappingProxyType
import unittest

from cerberus_engine.parsing.errors import freeze


class FreezeScalarPathTests(unittest.TestCase):
    def test_scalars_preserve_identity_and_type(self):
        for value in (None, True, 2**100, -0.0, float("nan"), "raw", b"raw",
                      date(2026, 10, 19), datetime(2026, 10, 30, tzinfo=timezone.utc)):
            self.assertIs(freeze(value), value)

    def test_external_mapping_proxy_is_not_trusted_as_deeply_immutable(self):
        source = {"nested": [1, {"value": 2}]}
        result = freeze(MappingProxyType(source))
        source["nested"][1]["value"] = 9
        source["nested"].append(3)
        self.assertEqual(result["nested"], (1, {"value": 2}))
        with self.assertRaises(TypeError):
            result["nested"][1]["value"] = 4

    def test_invalid_types_and_keys_keep_rejection(self):
        for value in ({1: "invalid"}, {"child": object()}, {"child": {1: "invalid"}}):
            with self.subTest(value=value), self.assertRaises(TypeError):
                freeze(value)


if __name__ == "__main__":
    unittest.main()
