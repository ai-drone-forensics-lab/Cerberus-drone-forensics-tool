"""DJI NEO aircraft DAT and companion-log parsing stage."""

from .parsing.session import DjiNeoAircraftParser
from .contracts import NeoParsedRecord
from .mapping.mapper import NeoMappedRecord, map_aircraft_record
from .normalization import NeoNormalizedRecord, normalize_aircraft_record
from .records import AircraftField, AircraftIssue, AircraftRecord, AircraftSessionTarget

__all__ = [
    "AircraftField", "AircraftIssue", "AircraftRecord", "AircraftSessionTarget",
    "DjiNeoAircraftParser", "NeoParsedRecord", "NeoMappedRecord",
    "NeoNormalizedRecord", "map_aircraft_record", "normalize_aircraft_record",
]
