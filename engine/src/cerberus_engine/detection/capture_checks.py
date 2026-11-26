"""Check capture media roles and externally processed text."""

import re
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

from .catalog_probes import media_format
from .metadata_checks import _path_parts, app_container_context, settings_check
from .models import DetectionContext, FormatProbe
from .recording_media_checks import probe_iso_media, probe_jpeg

if TYPE_CHECKING:
    from ..persistence.detection_store import InventoryFile


_PREFIX = re.compile(rb"^[ \t]*\[(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]:[0-9]{3}\][ \t]+(.+)$", re.M)
_CAMERA_EVENT = re.compile(rb"\bQuick[ \t]+Shot\b|\buav_mode\b[ \t]*[:=][ \t]*[A-Za-z0-9_-]+", re.I)
_MAX_TEXT = 256 * 1024
_CAPTURE_NAME = re.compile(r"hover_x1pro_[0-9]+\.mp4", re.I)
_THUMBNAIL_NAME = re.compile(r"hover_x1pro_[0-9]+_still\.jpe?g", re.I)
_IMAGE_MIME = {"jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp"}
_HOVER_CONTAINER = app_container_context("com.zerozerorobotics.hover")
_HOVER_IDENTITY = settings_check(key_delimiter="=", required_keys=("hover", "board"))


def camera_plaintext_check(stream: BinaryIO, _path: Path) -> FormatProbe:
    sample = stream.read(_MAX_TEXT + 1)
    limited = len(sample) > _MAX_TEXT
    if limited:
        sample = sample[:sample.rfind(b"\n", 0, _MAX_TEXT) + 1]
    if not sample or b"\0" in sample:
        return FormatProbe(None, None, "unknown", "No complete camera plaintext record was found.")
    try:
        sample.decode("utf-8-sig")
    except UnicodeDecodeError:
        return FormatProbe(None, None, "unknown", "The sample is not valid UTF-8 plaintext.")
    text = sample.removeprefix(b"\xef\xbb\xbf")
    for record in _PREFIX.finditer(text):
        if _CAMERA_EVENT.search(record[1]):
            return FormatProbe("text", None, "identified", "A bounded timestamped camera event was observed.", details={
                "sample_limited": limited, "record_offset": record.start() + len(sample) - len(text),
            })
    return FormatProbe(None, None, "unknown", "No timestamped Quick Shot or uav_mode record was found.")


def camera_plaintext_context(platform: str, original_path: re.Pattern[str]) -> Callable[[DetectionContext, FormatProbe], FormatProbe]:
    def verify(context: DetectionContext, probe: FormatProbe) -> FormatProbe:
        if probe.status == "unknown":
            if original_path.search(context.original_path.replace("\\", "/")):
                return replace(probe, status="pending", basis="The original candidate has no verified camera plaintext.",
                               details={**probe.details, "hold_kind": "input_evidence"})
            return probe
        matches = [link for link in context.original_links if link.get("original_input_role") == platform
                   and original_path.search(str(link.get("original_path", "")).replace("\\", "/"))]
        if not matches:
            return replace(probe, status="pending", basis="The plaintext is missing a verified original camera-log link.",
                           details={**probe.details, "hold_kind": "missing_processing_provenance",
                                    "condition_structure_match": not context.original_links})
        return replace(probe, confirmed_platform=platform, details={**probe.details, "matching_originals": matches})

    return verify


def capture_media_check(stream: BinaryIO, path: Path) -> FormatProbe:
    prefix = stream.read(32)
    stream.seek(0)
    kind = media_format(prefix)
    if kind == "jpeg":
        return probe_jpeg(stream, path)
    if kind == "mp4":
        return probe_iso_media(stream, path, mp4_only=True)
    if kind == "png" and len(prefix) >= 29 and prefix[8:16] == b"\0\0\0\rIHDR" and all(
        int.from_bytes(prefix[offset:offset + 4], "big") for offset in (16, 20)
    ):
        return FormatProbe("png", None, "identified", "The PNG signature and IHDR dimensions match.")
    if kind == "webp" and prefix[12:16] in {b"VP8 ", b"VP8L", b"VP8X"} and len(prefix) >= 20:
        riff_size = int.from_bytes(prefix[4:8], "little") + 8
        chunk_size = int.from_bytes(prefix[16:20], "little")
        if chunk_size > 0 and 20 + chunk_size + (chunk_size % 2) <= riff_size <= stream.seek(0, 2):
            return FormatProbe("webp", None, "identified", "The WebP RIFF and first image chunk fit.")
    return FormatProbe(None, None, "unknown", "No supported capture-media header was verified.")


