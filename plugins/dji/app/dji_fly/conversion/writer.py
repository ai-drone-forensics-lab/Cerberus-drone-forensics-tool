"""Write one self-contained FRDPAY02 file per original FlightRecord."""

from __future__ import annotations

import hashlib
import os
import struct
import tempfile
from pathlib import Path
from typing import Iterable

from .decrypt import DecodedRecord
from .framing import FramedFlightRecord


MAGIC = b"FRDPAY02"
FORMAT_VERSION = 2
HEADER = struct.Struct("<8sHHQ32sI")
ENTRY = struct.Struct("<IQBIBBI32s32s")


def write_container(
    source: FramedFlightRecord,
    decoded: Iterable[DecodedRecord],
    destination: Path,
) -> None:
    """Commit a complete file only after every source record was serialized."""
    destination = Path(destination)
    records = tuple(decoded)
    if len(records) != len(source.records):
        raise ValueError("decoded and source record counts differ")
    if destination.exists():
        raise FileExistsError(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent
    )
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(
                HEADER.pack(
                    MAGIC,
                    FORMAT_VERSION,
                    source.version,
                    len(source.data),
                    source.source_sha256,
                    len(records),
                )
            )
            for expected, item in enumerate(records):
                raw = item.source
                if raw != source.records[expected]:
                    raise ValueError("decoded records are out of source order")
                output.write(
                    ENTRY.pack(
                        raw.index,
                        raw.offset,
                        raw.record_type,
                        len(raw.payload),
                        item.status,
                        item.feature_id,
                        len(item.payload),
                        hashlib.sha256(raw.payload).digest(),
                        hashlib.sha256(item.payload).digest(),
                    )
                )
                output.write(item.payload)
            output.flush()
            os.fsync(output.fileno())
        if destination.exists():
            raise FileExistsError(destination)
        os.replace(temporary, destination)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
