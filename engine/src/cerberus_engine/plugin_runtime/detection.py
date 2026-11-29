"""Translate loaded plugin bindings at the optional detection boundary."""

from dataclasses import asdict
from inspect import signature

from cerberus_engine.parsing.errors import fail


class PluginProfileBindings(tuple):
    """Legacy descriptors and the loaded profiles' file role capabilities."""

    from_plugin_registry = True

    def __new__(cls, profiles=(), *, extraction_roles=None):
        result = super().__new__(cls, profiles)
        result.extraction_roles = extraction_roles if extraction_roles is not None else {}
        return result


def parser_profiles(registry, available):
    """Describe runnable plugins and translate any legacy detection bindings."""
    runnable = tuple(p for p in registry.available() if (p.profile_key, p.profile_version) in available)
    extraction_roles = {
        (plugin.profile_key, plugin.profile_version): tuple(
            (definition.file_role, frozenset(definition.options.get("companions", {}).values()))
            for definition in plugin.extractions
        )
        for plugin in runnable
    }
    plugins = tuple(plugin for plugin in runnable if plugin.detection_bindings)
    if not plugins:
        return PluginProfileBindings(extraction_roles=extraction_roles)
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
    return PluginProfileBindings(result, extraction_roles=extraction_roles)
