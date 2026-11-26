"""Decode the evidenced FIMI iOS FD flight-log envelopes."""

from collections.abc import Iterator

from .android_crypto import (
    DecodedFrame,
    FlightLogDecodeError,
    UndecodedFrame,
    _decode_fd_log,
    _no_cancel,
    _validate_payload as _validate_shared_payload,
    format_key as _shared_format_key,
)


__all__ = ("DecodedFrame", "FlightLogDecodeError", "decode_log", "format_key")
_SUPPORTED_KINDS = frozenset({"playback", "setting", "fc", "relay", "ar1002"})


def _kind(name: str) -> str:
    kind = name.removeprefix(".").casefold()
    if kind not in _SUPPORTED_KINDS:
        raise ValueError("Unsupported iOS FIMI flight-log format.")
    return kind


def format_key(kind: str) -> bytes:
    """Select the recorder or logger constant confirmed by the iOS receipts."""
    kind = _kind(kind)
    # The two constants match the Android APK bytes. iOS AR1002 uses the
    # logger constant for the same record family as setting, FC, and relay.
    return _shared_format_key("playback" if kind == "playback" else "setting")


def _validate_payload(kind, payload):
    if kind == "ar1002":
        return len(payload) == 52 and payload.startswith(b"\xff\x5a")
    return _validate_shared_payload(kind, payload)


def decode_log(stream, kind, *, key, check_cancel=_no_cancel, recover=False) -> Iterator[DecodedFrame | UndecodedFrame]:
    """Yield verified iOS plaintext envelopes with their original byte ranges."""
    yield from _decode_fd_log(stream, _kind(kind), key, check_cancel, _validate_payload,
                              platform="iOS", recover=recover)
