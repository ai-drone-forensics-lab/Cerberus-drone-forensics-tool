"""Read a verified FRDPAY02 result while retaining original record locations."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from ..conversion.decrypt import IDS_TO_FEATURE
from ..conversion.framing import read_flightrecord
from ..conversion.verify import verify_container
from ..conversion.writer import ENTRY, HEADER


@dataclass(frozen=True, slots=True)
class PreparedRecord:
    index: int
    record_type: int
    source_offset: int
    source_payload_length: int
    source_payload_sha256: str
    output_offset: int
    output_payload_offset: int
    output_payload_sha256: str
    status: int
    feature: str | None
    payload: bytes


@dataclass(frozen=True, slots=True)
class PreparedFile:
    source_path: Path
    output_path: Path
    source_sha256: str
    output_sha256: str
    records: tuple[PreparedRecord, ...]


def read_prepared(source_path: Path, output_path: Path) -> PreparedFile:
    """Reject changed originals, damaged payloads and mismatched record metadata."""
    verification = verify_container(source_path, output_path)
    source = read_flightrecord(source_path)
    output_path = Path(output_path)
    if output_path.stat().st_size > 1024 * 1024 * 1024:
        raise ValueError("prepared FlightRecord exceeds the size limit")
    data = output_path.read_bytes()
    cursor = HEADER.size
    records: list[PreparedRecord] = []
    for _ in source.records:
        entry_offset = cursor
        (index, source_offset, record_type, source_length, status, feature_id,
         payload_length, source_hash, payload_hash) = ENTRY.unpack_from(data, cursor)
        cursor += ENTRY.size
        payload_offset = cursor
        payload = data[cursor:cursor + payload_length]
        cursor += payload_length
        records.append(PreparedRecord(
            index, record_type, source_offset, source_length, source_hash.hex(),
            entry_offset, payload_offset, payload_hash.hex(), status,
            IDS_TO_FEATURE.get(feature_id), payload,
        ))
    if cursor != len(data) or hashlib.sha256(data).hexdigest() != verification.output_sha256:
        raise ValueError("prepared FlightRecord changed during reading")
    return PreparedFile(
        source.path, Path(output_path), verification.source_sha256,
        verification.output_sha256, tuple(records),
    )
