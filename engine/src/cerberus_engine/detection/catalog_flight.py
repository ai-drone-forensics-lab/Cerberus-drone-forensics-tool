"""DJI aircraft and DJI Fly artifact detection criteria."""

from dataclasses import replace
from functools import partial

from .acquisition_checks import acquisition_manifest, album_provenance, copy_manifest, manifest_provenance, model_attribution
from .catalog_types import Artifact
from .flight_checks import (
    android_installation_metadata, camera_text_context, decoded_android_records, decoded_ios_records,
    decoded_record_signature, dji_v3_framing, dji_v3_signature, logcat_serial, nav_declaration_context,
    raw_flight_record_reference, tracking_text, vio_header, vio_signature,
)
from .flight_media_checks import jpeg_album_file, sqlite_analytics
from .flight_record_bundle import flight_record_bundle_context
from .models import CompanionRule, DetectionContext, FormatProbe
from .sqlite_schema import inspect_sqlite_with_wal


_FLY_ACCOUNT_TABLES = {"notch_data": ("id", "mail")}


def _fly_account_schema(context: DetectionContext, probe: FormatProbe) -> FormatProbe:
    if "required_tables" not in probe.details:
        return probe
    effective = inspect_sqlite_with_wal(context, tables=_FLY_ACCOUNT_TABLES, main_file_probe=probe)
    if effective is probe:
        return probe
    main_matched = probe.status == "identified"
    wal_unverified = effective.status == "pending" and bool(effective.details.get("wal_candidate_ids"))
    return replace(
        effective,
        details={**effective.details, "main_file_schema_matched": main_matched,
                 "condition_structure_match": main_matched or effective.status == "identified" or wal_unverified},
    )


