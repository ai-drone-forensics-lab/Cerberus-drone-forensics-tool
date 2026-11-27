"""Read acquired-media identity from verified file roles and bounded signatures."""

import re

from cerberus_engine.parsing.errors import fail
from cerberus_engine.parsing.models import ReadRecord
from cerberus_engine.plugin_runtime.contracts import ExtractionDefinition
from .common import field, profile


def _role(path, platform):
    if platform == "aircraft":
        parts = tuple(part for part in path.split("/") if part)
        if len(parts) >= 2 and re.fullmatch(r"sd[a-z]", parts[0]) and re.fullmatch(r"p[0-9]+(?:_[^/]+)?", parts[1]):
            parts = parts[2:]
        if len(parts) == 1 and re.fullmatch(r"HOVER_X1PRO_[0-9]+\.mp4", parts[0], re.IGNORECASE):
            return "acquired_video"
        if len(parts) == 2 and parts[0] == ".mediathumb" and re.fullmatch(
                r"HOVER_X1PRO_[0-9]+_still\.[^/]+", parts[1], re.IGNORECASE):
            return "acquired_thumbnail"
    if platform == "android":
        if not re.search(r"(?:^|/)(?:data/user/0|storage/emulated/0/Android/data)/com\.zerozerorobotics\.hover/", path):
            return None
        if re.search(r"(?:^|/)cache/thumb/HOVER[^/]*$", path):
            return "acquired_thumbnail"
        if re.search(r"(?:^|/)files/preview_image_log/[^/]+$", path):
            return "acquired_preview"
    if platform == "ios" and re.search(r"(?:^|/)Library/LastFrame/(?:[^/]+/)*[^/]+$", path):
        return "acquired_last_frame"
    return None


def _signature(data, total_size):
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if len(data) >= 16 and data[4:8] == b"ftyp":
        size = int.from_bytes(data[:4], "big")
        brands = {data[8:12], *(data[index:index + 4] for index in range(16, min(size, len(data)), 4))}
        if 16 <= size <= total_size and brands & {b"isom", b"iso2", b"mp41", b"mp42", b"avc1", b"hvc1", b"dash"}:
            return "video/mp4"
    return None


def decode_media(source):
    path = source.context.logical_path
    platform = source.context.profile_key.split(".")[2]
    role = _role(path, platform)
    if role is None:
        raise fail("UNSUPPORTED_FORMAT", "The file is outside the acquired HOVER media roles.", "plugin.hover.media")
    header = source.read_range(0, min(256, source.size))
    mime = _signature(header, source.size)
    if mime is None:
        raise fail("UNSUPPORTED_FORMAT", "The acquired media signature is not supported.", "plugin.hover.media")
    locator = {"kind": "byte_range", "byte_offset": 0, "byte_length": len(header)}
    metadata = {"kind": "file_metadata", "attribute": "logical_path"}
    name = path.rsplit("/", 1)[-1]
    yield ReadRecord((
        field("__parsed.acquired_media_path", path, metadata),
        field("__parsed.acquired_media_name", name, metadata),
        field("__parsed.acquired_media_type", mime, locator,
              context={"extension": name.rsplit(".", 1)[-1] if "." in name else None}),
        field("__parsed.record_role", "media_metadata", metadata),
    ), locator, record_kind="input_metadata", context={"structure": {"media_role": role}})


def get_profiles():
    return tuple(profile(platform, "acquired_media", (
        ExtractionDefinition("primary", "decoder-v1", "input_metadata", file_decoder=decode_media),
    )) for platform in ("aircraft", "android", "ios"))
