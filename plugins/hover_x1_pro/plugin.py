"""HOVER factory package metadata; flight logs are not covered."""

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
