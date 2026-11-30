"""Select Mavic FLY sessions using the acquisition's explicit sortie manifest."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path, PurePosixPath
from typing import Iterable

from plugins.dji.evidence.registrar import (
    InventoryFile, TargetCandidate, TargetMember, _work_file,
)


_DAT = re.compile(r"FLY(?P<number>\d+)\.DAT(?:\.(?P<segment>\d+))?", re.IGNORECASE)
_INFO = re.compile(r"info\d+\.json", re.IGNORECASE)
_NAV = (
    (re.compile(r"navi_config\.vc", re.IGNORECASE), "navi_config"),
    (re.compile(r"navi_viewer_data\.bin\.\d+", re.IGNORECASE), "navi_viewer"),
    (re.compile(r"navi_tracking_info\.txt", re.IGNORECASE), "navi_tracking"),
    (re.compile(r"target_manager\.log", re.IGNORECASE), "target_manager"),
)
_PERCEPTION = ((re.compile(r"vio_pose\.log", re.IGNORECASE), "vio_pose"),)


def _canonical(path: str) -> str | None:
    if (not isinstance(path, str) or not path or "\\" in path or "\x00" in path
            or ":" in path):
        return None
    parts = PurePosixPath(path.lstrip("/")).parts
    if any(part in {".", ".."} for part in path.split("/")):
        return None
    lowered = tuple(part.casefold() for part in parts)
    if "blackbox" not in lowered:
        return None
    return "/".join(lowered[lowered.index("blackbox"):])


def _ready(file: InventoryFile) -> bool:
    return (file.hash_status == "COMPUTED" and file.access_state == "READY"
            and isinstance(file.sha256, str) and len(file.sha256) == 64)


def _manifest(file: InventoryFile, workspace: Path) -> dict:
    if not _ready(file):
        raise ValueError(f"Mavic sortie manifest is not hashed and READY: {file.logical_path}")
    path = _work_file(workspace, file)
    if file.size_bytes is not None and path.stat().st_size != file.size_bytes:
        raise ValueError(f"Mavic sortie manifest size differs from inventory: {file.logical_path}")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest().lower() != file.sha256.lower():
        raise ValueError(f"Mavic sortie manifest hash differs from inventory: {file.logical_path}")
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid Mavic sortie manifest: {file.logical_path}") from exc
    if not isinstance(document, dict):
        raise ValueError(f"invalid Mavic sortie manifest: {file.logical_path}")
    return document


def _listed_paths(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(path for path in (_canonical(item) for item in value) if path)


def select_mavic_sessions(files: Iterable[InventoryFile],
                          workspace: Path) -> tuple[TargetCandidate, ...]:
    """Use infoNNN.json to attach per-sortie companions; leave global logs unassigned."""
    inventory: dict[str, InventoryFile] = {}
    for file in files:
        key = _canonical(file.logical_path)
        if key:
            if key in inventory:
                raise ValueError(f"duplicate Mavic inventory path: {file.logical_path}")
            inventory[key] = file

    dats: dict[str, list[tuple[int, InventoryFile]]] = defaultdict(list)
    for key, file in inventory.items():
        parts = key.split("/")
        if len(parts) != 3 or parts[:2] != ["blackbox", "flyctrl"]:
            continue
        match = _DAT.fullmatch(parts[-1])
        if match:
            session = f"fly{int(match.group('number')):03d}"
            segment = int(match.group("segment") or 0)
            if any(previous == segment for previous, _ in dats[session]):
                raise ValueError(f"duplicate Mavic DAT segment in {session}: {segment}")
            dats[session].append((segment, file))

    manifests: dict[str, tuple[InventoryFile, dict]] = {}
    for key, file in inventory.items():
        parts = key.split("/")
        if len(parts) != 3 or parts[:2] != ["blackbox", "info"] or not _INFO.fullmatch(parts[-1]):
            continue
        document = _manifest(file, workspace)
        entries = document.get("log")
        if not isinstance(entries, list):
            continue
        for entry in entries:
            sortie = entry.get("sortie_path") if isinstance(entry, dict) else None
            if not isinstance(sortie, dict):
                continue
            for dat_path in _listed_paths(sortie.get("flyctrl")):
                match = _DAT.fullmatch(dat_path.rsplit("/", 1)[-1])
                if not match or not dat_path.startswith("blackbox/flyctrl/") or dat_path not in inventory:
                    continue
                session = f"fly{int(match.group('number')):03d}"
                if session not in dats:
                    continue
                if session in manifests and manifests[session][0].file_entry_id != file.file_entry_id:
                    raise ValueError(f"multiple Mavic manifests claim {session}")
                manifests[session] = (file, sortie)

    candidates = []
    for session in sorted(dats):
        segments = sorted(dats[session], key=lambda item: (item[0], item[1].logical_path))
        members = [TargetMember(file, "representative" if index == 0 else "dat", True)
                   for index, (_, file) in enumerate(segments)]
        excluded = []
        if session in manifests:
            info, sortie = manifests[session]
            if _ready(info):
                members.append(TargetMember(info, "info", False))
            for field, patterns in (("navigation", _NAV), ("perception", _PERCEPTION)):
                for prefix in _listed_paths(sortie.get(field)):
                    prefix = prefix.rstrip("/") + "/"
                    for key, file in sorted(inventory.items()):
                        if not key.startswith(prefix) or "/" in key[len(prefix):]:
                            continue
                        name = key[len(prefix):]
                        role = next((role for expression, role in patterns
                                     if expression.fullmatch(name)), None)
                        if role is None:
                            continue
                        if _ready(file):
                            members.append(TargetMember(file, role, False))
                        else:
                            excluded.append(file.logical_path)
        candidates.append(TargetCandidate(session, tuple(members), tuple(sorted(excluded))))
    return tuple(candidates)
