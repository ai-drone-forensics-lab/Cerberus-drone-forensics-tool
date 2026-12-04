"""Validated v14 XOR and AES-CBC payload conversion with per-feature IV state."""

from __future__ import annotations

from dataclasses import dataclass

from .framing import FramedFlightRecord, SourceRecord
from .key_input import FileKeys
from .xor import xor_decode


PLAINTEXT_TYPES = frozenset({17, 19, 50, 55, 56})
# Observed outer-XOR wrappers without a validated field layout. Preserve their
# bytes, but never interpret them or advance an AES feature's IV for them.
OPAQUE_XOR_TYPES = frozenset({26, 32})
FEATURE_TYPES = {
    "BASE": frozenset({1, 2, 6, 13, 14, 15, 40, 58, 59, 63}),
    "AIR_LINK": frozenset({49, 57}),
    "DJI_FLY_CUSTOM": frozenset({5, 9, 10, 20, 24, 30, 54, 253, 254}),
    "GIMBAL": frozenset({3}),
    "RC": frozenset({4, 11, 29, 33, 62}),
    "CAMERA": frozenset({25}),
    "BATTERY": frozenset({7, 8, 22}),
    "FLY_SAFE": frozenset({28, 51, 52}),
    "FLIGHT_HUB": frozenset({53}),
}
FEATURE_IDS = {name: index for index, name in enumerate(FEATURE_TYPES, 1)}
IDS_TO_FEATURE = {value: name for name, value in FEATURE_IDS.items()}
TYPE_TO_FEATURE = {
    record_type: feature
    for feature, types in FEATURE_TYPES.items()
    for record_type in types
}
if set(TYPE_TO_FEATURE) & PLAINTEXT_TYPES:
    raise RuntimeError("ambiguous FlightRecord record type classification")

AES_PLAINTEXT = 1
XOR_PLAINTEXT = 2


class ConversionError(ValueError):
    """A record could not be classified or safely decrypted."""


@dataclass(frozen=True, slots=True)
class DecodedRecord:
    source: SourceRecord
    status: int
    feature_id: int
    payload: bytes


def required_groups(source: FramedFlightRecord) -> frozenset[str]:
    return frozenset(
        TYPE_TO_FEATURE[record.record_type]
        for record in source.records
        if record.record_type in TYPE_TO_FEATURE
    )


def validate_key_coverage(source: FramedFlightRecord, material: FileKeys) -> None:
    if source.path.name != material.source_name:
        raise ConversionError("key input filename does not match the source")
    if material.source_sha256 and material.source_sha256 != source.source_sha256.hex():
        raise ConversionError("key input source SHA-256 does not match the source")
    unknown = {r.record_type for r in source.records} - set(TYPE_TO_FEATURE) - PLAINTEXT_TYPES - OPAQUE_XOR_TYPES
    if unknown:
        raise ConversionError(f"unsupported FlightRecord types: {sorted(unknown)}")
    missing = required_groups(source) - material.groups.keys()
    if missing:
        raise ConversionError(f"missing feature-group keys for {source.path.name}: {sorted(missing)}")


def _unpad_pkcs7(data: bytes, record_index: int) -> bytes:
    if not data:
        raise ConversionError(f"empty AES plaintext at record {record_index}")
    count = data[-1]
    if count < 1 or count > 16 or data[-count:] != bytes([count]) * count:
        raise ConversionError(f"invalid PKCS#7 padding at record {record_index}")
    return data[:-count]


def decrypt_records(
    source: FramedFlightRecord, material: FileKeys, *, allow_missing: bool = False
) -> tuple[DecodedRecord, ...]:
    """Decrypt records in source order; no key or IV is written to the result."""
    if allow_missing:
        required_groups(source)
        if source.path.name != material.source_name:
            raise ConversionError('key filename mismatch')
        if material.source_sha256 and material.source_sha256 != source.source_sha256.hex():
            raise ConversionError('key source hash mismatch')
    else:
        validate_key_coverage(source, material)
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except ImportError as exc:
        raise RuntimeError("install the DJI Fly conversion cryptography dependency") from exc

    iv_state = {
        feature: pair.initial_iv for feature, pair in material.groups.items()
    }
    decoded: list[DecodedRecord] = []
    for record in source.records:
        if record.record_type not in TYPE_TO_FEATURE and record.record_type not in PLAINTEXT_TYPES | OPAQUE_XOR_TYPES:
            if not allow_missing:
                raise ConversionError(f"unsupported FlightRecord type: {record.record_type}")
            # Status 4 is unsupported framing, never a claim of missing key or plaintext.
            decoded.append(DecodedRecord(record, 4, 0, record.payload))
            continue
        outer = xor_decode(record.payload, record.record_type)
        if record.record_type in PLAINTEXT_TYPES | OPAQUE_XOR_TYPES:
            decoded.append(DecodedRecord(record, XOR_PLAINTEXT, 0, outer))
            continue
        feature = TYPE_TO_FEATURE[record.record_type]
        if feature not in material.groups and allow_missing:
            decoded.append(DecodedRecord(record, 3, FEATURE_IDS[feature], record.payload))
            continue
        ciphertext = outer[:-1]
        if len(ciphertext) < 16 or len(ciphertext) % 16:
            raise ConversionError(
                f"invalid AES ciphertext length at record {record.index}"
            )
        pair = material.groups[feature]
        decryptor = Cipher(
            algorithms.AES(pair.key), modes.CBC(iv_state[feature])
        ).decryptor()
        padded = decryptor.update(ciphertext) + decryptor.finalize()
        clear = _unpad_pkcs7(padded, record.index)
        iv_state[feature] = ciphertext[-16:]
        decoded.append(
            DecodedRecord(record, AES_PLAINTEXT, FEATURE_IDS[feature], clear)
        )
    return tuple(decoded)
