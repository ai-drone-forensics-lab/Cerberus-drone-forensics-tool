"""Translate loaded plugin bindings at the optional detection boundary."""

from dataclasses import asdict


def parser_profiles(registry, available):
    """Derive keys from plugins and replace matching default descriptors."""
    from cerberus_engine.detection.models import CompanionRule, ParserProfile
    from cerberus_engine.detection.profiles import DEFAULT_PARSER_PROFILES

    bound_keys = set()
    result = []
    for plugin in registry.available():
        identity = (plugin.profile_key, plugin.profile_version)
        if identity not in available or not plugin.detection_bindings:
            continue
        bound_keys.add(identity)
        for binding in plugin.detection_bindings:
            result.append(ParserProfile(
                key=plugin.profile_key, version=plugin.profile_version,
                artifact_key=binding.artifact_key, format_version=binding.format_version,
                aircraft_model=binding.aircraft_model, manufacturer=binding.manufacturer,
                companions=tuple(CompanionRule(**asdict(item)) for item in binding.companions),
            ))
    defaults = [item for item in DEFAULT_PARSER_PROFILES if (item.key, item.version) not in bound_keys]
    return tuple(defaults + result)
