"""HOVER raw parsing profiles for aircraft, Android, and iOS evidence."""

from dataclasses import replace

from cerberus_engine.parsing.errors import fail
from cerberus_engine.parsing.models import ParsedField
from cerberus_engine.plugin_runtime.contracts import ExtractionDefinition, PluginSpec


EXPECTED_FIELDS = ("IMAGE_VERSION", "PACKAGE_NAME", "PACKAGE_MD5")


def decode_package(record):
    names = {item.field_path for item in record.fields}
    if not names.intersection(EXPECTED_FIELDS):
        raise fail("PARSE_INVALID_HEADER", "No HOVER package metadata fields were found.", "plugin.hover_x1_pro")
    missing = tuple(ParsedField(name, value_state="absent") for name in EXPECTED_FIELDS if name not in names)
    return replace(record, fields=record.fields + missing)


def get_plugin():
    return PluginSpec(
        plugin_id="hover_x1_pro.factory_package", plugin_version="0.1.0",
        profile_key="hover.x1_pro.aircraft.package_info", profile_version="1",
        parser_ruleset_version="hover-factory-package-v1",
        output_contract_version="cerberus-parsed-record-draft-v1",
        extractions=(ExtractionDefinition("package_info", "text-key-value-v1",
                                          "factory_package_metadata", {"delimiter": ":"}, decode_package),
                     ExtractionDefinition("primary", "text-key-value-v1",
                                          "factory_package_metadata", {"delimiter": ":"}, decode_package)))


def get_plugins():
    from .parsing.aircraft import get_profiles as aircraft_profiles
    from .parsing.android import get_profiles as android_profiles
    from .parsing.ios import get_profiles as ios_profiles
    from .parsing.media import get_profiles as media_profiles
    from .parsing.ubx import get_profiles as ubx_profiles
    return (get_plugin(), *aircraft_profiles(), *android_profiles(), *ios_profiles(), *media_profiles(), *ubx_profiles())


def get_mapper():
    from .mapping import map_record
    return map_record


def get_normalization_rules():
    from .normalization import rules_for
    return rules_for


def get_pipeline():
    from .loading.pipeline import run_prepared_pipeline
    return run_prepared_pipeline
