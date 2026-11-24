"""Bounded structure checks for flight logs and decoded record files."""

import json
import re
from binascii import crc_hqx
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from .metadata_checks import _unique_json_object
from .models import FormatProbe


_SAMPLE_LIMIT = 256 * 1024
_JSON_BOM = b"\xef\xbb\xbf"
_JSON_SPACE = b" \t\r\n"
_LOGCAT = re.compile(
    r"^(?:\s*\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d+\s+(?:\d+\s+){0,2}[VDIWEFAS]\s+[^:]+:\s*"
    r"|\s*[VDIWEFAS]/[^:]+:\s*)"
)
_PRODUCT_SERIAL = re.compile(r"(?:get product SN:|\[SEC activate\] production sn:)\s*\S", re.IGNORECASE)
_TRACK_VARIANTS = re.compile(r"\b(?:AppMultiObjectBox95|SOT_INDEX)\b")
_PACKAGE_BLOCK = re.compile(r"^\s*Package\s+\[([^\]]+)\]")
_V3_HEADER = b"DJI_LOG_V3"
_V3_DATA_OFFSET = 0x100
_V3_FRAME_MIN_BYTES = 12
_V3_DECLARATION_TYPE = 65533
# GPS type 2096 with 72 payload bytes occurs in both families.
_V3_FLIGHT_LAYOUTS = {
    "Neo": ((12, 84), frozenset({(2104, 76), (1125, 119), (49000, 402)})),
    "Mavic Air 2": ((12, 70), frozenset({(1000, 57), (1700, 38), (20560, 35)})),
}
_V3_LAYOUT_MARKERS = frozenset(
    marker for osd, others in _V3_FLIGHT_LAYOUTS.values() for marker in (osd, *others)
)
_REFLECTED_BYTES = bytes(int(f"{byte:08b}"[::-1], 2) for byte in range(256))
_VIO_HEADERS = (b"\x55\xaa", b"\xaa\x55")


def _sample(stream: BinaryIO) -> tuple[bytes, bool]:
    data = stream.read(_SAMPLE_LIMIT + 1)
    return data[:_SAMPLE_LIMIT], len(data) > _SAMPLE_LIMIT


def _strict_json(data: bytes):
    def invalid_constant(_value):
        raise ValueError("Non-JSON constant")

    return json.loads(data, parse_constant=invalid_constant, object_pairs_hook=_unique_json_object)


def raw_flight_record_reference(_stream: BinaryIO, _path: Path) -> FormatProbe:
    return FormatProbe(
        None, None, "unknown", "Provide a supported externally decoded input linked to this FlightRecord candidate.",
        details={"hold_kind": "external_processing_required", "protection_state": "unconfirmed"},
    )


def decoded_record_signature(prefix: bytes) -> bool:
    leading = prefix.removeprefix(_JSON_BOM).lstrip(_JSON_SPACE)
    return bool(prefix) and (not leading or leading.startswith((b"{", b"[")))


def decoded_android_records(stream: BinaryIO, _path: Path) -> FormatProbe:
    sample, limited = _sample(stream)
    if limited:
        leading = sample.removeprefix(_JSON_BOM).lstrip(_JSON_SPACE)
        possible_array = not leading or leading.startswith(b"[")
        return FormatProbe(
            None, None, "unknown", "No complete decoded Android record array was confirmed.",
            details={"sample_limited": possible_array},
        )
    try:
        tree = _strict_json(sample)
    except (ValueError, RecursionError):
        tree = None
    if not isinstance(tree, list) or not tree or not all(
        isinstance(record, dict) and {"record_index", "type", "data"} <= record.keys() for record in tree
    ):
        return FormatProbe(None, None, "unknown", "No top-level array of record_index/type/data objects was confirmed.")
    return FormatProbe("json", None, "pending", "The record envelope matches; the supported data leaf structure is unspecified.",
                       details={"condition_structure_match": True, "sampled_records": len(tree),
                                "hold_kind": "condition_unspecified"})


def decoded_ios_record(line: bytes) -> dict | None:
    try:
        record = _strict_json(line)
    except (ValueError, RecursionError):
        return None
    if isinstance(record, dict) and (
        isinstance(record.get("parsedClass"), str) and bool(record["parsedClass"].strip())
        and isinstance(record.get("parsed"), dict)
        and all(type(record.get(key)) is int and record[key] >= 0 for key in ("index", "offset"))
        and type(record.get("recordType")) in {str, int}
    ):
        return record
    return None


def decoded_ios_records(stream: BinaryIO, _path: Path) -> FormatProbe:
    sample, limited = _sample(stream)
    lines = sample.splitlines()
    if limited and not sample.endswith((b"\r", b"\n")):
        lines = lines[:-1]
    count = 0
    for line in lines:
        if not line.strip():
            continue
        if decoded_ios_record(line) is None:
            return FormatProbe(None, None, "unknown", "A complete line lacks the decoded object and typed source record fields.")
        count += 1
    if not count:
        return FormatProbe(None, None, "unknown", "No complete decoded JSONL records were available.",
                           details={"sample_limited": limited})
    return FormatProbe("jsonl", None, "identified", "Each sampled line has a decoded object and source record fields.",
                       details={"sampled_records": count, "sample_limited": limited})


