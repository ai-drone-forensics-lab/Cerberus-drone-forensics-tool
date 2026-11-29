"""Decode supported FIMI mobile FD flight-log envelopes."""

from collections.abc import Iterator
from dataclasses import dataclass, field
import json


_FC_LENGTHS = {b"\x0a\x30": 77, b"\x0a\x31": 64, b"\x0a\x32": 104}
_PLAYBACK_DATA = b"\xfd\x00"
_PLAYBACK_END = b"\xfd\x01"
_PLATFORM_NAMES = {"android": "Android", "ios": "iOS"}
_KINDS = frozenset({"playback", "setting", "fc", "relay", "ar1002"})

# Fixed format constants from com.fimi.app.x8h V1.0.44.20302/44,
# classes2.dex, c5.m constructor. These identify on-disk record formats.
_RECORDER_FORMAT_KEY = bytes.fromhex('b3a4f6e234212911')
_LOGGER_FORMAT_KEY = bytes.fromhex('b1a9c63234914957')


def _platform_name(platform: str) -> str:
    try:
        return _PLATFORM_NAMES[platform.casefold()]
    except KeyError:
        raise ValueError("Unsupported FIMI mobile platform.") from None


def _log_kind(kind: str, platform: str) -> str:
    kind = kind.removeprefix(".").casefold()
    if kind not in _KINDS:
        raise ValueError(f"Unsupported {platform} FIMI flight-log format.")
    return kind


def format_key(platform: str, kind: str) -> bytes:
    """Return the fixed format key for a supported mobile log kind."""
    platform = _platform_name(platform)
    kind = _log_kind(kind, platform)
    if kind == "playback":
        return _RECORDER_FORMAT_KEY
    if platform == "Android" and kind == "ar1002":
        return b""
    return _LOGGER_FORMAT_KEY


@dataclass(frozen=True, slots=True)
class DecodedFrame:
    original_index: int
    original_offset: int
    original_length: int
    decoded_bytes: bytes = field(repr=False)
    passthrough: bool = False


@dataclass(frozen=True, slots=True)
class UndecodedFrame:
    original_index: int
    original_offset: int
    original_length: int | None
    code: str
    message: str


class FlightLogDecodeError(ValueError):
    def __init__(self, kind, index, offset, message, *, platform="Android"):
        self.kind = kind
        self.record_index = index
        self.offset = offset
        super().__init__(f"{platform} FIMI {kind} record {index} at byte {offset}: {message}")


def _no_cancel():
    pass


def _reject_json_constant(_value):
    raise ValueError("A non-JSON constant was found.")


def _validate_payload(kind, payload):
    if kind == "playback":
        if len(payload) < 18 or payload[0] != 0xFE:
            return False
        return payload[16:18] != b"\x0e\x05" or len(payload) == 23
    if kind == "setting":
        try:
            document = json.loads(payload.decode("utf-8-sig"), parse_constant=_reject_json_constant)
        except (ValueError, RecursionError):
            return False
        return isinstance(document, dict)
    if kind == "fc":
        return _FC_LENGTHS.get(payload[:2]) == len(payload)
    if kind == "ar1002":
        return len(payload) == 52 and payload.startswith(b"\xff\x5a")
    return payload[:2] == b"\x0e\x05" and len(payload) == 19


def _decrypt_payload(cipher, encrypted):
    from cryptography.hazmat.primitives.padding import PKCS7

    decryptor = cipher.decryptor()
    unpadder = PKCS7(64).unpadder()
    padded = decryptor.update(encrypted) + decryptor.finalize()
    payload = unpadder.update(padded) + unpadder.finalize()
    padder = PKCS7(64).padder()
    encryptor = cipher.encryptor()
    padded = padder.update(payload) + padder.finalize()
    if encryptor.update(padded) + encryptor.finalize() != encrypted:
        raise ValueError("The ciphertext round trip differs.")
    return payload


def decode_log(stream, kind, *, platform, key, check_cancel=_no_cancel,
               recover=False) -> Iterator[DecodedFrame | UndecodedFrame]:
    """Yield rewritten records alongside their original byte locations.

    The caller selects the audited format key for the app and retains
    the original separately. Padding, plaintext structure, and an exact
    re-encryption check verify the transformation without authenticating the log.
    """
    platform = _platform_name(platform)
    kind = _log_kind(kind, platform)
    if platform == "Android" and kind == "ar1002":
        check_cancel()
        if stream.read(1):
            raise FlightLogDecodeError(kind, 0, 0, "only the observed empty Android AR1002 file is supported.")
        return
    yield from _decode_fd_log(stream, kind, key, check_cancel, platform=platform, recover=recover)


def _decode_fd_log(stream, kind, key, check_cancel, *, platform, recover):
    if not isinstance(key, bytes) or len(key) != 8:
        raise ValueError(f"An eight-byte {platform} FIMI format key is required.")

    from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
    from cryptography.hazmat.primitives.ciphers import Cipher, modes

    def reject(index, offset, code, message, length=None):
        error = FlightLogDecodeError(kind, index, offset, message, platform=platform)
        if not recover:
            raise error
        return UndecodedFrame(index, offset, length, code, str(error))

    cipher = Cipher(TripleDES(key * 3), modes.ECB())
    playback = kind == "playback"
    length_start = 2 if playback else 1
    prefix_size = length_start + 2
    header_size = 8 if playback else 3
    index = offset = 0
    while True:
        check_cancel()
        prefix = stream.read(prefix_size)
        if not prefix:
            return
        if len(prefix) != prefix_size:
            yield reject(index, offset, "PARSE_TRUNCATED_RECORD", "truncated FD header.")
            return
        length = int.from_bytes(prefix[length_start:], "little")
        terminal = playback and prefix[:2] == _PLAYBACK_END
        if (prefix[0] != 0xFD or (playback and prefix[:2] not in {_PLAYBACK_DATA, _PLAYBACK_END})
                or (length != 12 if terminal else length < header_size)):
            yield reject(index, offset, "PARSE_INVALID_HEADER", "invalid outer FD record boundary.")
            return

        tail = stream.read(length - prefix_size)
        if len(tail) != length - prefix_size:
            yield reject(index, offset, "PARSE_TRUNCATED_RECORD", "protected record exceeds the input.")
            return
        original = prefix + tail
        if terminal:
            has_trailing = bool(stream.read(1))
            if has_trailing and not recover:
                raise FlightLogDecodeError(kind, index, offset, "bytes follow the FD 01 terminal record.",
                                           platform=platform)
            yield DecodedFrame(index, offset, length, original, passthrough=True)
            if has_trailing:
                yield reject(index + 1, offset + length, "FIMI_TRAILING_PLAYBACK_BYTES",
                             "bytes follow the FD 01 terminal record.")
            return

        error_message = None
        encrypted = original[header_size:]
        try:
            if len(encrypted) < 8 or len(encrypted) % 8 != 0:
                raise ValueError("Invalid ciphertext block length.")
            payload = _decrypt_payload(cipher, encrypted)
        except ValueError:
            error_message = "protected payload failed validation."
        if error_message is None and not recover and not _validate_payload(kind, payload):
            error_message = "decoded payload does not match the documented format."
        if error_message:
            yield reject(index, offset, "FIMI_DECRYPTION_FAILED", error_message, length)
        else:
            decoded_length = (header_size + len(payload)).to_bytes(2, "little")
            decoded = original[:length_start] + decoded_length + original[prefix_size:header_size] + payload
            yield DecodedFrame(index, offset, length, decoded)
        index += 1
        offset += length
