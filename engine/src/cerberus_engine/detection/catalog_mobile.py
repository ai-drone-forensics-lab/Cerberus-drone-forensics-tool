"""Detection conditions for Hover and Potensic evidence."""

import re
from dataclasses import replace
from pathlib import Path
from typing import BinaryIO

from .capture_checks import (
    camera_plaintext_check, camera_plaintext_context, capture_media_check, capture_role, hover_csv_acquisition,
)
from .catalog_types import Artifact
from .hover_logs import hover_aircraft_log_check, hover_android_log_check, hover_ios_log_check
from .hover_ulog import hover_ulog_check
from .metadata_checks import (
    app_container_context, application_session_check, inventory_namespaces, json_member_array_check, plist_array_check,
    plist_preferences_check, session_device_context, settings_check, timed_caption_check,
)
from .models import CompanionRule, DetectionContext, FormatProbe
from .native_checks import (
    android_app_log_check, app_log_context, log_header_check, mmkv_account_check, native_log_check, wire_log_check,
)
from .package_check import android_package_check
from .recording_media_checks import probe_iso_media
from .sqlite_schema import inspect_sqlite_with_wal
from .tracking_settings import tracking_settings_check, tracking_settings_signature


_HOVER_PACKAGE = "com.zerozerorobotics.hover"
_HOVER_SETTINGS = settings_check(key_delimiter="=", required_keys=("hover", "board"),
                                 prototxt_paths=(("unit_info", "version"), ("captain_trajectory_settings",)))
_HOVER_PREFERENCES = plist_preferences_check(
    embedded_key="UserInfoModel", embedded_fields={"email": str},
    preference_groups=({"loginAccount": str},), container_identifier=_HOVER_PACKAGE, identify_variant=True,
)
_HOVER_SESSION_CONTEXT = session_device_context(_HOVER_PACKAGE)
_HOVER_SESSION_VARIANTS = {
    "stored_app_session_metadata": "stored_app",
    "stored_crash_session_device": "stored_device",
}
_ATOM_ANDROID = "com.ipotensic.atom"
_ATOM_IOS = "com.ipotensic.potensiceve"
_ATOM_DUMPSYS_HEADER = re.compile(
    rb"^[ \t]*Package \[com\.ipotensic\.atom\](?: \([0-9a-fA-F]+\))?:[ \t]*\r?$", re.M,
)
_URL_CACHE_TABLES = {
    "cfurl_cache_response": ["entry_ID", "version", "hash_value", "storage_policy", "request_key", "time_stamp",
                             "partition"],
    "cfurl_cache_blob_data": ["entry_ID", "response_object", "request_object", "proto_props", "user_info"],
    "cfurl_cache_receiver_data": ["entry_ID", "isDataOnFS", "receiver_data"],
}
_ATOM_IOS_CONTEXT = app_container_context(_ATOM_IOS)
_TRACKING_YAML_KEYS = ("model_parameters", "tracker_configs", "state_configs")


def _hover_settings_check(stream: BinaryIO, path: Path) -> FormatProbe:
    probe = _HOVER_SETTINGS(stream, path)
    if probe.status == "identified":
        variant = "serial" if probe.format == "text" else "trajectory_settings"
        return replace(probe, details={**probe.details, "format_variant": variant})
    return probe


def _hover_preferences_check(stream: BinaryIO, path: Path) -> FormatProbe:
    probe = _HOVER_PREFERENCES(stream, path)
    if probe.status == "identified" and "format_variant" not in probe.details:
        return replace(probe, status="pending", basis="The plist matches both preferences and container metadata.",
                       details={**probe.details, "condition_structure_match": True})
    return probe


def _hover_session_context(context: DetectionContext, probe: FormatProbe) -> FormatProbe:
    checked = _HOVER_SESSION_CONTEXT(context, probe)
    variant = _HOVER_SESSION_VARIANTS.get(checked.details.get("metadata_role"))
    if checked.status == "identified" and variant is not None:
        return replace(checked, details={**checked.details, "format_variant": variant})
    return checked


def _native_signature(prefix: bytes) -> bool:
    return len(prefix) >= 4 and prefix[0] == 0 and prefix[3:].lstrip().startswith(b"{")


