"""DJI NEO2 aircraft DAT and companion-log parsing stage."""

from .parsing.session import DjiNeo2AircraftParser
from .contracts import Neo2ParsedRecord
from .mapping.mapper import Neo2MappedRecord, map_aircraft_record
from .normalization import Neo2NormalizedRecord, normalize_aircraft_record
from .records import AircraftField, AircraftIssue, AircraftRecord, AircraftSessionTarget

__all__ = [
    "AircraftField", "AircraftIssue", "AircraftRecord", "AircraftSessionTarget",
    "DjiNeo2AircraftParser", "Neo2ParsedRecord", "Neo2MappedRecord",
    "Neo2NormalizedRecord", "map_aircraft_record", "normalize_aircraft_record",
]
