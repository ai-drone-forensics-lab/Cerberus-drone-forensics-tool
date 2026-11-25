"""Translate loaded plugin bindings at the optional detection boundary."""

from dataclasses import asdict
from inspect import signature

from cerberus_engine.parsing.errors import fail


def parser_profiles(registry, available):
    """Derive keys from plugins and replace matching default descriptors."""
    from cerberus_engine.detection.models import CompanionRule, ParserProfile
    from cerberus_engine.detection.profiles import DEFAULT_PARSER_PROFILES

    bound_keys = set()
    result = []
    parameters = signature(ParserProfile).parameters
    supports_format = "data_format" in parameters
    for plugin in registry.available():
        identity = (plugin.profile_key, plugin.profile_version)
        if identity not in available or not plugin.detection_bindings:
            continue
        bound_keys.add(identity)
        for binding in plugin.detection_bindings:
            if binding.data_format is not None and not supports_format:
                raise fail("DETECTION_CONTRACT_UNSUPPORTED",
                           "Artifact detection must support data_format profile selectors.",
                           "plugin_runtime.detection")
            if binding.format_variant is not None and "format_variant" not in parameters:
                raise fail("DETECTION_CONTRACT_UNSUPPORTED",
                           "Artifact detection must support format_variant profile selectors.",
                           "plugin_runtime.detection")
            format_selector = {"data_format": binding.data_format} if supports_format else {}
            if "format_variant" in parameters:
                format_selector["format_variant"] = binding.format_variant
            result.append(ParserProfile(
                key=plugin.profile_key, version=plugin.profile_version,
                artifact_key=binding.artifact_key, format_version=binding.format_version,
                aircraft_model=binding.aircraft_model, manufacturer=binding.manufacturer,
                companions=tuple(CompanionRule(**asdict(item)) for item in binding.companions),
                **format_selector,
            ))
    defaults = [item for item in DEFAULT_PARSER_PROFILES if (item.key, item.version) not in bound_keys]
    return tuple(defaults + result)
