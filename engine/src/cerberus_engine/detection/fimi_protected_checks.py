"""Verify a bounded sample of protected FIMI mobile log records."""

from collections.abc import Callable
from io import BytesIO
from itertools import islice
from pathlib import Path
from typing import BinaryIO

from ..formats import fimi_fd
from .models import FormatProbe
from .recording_checks import settings_probe

_MAX_SAMPLE_BYTES = 64 * 1024
_MAX_SAMPLE_FRAMES = 8
_PLAYBACK_MINIMUM_BYTES = {
    b"\x0e\x05": 23,
    b"\x0c\x01": 33,
    b"\x0c\x02": 50,
    b"\x0c\x03": 21,
    b"\x0c\x04": 36,
    b"\x0c\x06": 36,
    b"\x0b\x02": 28,
    b"\x0b\x12": 21,
}
_PLAYBACK_FIXED_MESSAGES = frozenset({b"\x0e\x05", b"\x0b\x12"})
_FORMAT_VERSIONS = {"android": "fd-block-v44", "ios": "fd-block-ios-1"}
_SETTINGS_KEYS = {
    "android": ("data.gpsTimestamp", "startupTime", "time"),
    "ios": ("gpsTimestamp", "startupTime"),
}


def _playback_shape(frame: bytes) -> bool:
    message = frame[24:26]
    minimum = _PLAYBACK_MINIMUM_BYTES.get(message)
    body_length = len(frame) - 8
    return (minimum is not None and body_length >= minimum
            and (message not in _PLAYBACK_FIXED_MESSAGES or body_length == minimum))


class _SampleLimitReached(Exception):
    pass


class _SampleReader:
    def __init__(self, stream: BinaryIO, size: int):
        self.stream = stream
        self.limited = size > _MAX_SAMPLE_BYTES
        self.bytes_read = 0
        self.short_read = False

    def read(self, size: int) -> bytes:
        if self.limited and self.bytes_read + size > _MAX_SAMPLE_BYTES:
            raise _SampleLimitReached
        data = self.stream.read(size)
        self.bytes_read += len(data)
        self.short_read = len(data) != size
        return data


def protected_log_probe(platform: str, kind: str) -> Callable[[BinaryIO, Path], FormatProbe]:
    """Verify the wire format; the catalog checks the acquisition independently."""
    version = _FORMAT_VERSIONS[platform]
    if kind not in {"playback", "relay", "fc", "setting"}:
        raise ValueError(f"Unsupported protected FIMI log probe: {kind}")
    check_settings = settings_probe(*_SETTINGS_KEYS[platform]) if kind == "setting" else None

    def probe(stream: BinaryIO, path: Path) -> FormatProbe:
        size = stream.seek(0, 2)
        stream.seek(0)
        if stream.read(1) != b"\xfd":
            basis = "The mobile log is empty." if not size else "No outer FD record was found."
            return FormatProbe(None, None, "unknown", basis, details={"condition_structure_match": False})
        stream.seek(0)
        sample = _SampleReader(stream, size)
        verified = []
        stop = None
        failure = None
        try:
            frames = fimi_fd.decode_log(sample, kind, platform=platform, key=fimi_fd.format_key(platform, kind))
            for frame in islice(frames, _MAX_SAMPLE_FRAMES):
                if frame.passthrough:
                    continue
                if kind == "playback" and not _playback_shape(frame.decoded_bytes):
                    continue
                if check_settings is not None:
                    settings = check_settings(BytesIO(frame.decoded_bytes), path)
                    if settings.status != "identified":
                        continue
                verified.append({"offset": frame.original_offset, "length": frame.original_length})
        except _SampleLimitReached:
            stop = "byte_limit"
        except fimi_fd.FlightLogDecodeError as error:
            stop = "truncated_record" if sample.short_read else "record_not_verified"
            failure = {"record_index": error.record_index, "offset": error.offset}
        except ImportError:
            return FormatProbe("binary", None, "pending", "The protected mobile log decoder is unavailable.",
                               details={"hold_kind": "protected_decoder_unavailable",
                                        "condition_structure_match": False})

        details = {
            "condition_structure_match": bool(verified),
            "checked_until": sample.bytes_read,
            "sample_limited": stop == "byte_limit" or (stop is None and sample.bytes_read < size),
            "verified_record_ranges": verified,
        }
        if failure is not None:
            details["unverified_record"] = {**failure, "reason": stop}
            if stop == "truncated_record":
                return FormatProbe("binary", None, "invalid", "An outer FD record is truncated.", details=details)
            return FormatProbe(None, None, "unknown", "A sampled FD record failed protected validation.",
                               details=details)
        if verified:
            details.update(native_log_kind=kind, protection_state="confirmed")
            return FormatProbe("binary", version, "identified",
                               "Sampled protected records decode to a supported message layout.", details=details)
        return FormatProbe(None, None, "unknown", "No supported protected message was verified.", details=details)

    return probe


def protected_additional_log_probe(platform: str) -> Callable[[BinaryIO, Path], FormatProbe]:
    probes = {f".{kind}": protected_log_probe(platform, kind) for kind in ("fc", "relay")}

    def probe(stream: BinaryIO, path: Path) -> FormatProbe:
        check = probes.get(path.suffix.casefold())
        if check is None:
            return FormatProbe(None, None, "unknown", "No supported additional log type was specified.",
                               details={"condition_structure_match": False})
        return check(stream, path)

    return probe
