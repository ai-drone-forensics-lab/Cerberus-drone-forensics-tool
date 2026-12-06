"""Check that repeated source validation never hides later malformed input."""
from copy import deepcopy
import unittest
import test_common_value_routing as fixtures
from cerberus_engine.normalization.validation import validate_normalized_record

class ObservationValidationScopeTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.CommonValueRoutingTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def normalized(self):
        row, provider = self.fixture.generic({"roll": 0.5}, {
            "roll": {"operation": "angle", "parameters": {"source_unit": "rad"}},
        })
        return self.fixture.router(row, provider).route(row, source_ref=self.fixture.source(row)).row

    def quality(self, row):
        return next(iter(row["normalization"]["records"][0]["quality"].values()))

    def test_invalid_pointer_after_a_valid_reference_is_still_rejected(self):
        row = self.normalized()
        quality = self.quality(row)
        invalid = deepcopy(quality["source_refs"][0])
        invalid["path"] = "/missing_after_the_first_valid_reference"
        quality["source_refs"].append(invalid)
        with self.assertRaises((ValueError, KeyError, TypeError)):
            validate_normalized_record(row)

    def test_wrong_profile_after_a_valid_reference_is_still_rejected(self):
        row = self.normalized()
        quality = self.quality(row)
        invalid = deepcopy(quality["source_refs"][0])
        invalid["profile_id"] = "other.vendor.aircraft.profile"
        quality["source_refs"].append(invalid)
        with self.assertRaises(ValueError):
            validate_normalized_record(row)

    def test_later_mutation_of_the_same_row_is_revalidated(self):
        row = self.normalized()
        validate_normalized_record(row)
        row["observations"][0]["raw_value"] = 999.0
        with self.assertRaises(ValueError):
            validate_normalized_record(row)

    def test_identical_observation_ids_in_an_independent_row_do_not_share_validation(self):
        row = self.normalized()
        validate_normalized_record(row)
        changed = deepcopy(row)
        changed["observations"][0]["source_fields"][0]["locator"] = {"invented": True}
        with self.assertRaises(ValueError):
            validate_normalized_record(changed)

    def test_repeated_valid_references_preserve_the_original_result(self):
        row = self.normalized()
        quality = self.quality(row)
        quality["source_refs"].append(deepcopy(quality["source_refs"][0]))
        before = deepcopy(row)
        validate_normalized_record(row)
        self.assertEqual(row, before)

if __name__ == "__main__":
    unittest.main()
