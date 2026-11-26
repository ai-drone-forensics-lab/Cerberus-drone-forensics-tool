"""Decode Android FD flight logs through the shared FIMI codec."""

from cerberus_engine.formats.fimi_fd import (
    DecodedFrame,
    FlightLogDecodeError,
    UndecodedFrame,
    _no_cancel,
    decode_log as _decode_log,
    format_key as _format_key,
)

__all__ = ("DecodedFrame", "FlightLogDecodeError", "UndecodedFrame", "decode_log", "format_key")


def format_key(kind: str) -> bytes:
    return _format_key("android", kind)


def decode_log(stream, kind, *, key, check_cancel=_no_cancel, recover=False):
    yield from _decode_log(stream, kind, platform="android", key=key, check_cancel=check_cancel, recover=recover)
