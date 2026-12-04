"""Mavic Air 2 aircraft profile entry points."""

from .records import MavicAircraftTarget, MavicCompanion, MavicParsedRecord
from .parsing.session import MavicAircraftParser
from .mapping.mapper import MavicMappedRecord, map_record
from .normalization.normalizer import normalize_document

__all__ = ["MavicAircraftTarget", "MavicCompanion", "MavicParsedRecord",
           "MavicAircraftParser", "MavicMappedRecord", "map_record",
           "normalize_document"]