def _dumpsys_signature(prefix: bytes) -> bool:
    text = prefix.removeprefix(b"\xef\xbb\xbf")
    return not text.startswith(b"PK") and b"\0" not in text and _ATOM_DUMPSYS_HEADER.search(text) is not None


def _url_cache_context(context: DetectionContext, probe: FormatProbe) -> FormatProbe:
    original = context.original_path.casefold()
    basename = original.replace("\\", "/").rsplit("/", 1)[-1]
    if probe.status == "unknown" and basename != "cache.db" and _ATOM_IOS not in original:
        return probe
    scoped = _ATOM_IOS_CONTEXT(context, probe)
    if scoped.status == "pending":
        return scoped
    checked = inspect_sqlite_with_wal(context, tables=_URL_CACHE_TABLES)
    structure_known = checked.status == "identified" or (checked.status == "pending" and probe.status == "identified")
    return replace(checked, details={**scoped.details, **checked.details,
                                     "condition_structure_match": structure_known})


def _sd_media_context(context: DetectionContext, probe: FormatProbe) -> FormatProbe:
    entry = context.inventory.files[context.file_id]
    fs_type = entry.metadata.get("file_system_type")
    fat = entry.metadata.get("backend") == "dfvfs" and fs_type in ("fat12", "fat16", "fat32")
    source = context.inventory.acquisition_source or ""
    sd = re.fullmatch(r"(?:aircraft[\s_-]+)?sd(?:[\s_-]*card)?", source, re.I) is not None
    original_parts = entry.original_path.casefold().replace("\\", "/").split("/")
    sd_location = original_parts[-3:-1] == ["atom_001", "dcim"]
    sd_export = sd and re.fullmatch(r"ptsc_.+\.mp4", original_parts[-1]) is not None
    offset = entry.metadata.get("fat_directory_entry_offset")
    modified_at = entry.metadata.get("fat_modified_at") if fat and type(offset) is int and offset > 0 else None
    modified_at = modified_at if isinstance(modified_at, str) and modified_at else None
    details = {**probe.details, "fat_modified_at": modified_at, "fat_metadata_available": modified_at is not None}
    if fat:
        details["fat_filesystem_type"] = fs_type
    if modified_at is not None:
        details.update(fat_directory_entry_offset=offset, fat_modified_time_is_local=True, fat_time_precision_seconds=2)
    else:
        details["fat_metadata_reason"] = (
            "The original FAT directory timestamp could not be verified." if fat else
            "No original FAT volume is recorded for this file."
        )
    if probe.details.get("brand") in {"qt  ", "avif", "avis", "heic", "heix", "mif1", "msf1"}:
        return replace(probe, status="unknown", basis="The file type box names another media representation.")
    if not ((sd_location and (fat or sd)) or sd_export):
        return replace(probe, status="pending", basis="The MP4 structure matches, but its SD provenance is unverified.",
                       details=details)
    return replace(probe, details=details)


