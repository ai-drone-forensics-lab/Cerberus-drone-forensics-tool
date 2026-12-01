"""Select NEO2 DAT sessions from Evidence inventory paths without DB writes."""
# 비행 세션 별로 모든 DAT 분할 파일과 같은 세션의 동반 로그 선택

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import PurePosixPath
from typing import Iterable

from plugins.dji.evidence.registrar import InventoryFile, TargetCandidate, TargetMember


_FLIGHT_DIR = re.compile(r"flight(?P<number>\d+)", re.IGNORECASE)
_DAT_NAME = re.compile(r"FLY-(?P<flight>\d+)-(?P<segment>\d+)\.DAT", re.IGNORECASE)
_COMPANIONS = {
    ("camera", "log", "cam.log"): "cam_log",
    ("system", "system.log"): "system_log",
    ("dji_perception", "1", "focus_track.log"): "focus_track_log",
    ("dji_perception", "1", "target_manager.log"): "target_manager_log",
    ("dji_perception", "1", "fl_motion_devices.log"): "fl_motion_log",
    ("dji_perception", "1", "vp.log"): "vp_log",
    ("system", "sys_perf", "info", "unrd.info"): "unrd_info",
}
_ROLE_ORDER = {role: index for index, role in enumerate(
    (*_COMPANIONS.values(), "export_list_json", "edcf_db"))}


def _parts(path: str) -> tuple[str, ...]:
    if (not isinstance(path, str) or not path or "\\" in path or "\x00" in path
            or path.startswith("/") or ":" in path):
        return ()
    parts = PurePosixPath(path).parts
    return () if any(part in {".", ".."} for part in path.split("/")) else parts


def _session(parts: tuple[str, ...], hint: str | None):
    matches = [(index, _FLIGHT_DIR.fullmatch(part)) for index, part in enumerate(parts)]
    matches = [(index, match) for index, match in matches if match is not None]
    if matches:
        index, match = matches[-1]
        return "/".join(parts[:index + 1]), match.group("number"), parts[index + 1:]
    match = _FLIGHT_DIR.fullmatch(hint) if isinstance(hint, str) else None
    if match:
        return hint.casefold(), match.group("number"), parts
    return None, None, parts


def select_neo2_sessions(files: Iterable[InventoryFile], *,
                        source_name: str | None = None) -> tuple[TargetCandidate, ...]:
    """Group all DAT segments and known companions by explicit flight session.

    A source whose root is ``flight####`` supplies the session directory that
    Evidence logical paths omit. With no such directory, DAT names can form
    groups, but unrelated companion logs are not guessed into those groups.
    """
    dats: dict[str, list[tuple[int, InventoryFile]]] = defaultdict(list)
    companions: dict[str, dict[str, InventoryFile]] = defaultdict(dict)
    global_files: dict[str, InventoryFile] = {}
    media_files: dict[str, InventoryFile] = {}
    excluded: dict[str, list[str]] = defaultdict(list)
    for file in files:
        parts = _parts(file.logical_path)
        if not parts:
            continue
        suffix = tuple(part.casefold() for part in parts)
        if ("dcim" in suffix and PurePosixPath(suffix[-1]).suffix in {".srt", ".mp4", ".jpg", ".jpeg"}
                and file.hash_status == "COMPUTED" and file.access_state == "READY"
                and isinstance(file.sha256, str) and len(file.sha256) == 64):
            if file.logical_path in media_files:
                raise ValueError(f"duplicate NEO2 media path: {file.logical_path}")
            media_files[file.logical_path] = file
            continue
        global_role = ("export_list_json" if suffix[-3:] ==
                       ("blackbox", "info", "export_list.json") else
                       "edcf_db" if suffix[-2:] == ("misc", "neo2_edcf.db") else None)
        if global_role is not None:
            if (file.hash_status == "COMPUTED" and file.access_state == "READY"
                    and isinstance(file.sha256, str) and len(file.sha256) == 64):
                if global_role in global_files:
                    raise ValueError(f"duplicate NEO2 {global_role}: {file.logical_path}")
                global_files[global_role] = file
            continue
        session_key, flight_number, relative = _session(parts, source_name)
        lowered = tuple(part.casefold() for part in relative)
        name = _DAT_NAME.fullmatch(relative[-1]) if relative else None
        is_dat_location = len(relative) == 1 or (len(relative) == 2
                                                  and lowered[0] == "flyctrl")
        if name and is_dat_location:
            named_flight = name.group("flight")
            if flight_number is not None and int(flight_number) != int(named_flight):
                raise ValueError(f"NEO2 DAT flight number disagrees with directory: {file.logical_path}")
            key = session_key or f"fly-{int(named_flight):04d}"
            segment = int(name.group("segment"))
            if any(previous == segment for previous, _ in dats[key]):
                raise ValueError(f"duplicate NEO2 DAT segment in {key}: {segment}")
            dats[key].append((segment, file))
            continue
        role = _COMPANIONS.get(lowered)
        if role is not None and session_key is not None:
            if (file.hash_status != "COMPUTED" or file.access_state != "READY"
                    or not isinstance(file.sha256, str) or len(file.sha256) != 64):
                excluded[session_key].append(file.logical_path)
                continue
            if role in companions[session_key]:
                raise ValueError(f"duplicate NEO2 {role} in {session_key}")
            companions[session_key][role] = file

    candidates = []
    for session_key in sorted(dats):
        segments = sorted(dats[session_key], key=lambda item: (item[0], item[1].logical_path))
        members = [TargetMember(file, "representative" if index == 0 else "dat", True)
                   for index, (_, file) in enumerate(segments)]
        members.extend(TargetMember(file, role, False)
                       for role, file in sorted(companions[session_key].items(),
                                                key=lambda item: _ROLE_ORDER[item[0]]))
        # Media belong to the acquisition, not to each flight. Include them
        # once; the parser emits aircraft-global records, never a flight match.
        members.extend(TargetMember(file, role, False)
                       for role, file in sorted(global_files.items(),
                                                key=lambda item: _ROLE_ORDER[item[0]])
                       if role != "edcf_db" or not candidates)
        if not candidates:
            members.extend(TargetMember(file, "srt" if PurePosixPath(path).suffix.lower() == ".srt" else "media", False)
                           for path,file in sorted(media_files.items()))
        candidates.append(TargetCandidate(session_key, tuple(members),
                                          tuple(sorted(excluded[session_key]))))
    return tuple(candidates)
