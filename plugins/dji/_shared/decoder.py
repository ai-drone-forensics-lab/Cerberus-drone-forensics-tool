"""Registry for model-specific DJI record layouts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable

from plugins.dji.models import ParsedField


class FieldDecodeError(ValueError):
    """Expected record-local data error raised by a semantic decoder."""


@dataclass(frozen=True, slots=True)
class DecodeContext:
    record_index: int
    record_type: int
    payload_length: int
    flightrecord_version: int
    platform: str
    conversion_status: str
    transform: str


Decoder = Callable[[memoryview, DecodeContext], Iterable[ParsedField]]


@dataclass(frozen=True, slots=True)
class DecoderSpec:
    record_structure: str
    decode: Decoder


class DecoderRegistry:
    """Select only a layout proven for the platform and prepared transform."""

    def __init__(self) -> None:
        self._decoders: dict[tuple[str, int, int, int, str, str], DecoderSpec] = {}

    def register(
        self,
        *,
        flightrecord_version: int,
        record_type: int,
        payload_length: int,
        platform: str,
        conversion_status: str,
        transform: str,
        record_structure: str,
        decoder: Decoder,
    ) -> None:
        key = (platform, flightrecord_version, record_type, payload_length, conversion_status, transform)
        if key in self._decoders:
            raise ValueError(f"decoder already registered for {key}")
        if not record_structure.strip():
            raise ValueError("record_structure must not be empty")
        self._decoders[key] = DecoderSpec(record_structure, decoder)

    def find(
        self,
        *,
        flightrecord_version: int,
        record_type: int,
        payload_length: int,
        platform: str | None,
        conversion_status: str,
        transform: str,
    ) -> DecoderSpec | None:
        if platform is None:
            return None
        return self._decoders.get(
            (platform, flightrecord_version, record_type, payload_length, conversion_status, transform)
        )

