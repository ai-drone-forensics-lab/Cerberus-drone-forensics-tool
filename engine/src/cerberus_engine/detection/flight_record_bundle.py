"""Verify registered FlightRecord intermediate bundles."""

import hashlib
import json
import re
from collections import Counter
from dataclasses import replace
from pathlib import PurePosixPath, PureWindowsPath

from ..evidence.readers import _open_local
from .metadata_checks import _unique_json_object
from .models import DetectionContext, FormatProbe


_PACKAGE_FORMAT = "CERBERUS-DJI-FR-DECRYPTED/1"
_DATA_FORMAT = "dji_flightrecord_intermediate"
_MAX_MANIFEST_BYTES = 1024 * 1024
_MAX_INDEX_BYTES = 16 * 1024 * 1024
_MAX_OUTPUT_BYTES = 8 * 1024 * 1024
_MAX_RECORDS = 25_000
_DIGEST = re.compile(r"[0-9a-fA-F]{64}")
_RECORD_STATES = {"aes_plaintext", "outer_xor_decoded_inner_unverified", "encrypted_original_payload"}


class _BundleLimit(ValueError):
    pass


def _logical_path(value: str) -> PurePosixPath:
    return PurePosixPath(value.replace("\\", "/").casefold())


def _count(value: object) -> bool:
    return type(value) is int and value >= 0


def _hash(value: object) -> str | None:
    return value.casefold() if isinstance(value, str) and _DIGEST.fullmatch(value) else None


def _registered_bytes(context: DetectionContext, item, limit: int, role: str) -> bytes:
    if not _count(item.size_bytes) or item.size_bytes > limit:
        raise _BundleLimit(f"The {role} exceeds the bundle inspection limit.")
    path = context.work_path if item.file_id == context.file_id else context.resolve_related(item.file_id)
    with _open_local(path, path.lstat()) as stream:
        data = stream.read(item.size_bytes + 1)
    if len(data) != item.size_bytes or hashlib.sha256(data).hexdigest() != _hash(item.sha256):
        raise ValueError(f"The {role} does not match its registered size and SHA-256.")
    return data


def _document(context: DetectionContext, item, limit: int, role: str) -> dict:
    data = _registered_bytes(context, item, limit, role)
    try:
        value = json.loads(data, object_pairs_hook=_unique_json_object)
    except (ValueError, RecursionError) as error:
        raise ValueError(f"The {role} is not a valid JSON object.") from error
    if not isinstance(value, dict):
        raise ValueError(f"The {role} is not a valid JSON object.")
    return value


def _named(value: object, expected: str) -> bool:
    return isinstance(value, str) and value.casefold() == expected


def _manifest_rows(manifest: dict, name: str) -> list[dict]:
    entries = manifest.get("files")
    if not isinstance(entries, list):
        return []
    return [row for row in entries if isinstance(row, dict) and _named(row.get("file"), name)]


def _record_counts(data: bytes, index: dict, declared: dict) -> dict:
    start, end = index.get("recordStartOffset"), index.get("recordEndOffset")
    if not _count(start) or not _count(end) or not start < end <= len(data):
        raise ValueError("The indexed record range falls outside the bundle output.")
    trailer = index.get("trailerHex")
    trailer_offset = index.get("trailerOffset")
    if not _count(trailer_offset) or trailer_offset != end or not isinstance(trailer, str) or trailer.casefold() != data[end:].hex():
        raise ValueError("The output trailer does not match the index.")

    records, count = index.get("records"), declared.get("records")
    if not isinstance(records, list) or not _count(count) or not records or len(records) != count:
        raise ValueError("The manifest record count does not match the index.")
    if len(records) > _MAX_RECORDS:
        raise _BundleLimit("The record count exceeds the bundle inspection limit.")

    offset = start
    counts = Counter()
    view = memoryview(data)
    for ordinal, row in enumerate(records):
        if not isinstance(row, dict) or type(row.get("index")) is not int or row["index"] != ordinal:
            raise ValueError("The record index is not a contiguous sequence.")
        size = row.get("outputPayloadLength")
        kind = row.get("recordType")
        state = row.get("status")
        payload = offset + 3
        if not _count(size) or size > 65535 or not _count(kind) or kind > 255 or not isinstance(state, str):
            raise ValueError(f"Invalid record metadata at index {ordinal}.")
        tail = payload + size
        frame_offset, payload_offset = row.get("outputOffset"), row.get("outputPayloadOffset")
        if (tail >= end or not _count(frame_offset) or frame_offset != offset
                or not _count(payload_offset) or payload_offset != payload
                or data[offset] != kind or int.from_bytes(view[offset + 1:payload], "little") != size or data[tail] != 255):
            raise ValueError(f"The frame at index {ordinal} does not match the indexed bounds, type or terminator.")
        if hashlib.sha256(view[payload:tail]).hexdigest() != _hash(row.get("outputPayloadSha256")):
            raise ValueError(f"The payload SHA-256 differs at index {ordinal}.")
        if state not in _RECORD_STATES:
            raise ValueError(f"Unrecognized record status at index {ordinal}.")
        counts[state] += 1
        offset = tail + 1
    expected = declared.get("counts")
    if (offset != end or not isinstance(expected, dict)
            or any(key not in _RECORD_STATES or not _count(value) for key, value in expected.items())
            or counts != Counter(expected)):
        raise ValueError("The indexed records do not cover the declared range and status counts.")
    return {
        "record_count": count,
        "record_status_counts": dict(counts),
        "record_start_offset": start,
        "record_end_offset": end,
    }


