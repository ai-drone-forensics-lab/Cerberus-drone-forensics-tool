"""Check section 5.5 identifiers at the local plugin boundary."""

from dataclasses import replace
import unittest

from cerberus_engine.parsing.errors import ParserError
from cerberus_engine.plugin_runtime import PluginRegistry
from cerberus_engine.plugin_runtime.contracts import ExtractionDefinition, PluginSpec
from cerberus_engine.plugin_runtime.naming import (
    valid_profile_id, valid_profile_revision, valid_record_kind,
)


def plugin(**changes):
    return replace(PluginSpec(
        "synthetic.plugin", "1", "synthetic.device.aircraft.samples", "1", "rules-v1",
        "cerberus-parsed-record-draft-v1",
        (ExtractionDefinition("primary", "csv-v1", "state_sample"),),
    ), **changes)


class PluginNamingTests(unittest.TestCase):
    def test_profile_identifiers_keep_manufacturer_and_model_extensible(self):
        for value in (
            "potensic.atom2.aircraft.srt", "hover.x1_pro.android.app_log",
            "dji.mavic_air2.ios.flight_log", "new_vendor.model3.aircraft.telemetry.raw",
        ):
            with self.subTest(value=value):
                self.assertTrue(valid_profile_id(value))

    def test_invalid_profile_identifiers_are_rejected(self):
        for value in (
            None, True, 1, b"vendor.model.aircraft.data", "", "profile",
            "vendor.model.aircraft", "vendor.model.other.data", "vendor.model.Aircraft.data",
            "Vendor.model.aircraft.data", "vendor..aircraft.data", ".vendor.model.aircraft.data",
            "vendor.model.aircraft.data.", "vendor.model.aircraft.flight-log",
            "vendor.model.aircraft.data\n", "vendor.model.aircraft.d\u0430ta",
        ):
            with self.subTest(value=value):
                self.assertFalse(valid_profile_id(value))

    def test_revisions_are_positive_ascii_integer_strings(self):
        for value in ("1", "2", "100", "9" * 5000):
            with self.subTest(value=value[:20]):
                self.assertTrue(valid_profile_revision(value))
        for value in (None, True, 1, "", "0", "01", "-1", "+1", "1.0", "v1", "1 ", "1\n", "\u0661"):
            with self.subTest(value=value):
                self.assertFalse(valid_profile_revision(value))

    def test_record_kinds_are_lowercase_snake_names(self):
        for value in ("sample", "state_sample", "media_info_row", "app_log_message"):
            with self.subTest(value=value):
                self.assertTrue(valid_record_kind(value))
        for value in (None, True, 1, "", "StateSample", "state.sample", "state-sample",
                      "sample2", "_sample", "sample_", "state__sample", "sample\n", "\u0430pp_log"):
            with self.subTest(value=value):
                self.assertFalse(valid_record_kind(value))

    def test_registration_rejects_invalid_identifiers_without_mutation(self):
        original = plugin()
        invalid = (
            plugin(profile_key="synthetic.samples"),
            plugin(profile_key="synthetic.device.unknown.samples"),
            plugin(profile_version="beta"), plugin(profile_version="0"),
            plugin(extractions=(replace(original.extractions[0], record_kind="Flight-Log"),)),
            plugin(extractions=(replace(original.extractions[0], record_kind=["sample"]),)),
        )
        for specification in invalid:
            with self.subTest(specification=specification):
                registry = PluginRegistry()
                registry.register(original)
                with self.assertRaises(ParserError) as caught:
                    registry.register(specification)
                self.assertEqual(caught.exception.diagnostic.code, "PLUGIN_INVALID_CONTRACT")
                self.assertEqual(registry.available(), (original,))

    def test_unknown_well_formed_profile_does_not_fall_back(self):
        registry = PluginRegistry()
        original = plugin()
        registry.register(original)
        for key, version in (("synthetic.device.aircraft.unknown", "1"),
                             (original.profile_key, "2")):
            with self.subTest(key=key, version=version):
                with self.assertRaises(ParserError) as caught:
                    registry.resolve(key, version)
                self.assertEqual(caught.exception.diagnostic.code, "PARSER_PROFILE_NOT_FOUND")
        self.assertIs(registry.resolve(original.profile_key, "1"), original)


if __name__ == "__main__":
    unittest.main()
