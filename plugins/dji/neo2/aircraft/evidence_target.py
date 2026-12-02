"""Interpret Evidence target file roles for one NEO2 aircraft session."""

from __future__ import annotations

from collections.abc import Mapping

from plugins.dji.evidence.reader import EvidenceTarget
from plugins.dji.models import EvidenceFileRef

from .records import AircraftSessionTarget


_ROLES = {
    "representative": "dat", "dat": "dat", "fly_dat": "dat",
    "aircraft_dat": "dat", "cam_log": "camera", "camera": "camera",
    "system_log": "system", "system": "system",
    "focus_track_log": "focus_track", "focus_track": "focus_track",
    "target_manager_log": "target_manager", "target_manager": "target_manager",
    "fl_motion_log": "fl_motion", "fl_motion": "fl_motion",
    "vp_log": "vp", "vp": "vp",
    "unrd_info": "unrd", "unrd": "unrd",
    "export_list_json": "export_list", "export_list": "export_list",
    "edcf_db": "edcf", "edcf": "edcf",
    "srt": "srt", "subtitle": "srt",
    "media": "media", "mp4": "media", "image": "media",
}


def build_target(target: EvidenceTarget,
                 files: Mapping[str, EvidenceFileRef]) -> AircraftSessionTarget:
    dat: list[EvidenceFileRef] = []
    srt: list[EvidenceFileRef] = []
    media: list[EvidenceFileRef] = []
    companions: dict[str, EvidenceFileRef] = {}
    for member in target.files:
        role = _ROLES.get(member.role.strip().lower().replace("-", "_"))
        if role is None:
            raise ValueError(f"unsupported NEO2 aircraft file role: {member.role}")
        ref = files[str(member.file_entry_id)]
        if role == "dat":
            dat.append(ref)
        elif role == "srt":
            srt.append(ref)
        elif role == "media":
            media.append(ref)
        elif role in companions:
            raise ValueError(f"NEO2 target has multiple {role} companions")
        else:
            companions[role] = ref
    if not dat:
        raise ValueError("NEO2 target has no representative DAT")
    return AircraftSessionTarget(
        session_id=str(target.target_id),
        dat_files=tuple(sorted(dat, key=lambda ref: ref.logical_name or "")),
        cam_log=companions.get("camera"), system_log=companions.get("system"),
        focus_track_log=companions.get("focus_track"),
        target_manager_log=companions.get("target_manager"),
        fl_motion_log=companions.get("fl_motion"),
        vp_log=companions.get("vp"), unrd_info=companions.get("unrd"),
        export_list_json=companions.get("export_list"), edcf_db=companions.get("edcf"),
        srt_files=tuple(sorted(srt, key=lambda ref: ref.logical_name or "")),
        media_files=tuple(sorted(media, key=lambda ref: ref.logical_name or "")),
    )