ARTIFACTS = (
    Artifact(
        "HOV01",
        paths=("ffc_log/ffc_data_log.ulg", "ffc_log/ffc_data_log.ulg.zip/ffc_data_log.ulg"),
        names=("ffc_data_log.ulg",),
        kind="ulog",
        evidence={"topics": [
            "sensor_gps", "drone_fusion", "fusion_gps", "sensor_motor", "control_captain", "RCRecvInfo", "TrackerFrame",
        ]},
        check=hover_ulog_check("ffc"),
        version="2",
    ),
    Artifact(
        "HOV02",
        paths=("captain_log/captain.[0-9]*.ulg", "captain_log/captain.[0-9]*.ulg.zip/captain.[0-9]*.ulg"),
        names=("captain.[0-9]*.ulg",),
        kind="ulog",
        evidence={"topics": ["RCRecvInfo", "TrackerFrame", "TrackerFusionInfo"]},
        check=hover_ulog_check("captain"),
        version="2",
    ),
    Artifact(
        "HOV03",
        paths=(
            "control_engine_log/control_engine.log", "control_engine_log/control_engine.log.zip/control_engine.log",
            "captain_log/captain.log", "captain_log/captain.log.zip/captain.log",
            "track_manager_log/track_manager.log", "track_manager_log/track_manager.log.zip/track_manager.log",
            "exception_manager_log/exception_manager.log",
            "exception_manager_log/exception_manager.log.zip/exception_manager.log",
            "camera_service_log/camera_service.log", "camera_service_log/camera_service.log.zip/camera_service.log",
        ),
        names=("control_engine.log", "captain.log", "track_manager.log", "exception_manager.log", "camera_service.log"),
        kind="text",
        signature=lambda prefix: b"[" in prefix and b"] [" in prefix and b"]:" in prefix,
        check=hover_aircraft_log_check,
        version="2",
    ),
    Artifact(
        "HOV04",
        paths=("data/misc/.media-v10.db",),
        names=(".media-v10.db",),
        kind="sqlite",
        evidence={"tables": {"MEDIADATA": [], "MEDIATOTAL": []}},
        pending="The table pair is documented, but its minimum identifying columns are unverified.",
    ),
    Artifact(
        "HOV05",
        paths=("persist/hover.sn", "persist/configs/captain_trajectory_settings.prototxt"),
        names=("hover.sn", "captain_trajectory_settings.prototxt"),
        kind="text",
        evidence={"marker_groups": [["hover", "board"], ["unit_info", "captain_trajectory_settings"]]},
        check=_hover_settings_check,
        version="2",
    ),
    Artifact(
        "HOV06",
        paths=("system_log/hover_x1pro_*.txt", "system_log/hover_x1pro_*.txt.zip/hover_x1pro_*.txt"),
        names=("hover_x1pro_*.txt",),
        kind="text",
        evidence={"marker_groups": [["VideoPath", "StartSystime"]]},
        check=settings_check(key_delimiter=":", required_keys=("VideoPath", "StartSystime")),
    ),
    Artifact(
        "HOV07",
        paths=("files/applog/hoverx1/*_android_mx.log",),
        names=("*_android_mx.log",),
        kind="text",
        evidence={"marker_groups": [["cn.zerozero.proto.h130."], ["BaseApplication"]]},
        check=hover_android_log_check,
        version="2",
    ),
    Artifact(
        "HOV08",
        paths=("files/mmkv/mmkv.default", "files/mmkv/mmkv.default.crc"),
        names=("mmkv.default", "mmkv.default.crc"),
        kind="mmkv",
        signature=lambda prefix: b"KEY_LATEST_LOGIN_ACCOUNT" in prefix or b"KEY_LOGIN_INFO" in prefix,
        check=mmkv_account_check("KEY_LATEST_LOGIN_ACCOUNT", "KEY_LOGIN_INFO"),
        note="CRC validation and encrypted MMKV are outside this check.",
    ),
    Artifact(
        "HOV09",
        paths=("library/caches/logs/*.log",),
        names=("[0-9]*.log",),
        kind="text",
        evidence={"marker_groups": [["<H130PB"]]},
        check=hover_ios_log_check,
        version="2",
    ),
    Artifact(
        "HOV10",
        paths=("library/preferences/com.zerozerorobotics.hover.plist",),
        names=("com.zerozerorobotics.hover.plist", ".com.apple.mobile_container_manager.metadata.plist"),
        kind="plist",
        evidence={"key_groups": [["UserInfoModel"], ["loginAccount"], ["MCMMetadataIdentifier"]]},
        check=_hover_preferences_check,
        context_check=app_container_context(_HOVER_PACKAGE),
        note="Container MCMMetadataIdentifier is separate from the account preferences.",
        version="2",
    ),
    Artifact(
        "HOV11",
        paths=("library/caches/zzanalytics/analytics.sqlite",),
        names=("analytics.sqlite",),
        kind="sqlite",
        evidence={
            "tables": {"ZZDataCache": ["id", "timeStamp", "content", "type"]},
            "declared_types": {"ZZDataCache": {"id": "INTEGER", "timeStamp": "TEXT", "content": "TEXT", "type": "INTEGER"}},
        },
        context_check=app_container_context(_HOVER_PACKAGE, require_metadata=True), version="2",
        note="The schema is recognizable with zero rows. JSON content is outside this probe.",
    ),
    Artifact(
        "HOV12",
        names=("trajectory_wp.csv",),
        kind="csv",
        evidence={
            "column_groups": [["t", "x", "y", "z", "yaw"]],
            "column_types": {"t": "int", "x": "float", "y": "float", "z": "float", "yaw": "float"},
        },
        context_check=hover_csv_acquisition(), version="2",
        note="The typed waypoint layout identifies the structure. Aircraft provenance is a separate observation.",
    ),
    Artifact(
        "HOV13",
        paths=(
            "data/user/0/com.zerozerorobotics.hover", "storage/emulated/0/android/data/com.zerozerorobotics.hover",
            "files/.crashlytics.v3/*/open-sessions/*/native/app.json",
            "files/.crashlytics.v3/*/open-sessions/*/native/device.json",
            "open-sessions/*/native/app.json", "open-sessions/*/native/device.json",
        ),
        names=("app.json", "device.json"),
        kind="json",
        evidence={"key_groups": [["app_identifier", "version_name", "version_code"], ["build_model"]]},
        check=application_session_check(_HOVER_PACKAGE),
        context_check=_hover_session_context,
        companions=(CompanionRule(None, "session_app", True, "SAME_CRASH_SESSION",
                                  verified_file_key="companion_app_file_id"),),
        input_check=inventory_namespaces(
            "data/user/0/com.zerozerorobotics.hover", "storage/emulated/0/android/data/com.zerozerorobotics.hover",
        ),
        note="The directory names provide extraction namespace observations.",
        entry_types=("file", "directory"),
        version="2",
    ),
    Artifact(
        "HOV14",
        paths=(".hover/trajectory/*.csv",),
        names=("*.csv",),
        kind="csv",
        evidence={"column_groups": [[
            "utc_time", "presentation_time", "flight_time", "altitude", "source", "gps_status",
            "latitude", "longitude", "flight_speed", "flight_distance",
        ]]},
        context_check=hover_csv_acquisition(media_trajectory=True), version="2",
        note="This header identifies the media trajectory structure. Aircraft provenance is a separate observation.",
    ),
    Artifact(
        "HOV15",
        paths=(
            ".mediathumb/hover_x1pro_*_still.jpg", "cache/thumb/hover/*", "files/preview_image_log/*",
            "library/lastframe/*",
        ),
        names=("hover_x1pro_*.mp4", "hover_x1pro_*_still.jpg"),
        kind="media",
        evidence={"formats": ["jpeg", "png", "webp", "mp4"]},
        check=capture_media_check,
        context_check=capture_role, version="4",
    ),
    Artifact(
        "POT01",
        paths=("track_configs/*",),
        names=(
            "feature_check_config_free_track.xml", "feature_check_config_quick_shot.xml",
            "tracking_config_free_track.xml", "tracking_config_quick_shot.xml", "nano_tracker_config_quick_shotv3.yaml",
            "nano_tracker_config_quick_shot.yaml", "nano_tracker_config_free_track.yaml",
        ),
        kind="xml",
        formats=("xml", "yaml"),
        signature=tracking_settings_signature(_TRACKING_YAML_KEYS),
        check=tracking_settings_check(yaml_keys=_TRACKING_YAML_KEYS, xml_root="tracking_config"),
        note="The settings check applies to prepared XML and YAML files.",
        version="3",
    ),
    Artifact(
        "POT02",
        paths=("config/rf_power_offset",),
        names=("rf_power_offset",),
        kind="text",
        signature=lambda prefix: prefix.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b'"pwr_offset"'),
        check=json_member_array_check("pwr_offset"),
    ),
    Artifact(
        "POT03",
        paths=("storage/emulated/0/android/data/com.ipotensic.atom/files/flightreplay/*.txt", "files/flightreplay/*.txt"),
        kind="binary",
        evidence={"frames": [{
            "magic_hex": "00", "header_size": 3, "length_offset": 1, "length_size": 2, "body_prefixes": ["7b"],
            "length_includes_header": False,
        }]},
        signature=_native_signature,
        check=native_log_check(header_values={"lv": 2, "av": "3.4.2", "fv": "4.5.2"},
                               lengths={1: 52, 3: 34, 4: 68}, version="native-lv2"),
        note="Observed av=3.4.2, fv=4.5.2, and a 68-byte type 4 body. The type 0 length is variable.",
        version="2",
    ),
    Artifact(
        "POT04",
        paths=("files/logs/app_log_*.log",),
        names=("app_log_*.log",),
        kind="text",
        evidence={"marker_groups": [["FlightRevGps"], ["FlightRevRecord"]]},
        check=android_app_log_check,
        context_check=app_log_context("android"),
        context_check_on_unknown=True,
        version="2",
    ),
    Artifact(
        "POT05",
        paths=("data/user/0/com.ipotensic.atom/databases/map.db", "databases/map.db"),
        names=("map.db",),
        kind="sqlite",
        evidence={"tables": {
            "flightitemheader": ["id", "date", "flightsn", "flightlogfile"],
            "localfileitem": ["id", "localabspath", "latitude", "longitude"],
        }},
        companions=(CompanionRule("-journal", "journal", False, "HAS_JOURNAL", require_adjacent_name=True,
                                  block_if_registered=True),),
        version="2",
    ),
    Artifact(
        "POT06",
        paths=("files/mmkv/mmkv.default", "files/mmkv/mmkv.default.crc"),
        names=("mmkv.default", "mmkv.default.crc"),
        kind="mmkv",
        signature=lambda prefix: b"key_login_account" in prefix,
        check=mmkv_account_check("key_login_account"),
        note="A related CRC file does not itself provide a validation result.",
    ),
    Artifact(
        "POT07",
        paths=("files/flightlog/*/*-camlinux.bin",),
        names=("*-camlinux.bin",),
        kind="text",
        evidence={"marker_groups": [["Quick Shot"], ["uav_mode"]]},
        check=camera_plaintext_check,
        context_check=camera_plaintext_context(
            "android", re.compile(r"(?:^|/)files/flightlog/[^/]+/[^/]+-camlinux\.bin$", re.I),
        ),
        context_check_on_unknown=True,
        requirements=("processing_provenance",),
    ),
    Artifact(
        "POT08",
        paths=("documents/flightlogfiles/*/*.txt",),
        kind="binary",
        evidence={"frames": [{
            "magic_hex": "00", "header_size": 3, "length_offset": 1, "length_size": 2, "body_prefixes": ["7b"],
            "length_includes_header": False,
        }]},
        signature=_native_signature,
        check=native_log_check(header_values={"lv": 0, "av": "2.0.4(501)", "fv": "4.5.2"},
                               lengths={1: 52, 3: 34, 4: 71}, version="native-lv0"),
        note="Observed av=2.0.4(501), fv=4.5.2, and a 71-byte type 4 body. The type 0 length is variable.",
        version="2",
    ),
    Artifact(
        "POT09",
        paths=("meta/dumpsys_package.txt",),
        names=("dumpsys_package.txt",),
        kind="text",
        signature=_dumpsys_signature,
        check=android_package_check(_ATOM_ANDROID, include_manifest=False),
        version="2",
    ),
    Artifact(
        "POT10",
        paths=("library/preferences/com.ipotensic.potensiceve.plist",),
        names=("com.ipotensic.potensiceve.plist", ".com.apple.mobile_container_manager.metadata.plist"),
        kind="plist",
        evidence={"key_groups": [["accountUserInfo"], ["preAcount"], ["ATUserDafaultManageKey"], ["MCMMetadataIdentifier"]]},
        check=plist_preferences_check(
            embedded_key="accountUserInfo", embedded_fields={"mail": str, "userId": int},
            preference_groups=({"preAcount": str}, {"preAccountWay": int}),
            container_identifier=_ATOM_IOS, integer_list="connectDeviceID", identify_variant=True,
        ),
        context_check=_ATOM_IOS_CONTEXT,
        note="The stored-location settings shape is outside the typed account and container checks.",
        version="2",
    ),
    Artifact(
        "POT11",
        paths=("documents/p1profiles/identifermodel.data",),
        names=("identifermodel.data",),
        kind="plist",
        evidence={"key_groups": [["identifer", "file", "mediaAllType"]],
                  "key_types": {"identifer": "str", "file": "str", "mediaAllType": "int"}},
        check=plist_array_check(required={"identifer": str, "file": str, "mediaAllType": int},
                                optional={"filesize": str, "fps": str, "width": str, "height": str}),
        context_check=_ATOM_IOS_CONTEXT,
    ),
    Artifact(
        "POT12",
        paths=("library/caches/com.ipotensic.potensiceve/cache.db",),
        names=("cache.db",),
        kind="sqlite",
        evidence={"tables": _URL_CACHE_TABLES},
        context_check=_url_cache_context,
        context_check_on_unknown=True,
        companions=(
            CompanionRule("-wal", "wal", True, "HAS_WAL", require_adjacent_name=True,
                          verified_file_key="verified_wal_file_id"),
            CompanionRule("-shm", "shm", False, "HAS_SHM", require_adjacent_name=True, block_if_registered=True),
        ),
        version="2",
    ),
    Artifact(
        "POT13",
        paths=("documents/applogs/ios_app_log_*.log",),
        names=("ios_app_log_*.log",),
        kind="text",
        evidence={"marker_groups": [["Send", "fffd"], ["Receive", "fffe"]]},
        check=wire_log_check,
        context_check=app_log_context("ios"),
        context_check_on_unknown=True,
        extended_signature=True,
        version="4",
    ),
    Artifact(
        "POT14",
        paths=("documents/fcfpvlogsfiles/*-atom-drone/*-camlinux.bin",),
        names=("*-camlinux.bin",),
        kind="text",
        evidence={"marker_groups": [["Quick Shot"], ["uav_mode"]]},
        check=camera_plaintext_check,
        context_check=camera_plaintext_context(
            "ios", re.compile(r"(?:^|/)documents/fcfpvlogsfiles/[^/]+-atom-drone/[^/]+-camlinux\.bin$", re.I),
        ),
        context_check_on_unknown=True,
        requirements=("processing_provenance",),
    ),
    Artifact(
        "POT15",
        paths=("app/sd/atom_001/dcim/ptsc_*.srt", "atom_001/dcim/ptsc_*.srt"),
        names=("ptsc_*.srt",),
        kind="text",
        evidence={"marker_groups": [[" --> ", "H:", "D:", "HS:", "DS:", "GPS:("]]},
        check=timed_caption_check(measurements=(("H", "m"), ("D", "m"), ("HS", "m/s"), ("DS", "m/s")),
                                  coordinate_key="GPS", allow_surrounding_text=True),
        version="2",
    ),
    Artifact(
        "POT16",
        paths=("app/sd/.atom_media.db",),
        names=(".atom_media.db",),
        kind="sqlite",
        evidence={
            "tables": {"media_info": ["ID", "key", "mtype", "time", "path"]},
            "declared_types": {"media_info": {"ID": "INTEGER", "key": "INT", "mtype": "INT",
                                               "time": "UNSIGNED BIGINT", "path": ("VARCHAR", "VARCHAR(255)")}},
            "primary_keys": {"media_info": ("ID",)}, "not_null": {"media_info": ("path",)},
        },
        version="2",
    ),
    Artifact(
        "POT17",
        paths=("app/sd/atom_001/dcim/ptsc_*.mp4", "atom_001/dcim/ptsc_*.mp4"),
        names=("ptsc_*.mp4",),
        kind="media",
        evidence={"formats": ["mp4"]},
        signature=lambda prefix: len(prefix) >= 16 and prefix[4:8] == b"ftyp",
        check=probe_iso_media,
        context_check=_sd_media_context,
    ),
    Artifact(
        "POT18",
        paths=("tmp/atom2_probe_result.txt", "app/sd/atom2_probe_result.txt"),
        names=("atom2_probe_result.txt",),
        kind="text",
        evidence={"marker_groups": [["start_rtl8821", "RemoteID"]]},
        check=log_header_check(
            r"^[ \t]*[0-9]+[ \t]+\S+[ \t]+[0-9]+:[0-9]{2}[ \t]+"
            r"(?:\{[^{}]+\}[ \t]+)?(?:/bin/sh[ \t]+)?(?:\S+/)?start_rtl8821(?:\.sh)?"
            r"[ \t]+RemoteID[ \t]+(?:2\.4G|5G)[ \t]+\S+[ \t]+\S+(?:[ \t]|$)",
            "remote_id_process_arguments",
        ),
        note="This is acquisition metadata. A process argument alone does not establish the aircraft serial number.",
        version="2",
    ),
)
