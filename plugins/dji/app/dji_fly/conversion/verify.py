"""Read back an FRDPAY02 file and bind it to the exact original source."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from .decrypt import AES_PLAINTEXT, XOR_PLAINTEXT, FEATURE_IDS, TYPE_TO_FEATURE, PLAINTEXT_TYPES, OPAQUE_XOR_TYPES
from .framing import read_flightrecord
from .writer import ENTRY, FORMAT_VERSION, HEADER, MAGIC
from .xor import xor_decode


class VerificationError(ValueError):
    """The prepared file is damaged or does not match the selected original."""


@dataclass(frozen=True, slots=True)
class VerificationResult:
    source_sha256: str
    output_sha256: str
    record_count: int
    aes_record_count: int
    xor_record_count: int
    encrypted_record_count: int = 0
    unsupported_record_count: int = 0


def verify_container(source_path: Path, container_path: Path) -> VerificationResult:
    source = read_flightrecord(source_path)
    container = Path(container_path)
    output_digest = hashlib.sha256()
    aes_count = xor_count = encrypted_count = unsupported_count = 0
    with container.open("rb") as stream:
        header = stream.read(HEADER.size)
        output_digest.update(header)
        if len(header) != HEADER.size:
            raise VerificationError("truncated FRDPAY02 header")
        magic, format_version, source_version, source_size, source_hash, count = HEADER.unpack(header)
        if (
            magic != MAGIC
            or format_version != FORMAT_VERSION
            or source_version != source.version
            or source_size != len(source.data)
            or source_hash != source.source_sha256
            or count != len(source.records)
        ):
            raise VerificationError("FRDPAY02 header does not match the original")
        for raw in source.records:
            entry = stream.read(ENTRY.size)
            output_digest.update(entry)
            if len(entry) != ENTRY.size:
                raise VerificationError(f"truncated entry at record {raw.index}")
            index, offset, record_type, source_length, status, feature_id, payload_length, source_digest, payload_digest = ENTRY.unpack(entry)
            if (
                index != raw.index
                or offset != raw.offset
                or record_type != raw.record_type
                or source_length != len(raw.payload)
                or source_digest != hashlib.sha256(raw.payload).digest()
            ):
                raise VerificationError(f"source record mismatch at {raw.index}")
            expected_status = (XOR_PLAINTEXT if record_type in PLAINTEXT_TYPES | OPAQUE_XOR_TYPES else
                               AES_PLAINTEXT if record_type in TYPE_TO_FEATURE else 4)
            expected_feature = FEATURE_IDS[TYPE_TO_FEATURE[record_type]] if expected_status == AES_PLAINTEXT else 0
            if (status != expected_status and not (status == 3 and expected_status == AES_PLAINTEXT)) or feature_id != expected_feature:
                raise VerificationError(f"record transform metadata mismatch at {raw.index}")
            if payload_length > 65535:
                raise VerificationError(f"oversized decoded payload at {raw.index}")
            payload = stream.read(payload_length)
            output_digest.update(payload)
            if len(payload) != payload_length or hashlib.sha256(payload).digest() != payload_digest:
                raise VerificationError(f"decoded payload mismatch at {raw.index}")
            if status in (3, 4) and payload != raw.payload:
                raise VerificationError('preserved encrypted payload differs from original')
            if status == XOR_PLAINTEXT and payload != xor_decode(raw.payload,record_type):
                raise VerificationError('XOR payload differs from original transformation')
            if status == AES_PLAINTEXT:
                aes_count += 1
            elif status == XOR_PLAINTEXT:
                xor_count += 1
            elif status == 3:
                encrypted_count += 1
            else:
                unsupported_count += 1
        if stream.read(1):
            raise VerificationError("unexpected bytes after the final record")
    return VerificationResult(
        source.source_sha256.hex(),
        output_digest.hexdigest(),
        count,
        aes_count,
        xor_count,
        encrypted_count,
        unsupported_count,
    )
