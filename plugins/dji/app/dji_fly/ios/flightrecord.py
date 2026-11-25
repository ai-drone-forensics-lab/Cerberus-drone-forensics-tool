"""iOS DJI Fly prepared FlightRecord entry point."""

from __future__ import annotations

from typing import Iterator

from plugins.dji import (
    DecryptedV1FlightRecordParser,
    FlightRecordTarget,
    ParseError,
    ParsedRecord,
)


class IosDjiFlyFlightRecord:
    def iter_records(
        self,
        target: FlightRecordTarget,
        *,
        profile_parser: DecryptedV1FlightRecordParser,
    ) -> Iterator[ParsedRecord]:
        if target.platform != "ios":
            raise ParseError(
                "PLATFORM_MISMATCH",
                "iOS DJI Fly source requires platform=ios",
                path=target.index.path,
            )
        yield from profile_parser.iter_records(target)
