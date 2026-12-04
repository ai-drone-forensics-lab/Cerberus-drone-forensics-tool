"""Interpret Evidence target file roles for one Mavic Air 2 FLY session."""

from __future__ import annotations

from collections.abc import Mapping

from plugins.dji.evidence.reader import EvidenceTarget
from plugins.dji.models import EvidenceFileRef

from .records import MavicAircraftTarget, MavicCompanion, ROLES


_DAT_ROLES = {"representative", "dat", "fly_dat", "aircraft_dat"}
_ALIASES = {
    "info_json": "info", "vio_pose_log": "vio_pose",
    "navi_config_vc": "navi_config", "navi_viewer_data": "navi_viewer",
    "navi_tracking_info": "navi_tracking",
    "target_manager_log": "target_manager", "kmsg": "kernel",
    "system_log": "system", "cam_log": "camera",
}


def build_target(target: EvidenceTarget,
                 files: Mapping[str, EvidenceFileRef]) -> MavicAircraftTarget:
    dat: list[EvidenceFileRef] = []
    companions: list[MavicCompanion] = []
    for member in target.files:
        role = member.role.strip().lower().replace("-", "_")
        ref = files[str(member.file_entry_id)]
        if role in _DAT_ROLES:
            dat.append(ref)
            continue
        role = _ALIASES.get(role, role)
        if role not in ROLES:
            raise ValueError(f"unsupported Mavic aircraft file role: {member.role}")
        companions.append(MavicCompanion(role, ref))
    if not dat:
        raise ValueError("Mavic target has no representative FLY DAT")
    if sum(item.role == "navi_config" for item in companions) > 1:
        raise ValueError("Mavic target has multiple NAV configuration files")
    return MavicAircraftTarget(
        str(target.target_id),
        tuple(sorted(dat, key=lambda ref: ref.logical_name or "")),
        tuple(sorted(companions, key=lambda item: (item.role, item.file.logical_name or ""))),
    )
