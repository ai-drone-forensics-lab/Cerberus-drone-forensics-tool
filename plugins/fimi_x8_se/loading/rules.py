"""Versions and storage rules for FIMI Common loading."""

import re
from plugins.fimi_x8_se.loading.projection import LEGACY_NORMALIZATION_VERSION
from plugins.fimi_x8_se.normalization.rules import PREVIOUS_VERSIONS, VERSION as NORMALIZATION_VERSION


_MANIFEST_VERSION = "cerberus.fimi.processing.v1"


_MAPPED_MANIFEST_VERSION = "cerberus.mapped_manifest.v1"


_NORMALIZED_MANIFEST_VERSION = "cerberus.normalized_manifest.v1"


_COMMON_LOAD_VERSION = "cerberus.common_load.v1"


_LOADER_VERSION = "fimi.common.v18.box-raw-observations"


_SHA256 = re.compile("[0-9a-f]{64}")


_TIMING_VERSION = "fimi.common.timing.v1"


_NORMALIZATION_VERSIONS = PREVIOUS_VERSIONS | {LEGACY_NORMALIZATION_VERSION, NORMALIZATION_VERSION}


_TIMING_COLUMNS = frozenset(("sample_time_utc_s", "boot_elapsed_s", "flight_elapsed_s", "log_elapsed_s",
                             "event_time_utc_s", "media_start_utc_s", "media_end_utc_s"))


_TIMING_OBSERVATIONS = frozenset(("raw_sample_time", "raw_boot_elapsed", "raw_flight_elapsed", "raw_log_elapsed",
                                  "media_starttime", "media_endtime"))


_MEDIA_CLOCK_FIELDS = {
    "IFD0.DateTime": "image_metadata_time",
    "Exif.DateTimeOriginal": "still_capture_time",
    "Exif.DateTimeDigitized": "digitized_time",
    "Exif.OffsetTime": "image_metadata_time_offset",
    "Exif.OffsetTimeOriginal": "still_capture_time_offset",
    "Exif.OffsetTimeDigitized": "digitized_time_offset",
    "mvhd.creation_time": "container_creation_time",
    "mvhd.modification_time": "container_modification_time",
    "mvhd.timescale": "container_timescale",
    "mvhd.duration": "playback_duration",
}


_TIMING_TEXT = re.compile(r"[0-9eE:+. \-]{1,128}")


_TIMING_ISSUE = re.compile(r"(?:TIME|CLOCK|ANCHOR|CACHE|ELAPSED|TIMESTAMP|SEQUENCE)", re.IGNORECASE)


_TIMING_REF_KEYS = ("source_input_ref", "source_file_ref", "run_id", "record_id", "profile_id", "profile_revision",
                    "snapshot_id", "observation_id", "path", "record_locator", "field_locator", "decoded_locator",
                    "record_no", "sequence_space", "field")


_TABLES = ("aircraft", "device", "time_position", "behavior", "control", "media", "app_info")


_LINKS = {
    "time_basis_ref": "time_basis_id", "pos_basis_ref": "pos_basis_id", "height_basis_ref": "height_basis_id",
    "aircraft_result_ref": "aircraft_id", "device_result_ref": "device_id", "session_key": "session_key",
}


_TEXT_FORMS = {"behavior": {"flight_state"}, "control": {"request_result", "command_state"}}


_FIXED_COLUMNS = {"common_run_id", "source_record_id", "occurrence", "observation_role",
                  "evidence_file_id", "source_location", "quality_json", *_LINKS.values()}
