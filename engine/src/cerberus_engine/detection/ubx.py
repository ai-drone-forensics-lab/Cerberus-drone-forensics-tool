"""Detect UBX NAV-PVT artifact candidates."""

from pathlib import PurePosixPath
from typing import BinaryIO

from .models import DetectionRule, FormatProbe, MatchStage


# u-blox UBXDOC-304424225-21635, sections 3.2, 3.4, and 3.14.12.
_SYNC = b"\xb5\x62"
_NAV_PVT_HEADER = _SYNC + b"\x01\x07"
_HEADER_SIZE = 6
_CHECKSUM_SIZE = 2
_NAV_PVT_SIZE = 92
_SAMPLE_LIMIT = 256 * 1024


def match_candidate(original_path: str, parent_paths: tuple[str, ...]) -> MatchStage | tuple[MatchStage, ...] | None:
    name = PurePosixPath(original_path.replace("\\", "/")).name.casefold()
    if not name.endswith(".ubx"):
        return None
    if name != "gps_log.ubx":
        return "S2"

    for parent_path in parent_paths:
        parent = PurePosixPath(parent_path.replace("\\", "/"))
        if (
            len(parent.parts) >= 2 and ".." not in parent.parts
            and parent.parts[-2].casefold() == "remote_fly" and parent.suffix.casefold() == ".zip"
        ):
            return ("S1", "S2")
    return "S2"


def _checksum_matches(sample: bytes, offset: int, end: int) -> bool:
    # UBX checksum covers the class, message ID, length, and payload.
    checksum_a = checksum_b = 0
    for value in memoryview(sample)[offset + len(_SYNC):end - _CHECKSUM_SIZE]:
        checksum_a = (checksum_a + value) & 0xff
        checksum_b = (checksum_b + checksum_a) & 0xff
    return sample[end - _CHECKSUM_SIZE:end] == bytes((checksum_a, checksum_b))


def probe_format(stream: BinaryIO) -> FormatProbe:
    sample = stream.read(_SAMPLE_LIMIT + 1)
    limited = len(sample) > _SAMPLE_LIMIT
    sample = sample[:_SAMPLE_LIMIT]
    details = {"sampled_bytes": len(sample), "sample_limit_reached": limited}
    checksum_budget = 2 * len(sample)
    unsupported: tuple[int, int] | None = None
    invalid: tuple[int, str] | None = None
    cursor = 0

    while (offset := sample.find(_SYNC, cursor)) >= 0:
        cursor = offset + len(_SYNC)
        nav_pvt = sample.startswith(_NAV_PVT_HEADER, offset)
        header_end = offset + _HEADER_SIZE
        if header_end > len(sample):
            if nav_pvt and not limited and invalid is None:
                invalid = offset, "The NAV-PVT header is truncated."
            break

        payload_size = int.from_bytes(sample[offset + 4:header_end], "little")
        end = header_end + payload_size + _CHECKSUM_SIZE
        nav_pvt_data = nav_pvt and payload_size > 0
        if end > len(sample):
            if nav_pvt_data and not limited and invalid is None:
                invalid = offset, "The NAV-PVT frame ends before its declared payload and checksum."
            continue

        # Cap checksum work for overlapping sync candidates.
        checksum_budget -= end - cursor - _CHECKSUM_SIZE
        if checksum_budget < 0:
            details["checksum_budget_exhausted"] = True
            break
        if not _checksum_matches(sample, offset, end):
            if nav_pvt_data and invalid is None:
                invalid = offset, "The NAV-PVT frame checksum does not match."
            continue
        cursor = end

        if not nav_pvt_data:
            continue
        if payload_size == _NAV_PVT_SIZE:
            return FormatProbe(
                format="ubx", version="NAV-PVT-92", status="identified",
                basis="Found a checksum-valid UBX NAV-PVT frame with a 92-byte payload.",
                details={**details, "frame_offset": offset, "payload_length": payload_size},
            )
        if unsupported is None:
            unsupported = offset, payload_size

    if unsupported is not None:
        offset, payload_size = unsupported
        return FormatProbe(
            format="ubx", version=f"NAV-PVT-{payload_size}", status="unsupported",
            basis="Found a checksum-valid UBX NAV-PVT frame with an unsupported payload length.",
            details={**details, "frame_offset": offset, "payload_length": payload_size},
        )
    if invalid is not None:
        offset, basis = invalid
        return FormatProbe(
            format=None, version=None, status="invalid", basis=basis,
            details={**details, "frame_offset": offset},
        )
    return FormatProbe(
        format=None, version=None, status="unknown",
        basis="No NAV-PVT frame was confirmed in the sample.", details=details,
    )


UBX_NAV_PVT_RULE = DetectionRule(
    key="ubx.nav_pvt",
    match=match_candidate,
    probe=lambda stream, _path: probe_format(stream),
    signature=lambda prefix: _NAV_PVT_HEADER in prefix,
    signature_may_occur_later=True,
    platform_hints=("aircraft",),
)
