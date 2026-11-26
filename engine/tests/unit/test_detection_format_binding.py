"""Keep profile format selectors across the detection boundary."""

from dataclasses import dataclass
import sys
import unittest

from cerberus_engine.parsing.errors import ParserError
from cerberus_engine.plugin_runtime import PluginRegistry
from cerberus_engine.plugin_runtime.contracts import DetectionBinding
from cerberus_engine.plugin_runtime.detection import parser_profiles
from test_plugin_detection_bindings import ParserProfile, detection_stub, plugin


@dataclass(frozen=True, slots=True)
class FormatProfile(ParserProfile):
    data_format: str | None = None


@dataclass(frozen=True, slots=True)
class VariantProfile(FormatProfile):
    format_variant: str | None = None


class DetectionFormatBindingTests(unittest.TestCase):
    def registry(self):
        registry = PluginRegistry()
        for data_format in ("xml", "yaml"):
            registry.register(plugin(
                (DetectionBinding("POT01", None, data_format=data_format),),
                key="potensic.atom2.aircraft." + data_format,
            ))
        return registry

    def test_two_profiles_keep_exact_format_selectors(self):
        registry = self.registry()
        available = frozenset((p.profile_key, p.profile_version) for p in registry.available())
        with detection_stub():
            sys.modules["cerberus_engine.detection.models"].ParserProfile = FormatProfile
            profiles = parser_profiles(registry, available)
        self.assertEqual({p.data_format for p in profiles}, {"xml", "yaml"})
        self.assertTrue(all(p.artifact_key == "POT01" and p.format_version is None for p in profiles))
        self.assertEqual({p.key for p in profiles}, {key for key, _ in available})

    def test_old_producer_rejects_format_binding_before_detection(self):
        registry = self.registry()
        available = frozenset((p.profile_key, p.profile_version) for p in registry.available())
        with detection_stub(), self.assertRaises(ParserError) as caught:
            parser_profiles(registry, available)
        self.assertEqual(caught.exception.diagnostic.code, "DETECTION_CONTRACT_UNSUPPORTED")

    def test_unqualified_binding_still_supports_old_producer(self):
        registry = PluginRegistry()
        registry.register(plugin((DetectionBinding("POT01", None),)))
        available = frozenset((p.profile_key, p.profile_version) for p in registry.available())
        with detection_stub():
            result = parser_profiles(registry, available)
        self.assertEqual(len(result), 1)
        self.assertIsInstance(result[0], ParserProfile)

    def test_same_profile_can_bind_distinct_formats(self):
        registry = PluginRegistry()
        specification = plugin(tuple(DetectionBinding("POT01", None, data_format=f) for f in ("xml", "yaml")))
        registry.register(specification)
        self.assertEqual(registry.available(), (specification,))

    def test_plist_variants_are_forwarded_without_changing_format(self):
        registry = PluginRegistry()
        for variant in ("preferences", "container_metadata"):
            registry.register(plugin(
                (DetectionBinding("POT10", None, data_format="plist", format_variant=variant),),
                key="potensic.atom2.ios." + variant))
        available = frozenset((p.profile_key, p.profile_version) for p in registry.available())
        with detection_stub():
            sys.modules["cerberus_engine.detection.models"].ParserProfile = VariantProfile
            profiles = parser_profiles(registry, available)
        self.assertEqual({p.format_variant for p in profiles}, {"preferences", "container_metadata"})
        self.assertTrue(all(p.data_format == "plist" and p.format_version is None for p in profiles))

    def test_variant_requires_compatible_producer(self):
        registry = PluginRegistry()
        registry.register(plugin((DetectionBinding("POT10", None, format_variant="preferences"),)))
        available = frozenset((p.profile_key, p.profile_version) for p in registry.available())
        with detection_stub(), self.assertRaises(ParserError) as caught:
            parser_profiles(registry, available)
        self.assertEqual(caught.exception.diagnostic.code, "DETECTION_CONTRACT_UNSUPPORTED")

    def test_variant_validation_and_duplicate_identity(self):
        for value in ("", " ", 1, False):
            with self.subTest(value=value), self.assertRaises(ParserError):
                PluginRegistry().register(plugin((DetectionBinding("POT10", None, format_variant=value),)))
        bindings = tuple(DetectionBinding("POT10", None, data_format="plist", format_variant=v)
                         for v in ("preferences", "container_metadata"))
        registry = PluginRegistry()
        registry.register(plugin(bindings))
        with self.assertRaises(ParserError):
            PluginRegistry().register(plugin((bindings[0], bindings[0])))

    def test_invalid_format_is_rejected(self):
        for value in ("", " ", 1, False):
            with self.subTest(value=value), self.assertRaises(ParserError) as caught:
                PluginRegistry().register(plugin((DetectionBinding("POT01", None, data_format=value),)))
            self.assertEqual(caught.exception.diagnostic.code, "PLUGIN_INVALID_CONTRACT")


if __name__ == "__main__":
    unittest.main()
