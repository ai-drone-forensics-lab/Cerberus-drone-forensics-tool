"""Guard exact evidence comparison and cached SQL column ordering."""

import unittest
from itertools import product

from plugins.fimi_x8_se.loading.storage import _insert_statement
from plugins.fimi_x8_se.normalization.normalizer import _format_value
from plugins.fimi_x8_se.normalization.validation import _json, _same_json_value
from hashlib import sha256


class FimiPerformanceContractTests(unittest.TestCase):
    def test_nested_comparison_matches_canonical_json(self):
        values = [None, False, True, 0, 1, 0.0, -0.0, 1.0, 2**80,
                  "한글", [], [1, False], {"a": 1, "b": [0.0]},
                  {"b": [0.0], "a": 1}, {"a": True, "b": [-0.0]}]
        for left, right in product(values, repeat=2):
            with self.subTest(left=left, right=right):
                # Source fields contain nested locator, semantics and value objects.
                a, b = {"value": left}, {"value": right}
                self.assertEqual(_same_json_value(a, b), _json(a) == _json(b))

    def test_cached_insert_preserves_table_and_column_order(self):
        first = _insert_statement("time_position", ("latitude_deg", "longitude_deg"))
        self.assertEqual(first, "INSERT INTO time_position (latitude_deg, longitude_deg) VALUES (?, ?)")
        self.assertIs(first, _insert_statement("time_position", ("latitude_deg", "longitude_deg")))
        self.assertNotEqual(first, _insert_statement("time_position", ("longitude_deg", "latitude_deg")))
        self.assertNotEqual(first, _insert_statement("media", ("latitude_deg", "longitude_deg")))

    def test_format_cache_preserves_hash_and_output_ownership(self):
        row = {"platform": "aircraft", "profile_id": "blackbox", "profile_revision": "1"}
        observation = {"source_fields": [{"field_path": "lat", "value_type": "float64"}]}
        first = _format_value(row, observation, 37.5, "position", "raw", {"unit": "degree"})
        expected = "fimi.format." + sha256(_json(first["value_basis"]).encode()).hexdigest()
        self.assertEqual(first["basis_id"], expected)
        first["value_basis"]["source_format"][0]["field_path"] = "changed"
        first["value_basis"]["params"]["unit"] = "changed"
        second = _format_value(row, observation, 38.5, "position", "raw", {"unit": "degree"})
        self.assertEqual(second["basis_id"], expected)
        self.assertEqual(second["value"], 38.5)
        self.assertEqual(second["value_basis"]["source_format"][0]["field_path"], "lat")
        self.assertEqual(second["value_basis"]["params"], {"unit": "degree"})
        changed = _format_value({**row, "profile_revision": "2"}, observation, 38.5,
                                "position", "raw", {"unit": "degree"})
        self.assertNotEqual(changed["basis_id"], expected)


if __name__ == "__main__":
    unittest.main()
