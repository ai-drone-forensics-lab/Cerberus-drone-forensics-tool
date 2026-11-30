"""DJI NEO public FlightRecord imports and aircraft package."""

from plugins.dji.app.dji_fly.flightrecord.identity import (
    DjiProductIdentity,
    detect_dji_product,
)
from plugins.dji.app.dji_fly.flightrecord.layouts.v14 import (
    DjiNeoFlightRecordParser,
    build_decoder_registry,
)

__all__ = [
    "DjiProductIdentity",
    "DjiNeoFlightRecordParser",
    "build_decoder_registry",
    "detect_dji_product",
]
