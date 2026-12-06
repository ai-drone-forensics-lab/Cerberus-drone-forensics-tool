"""HOVER detection metadata independent of the source parser implementations."""

from cerberus_engine.plugin_runtime.contracts import CompanionBinding, DetectionBinding


PROFILE_REVISION = "1"
SQLITE_COMPANIONS = (
    CompanionBinding("-wal", "wal", False, "has_wal", require_adjacent_name=True,
                     block_if_registered=True),
    CompanionBinding("-shm", "shm", False, "has_shm", require_adjacent_name=True),
)
_SESSION_APP = (CompanionBinding(None, "session_app", True, "SAME_CRASH_SESSION",
                               verified_file_key="companion_app_file_id"),)


def _binding(artifact, data_format=None, variant=None, *, version=None, companions=()):
    return DetectionBinding(artifact, version, aircraft_model="Hover X1 Pro", manufacturer="Hover",
                            companions=companions, data_format=data_format, format_variant=variant)


_BINDINGS = {
    "aircraft.ffc_log": (_binding("HOV01", "ulog", "ffc"),),
    "aircraft.captain_ulog": (_binding("HOV02", "ulog", "captain"),),
    "aircraft.app_log": (_binding("HOV03", "text"),),
    "aircraft.media_db": (_binding("HOV04", "sqlite", companions=SQLITE_COMPANIONS),),
    "aircraft.serial": (_binding("HOV05", "text", "serial"),),
    "aircraft.trajectory_settings": (_binding("HOV05", "prototxt", "trajectory_settings"),),
    "aircraft.video_sidecar": (_binding("HOV06", "text"),),
    "aircraft.waypoint": (_binding("HOV12", "csv"),),
    "aircraft.trajectory": (_binding("HOV14", "csv"),),
    "aircraft.acquired_media": (_binding("HOV15", variant="aircraft"),),
    "aircraft.gps_ubx": (_binding("ubx.nav_pvt", "ubx", version="NAV-PVT-92"),
                         _binding("ubx.nav_pvt", "ubx", version="NAV-PVT-84")),
    "android.app_log": (_binding("HOV07", "text"),),
    "android.mmkv_account": (_binding("HOV08", "mmkv"),),
    "android.stored_app": (_binding("HOV13", "json", "stored_app"),),
    "android.stored_device": (_binding("HOV13", "json", "stored_device", companions=_SESSION_APP),),
    "android.acquisition_package": (_binding("HOV13", "text", "acquisition_package"),),
    "android.acquired_media": (_binding("HOV15", variant="android"),),
    "ios.app_log": (_binding("HOV09", "text"),),
    "ios.preferences": (_binding("HOV10", "plist", "preferences"),),
    "ios.container_metadata": (_binding("HOV10", "plist", "container_metadata"),),
    "ios.analytics": (_binding("HOV11", "sqlite", companions=SQLITE_COMPANIONS),),
    "ios.acquired_media": (_binding("HOV15", variant="ios"),),
}
PROFILE_BINDINGS = {"hover.x1_pro." + name: bindings for name, bindings in _BINDINGS.items()}
LEGACY_PROFILE_IDS = frozenset("hover.x1_pro.aircraft." + name for name in (
    "package_info", "ffc_sensor_gps", "ffc_drone_fusion", "ffc_fusion_gps", "ffc_sensor_motor",
    "ffc_control_captain", "captain_rc_recv_info", "captain_tracker_frame", "captain_tracker_fusion_info"))


def get_detection_profiles():
    """Expose profile identities before their parser implementations are installed."""
    from cerberus_engine.detection.models import CompanionRule, ParserProfile
    return tuple(ParserProfile(
        identity, PROFILE_REVISION, binding.artifact_key, binding.format_version,
        binding.aircraft_model, binding.manufacturer,
        tuple(CompanionRule(item.suffix, item.role, item.required, item.relation_type,
            item.require_adjacent_name, item.block_if_registered, item.verified_file_key) for item in binding.companions),
        binding.data_format, binding.format_variant)
        for identity, bindings in PROFILE_BINDINGS.items() for binding in bindings)
