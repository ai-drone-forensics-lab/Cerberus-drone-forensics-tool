"""Translate loaded plugin bindings at the optional detection boundary."""

from dataclasses import asdict
from inspect import signature

from cerberus_engine.parsing.errors import fail


def parser_profiles(registry, available):
    """Build descriptors only from runnable plugins with explicit bindings."""
    plugins = tuple(p for p in registry.available()
                    if (p.profile_key, p.profile_version) in available and p.detection_bindings)
    if not plugins:
        return ()
    from cerberus_engine.detection.models import CompanionRule, ParserProfile

    result = []
    parameters = signature(ParserProfile).parameters
    supports_format = "data_format" in parameters
    for plugin in plugins:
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
    return tuple(result)