def capture_role(context: DetectionContext, probe: FormatProbe) -> FormatProbe:
    parts = context.original_path.replace("\\", "/").casefold().strip("/").split("/")
    platform = context.input_source_metadata.get("input_role")
    if platform == "aircraft" and context.input_source_metadata.get("input_format") == "img":
        file = context.inventory.files.get(context.file_id)
        parts = list(_image_member_path(context, file) or ()) if file is not None else []
    name = parts[-1] if parts else ""
    mime = _IMAGE_MIME.get(probe.format)
    role = None
    if platform == "aircraft" and len(parts) == 1 and _CAPTURE_NAME.fullmatch(name) and probe.format == "mp4":
        role, mime = "acquired_media_file", "video/mp4"
    elif platform == "aircraft" and len(parts) == 2 and parts[0] == ".mediathumb" and _THUMBNAIL_NAME.fullmatch(name) and mime:
        role = "acquired_thumbnail"
    elif platform == "android" and "com.zerozerorobotics.hover" in parts and mime:
        if parts[-4:-1] == ["cache", "thumb", "hover"]:
            role = "acquired_thumbnail"
        elif parts[-3:-1] == ["files", "preview_image_log"]:
            role = "acquired_preview_frame"
    elif platform == "ios" and parts[-3:-1] == ["library", "lastframe"] and mime:
        scoped = _HOVER_CONTAINER(context, probe)
        if scoped.status == "identified":
            role, probe = "acquired_preview_frame", scoped
    if role is None:
        return replace(probe, status="pending", basis="The media header matches, but the acquisition role is unverified.",
                       details={**probe.details, "condition_structure_match": False, "hold_kind": "input_evidence"})
    return replace(probe, basis="The media header matches its registered acquisition location and role.",
                   details={**probe.details, "mime": mime, "media_role": role, "format_variant": platform})


def _registered_ancestors(context: DetectionContext, file: "InventoryFile") -> Iterator["InventoryFile"]:
    seen = {file.file_id}
    while file.parent_id is not None and file.parent_id not in seen:
        parent = context.inventory.files.get(file.parent_id)
        if parent is None:
            return
        yield parent
        seen.add(parent.file_id)
        file = parent


def _image_member_path(context: DetectionContext, file: "InventoryFile") -> tuple[str, ...] | None:
    locator = file.metadata
    volume = locator.get("volume_number")
    internal = locator.get("internal_path")
    if (context.input_source_metadata.get("input_format") != "img" or locator.get("backend") != "dfvfs"
            or type(volume) is not int or volume < 1 or not isinstance(internal, str)):
        return None
    volume_name = f"volume-{volume:04d}"
    path = _path_parts(internal)
    if not path or _path_parts(file.original_path) != (volume_name, *path):
        return None
    if any(
        parent.entry_type == "directory" and parent.original_path.casefold() == volume_name
        and parent.metadata.get("backend") == "dfvfs" and parent.metadata.get("filesystem_root") is True
        and parent.metadata.get("volume_number") == volume
        for parent in _registered_ancestors(context, file)
    ):
        return path
    return None


def _hover_identity_file(context: DetectionContext, file: "InventoryFile") -> "InventoryFile | None":
    original_parts = _path_parts(file.original_path)
    image = _image_member_path(context, file) is not None
    container = next((parent.file_id for parent in _registered_ancestors(context, file) if parent.entry_type == "file"), None)
    markers = []
    for item in context.inventory.files.values():
        if item.entry_type != "file" or _path_parts(item.original_path)[-2:] != ("persist", "hover.sn"):
            continue
        if image:
            if _image_member_path(context, item) == ("persist", "hover.sn"):
                markers.append(item)
            continue
        scope = _path_parts(item.original_path)[:-2]
        if original_parts[:len(scope)] != scope:
            continue
        marker_container = next(
            (parent.file_id for parent in _registered_ancestors(context, item) if parent.entry_type == "file"), None,
        )
        if marker_container == container:
            markers.append(item)
    if len(markers) != 1:
        return None
    marker = markers[0]
    try:
        marker_path = context.resolve_related(marker.file_id)
        with marker_path.open("rb") as stream:
            result = _HOVER_IDENTITY(stream, marker_path)
    except (OSError, ValueError):
        return None
    return marker if result.status == "identified" else None


def hover_csv_acquisition(*, media_trajectory: bool = False) -> Callable[[DetectionContext, FormatProbe], FormatProbe]:
    """Verify the CSV's registered Hover aircraft provenance."""
    def confirm(context: DetectionContext, probe: FormatProbe) -> FormatProbe:
        file = context.inventory.files.get(context.file_id)
        if file is not None and context.input_source_metadata.get("input_role") == "aircraft":
            image_path = _image_member_path(context, file)
            if media_trajectory and image_path and len(image_path) > 2 and image_path[:2] == (".hover", "trajectory"):
                return replace(probe, confirmed_platform="aircraft",
                               details={**probe.details, "acquisition_scope": "registered_hover_trajectory_volume",
                                        "volume_number": file.metadata["volume_number"]})
            marker = _hover_identity_file(context, file)
            if marker is not None:
                return replace(probe, confirmed_platform="aircraft",
                               details={**probe.details, "acquisition_scope": "verified_hover_identity",
                                        "hover_identity_file_id": str(marker.file_id)})
        return replace(probe, status="pending",
                       basis="The CSV structure matches, but its Hover aircraft acquisition was not verified.",
                       details={**probe.details, "hold_kind": "input_evidence", "condition_structure_match": True})

    return confirm
