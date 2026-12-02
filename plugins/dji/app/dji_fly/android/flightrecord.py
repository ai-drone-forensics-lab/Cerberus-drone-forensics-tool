"""Android DJI Fly prepared FlightRecord entry point."""

from __future__ import annotations

from typing import Iterator

from plugins.dji import (
    DecryptedV1FlightRecordParser,
    FlightRecordTarget,
    ParseError,
    ParsedRecord,
)


class AndroidDjiFlyFlightRecord:
    def iter_records(
        self,
        target: FlightRecordTarget,
        *,
        profile_parser: DecryptedV1FlightRecordParser,
    ) -> Iterator[ParsedRecord]:
        if target.platform != "android":
            raise ParseError(
                "PLATFORM_MISMATCH",
                "Android DJI Fly source requires platform=android",
                path=target.index.path,
            )
        yield from profile_parser.iter_records(target)
