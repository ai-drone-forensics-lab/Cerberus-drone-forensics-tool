"""Reject unsafe interpretations without depending on a vendor codebook."""

from copy import deepcopy
import unittest
from uuid import uuid4

from contracts.common.observations_v1 import (
    AXES,
    KEY,
    VERSION,
    read_envelope,
    validate_envelope,
    validate_semantic,
)


class CommonObservationContractTests(unittest.TestCase):
    def setUp(self):
        self.owner = {
            name: str(uuid4())
            for name in ("common_run_id", "source_record_id", "source_file_ref", "source_input_ref")
        }
        self.ref = {
            key: self.owner[key] for key in ("common_run_id", "source_record_id", "source_file_ref")
        }
        self.ref.update(
            field_path="telemetry.height",
            locator_space="source_bytes",
            field_locator={"offset": 24, "length": 4},
        )
        self.measurement = {
            "measurement_id": "reported-height",
            "quantity": "height",
            "value": -2.5,
            "unit": "m",
            "value_kind": "reported",
            "reference": {"kind": "unknown", "key": None, "status": "unconfirmed"},
            "basis": {"kind": "source_layout_verified", "evidence": {"layout": "fixture-v1"}},
            "source_refs": [deepcopy(self.ref)],
            "time_ref": {
                "common_run_id": self.owner["common_run_id"],
                "source_record_id": self.owner["source_record_id"],
                "time_basis_id": None,
                "kind": "unknown",
                "status": "unavailable",
                "reason": "no_clock",
            },
        }
        self.envelope = {
            "schema_version": VERSION,
            "measurements": [self.measurement],
            "control_axes": {"required_axes": [], "definitions": {}},
            "diagnostics": [],
        }

    def check(self):
        return validate_envelope(self.envelope, owner=self.owner)

    def test_signed_height_and_unknown_reference_are_retained(self):
        self.assertIs(self.check(), self.envelope)
        self.assertEqual(self.measurement["reference"]["status"], "unconfirmed")

    def test_nonfinite_boolean_and_wrong_dimension_are_rejected(self):
        for value, unit in ((float("nan"), "m"), (float("inf"), "m"), (True, "m"), (1, "g")):
            with self.subTest(value=value, unit=unit):
                self.measurement.update(value=value, unit=unit)
                with self.assertRaises(ValueError):
                    self.check()

    def test_distance_cannot_be_negative_or_duplicate(self):
        self.measurement["quantity"] = "distance_from_home"
        with self.assertRaises(ValueError):
            self.check()
        self.measurement["value"] = 12
        self.envelope["measurements"].append(deepcopy(self.measurement))
        with self.assertRaises(ValueError):
            self.check()

    def test_foreign_or_unresolved_common_references_are_rejected(self):
        self.measurement["source_refs"][0]["source_file_ref"] = str(uuid4())
        with self.assertRaises(ValueError):
            self.check()
        self.measurement["source_refs"] = [deepcopy(self.ref)]
        with self.assertRaises(ValueError):
            validate_envelope(self.envelope, record_exists=lambda *args: False)

    def test_available_time_requires_resolved_basis(self):
        time = self.measurement["time_ref"]
        time.update(status="available", reason=None)
        with self.assertRaises(ValueError):
            self.check()
        time["time_basis_id"] = str(uuid4())
        with self.assertRaises(ValueError):
            validate_envelope(self.envelope, basis_exists=lambda *args: False)
        self.check()

    def test_norm_requires_three_distinct_components(self):
        self.measurement.update(
            quantity="acceleration_norm",
            unit="g",
            value=1,
            value_kind="derived",
            derivation={"algorithm": "euclidean_norm.v1", "parameters": {}},
        )
        with self.assertRaises(ValueError):
            self.check()
        self.measurement["source_refs"] = [deepcopy(self.ref) for _ in range(3)]
        with self.assertRaises(ValueError):
            self.check()
        for ref, axis in zip(self.measurement["source_refs"], "xyz"):
            ref["field_path"] = "imu.acc." + axis
        self.measurement["derivation"]["parameters"]["components"] = [
            ref["field_path"] for ref in self.measurement["source_refs"]
        ]
        self.check()

    def test_calibration_cannot_be_invented_or_escape_its_scope(self):
        basis = {"kind": "unconfirmed", "evidence": {"reason": "not verified"}}
        definition = {
            "definition_id": "fixture-controls",
            "unit": None,
            "minimum": None,
            "maximum": None,
            "neutral_band": None,
            "direction": None,
            "basis": {
                key: deepcopy(basis) for key in ("unit", "range", "neutral_band", "direction")
            },
            "scope": {key: self.owner[key] for key in ("source_input_ref", "source_file_ref")},
            "source_refs": [deepcopy(self.ref)],
        }
        definition["scope"].update(
            profile_id="other-vendor.layout",
            profile_revision="2",
            configuration_key="mode-2",
            from_sequence=0,
            until_sequence=None,
        )
        self.envelope["control_axes"] = {
            "required_axes": list(AXES),
            "definitions": {AXES[0]: definition},
        }
        self.check()
        definition["neutral_band"] = [512, 512]
        with self.assertRaises(ValueError):
            self.check()
        definition["neutral_band"] = None
        definition["scope"]["source_file_ref"] = str(uuid4())
        with self.assertRaises(ValueError):
            self.check()

    def test_old_invalid_and_future_metadata_leave_legacy_quality_unchanged(self):
        quality = {"height_m": {"context": {"vendor": "retained"}}}
        original = deepcopy(quality)
        self.assertEqual(read_envelope(quality), (None, []))
        self.assertEqual(quality, original)
        quality[KEY] = {**self.envelope, "schema_version": "common.observations.v99"}
        self.assertEqual(read_envelope(quality)[1], ["unsupported_common_observations_version"])
        quality[KEY] = {**self.envelope, "measurements": "broken"}
        self.assertIn("invalid_common_observations", read_envelope(quality)[1][0])
        self.assertEqual(quality["height_m"], original["height_m"])

    def test_semantic_needs_verified_matching_code(self):
        meaning = {
            "semantic_version": 1,
            "semantic_key": "flight.mode.follow",
            "code": 11,
            "basis": "reference_sdk_verified",
            "evidence": {"reference": "fixture-sdk"},
            "scope": "fixture-v1",
            "codebook": "fixture-mode",
        }
        validate_semantic(meaning, "11")
        with self.assertRaises(ValueError):
            validate_semantic(meaning, "20")
        meaning["semantic_key"] = "incident.collision"
        with self.assertRaises(ValueError):
            validate_semantic(meaning, "11")


if __name__ == "__main__":
    unittest.main()
