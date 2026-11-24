"""Test plugin detection declarations against the PR17 descriptor shape."""

from contextlib import contextmanager
from dataclasses import dataclass, replace
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from cerberus_engine.parsing.errors import ParserError
from cerberus_engine.parsing.pipeline import detect_and_parse_inputs
from cerberus_engine.plugin_runtime import PluginRegistry
from cerberus_engine.plugin_runtime.contracts import (
    CompanionBinding, DetectionBinding, ExtractionDefinition, PluginSpec,
)
from cerberus_engine.plugin_runtime.detection import parser_profiles


@dataclass(frozen=True, slots=True)
class CompanionRule:
    suffix: str | None
    role: str
    required: bool
    relation_type: str
    require_adjacent_name: bool = False
    block_if_registered: bool = False
    verified_file_key: str | None = None


@dataclass(frozen=True, slots=True)
class ParserProfile:
    key: str
    version: str
    artifact_key: str
    format_version: str | None
    aircraft_model: str | None = None
    manufacturer: str | None = None
    companions: tuple[CompanionRule, ...] = ()


@contextmanager
def detection_stub(defaults=()):
    package = ModuleType("cerberus_engine.detection")
    package.__path__ = []
    models = ModuleType("cerberus_engine.detection.models")
    models.CompanionRule = CompanionRule
    models.ParserProfile = ParserProfile
    profiles = ModuleType("cerberus_engine.detection.profiles")
    profiles.DEFAULT_PARSER_PROFILES = defaults
    service = ModuleType("cerberus_engine.detection.service")
    service.detect_and_prepare_inputs = Mock()
    with patch.dict("sys.modules", {module.__name__: module for module in (
        package, models, profiles, service,
    )}):
        yield service.detect_and_prepare_inputs


def plugin(bindings=(), *, key="test.fixture.aircraft.bound", version="1", reader="csv-v1"):
    return PluginSpec(
        "test.binding", "1", key, version, "test-rules-v1",
        "cerberus-parsed-record-draft-v1",
        (ExtractionDefinition("primary", reader, "synthetic_record"),),
        detection_bindings=bindings,
    )


class DetectionBindingTests(unittest.TestCase):
    def test_declarations_copy_sequence_inputs(self):
        companion = CompanionBinding("-wal", "wal", False, "sidecar")
        companions = [companion]
        binding = DetectionBinding("test.artifact", "1", companions=companions)
        bindings = [binding]
        extraction = ExtractionDefinition("primary", "csv-v1", "synthetic_record")
        extractions = [extraction]
        specification = replace(plugin(), extractions=extractions, detection_bindings=bindings)
        companions.clear()
        bindings.clear()
        extractions.clear()
        self.assertEqual(binding.companions, (companion,))
        self.assertEqual(specification.detection_bindings, (binding,))
        self.assertEqual(specification.extractions, (extraction,))

    def test_multiple_artifacts_preserve_companions_and_replace_same_default_pair(self):
        companion = CompanionBinding(
            None, "verified_companion", True, "same_recording",
            require_adjacent_name=True, block_if_registered=True,
            verified_file_key="probe.companion",
        )
        bindings = (
            DetectionBinding("test.factory", "factory-v2", "test-model", "test-vendor", (companion,)),
            DetectionBinding("test.ubx", None),
        )
        registry = PluginRegistry()
        registry.register(plugin(bindings))
        old = ParserProfile("test.fixture.aircraft.bound", "1", "old.artifact", "old-format")
        other_version = ParserProfile("test.fixture.aircraft.bound", "2", "other.version", None)
        other_key = ParserProfile("test.fixture.aircraft.other", "1", "other.artifact", None)
        with detection_stub((old, old, other_version, other_key)):
            result = parser_profiles(registry, frozenset({("test.fixture.aircraft.bound", "1")}))
        self.assertEqual(result, (
            other_version, other_key,
            ParserProfile("test.fixture.aircraft.bound", "1", "test.factory", "factory-v2", "test-model", "test-vendor", (
                CompanionRule(None, "verified_companion", True, "same_recording", True, True, "probe.companion"),
            )),
            ParserProfile("test.fixture.aircraft.bound", "1", "test.ubx", None),
        ))
        self.assertNotIn(old, result)

    def test_unavailable_pair_adds_no_binding_and_preserves_its_default(self):
        registry = PluginRegistry()
        registry.register(plugin((DetectionBinding("test.custom", None),)))
        old = ParserProfile("test.fixture.aircraft.bound", "1", "default.artifact", None)
        for available in (frozenset(), frozenset({("test.fixture.aircraft.bound", "2")})):
            with self.subTest(available=available), detection_stub((old,)):
                self.assertEqual(parser_profiles(registry, available), (old,))

    def test_invalid_binding_metadata_is_rejected_without_registering(self):
        companion = CompanionBinding("-wal", "wal", False, "sidecar")
        invalid = (
            object(),
            DetectionBinding(" ", "1"),
            DetectionBinding(1, "1"),
            DetectionBinding("test.artifact", 1),
            DetectionBinding("test.artifact", " "),
            DetectionBinding("test.artifact", None, aircraft_model=""),
            DetectionBinding("test.artifact", None, manufacturer=2),
            DetectionBinding("test.artifact", None, companions=(object(),)),
            *(DetectionBinding("test.artifact", None, companions=(replace(companion, **changes),))
              for changes in (
                  {"role": ""}, {"relation_type": " "}, {"required": 1},
                  {"require_adjacent_name": 0}, {"block_if_registered": "yes"},
                  {"suffix": ""}, {"suffix": 1}, {"verified_file_key": ""},
                  {"verified_file_key": False},
                  {"suffix": None, "verified_file_key": None, "required": False},
                  {"suffix": None, "verified_file_key": None, "required": True},
                  {"suffix": "directory/sidecar"}, {"suffix": "directory\\sidecar"},
                  {"suffix": "side\x00car"},
              )),
        )
        for binding in invalid:
            with self.subTest(binding=binding):
                registry = PluginRegistry()
                with self.assertRaises(ParserError) as caught:
                    registry.register(plugin((binding,)))
                self.assertEqual(caught.exception.diagnostic.code, "PLUGIN_INVALID_CONTRACT")
                self.assertEqual(registry.available(), ())

    def test_duplicate_binding_and_duplicate_profile_are_rejected(self):
        binding = DetectionBinding("test.artifact", None)
        registry = PluginRegistry()
        with self.assertRaises(ParserError) as duplicate:
            registry.register(plugin((binding, binding)))
        self.assertEqual(duplicate.exception.diagnostic.code, "PLUGIN_INVALID_CONTRACT")
        self.assertEqual(registry.available(), ())
        original = plugin((binding,))
        registry.register(original)
        with self.assertRaises(ParserError) as conflict:
            registry.register(plugin((DetectionBinding("test.other", None),)))
        self.assertEqual(conflict.exception.diagnostic.code, "PLUGIN_CONFLICT")
        self.assertEqual(registry.available(), (original,))

    def test_bindings_with_the_same_detection_selector_are_rejected(self):
        original = DetectionBinding("test.artifact", "1", "Mavic Air 2", "DJI")
        companion = CompanionBinding("-wal", "wal", False, "sidecar")
        variations = {
            "manufacturer": replace(original, manufacturer="other vendor"),
            "companions": replace(original, companions=(companion,)),
            "model case": replace(original, aircraft_model="mavic air 2"),
            "manufacturer prefix": replace(original, aircraft_model="DJI Mavic Air 2"),
        }
        for variation, binding in variations.items():
            with self.subTest(variation=variation):
                registry = PluginRegistry()
                with self.assertRaises(ParserError) as caught:
                    registry.register(plugin((original, binding)))
                self.assertEqual(caught.exception.diagnostic.code, "PLUGIN_INVALID_CONTRACT")
                self.assertEqual(registry.available(), ())

    def test_bindings_for_distinct_models_remain_valid(self):
        bindings = (
            DetectionBinding("test.artifact", "1", "Mavic Air 2", "DJI"),
            DetectionBinding("test.artifact", "1", "DJI Neo", "DJI"),
        )
        specification = plugin(bindings)
        registry = PluginRegistry()
        registry.register(specification)
        self.assertEqual(registry.available(), (specification,))


