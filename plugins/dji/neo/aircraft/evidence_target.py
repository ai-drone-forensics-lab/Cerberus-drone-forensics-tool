"""Interpret Evidence target file roles for one NEO aircraft session."""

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
    "export_list_json": "export_list", "export_list": "export_list",
    "motion_log": "motion", "motion": "motion", "fl_motion_log": "motion",
}


def build_target(target: EvidenceTarget,
                 files: Mapping[str, EvidenceFileRef]) -> AircraftSessionTarget:
    dat: list[EvidenceFileRef] = []
    companions: dict[str, EvidenceFileRef] = {}
    for member in target.files:
        role = _ROLES.get(member.role.strip().lower().replace("-", "_"))
        if role is None:
            raise ValueError(f"unsupported NEO aircraft file role: {member.role}")
        ref = files[str(member.file_entry_id)]
        if role == "dat":
            dat.append(ref)
        elif role in companions:
            raise ValueError(f"NEO target has multiple {role} companions")
        else:
            companions[role] = ref
    if not dat:
        raise ValueError("NEO target has no representative DAT")
    return AircraftSessionTarget(
        session_id=str(target.target_id),
        dat_files=tuple(sorted(dat, key=lambda ref: ref.logical_name or "")),
        cam_log=companions.get("camera"), system_log=companions.get("system"),
        focus_track_log=companions.get("focus_track"),
        target_manager_log=companions.get("target_manager"),
        export_list_json=companions.get("export_list"),
        motion_log=companions.get("motion"),
    )