def flight_record_bundle_context(context: DetectionContext, probe: FormatProbe) -> FormatProbe:
    """Check the intermediate format, sidecars, and original link."""
    current = context.inventory.files.get(context.file_id)
    if current is None:
        return replace(probe, status="pending")
    logical = _logical_path(current.original_path)
    if not logical.name.endswith(".txt"):
        return replace(probe, status="pending")
    manifest_name = "format-manifest.json"
    index_name = logical.name.removesuffix(".txt") + ".index.json"
    siblings = {manifest_name: [], index_name: []}
    for item in context.inventory.files.values():
        if item.entry_type != "file" or item.parent_id != current.parent_id:
            continue
        path = _logical_path(item.original_path)
        if path.parent == logical.parent and path.name in siblings:
            siblings[path.name].append(item)
    manifests, indices = siblings[manifest_name], siblings[index_name]
    if not indices and len(manifests) != 1:
        return replace(probe, status="pending")

    details = dict(probe.details)
    try:
        if len(manifests) > 1 or len(indices) > 1:
            raise ValueError("Multiple manifest or index files match the bundle directory.")
        manifest = _document(context, manifests[0], _MAX_MANIFEST_BYTES, "manifest") if manifests else {}
        rows = _manifest_rows(manifest, logical.name)
        if not indices and (manifest.get("format") != _PACKAGE_FORMAT or not rows):
            return replace(probe, status="pending")
        index = _document(context, indices[0], _MAX_INDEX_BYTES, "index") if indices else {}
        if _PACKAGE_FORMAT not in (manifest.get("format"), index.get("format")):
            return replace(probe, status="pending")
        details["package_format"] = _PACKAGE_FORMAT
        if not indices or not manifests:
            details["hold_kind"] = "intermediate_bundle_incomplete"
            return replace(probe, status="pending", basis="The intermediate bundle requires both same-directory sidecars.",
                           details=details)
        if (any(doc.get("format") != _PACKAGE_FORMAT or doc.get("nativeDjiCompatible") is not False
                for doc in (manifest, index)) or len(rows) != 1 or not _named(rows[0].get("index"), index_name)
                or not _named(index.get("outputFile"), logical.name)):
            raise ValueError("The bundle manifest and index do not identify the same supported output.")
        declared = rows[0]
        data = _registered_bytes(context, current, _MAX_OUTPUT_BYTES, "output")
        if (not _count(declared.get("bytes")) or declared["bytes"] != len(data)
                or _hash(current.sha256) != _hash(declared.get("sha256"))
                or _hash(current.sha256) != _hash(index.get("outputSha256"))):
            raise ValueError("The output size or SHA-256 disagrees with the manifest or index.")
        details.update(_record_counts(data, index, declared))
    except _BundleLimit as error:
        if not indices:
            return replace(probe, status="pending")
        details.update(hold_kind="intermediate_bundle_incomplete", sample_limited=True)
        return replace(probe, status="pending", basis=str(error), details=details)
    except OSError:
        if not indices:
            return replace(probe, status="pending")
        details.update(hold_kind="intermediate_bundle_incomplete", inspection_failed=True)
        return replace(probe, status="pending", basis="A registered intermediate bundle file could not be read.",
                       details=details)
    except ValueError as error:
        if not indices:
            return replace(probe, status="pending")
        return replace(probe, status="invalid", basis=str(error),
                       details={**details, "condition_structure_match": False})

    details.update(condition_structure_match=True, manifest_file_id=str(manifests[0].file_id),
                   index_file_id=str(indices[0].file_id))
    source_sha256, source_file = _hash(index.get("sourceSha256")), index.get("sourceFile")
    declared_archive, source_member = index.get("sourceTar"), index.get("sourceMember")
    source_archive = PureWindowsPath(declared_archive).name if isinstance(declared_archive, str) else None
    lookup = context.find_original_file
    original_verified = bool(
        lookup is not None and source_sha256 and isinstance(source_file, str) and source_file.strip()
        and (declared_archive is None or bool(source_archive))
        and (source_member is None or isinstance(source_member, str) and bool(source_member.strip()))
        and bool(source_archive) == bool(source_member)
        and lookup(source_sha256, source_file, source_archive, source_member)
    )
    details["original_verified"] = original_verified
    if not original_verified:
        details["hold_kind"] = "missing_processing_provenance"
        return FormatProbe(_DATA_FORMAT, None, "pending",
                           "The intermediate bundle is verified, but its linked original was not verified.", details=details)
    details.pop("hold_kind", None)
    return FormatProbe(_DATA_FORMAT, None, "unsupported",
                       "The intermediate bundle and original link are verified. Supply an interpreted FLY02 or FLY03 export.",
                       details=details)