def logcat_serial(stream: BinaryIO, _path: Path) -> FormatProbe:
    sample, limited = _sample(stream)
    try:
        lines = sample.decode("utf-8-sig").splitlines()
    except UnicodeDecodeError:
        lines = []
    if limited and lines and not sample.endswith((b"\r", b"\n")):
        lines.pop()
    for line in lines:
        prefix = _LOGCAT.match(line)
        if prefix is not None and _PRODUCT_SERIAL.search(line, prefix.end()):
            return FormatProbe("text", None, "identified", "A logcat record contains the documented product serial marker.",
                               details={"log_variant": "product_serial", "sample_limited": limited})
    return FormatProbe(None, None, "unknown", "The product serial markers did not occur in a verified logcat record.")


def camera_text_context(context, probe: FormatProbe) -> FormatProbe:
    basename = PurePosixPath(context.original_path.replace("\\", "/")).name.casefold()
    if probe.status == "unknown" and basename == "cam.log":
        return replace(probe, status="pending", basis="The camera recording message grammar is unspecified.",
                       details={**probe.details, "hold_kind": "condition_unspecified"})
    return probe


def tracking_text(stream: BinaryIO, _path: Path) -> FormatProbe:
    sample, limited = _sample(stream)
    try:
        tokens = sorted(set(_TRACK_VARIANTS.findall(sample.decode("utf-8-sig"))))
    except UnicodeDecodeError:
        tokens = []
    basis = "The focus state and target parent/index grammars are unspecified."
    return FormatProbe("text" if tokens else None, None, "pending", basis,
                       details={"condition_structure_match": bool(tokens), "matched_markers": tokens,
                                "sample_limited": limited, "hold_kind": "condition_unspecified"})


def android_installation_metadata(package: str, stream: BinaryIO, _path: Path) -> FormatProbe:
    sample, limited = _sample(stream)
    try:
        lines = sample.decode("utf-8-sig").splitlines()
    except UnicodeDecodeError:
        lines = []
    if limited and lines and not sample.endswith((b"\r", b"\n")):
        lines.pop()
    current: dict[str, str] = {}
    blocks: list[dict[str, str]] = [current]
    model_present = False
    for line in lines:
        block = _PACKAGE_BLOCK.match(line)
        if block:
            current = {"package": block[1]}
            blocks.append(current)
            continue
        key, separator, value = line.strip().partition("=")
        if not separator or not value.strip():
            continue
        if key == "ro.product.model":
            model_present = True
        elif key in {"package", "versionName", "versionCode"}:
            if key == "package" and "package" in current:
                current = {}
                blocks.append(current)
            current[key] = value
    for block in blocks:
        if block.get("package") != package:
            continue
        version_code = block.get("versionCode", "").split(maxsplit=1)
        if "versionName" in block or (version_code and re.fullmatch(r"[0-9]+", version_code[0])):
            return FormatProbe("text", None, "identified", "Package and versions occur together in an installation block.",
                               details={"metadata_role": "installed_package", "sample_limited": limited})
    if model_present:
        return FormatProbe("text", None, "identified", "An acquisition-time device model property is present.",
                           details={"metadata_role": "device_property", "sample_limited": limited})
    return FormatProbe(None, None, "unknown", "No supported device property or matching package block was confirmed.")


def dji_v3_signature(prefix: bytes) -> bool:
    return _V3_HEADER in prefix[:_V3_DATA_OFFSET]


def _reflect_crc_word(value: int) -> int:
    return (_REFLECTED_BYTES[value & 0xFF] << 8) | _REFLECTED_BYTES[value >> 8]


_V3_REFLECTED_SEED = _reflect_crc_word(0x3692)


def _v3_crc(frame: memoryview) -> int:
    # Reflect the input and result to use the high-bit-first CCITT implementation.
    return _reflect_crc_word(crc_hqx(frame.tobytes().translate(_REFLECTED_BYTES), _V3_REFLECTED_SEED))


