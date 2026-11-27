"""Detect Atom2 aircraft settings and link metadata."""

import re
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, BinaryIO

from .catalog_types import Artifact
from .models import DetectionContext, FormatProbe

if TYPE_CHECKING:
    from ..persistence.detection_store import InventoryFile


_TEXT_LIMIT = 64 * 1024
_AIRCRAFT = ("aircraft",)


def _setting_check(pattern: str, basis: str) -> Callable[[BinaryIO, Path], FormatProbe]:
    match = re.compile(pattern, re.MULTILINE)

    def check(stream: BinaryIO, _path: Path) -> FormatProbe:
        sample = stream.read(_TEXT_LIMIT + 1)
        limited = len(sample) > _TEXT_LIMIT
        details = {"sampled_bytes": len(sample), "sample_limited": limited}
        if limited:
            return FormatProbe(None, None, "unknown", "The aircraft setting exceeds the sample limit.", details=details)
        try:
            text = sample.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = ""
        printable = all(char.isprintable() or char in "\r\n\t" for char in text)
        if not printable or match.search(text) is None:
            return FormatProbe(None, None, "unknown", "The expected aircraft setting was not found.", details=details)
        return FormatProbe("text", None, "identified", basis, details=details)

    return check


def _index_scope(context: DetectionContext, probe: FormatProbe) -> FormatProbe:
    member = context.original_path.replace("\\", "/").lstrip("/")
    if PurePosixPath(member).parts != ("last_index",):
        return FormatProbe(None, None, "unknown", "LastIndex is outside the data root.", details=probe.details)
    return probe


def _symlink_check(entry: "InventoryFile") -> FormatProbe:
    target = entry.link_target
    if entry.entry_type not in {"symlink", "link"} or not target or "\0" in target:
        return FormatProbe(None, None, "unknown", "No registered symbolic link target was found.")
    return FormatProbe("symlink", None, "identified", "The symbolic link target is recorded in evidence metadata.",
                       details={"link_target": target})


def _raw_byte_check(stream: BinaryIO, _path: Path) -> FormatProbe:
    if not stream.read(1):
        return FormatProbe(None, None, "unknown", "No byte was found at offset zero.")
    return FormatProbe("binary", None, "identified", "Found a byte at offset zero.")


ARTIFACTS = (
    Artifact(
        "POT19",
        paths=("config/wifi/hostapd_2.4g.conf", "config/wifi/hostapd_5g.conf", "config/wifi/hostapd_rid.conf"),
        kind="text",
        check=_setting_check(r"^ssid=", "Found an SSID setting line."),
        platform_hints=_AIRCRAFT,
    ),
    Artifact(
        "POT20",
        paths=("last_index",),
        kind="text",
        check=_setting_check(r"\ALastIndex=[0-9]+;(?:\r?\n)?\Z", "Found a LastIndex setting."),
        context_check=_index_scope,
        platform_hints=_AIRCRAFT,
    ),
    Artifact(
        "POT21",
        paths=("config/cellphone_id", "config/token", "config/wifi/country_code.txt", "upgrading/big_pack_md5",
               "upgrading/big_pack_version", "etc/fs-version"),
        kind="text",
        check=_setting_check(r"\S", "Found a non-empty aircraft setting."),
        platform_hints=_AIRCRAFT,
    ),
    Artifact(
        "POT22",
        paths=("config/rid",),
        kind="symlink",
        entry_types=("symlink", "link"),
        entry_check=_symlink_check,
        platform_hints=_AIRCRAFT,
    ),
    Artifact(
        "POT23",
        paths=("upgrading/dev_id/esc",),
        kind="binary",
        check=_raw_byte_check,
        platform_hints=_AIRCRAFT,
    ),
)