class DetectionBindingPipelineTests(unittest.TestCase):
    def run_pipeline(self, registry, detector, **kwargs):
        input_id = uuid4()
        detector.return_value = ((SimpleNamespace(input_source_id=input_id), None),)
        case, consumer = Mock(), Mock()
        with patch("cerberus_engine.parsing.pipeline.run_prepared_input", return_value=()):
            detect_and_parse_inputs(case, (input_id,), registry, consumer, **kwargs)
        return detector.call_args.kwargs

    def test_explicit_profiles_skip_the_binding_adapter(self):
        registry = PluginRegistry()
        registry.register(plugin((DetectionBinding("test.artifact", None),)))
        explicit = (object(),)
        with detection_stub() as detector, patch(
                "cerberus_engine.plugin_runtime.detection.parser_profiles") as adapter:
            forwarded = self.run_pipeline(registry, detector, parser_profiles=explicit)
        adapter.assert_not_called()
        self.assertIs(forwarded["parser_profiles"], explicit)

    def test_unbound_plugins_leave_detection_defaults_to_the_detector(self):
        registry = PluginRegistry()
        registry.register(plugin())
        with detection_stub() as detector, patch(
                "cerberus_engine.plugin_runtime.detection.parser_profiles") as adapter:
            forwarded = self.run_pipeline(registry, detector)
        adapter.assert_not_called()
        self.assertIsNone(forwarded["parser_profiles"])

    def test_bound_plugins_forward_derived_profiles_and_loadable_pairs(self):
        registry = PluginRegistry()
        registry.register(plugin((DetectionBinding("test.artifact", "format-v2"),)))
        registry.register(plugin(
            (DetectionBinding("test.unavailable", None),),
            key="test.fixture.aircraft.missing_reader", reader="missing-reader-v1",
        ))
        default = ParserProfile("test.fixture.aircraft.default", "1", "default.artifact", None)
        available = frozenset({("test.fixture.aircraft.bound", "1")})
        with detection_stub((default,)) as detector, patch(
                "cerberus_engine.plugin_runtime.detection.parser_profiles", wraps=parser_profiles) as adapter:
            forwarded = self.run_pipeline(registry, detector)
        adapter.assert_called_once_with(registry, available)
        self.assertEqual(forwarded["available_profiles"], available)
        self.assertEqual(forwarded["parser_profiles"], (
            default, ParserProfile("test.fixture.aircraft.bound", "1", "test.artifact", "format-v2"),
        ))


if __name__ == "__main__":
    unittest.main()
