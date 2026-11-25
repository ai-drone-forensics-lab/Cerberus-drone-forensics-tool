"""DJI entry points for app and aircraft artifacts."""

from __future__ import annotations

from typing import Iterator

from plugins.dji import FlightRecordTarget, NormalizedRecord, ParseError

from .app.dji_fly.android.flightrecord import AndroidDjiFlyFlightRecord
from .app.dji_fly.ios.flightrecord import IosDjiFlyFlightRecord
from .neo._flightrecord_fields import DjiNeoFlightRecordParser
from .neo.aircraft import (
    AircraftSessionTarget, DjiNeoAircraftParser, NeoMappedRecord,
    NeoParsedRecord, map_aircraft_record,
)
from .neo.mapping import map_common_fields
from .neo.normalization import normalize_common_fields


class DjiPlugin:
    """Route an already identified model to its artifact profile."""

    def iter_records(
        self, target: FlightRecordTarget, *, model: str
    ) -> Iterator[NormalizedRecord]:
        if model != "neo":
            raise ParseError(
                "UNSUPPORTED_MODEL",
                f"no DJI profile is implemented for {model!r}",
                path=target.index.path,
            )
        yield from DjiNeoPlugin().iter_records(target)

    def iter_aircraft_records(
        self, target: AircraftSessionTarget, *, model: str
    ) -> Iterator[NeoParsedRecord]:
        if model != "neo":
            raise ParseError(
                "UNSUPPORTED_MODEL",
                f"no DJI aircraft profile is implemented for {model!r}",
                path=target.dat_files[0].path,
            )
        yield from DjiNeoPlugin().iter_aircraft_records(target)

    def iter_mapped_aircraft_records(
        self, target: AircraftSessionTarget, *, model: str
    ) -> Iterator[NeoMappedRecord]:
        if model != "neo":
            raise ParseError(
                "UNSUPPORTED_MODEL",
                f"no DJI aircraft profile is implemented for {model!r}",
                path=target.dat_files[0].path,
            )
        yield from DjiNeoPlugin().iter_mapped_aircraft_records(target)


class DjiNeoPlugin:
    """Run the app pipeline or the NEO aircraft parse/map boundary."""

    def iter_records(
        self, target: FlightRecordTarget
    ) -> Iterator[NormalizedRecord]:
        parsers = {
            "android": AndroidDjiFlyFlightRecord,
            "ios": IosDjiFlyFlightRecord,
        }
        source_type = parsers.get(target.platform)
        if source_type is None:
            raise ParseError(
                "UNSUPPORTED_PLATFORM",
                f"no DJI NEO parser is implemented for {target.platform!r}",
                path=target.index.path,
            )
        profile_parser = DjiNeoFlightRecordParser()
        for parsed_record in source_type().iter_records(
            target, profile_parser=profile_parser
        ):
            mapped_record = map_common_fields(parsed_record)
            yield normalize_common_fields(mapped_record)

    def iter_aircraft_records(
        self, target: AircraftSessionTarget
    ) -> Iterator[NeoParsedRecord]:
        """Yield the NEO ParsedRecord contract, one source record at a time."""

        yield from DjiNeoAircraftParser().iter_records(target)

    def iter_mapped_aircraft_records(
        self, target: AircraftSessionTarget
    ) -> Iterator[NeoMappedRecord]:
        """Hand each immutable parse snapshot to the NEO aircraft mapper."""

        for parsed in self.iter_aircraft_records(target):
            yield map_aircraft_record(parsed)

