"""FlightRecord outer XOR decoder using the CRC64/Jones variant."""

from __future__ import annotations


_POLY = 0x95AC9329AC4BC9B5
_MASK64 = 0xFFFFFFFFFFFFFFFF
_MAGIC = 0x123456789ABCDEF0


def _crc64(seed: int, data: bytes) -> int:
    crc = seed & _MASK64
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (_POLY if crc & 1 else 0)
    return crc & _MASK64


def xor_decode(payload: bytes, record_type: int) -> bytes:
    if not payload:
        return b""
    first = payload[0]
    seed = (first + record_type) & 0xFF
    key_input = ((_MAGIC * first) & _MASK64).to_bytes(8, "little")
    key = _crc64(seed, key_input).to_bytes(8, "little")
    return bytes(value ^ key[index % 8] for index, value in enumerate(payload[1:]))
