"""Reuse only the exact result verified by the built-in routing call."""

from copy import deepcopy
import unittest
from unittest.mock import patch

import test_common_value_routing as fixtures
from cerberus_engine.normalization import routing


class RoutingValidationReuseTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.CommonValueRoutingTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        row, provider = self.fixture.generic(
            {"roll": 0.5}, {"roll": {"operation": "angle", "parameters": {"source_unit": "rad"}}})
        self.router = self.fixture.router(row, provider)
        self.source = self.fixture.source(row)
        self.row = self.router.route(row, source_ref=self.source).row

    def validate(self, row):
        return self.router.validate(row, source_ref=self.source)

    def test_exact_result_keeps_inner_validation_and_skips_only_duplicate(self):
        with patch.object(routing, "_validate_routed_record", wraps=routing._validate_routed_record) as validator:
            result = self.validate(self.row)
        self.assertEqual(validator.call_count, 1)
        self.assertEqual(result.row, self.row)

    def test_changed_result_uses_complete_validation_and_rejects(self):
        row = deepcopy(self.row)
        row["normalization"]["status"] = "failed"
        with patch.object(routing, "_validate_routed_record", wraps=routing._validate_routed_record) as validator:
            with self.assertRaises(ValueError):
                self.validate(row)
        self.assertEqual(validator.call_count, 2)

    def test_later_call_does_not_reuse_previous_success(self):
        self.validate(self.row)
        self.row["normalization"]["records"][0]["values"]["roll_deg"] = 123
        with self.assertRaises(ValueError):
            self.validate(self.row)

    def test_route_override_does_not_skip_outer_validator(self):
        original = self.router.route
        with patch.object(self.router, "route", side_effect=original):
            with patch.object(routing, "_validate_routed_record", wraps=routing._validate_routed_record) as validator:
                self.validate(self.row)
        self.assertEqual(validator.call_count, 2)

    def test_non_native_container_uses_original_validation(self):
        row = deepcopy(self.row)
        row["normalization"]["records"] = tuple(row["normalization"]["records"])
        with patch.object(routing, "_validate_routed_record", wraps=routing._validate_routed_record) as validator:
            with self.assertRaises(ValueError):
                self.validate(row)
        self.assertEqual(validator.call_count, 2)

    def test_comparison_distinguishes_json_coercions(self):
        for left, right in ((True, 1), (1, 1.0), (-0.0, 0.0), ([1], (1,)),
                            ({1: "x"}, {"1": "x"}), (float("nan"), float("nan"))):
            with self.subTest(left=left, right=right):
                self.assertFalse(routing._same_native_tree(left, right))
        self.assertTrue(routing._same_native_tree({"x": [1, True, None, -0.0]},
                                                 {"x": [1, True, None, -0.0]}))


if __name__ == "__main__":
    unittest.main()
