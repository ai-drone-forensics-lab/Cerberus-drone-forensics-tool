"""HOVER common-item mapping, independent of parsing and normalization."""

from cerberus_engine.mapping.models import MappingResult
from .mapping_aircraft import map_aircraft
from .mapping_mobile import map_mobile


MAPPING_VERSION = "hover-common-v2"
PARSER_BUNDLE_VERSION = "cerberus-hover-parser-0.2.2"


def map_record(record):
    execution = record.execution
    if execution is None or not execution.profile_id.startswith("hover.x1_pro."):
        raise ValueError("The HOVER mapper requires a verified HOVER profile")
    if record.platform != execution.profile_id.split(".")[2]:
        raise ValueError("The HOVER profile and source platform disagree")
    if execution.profile_id == "hover.x1_pro.aircraft.package_info":
        return MappingResult()
    if record.platform == "aircraft":
        return map_aircraft(record)
    return map_mobile(record)