ARTIFACTS = (
    Artifact(
        "NEO01",
        names=("inventory.json", "acquisition.jsonl", "summary.json"),
        kind="json",
        evidence={"key_groups": [["entries"], ["remote", "attempt", "status"]]},
        check=acquisition_manifest,
        context_check=manifest_provenance,
        context_check_on_unknown=True,
        version="2",
        note=(
            "Inventory entries carry path and kind. Acquisition rows carry remote, status, attempt, bytes, and sha256. "
            "Link the final complete record to the acquired files and retain incomplete attempts. The package root varies."
        ),
    ),
    Artifact(
        "NEO02",
        paths=("flight*/flyctrl/*.dat",),
        names=("fly-*.dat",),
        check=partial(dji_v3_framing, "Neo"),
        signature=dji_v3_signature,
        version="3",
        note=(
            "The optional files directory is acquisition packaging. Verify build information, 0x55 frames after 0x100, "
            "the U16LE total length of at least 12 bytes, and supported declarations. Known payloads include "
            "OSD 12 (84B), GNSS0 2104 (76B), Core 1125 (119B), and Extend 49000 (402B, "
            "fmu_fly_extend.in_air_time). Detection verifies frame CRCs and observed layout markers. "
            "Handoff requires verification against a supported declaration schema."
        ),
    ),
    Artifact(
        "NEO03",
        paths=("flight*/camera/log/*.log", "flight*/system/*.log"),
        names=("cam.log", "system.log"),
        kind="text",
        evidence={"marker_groups": [["get product SN:"], ["[SEC activate] production sn:"]]},
        check=logcat_serial,
        context_check=camera_text_context,
        context_check_on_unknown=True,
        note="The camera recording and filename messages use a separate grammar from system serial-number messages.",
    ),
    Artifact(
        "NEO04",
        paths=("flight*/dji_perception/1/*.log",),
        names=("focus_track.log", "target_manager.log"),
        kind="text",
        evidence={"marker_groups": [["AppMultiObjectBox95"], ["SOT_INDEX"]]},
        check=tracking_text,
        note="Preserve the focus-track status and target-manager record types separately.",
    ),
    Artifact(
        "MAV01",
        paths=("info/info*.json",),
        names=("획득파일_복사검증.json", "info*.json"),
        kind="json",
        evidence={"key_groups": [["relative_destination", "remote", "acquisition_status", "bytes", "sha256"],
                                 ["common.production_sn"]]},
        check=copy_manifest,
        context_check=manifest_provenance,
        version="2",
        note=(
            "Compare a copy-verification record's bytes and SHA-256 to the acquired file and retain the processing "
            "history. Product info uses the separate /common/production_sn structure."
        ),
    ),
    Artifact(
        "MAV02",
        paths=("flyctrl/fly*.dat",),
        names=("fly*.dat",),
        check=partial(dji_v3_framing, "Mavic Air 2"),
        signature=dji_v3_signature,
        version="3",
        note=(
            "FLY056.DAT and FLY057.DAT are the documented samples. Other numbers are candidates. Verify OSD 12 (70B), "
            "mr_controller 1000 (57B), rc_debug_info 1700 (38B), GPS 2096 (72B, same-record date/time), "
            "drone_pos_valid 20560 (35B), and the 32768 diagnostic/API/FSM message role where present. "
            "GPS records can overlap with Neo, so the detector uses the Air 2 OSD and corroborating layouts. "
            "Handoff requires verification against a supported declaration schema."
        ),
    ),
    Artifact(
        "MAV03",
        paths=("dji_perception/*/vio_pose.log",),
        names=("vio_pose.log",),
        check=vio_header,
        signature=vio_signature,
        note="Sessions 55 and 56 are documented samples. A .log extension does not identify the binary layout.",
    ),
    Artifact(
        "MAV04",
        paths=("navigation/*/navi_config.vc", "navigation/*/navi_viewer_data.bin*"),
        names=("navi_config.vc", "navi_viewer_data.bin*"),
        kind="binary",
        context_check=nav_declaration_context,
        context_check_on_unknown=True,
        note="The documented samples use sessions 55/56 and navi_viewer_data.bin.1. Retain declaration ID 28 and its data link.",
    ),
    Artifact(
        "MAV05",
        paths=(
            "navigation/*/navi_tracking_info.txt",
            "navigation/*/target_manager.log",
            "system/kmsg.log*",
            "system/system.log*",
            "camera/log/timestamp_check_log_index_*.log",
        ),
        names=(
            "navi_tracking_info.txt", "target_manager.log", "kmsg.log*", "system.log*",
            "timestamp_check_log_index_*.log",
        ),
        pending="Requires the corresponding tracking, request, uptime, media, or recording start/stop message grammar.",
        note="Sessions 55 and 56 are documented samples. Keep the distinct log types and their record roles.",
    ),
    Artifact(
        "FLY01",
        names=("*flightrecord_*.txt",),
        check=raw_flight_record_reference,
        context_check=flight_record_bundle_context,
        context_check_on_unknown=True,
        version="2",
        note=(
            "The filename alone leaves protection unresolved. Verify intermediate output with its index and manifest."
        ),
    ),
    Artifact(
        "FLY02",
        kind="json",
        evidence={"key_groups": [["record_index", "type", "data"]]},
        check=decoded_android_records,
        signature=decoded_record_signature,
        requirements=("processing_provenance", "processing_tool_version"),
        model_condition="FLY08",
        version="2",
        note=(
            "The external Android record has no fixed filename or suffix. Retain TAR/member/hash, decoder version, "
            "output location and hash. The documented profile is fly.android.external.air2.v1."
        ),
    ),
    Artifact(
        "FLY03",
        kind="json",
        evidence={"json_lines": True, "key_groups": [["parsedClass", "parsed", "index", "offset", "recordType"]]},
        check=decoded_ios_records,
        signature=decoded_record_signature,
        requirements=("processing_provenance", "processing_tool_version"),
        model_condition="FLY08",
        version="3",
        note="The output has no fixed name or suffix. The documented iOS profile is fly.ios.external.air2.v1.",
    ),
    Artifact(
        "FLY04",
        paths=("dji.go.v5/databases/notch_data.db",),
        names=("notch_data.db",),
        kind="sqlite",
        evidence={"tables": _FLY_ACCOUNT_TABLES},
        context_check=_fly_account_schema,
        context_check_on_unknown=True,
        companions=(
            CompanionRule("-wal", "wal", False, "HAS_WAL", require_adjacent_name=True, block_if_registered=True,
                          verified_file_key="verified_wal_file_id"),
            CompanionRule("-shm", "shm", False, "HAS_SHM", require_adjacent_name=True, block_if_registered=True),
        ),
        note="Verify the effective schema with the acquired WAL when present. Keep any acquired SHM as a companion.",
        version="2",
    ),
    Artifact(
        "FLY05",
        paths=("dji.go.v5/files/analytics.db",),
        names=("analytics.db",),
        kind="sqlite",
        evidence={"tables": {"com_dji_analytics": ["Message", "Timestamp"]}},
        check=sqlite_analytics,
        note="Confirm both the main database schema and the supported payload variant before selecting a reader.",
    ),
    Artifact(
        "FLY06",
        paths=("dji.go.v5/databases/media_provider.db",),
        names=("media_provider.db",),
        kind="sqlite",
        evidence={"tables": {"files": ["_id", "file_guid", "file_path"]}},
        pending="The source table does not name the exact required media-type column.",
        note="files.file_path is the recorded path. An acquired file requires its own inventory entry and provenance.",
    ),
    Artifact(
        "FLY07",
        paths=("documents/djiplaybackdatabase.sqlite",),
        names=("djiplaybackdatabase.sqlite",),
        kind="sqlite",
        evidence={"tables": {"DJIPlayback_MediaMap": ["_id", "file_guid", "file_name", "phasset_path", "file_type"]}},
        note="Keep any acquired database companions in their original context. TAR packaging and a leading ./ are optional.",
    ),
    Artifact(
        "FLY08",
        kind="inventory",
        input_check=model_attribution,
        input_source_rules=("FLY03",),
        version="2",
        note="Read the exact aircraft_name in a linked decoded FlightRecord Recover record. Other record layouts are unspecified.",
    ),
    Artifact(
        "FLY09",
        paths=("meta/device.txt", "meta/dumpsys_package*.txt"),
        names=("device.txt", "dumpsys_package*.txt"),
        kind="text",
        evidence={"marker_groups": [["ro.product.model="], ["package=", "versionName=", "versionCode="],
                                    ["Package [dji.go.v5]", "versionName=", "versionCode="]]},
        check=partial(android_installation_metadata, "dji.go.v5"),
        note=(
            "Retain the complete value after the first equals sign. Device properties and package installations "
            "are independent observations from acquisition time. minSdk and targetSdk are separate from versionCode."
        ),
    ),
    Artifact(
        "FLY10",
        paths=("dcim/djialbum/*", "sdcard_dcim_djialbum.tar/*", "external/sdcard_dcim_djialbum.tar"),
        names=("sdcard_dcim_djialbum.tar",),
        kind="media",
        evidence={"formats": ("jpeg",)},
        check=jpeg_album_file,
        context_check=album_provenance,
        note=(
            "Use real files from the acquired album and retain their name, size, hash, and source/member location. "
            "The TAR is sample packaging. Preserve acquired_path separately from FLY06 recorded_path. A JPEG may lack "
            "EXIF DateTimeOriginal. The attachment gives no specific format rule for other album media."
        ),
    ),
)