def dji_v3_framing(family: str, stream: BinaryIO, _path: Path) -> FormatProbe:
    sample, limited = _sample(stream)
    if not dji_v3_signature(sample):
        return FormatProbe(None, None, "unknown", "No DJI_LOG_V3 header was confirmed.")

    view = memoryview(sample)
    cursor = _V3_DATA_OFFSET
    checksum_budget = 8 * len(sample)
    checksum_budget_exhausted = False
    boundary_failures = checksum_failures = verified_frames = declaration_frames = 0
    first_frame = None
    markers = set()
    while (offset := sample.find(b"\x55", cursor)) >= 0:
        cursor = offset + 1
        if offset + 3 > len(sample):
            if not limited:
                boundary_failures += 1
            break
        length = int.from_bytes(view[offset + 1:offset + 3], "little")
        end = offset + length
        if length < _V3_FRAME_MIN_BYTES:
            boundary_failures += 1
            continue
        if end > len(sample):
            if not limited:
                boundary_failures += 1
            continue
        # Cap checksum work during resynchronization.
        if length - 2 > checksum_budget:
            checksum_budget_exhausted = True
            break
        checksum_budget -= length - 2
        if _v3_crc(view[offset:end - 2]) != int.from_bytes(view[end - 2:end], "little"):
            checksum_failures += 1
            continue
        if first_frame is None:
            first_frame = (offset, length)
        verified_frames += 1
        record_type = int.from_bytes(view[offset + 4:offset + 6], "little")
        payload_bytes = length - _V3_FRAME_MIN_BYTES
        if record_type == _V3_DECLARATION_TYPE and payload_bytes:
            declaration_frames += 1
        marker = (record_type, payload_bytes)
        if marker in _V3_LAYOUT_MARKERS:
            markers.add(marker)
        cursor = end

    details = {
        "representation": "dji_log_v3",
        "condition_structure_match": False,
        "sampled_bytes": len(sample),
        "sample_limited": limited,
        "checksum_budget_exhausted": checksum_budget_exhausted,
        "verified_frame_count": verified_frames,
        "checksum_failed_candidates": checksum_failures,
        "boundary_failed_candidates": boundary_failures,
        "declaration_type_frames": declaration_frames,
        "declaration_schema_status": "unverified",
        "observed_layouts": sorted(markers),
    }
    if first_frame is None:
        status = "invalid" if not (limited or checksum_budget_exhausted) and (checksum_failures or boundary_failures) else "unknown"
        return FormatProbe("binary" if status == "invalid" else None, None, status,
                           "No complete CRC-verified DJI Log v3 frame was found in the inspected range.", details=details)
    details.update(frame_offset=first_frame[0], declared_frame_bytes=first_frame[1])

    osd_families = {name for name, (osd, _) in _V3_FLIGHT_LAYOUTS.items() if osd in markers}
    if checksum_budget_exhausted:
        basis = "CRC-verified frames were found. The checksum budget was exhausted before checking the layout evidence."
    elif len(osd_families) > 1:
        return FormatProbe("binary", None, "pending",
                           "CRC-verified frames contain conflicting Neo and Mavic Air 2 OSD layouts.", details={
                               **details, "condition_structure_match": True, "hold_kind": "conflicting_layout_evidence",
                           })
    elif not declaration_frames:
        basis = "CRC-verified frames were found. The sample lacks a CRC-verified, nonempty type 65533 record."
    else:
        observed_family = next(iter(osd_families), None)
        if observed_family is not None and markers & _V3_FLIGHT_LAYOUTS[observed_family][1]:
            details["observed_layout_family"] = observed_family
            if observed_family != family:
                return FormatProbe(None, None, "unknown", f"The sample supports the {observed_family} layout family.",
                                   details=details)
            return FormatProbe(
                "binary", None, "identified",
                f"CRC-verified {family} OSD and corroborating layouts occur with a type 65533 record.",
                details={**details, "condition_structure_match": True},
            )
        basis = "CRC-verified frames and a type 65533 record were found. The sample lacks corroborating family layouts."
    return FormatProbe("binary", None, "pending", basis, details={**details, "hold_kind": "condition_unspecified"})


def vio_signature(prefix: bytes) -> bool:
    return prefix.startswith(_VIO_HEADERS)


def vio_header(stream: BinaryIO, _path: Path) -> FormatProbe:
    sample = stream.read(50)
    if not vio_signature(sample) or len(sample) < 50:
        return FormatProbe(None, None, "unknown", "No VIO marker with enough bytes for a 48-byte payload was confirmed.")
    return FormatProbe(
        "binary", None, "pending", "The VIO marker matches; the type 151 and length field offsets are unspecified.",
        details={"condition_structure_match": True, "hold_kind": "condition_unspecified"},
    )


def nav_declaration_context(context, probe: FormatProbe) -> FormatProbe:
    inventory = context.inventory
    active = inventory.files[context.file_id]
    path = PurePosixPath(active.original_path.replace("\\", "/"))
    declaration = path.name.casefold() == "navi_config.vc"
    siblings = []
    for file in inventory.files.values():
        if file.file_id == active.file_id or file.parent_id != active.parent_id or file.entry_type != "file":
            continue
        candidate = PurePosixPath(file.original_path.replace("\\", "/"))
        if candidate.parent != path.parent:
            continue
        name_matches = (candidate.name.casefold().startswith("navi_viewer_data.bin") if declaration else
                        candidate.name.casefold() == "navi_config.vc")
        if name_matches:
            try:
                context.resolve_related(file.file_id)
            except (OSError, ValueError):
                continue
            siblings.append(str(file.file_id))
    if len(siblings) != 1:
        basis = "The matching NAV declaration or data file is missing or ambiguous in the same original session."
        hold_kind = "input_evidence"
    else:
        basis = "The NAV companion is present; the declaration and BOX_detection_flag layout are unspecified."
        hold_kind = "condition_unspecified"
    return replace(probe, status="pending", basis=basis, details={
        **probe.details, "nav_companion_candidates": siblings, "hold_kind": hold_kind,
    })
