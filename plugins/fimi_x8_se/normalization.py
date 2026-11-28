"""Normalize FIMI X8 SE 2022 V2 mapped records."""

from __future__ import annotations

import base64
import binascii
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import closing
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import re
from statistics import median
from tempfile import NamedTemporaryFile, TemporaryFile
from uuid import uuid4

from .mapping import SCHEMA_VERSION, _component, _condition, _layout_evidence_matches, _valid_type, _value_kind
from .mapping_rules import (
    BOX_TIME_ROWS, FC_BAROMETRIC, FC_LOG_ROWS, FC_POSITION, FC_VELOCITY, FC_YAW, HOME_INFO, INSTALL_CACHE,
    PROFILE_PREFIX, RECORD_KINDS, RULES, profile_rules, _REVIEWED_LAYOUTS,
)
from .physical_evidence import BOX_GROUND_STATES, index_physical_evidence


VERSION = "fimi-x8-se-2022-v2-normalization-13"
SCOPED_SPATIAL_VERSIONS = frozenset((VERSION, "fimi-x8-se-2022-v2-normalization-12",
                                    "fimi-x8-se-2022-v2-normalization-11"))
COMPACT_CLOCK_VERSIONS = SCOPED_SPATIAL_VERSIONS | {"fimi-x8-se-2022-v2-normalization-9",
                                                  "fimi-x8-se-2022-v2-normalization-10"}
PREVIOUS_VERSIONS = COMPACT_CLOCK_VERSIONS - {VERSION} | {"fimi-x8-se-2022-v2-normalization-8"}
SCHEMA = SCHEMA_VERSION
BOX_POSITION = "BOX / 0x0A / 431B"
BOX_ATTITUDE = "BOX / 0x32 / 519B"
MEDIA = "촬영물 / 파일"
SETTING = "setting / JSON 객체"
FC_HEART = "playback / 0C:01 / FcHeart"
FC_HOME = HOME_INFO
HOME_POINT = "home_point"
NATIVE_TRACK_ROWS = frozenset((BOX_POSITION, BOX_ATTITUDE, FC_POSITION, FC_YAW, FC_VELOCITY))
NATIVE_HEIGHT_ROWS = frozenset((FC_POSITION, FC_BAROMETRIC, FC_VELOCITY))
PLAYBACK_RELAY = "playback / 0E:05 / Relay"
RELAY = "relay / 0E:05 / 19B"
PLAYBACK_ROWS = frozenset((
    *_REVIEWED_LAYOUTS,
    FC_HEART, FC_POSITION, FC_HOME, PLAYBACK_RELAY,
    "playback / 0C:03 / FcSignalState", "playback / 0C:04 / FcErrCode",
    "playback / 0B:02 / RC", "playback / 0B:12 / RC 모드",
))
MOBILE = frozenset(("android", "ios"))
GEO_FIELDS = {
    "raw_latitude": ("latitude_deg", 90, ("GPS.GPSLatitude", "GPS.GPSLatitudeRef"), "NS"),
    "raw_longitude": ("longitude_deg", 180, ("GPS.GPSLongitude", "GPS.GPSLongitudeRef"), "EW"),
}
ATTITUDE_AXES = {"roll": "body_x", "pitch": "body_y"}
MOTION_COLUMNS = {
    "horizontal_speed": "horizontal_speed_m_s", "vertical_speed": "vertical_speed_m_s",
    "heading": "heading_deg", "roll": "roll_deg", "pitch": "pitch_deg",
    "yaw": "yaw_deg", "velocity_x": "velocity_x_m_s", "velocity_y": "velocity_y_m_s",
    "velocity_z": "velocity_z_m_s",
}
FC_MOTION = {
    "yaw": (FC_YAW, "yaw_true", "deg", {"reference": "true_north", "direction": "clockwise"}),
    "velocity_x": (FC_VELOCITY, "vel_n", "m/s", {"axis": "north"}),
    "velocity_y": (FC_VELOCITY, "vel_e", "m/s", {"axis": "east"}),
    "velocity_z": (FC_VELOCITY, "vel_d", "m/s", {"axis": "down"}),
}
TARGET_COLUMNS = {
    "app_version": "app_version",
    "raw_boot_elapsed": "boot_elapsed_s", "raw_flight_elapsed": "flight_elapsed_s",
    "raw_log_elapsed": "log_elapsed_s", "raw_sample_time": "sample_time_utc_s",
    "media_starttime": "media_start_utc_s",
    "raw_latitude": "latitude_deg", "raw_longitude": "longitude_deg",
    "raw_altitude": "height_m", "on_ground": "on_ground", "flight_state": "on_ground", **MOTION_COLUMNS,
}
DECIMAL_TEXT = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?")
EXIF_UTC_OFFSET = re.compile(r"([+-])([01][0-9]|2[0-3]):([0-5][0-9])")
LINKS = ("aircraft_result_ref", "device_result_ref", "session_key",
         "time_basis_ref", "pos_basis_ref", "height_basis_ref")


class FimiNormalizationCancelled(Exception):
    """FIMI normalization was cancelled before publication."""


def _cancel_if_requested(cancel):
    if cancel is not None and cancel.is_set():
        raise FimiNormalizationCancelled("FIMI normalization was cancelled.")


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _key(value):
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key {key!r}")
        result[key] = value
    return result


def _bad_constant(value):
    raise ValueError(f"Invalid JSON constant {value}")


def _finite_json_number(value):
    result = float(value)
    significand = value.casefold().partition("e")[0]
    if not math.isfinite(result) or (result == 0 and any(digit in "123456789" for digit in significand)):
        raise ValueError("JSON number is outside the supported finite range")
    return result


def _source_version(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _rows(paths, versions):
    next_record_sequence = defaultdict(int)
    for path in paths:
        with path.open(encoding="utf-8") as source:
            if _source_version(os.fstat(source.fileno())) != versions[path]:
                raise ValueError(f"{path}: Mapped source changed before reading")
            for number, line in enumerate(source, 1):
                try:
                    document = json.loads(line, object_pairs_hook=_object, parse_constant=_bad_constant,
                                          parse_float=_finite_json_number)
                    row = _validate(document)
                    run = row["run_id"]
                    if row["record_seq"] != next_record_sequence[run]:
                        raise ValueError("Invalid mapped record sequence in upstream run")
                    next_record_sequence[run] += 1
                    yield row, line
                except (ValueError, TypeError, OverflowError) as error:
                    raise ValueError(f"{path}:{number}: {error}") from error
            if _source_version(os.fstat(source.fileno())) != versions[path]:
                raise ValueError(f"{path}: Mapped source changed while reading")


def _validate(row):
    if not isinstance(row, dict) or row.get("schema_version") != SCHEMA:
        raise ValueError(f"Expected a {SCHEMA} JSON object")
    if not isinstance(row.get("manufacturer"), str) or row["manufacturer"].casefold() != "fimi":
        raise ValueError("Expected a FIMI mapped record")
    if row.get("platform") not in ("aircraft", "android", "ios"):
        raise ValueError("Invalid FIMI source platform")
    if "model" not in row or (row["model"] is not None and not isinstance(row["model"], str)):
        raise ValueError("Invalid model")
    for name in ("run_id", "profile_id", "profile_revision", "parser_version", "mapping_version"):
        if not isinstance(row.get(name), str) or not row[name]:
            raise ValueError(f"Missing {name}")
    if not _int_range(row.get("record_seq"), 0, 2**63 - 1):
        raise ValueError("Invalid record_seq")
    for name in ("record_ref", "parsed_snapshot"):
        if not isinstance(row.get(name), dict):
            raise ValueError(f"Missing {name} object")
    for name in ("observations", "analysis_observations", "issues"):
        if not isinstance(row.get(name), list) or any(not isinstance(item, dict) for item in row[name]):
            raise ValueError(f"Invalid {name} array")
    status = row.get("mapping_status")
    if status not in ("mapped", "partial", "unmapped", "error", "upstream_error"):
        raise ValueError("Invalid mapping_status")
    if status in ("unmapped", "error", "upstream_error") and (row["observations"] or row["analysis_observations"]):
        raise ValueError("Unexpected observations for the mapping status")
    if "normalization" not in row or (row["normalization"] is not None
                                       and not isinstance(row["normalization"], dict)):
        raise ValueError("Invalid normalization slot")
    ref = row["record_ref"]
    if not isinstance(ref.get("record_id"), str) or not ref["record_id"]:
        raise ValueError("Missing record_ref.record_id")
    for name in ("structure", "source", "locator"):
        if not isinstance(ref.get(name), dict):
            raise ValueError(f"Missing record_ref.{name}")
    for name in ("decoded", "decoder", "snapshot"):
        if name not in ref or (ref[name] is not None and not isinstance(ref[name], dict)):
            raise ValueError(f"Invalid record_ref.{name}")
    for name in ("parent_record_id", "session_id", "boot_id", "schema_hash", "snapshot_id"):
        if name not in ref or (ref[name] is not None and not isinstance(ref[name], str)):
            raise ValueError(f"Invalid record_ref.{name}")
    if (not isinstance(ref.get("record_kind"), str) or not ref["record_kind"]
            or ref.get("locator_space") not in ("source", "decoded")):
        raise ValueError("Invalid record_ref kind or locator space")
    if not _int_range(ref.get("source_sequence"), 0, 2**63 - 1):
        raise ValueError("Invalid record_ref.source_sequence")
    for section in ("fields", "captures", "auxiliary", "context_inputs", "errors"):
        items = row["parsed_snapshot"].get(section)
        if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
            raise ValueError(f"Invalid parsed_snapshot.{section}")
    parse_status = row["parsed_snapshot"].get("parse_status")
    if parse_status not in ("ok", "partial", "error", "unsupported"):
        raise ValueError("Invalid parsed_snapshot.parse_status")
    if (parse_status in ("error", "unsupported")) != (status == "upstream_error"):
        raise ValueError("Mapping status does not match the upstream parse status")
    return row


def _int_range(value, start, end):
    return type(value) is int and start <= value <= end


def _number(value):
    if type(value) is int and abs(value) <= 2**53:
        return value
    if type(value) is float and math.isfinite(value):
        return value
    return None


def _field_entries(row):
    for section in ("fields", "captures", "auxiliary"):
        for index, item in enumerate(row["parsed_snapshot"].get(section, ())):
            if isinstance(item, dict):
                yield item, f"/parsed_snapshot/{section}/{index}"


def _snapshot_fields(row):
    indexed = defaultdict(list)
    for item, _ in _field_entries(row):
        name = item.get("field_path")
        if isinstance(name, str):
            indexed[name].append(item)
    return indexed


def _present(row, name):
    candidates = [(item, pointer) for item, pointer in _field_entries(row) if item.get("field_path") == name]
    if len(candidates) == 1:
        item, pointer = candidates[0]
        if item.get("field_status") == "ok" and item.get("presence") == "present":
            return item, pointer
    return None, None


def _identity(locator):
    if isinstance(locator, dict):
        source = locator.get("source_input_ref")
        file = locator.get("file_entry_id", locator.get("evidence_file_id"))
        if isinstance(source, str) and source and isinstance(file, str) and file:
            return source, file
    return None


def _box_file_session_key(row, table):
    """Use the BOX session key if it matches the registered file."""
    if (table not in ("time_position", "behavior", "control")
            or row["profile_id"] != f"{PROFILE_PREFIX}.aircraft.blackbox"):
        return None
    ref = row["record_ref"]
    group_key = ref["structure"].get("box_file_group_key")
    identity = _identity(ref["locator"])
    if ref["locator_space"] == "source" and identity and group_key == "/".join(identity):
        return group_key
    return None


def _decoded_location(ref):
    decoded = ref.get("decoded")
    return decoded.get("locator") if isinstance(decoded, dict) else None


def _reference(row, pointer=None, observation=None):
    ref = row["record_ref"]
    source, file = _identity(ref["locator"])
    return {
        "source_input_ref": source,
        "source_file_ref": file,
        "run_id": row["run_id"],
        "record_id": ref["record_id"],
        "profile_id": row["profile_id"],
        "profile_revision": row["profile_revision"],
        "snapshot_id": ref.get("snapshot_id"),
        "observation_id": observation,
        "path": pointer,
    }


def _basis(kind, unit, definition, *, time_basis=None, coordinate_frame=None,
           reference_key=None, anchor_record_ref=None):
    basis = {
        "kind": kind, "unit": unit, "time_basis": time_basis,
        "coordinate_frame": coordinate_frame, "reference_key": reference_key,
        "anchor_record_ref": anchor_record_ref, "definition": definition, "uncertainty": {},
    }
    digest = _key(basis)
    return {**basis, "key": f"fimi.{kind}.{digest}", "basis_ref": f"fimi.basis.{digest}"}


def _anchor_group(row):
    structure = row["record_ref"]["structure"]
    scope = structure.get("app_evidence_scope")
    label = structure.get("recording_label")
    if all(isinstance(item, str) and item for item in (scope, label)):
        return scope, row["platform"], label
    return None


def _anchor_kind(row):
    structure = row["record_ref"]["structure"]
    name = structure.get("record_structure", "")
    profile = row["profile_id"].rsplit(".", 1)[-1]
    if profile in ("playback", "playback_mapped", "playback_encrypted"):
        if isinstance(name, str) and name.startswith("playback / "):
            return "playback"
    if profile in ("additional_log", "additional_log_encrypted"):
        if name == RELAY or structure.get("log_kind") == "relay":
            return "relay"
    return None


def _profile_confirmed(row):
    prefix = f"{PROFILE_PREFIX}.{row['platform']}."
    return (row["profile_id"].startswith(prefix) and row["profile_revision"] == "1"
            and row["profile_id"].removeprefix(f"{PROFILE_PREFIX}.") in RULES)


def _field_kind(item):
    value_type = item.get("value_type") if item else None
    return _value_kind(value_type) if isinstance(value_type, str) else None


def _relay_bytes(item):
    if (_field_kind(item) == "bytes"
            and item.get("value_encoding") == "binary_base64" and isinstance(item.get("value"), str)):
        try:
            body = base64.b64decode(item["value"], validate=True)
        except (ValueError, binascii.Error):
            return None
        if len(body) == 7 and body[:2] == b"\x0e\x05":
            return body


def _clock_value(item, kind):
    value_type = "int32" if kind == "playback" else "uint64"
    clocks = ("elapsed", "relative", "app_record") if kind == "playback" else ("app_record",)
    semantics = (item.get("source_semantics"),) if item else ()
    if (_field_kind(item) == value_type
            and _unit_matches(semantics, ("ms", "millisecond", "milliseconds"))
            and _semantic_matches(semantics, "time_basis", clocks)
            and item.get("value_encoding") in ("native", "int_decimal")):
        value = item.get("value")
        if item["value_encoding"] == "int_decimal" and isinstance(value, str):
            if re.fullmatch(r"-?[0-9]{1,16}", value):
                value = int(value)
        low, high = (-2**31, 2**31 - 1) if kind == "playback" else (0, 2**52 - 1)
        if _int_range(value, low, high):
            return value
    return None


def _anchor_reference(row, item, pointer):
    ref = row["record_ref"]
    field_locator = item["locator"]
    evidence = _reference(row, pointer=pointer)
    for name, locator in (("record_locator", ref["locator"]),
                          ("field_locator", field_locator), ("decoded_locator", _decoded_location(ref))):
        if isinstance(locator, dict) and locator:
            evidence[name] = locator
    return {**evidence, "record_no": ref["source_sequence"],
            "sequence_space": ref["structure"].get("source_sequence_space", "source"),
            "field": item["field_path"]}


def _ios_cache_reason(elapsed, sequence, definition):
    if elapsed <= -10000:
        return "APP_ANCHOR_IOS_CACHE_EXCLUDED"
    if elapsed < 0 and definition:
        conflict = definition.get("ios_leading_negative_cache_conflict")
        if conflict and sequence <= conflict["last_reversal_playback_sequence"]:
            return "APP_ANCHOR_IOS_NEGATIVE_CACHE_CLOCK_CONFLICT"
        if (elapsed < definition["first_matched_elapsed_ms"]
                or sequence < definition["first_matched_playback_sequence"]):
            return "APP_ANCHOR_IOS_NEGATIVE_CACHE_UNCONFIRMED"
    return None


def _original_order_issues(row):
    return [item["issue_id"] for item in row["issues"]
            if item.get("code") == "SOURCE_SEQUENCE_UNCONFIRMED"
            and isinstance(item.get("issue_id"), str)]


def _original_order_known(row):
    ref = row["record_ref"]
    return (ref.get("locator_space") == "source" and ref["structure"].get("source_sequence_space") != "decoded"
            and not _original_order_issues(row))


@dataclass
class _AnchorPoint:
    body: bytes
    value: int
    sequence: int
    field_ref: dict
    body_ref: dict


@dataclass
class _Log:
    points: list[_AnchorPoint] = field(default_factory=list)
    failure: str | None = None
    order: int = -1
    last_time: int | None = None
    nonnegative_clock_seen: bool = False
    leading_negative_reversal_count: int = 0
    last_leading_negative_reversal_sequence: int | None = None
    rows: int = 0
    original_ids: set[tuple[str, str]] = field(default_factory=set)
    content_signature: object = field(default_factory=hashlib.sha256)
    original_order_confirmed: bool = True
    last_original_sequence: int = -1
    negative_playback_clocks: list[tuple[int, int]] = field(default_factory=list)

    def add(self, row, kind):
        ref = row["record_ref"]
        structure = ref["structure"]
        sequence = structure.get("decoded_source_sequence", ref["source_sequence"])
        original_sequence = ref["source_sequence"]
        if not _original_order_known(row) or original_sequence <= self.last_original_sequence:
            self.original_order_confirmed = False
        self.last_original_sequence = original_sequence
        if not _int_range(sequence, self.order + 1, self.order + 1):
            self.failure = "APP_ANCHOR_ORDER_UNCONFIRMED"
        else:
            self.order = sequence
        self.rows += 1

        if ref.get("locator_space") == "source" and (original := _identity(ref["locator"])) is not None:
            self.original_ids.add(original)
        snapshot = row["parsed_snapshot"]
        problems = {problem.get("code") for problem in snapshot.get("errors", ()) if isinstance(problem, dict)}
        recognized_boundary = problems == {"FIMI_UNSUPPORTED_MESSAGE"} and structure.get("file_complete") is True
        status = snapshot["parse_status"]
        if (structure.get("file_complete") is not True
                or (status != "ok" and not recognized_boundary)):
            self.failure = "APP_ANCHOR_INCOMPLETE_LOG"
        if structure.get("clock_conflict") or structure.get("clock_changed"):
            self.failure = "APP_ANCHOR_CLOCK_CONFLICT"

        name = structure.get("record_structure")
        is_point = name == (PLAYBACK_RELAY if kind == "playback" else RELAY)
        expected_kind = RECORD_KINDS.get(name) if isinstance(name, str) else None
        if name == RELAY:
            expected_kind = "raw_record"
        if expected_kind and ref["record_kind"] != expected_kind:
            self.failure = "APP_ANCHOR_RECORD_KIND_MISMATCH"
        clock_name = "경과시간" if kind == "playback" else "app_record_time_ms"
        clock_field, clock_pointer = _present(row, clock_name)
        clock = _clock_value(clock_field, kind)
        self.content_signature.update(_json([name, clock]).encode("utf-8"))
        if clock is not None:
            if row["platform"] == "ios" and kind == "playback" and clock < 0:
                self.negative_playback_clocks.append((sequence, clock))
            if self.last_time is not None and clock < self.last_time:
                if row["platform"] == "ios" and kind == "playback" and not self.nonnegative_clock_seen:
                    self.leading_negative_reversal_count += 1
                    self.last_leading_negative_reversal_sequence = sequence
                else:
                    self.failure = "APP_ANCHOR_CLOCK_CONFLICT"
            self.nonnegative_clock_seen |= clock >= 0
            self.last_time = clock

        if is_point:
            body_field, body_pointer = _present(row, "relay_body")
            body = _relay_bytes(body_field)
            if clock is None or body is None or _identity(ref["locator"]) is None:
                self.failure = "APP_ANCHOR_INVALID_FIELDS"
                return
            if not all(_within(row, item) for item in (clock_field, body_field)):
                self.failure = "APP_ANCHOR_INVALID_LOCATOR"
                return
            self.points.append(_AnchorPoint(body, clock, sequence,
                                            _anchor_reference(row, clock_field, clock_pointer),
                                            _anchor_reference(row, body_field, body_pointer)))

    def signature(self):
        return self.rows, self.content_signature.digest(), [(point.body, point.value) for point in self.points]


def _byte_range(locator):
    return (isinstance(locator, dict) and _int_range(locator.get("offset"), 0, 2**63 - 1)
            and _int_range(locator.get("length"), 1, 2**63 - 1))


def _within(row, item):
    locator = item.get("locator")
    if not isinstance(locator, dict):
        return False
    ref = row["record_ref"]
    structure = ref["structure"]
    original = ref["locator"]
    profile = row["profile_id"].rsplit(".", 1)[-1]
    protected = profile in ("playback_encrypted", "additional_log_encrypted") and ref["decoded"] is None
    relative_keys = ("relative_byte_offset", "relative_byte_length")
    if protected:
        if (not _original_order_known(row)
                or not _identity(original) or not _byte_range(original)
                or "decoded_source_sequence" in structure
                or not _int_range(structure.get("record_index"), ref["source_sequence"], ref["source_sequence"])):
            return False
        receipt = structure.get("internal_decode")
        if (not isinstance(receipt, dict) or receipt.get("ciphertext_reproduced") is not True
                or receipt.get("decoder_name") != f"fimi-{row['platform']}-flight-log"
                or receipt.get("decoder_version") not in ("1", "2")):
            return False
        digest = receipt.get("output_sha256")
        record_length = receipt.get("record_length")
        if (not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None
                or not _int_range(record_length, 1, original["length"])):
            return False
        outer_elapsed = profile == "playback_encrypted" and item.get("field_path") == "경과시간"
        if outer_elapsed and receipt["decoder_version"] == "2":
            offset = original["offset"] + 4
            return (locator.get("basis") in (None, "source")
                    and not any(key in locator for key in relative_keys)
                    and _byte_range(locator) and original["length"] >= 8
                    and locator["offset"] == offset and locator["length"] == 4
                    and structure.get("original_elapsed_offset") == offset
                    and receipt.get("original_elapsed_offset") == offset)
        if (locator.get("basis") != "decoded_record"
                or any(key in locator for key in ("offset", "length", "byte_offset", "byte_length"))):
            return False
        offset, length = (locator.get(key) for key in relative_keys)
        return _int_range(offset, 0, record_length - 1) and _int_range(length, 1, record_length - offset)

    if locator.get("basis") == "decoded_record" or any(key in locator for key in relative_keys):
        return False
    record = _decoded_location(ref) or original
    return (_byte_range(record) and _byte_range(locator)
            and record["offset"] <= locator["offset"]
            and locator["offset"] + locator["length"] <= record["offset"] + record["length"])


class _MobileLogPairs:
    def __init__(self):
        self.groups = defaultdict(dict)
        self.failures = {}

    def observe(self, row, group):
        kind = _anchor_kind(row)
        if row["platform"] not in MOBILE or group is None or kind is None or not _profile_confirmed(row):
            return
        ref = row["record_ref"]
        representation = _identity(_decoded_location(ref)) or _identity(ref["locator"])
        if representation is None:
            self.failures[group] = "APP_ANCHOR_SOURCE_UNCONFIRMED"
            return
        # Merge copies only when the registered source and ordered anchor records agree.
        key = kind, representation, row["run_id"], row["profile_id"], row["profile_revision"]
        if key not in self.groups[group]:
            self.groups[group][key] = _Log()
        self.groups[group][key].add(row, kind)

    def match(self, group, platform):
        if group in self.failures:
            return None, self.failures[group]
        grouped_files = {"playback": defaultdict(list), "relay": defaultdict(list)}
        for (kind, representation, *_), log in self.groups.get(group, {}).items():
            if len(log.original_ids) > 1:
                return None, "APP_ANCHOR_CONFLICTING_SOURCES"
            original = next(iter(log.original_ids), representation)
            grouped_files[kind][original].append(log)
        candidates = {}
        if not all(grouped_files.values()):
            return None, "APP_ANCHOR_MISSING_COUNTERPART"
        for kind, files in grouped_files.items():
            if len(files) != 1:
                return None, "APP_ANCHOR_AMBIGUOUS_FILES"
            representations = next(iter(files.values()))
            for log in representations:
                if log.failure:
                    return None, log.failure
                if not log.original_order_confirmed:
                    return None, "APP_ANCHOR_ORIGINAL_ORDER_UNCONFIRMED"
            first = representations[0]
            if any(log.signature() != first.signature() for log in representations[1:]):
                return None, "APP_ANCHOR_CONFLICTING_COPIES"
            candidates[kind] = first

        playback, relay = candidates["playback"].points, candidates["relay"].points
        excluded = 0
        if (platform == "ios" and len(playback) == len(relay) + 1 and playback[0].value < 0):
            playback = playback[1:]
            excluded = 1
        if len(playback) != len(relay):
            return None, "APP_ANCHOR_COUNT_MISMATCH"
        if len(relay) < 2:
            return None, "APP_ANCHOR_INSUFFICIENT_PAIRS"
        cache = candidates["playback"]
        last_cache_reversal = cache.last_leading_negative_reversal_sequence
        if last_cache_reversal is not None and (playback[0].value < 0 or playback[0].sequence <= last_cache_reversal):
            return None, "APP_ANCHOR_CLOCK_CONFLICT"
        if any(left.body != right.body for left, right in zip(playback, relay, strict=True)):
            return None, "APP_ANCHOR_BODY_MISMATCH"
        if len({(left.body, left.value, right.value) for left, right in zip(playback, relay, strict=True)}) < 2:
            return None, "APP_ANCHOR_AMBIGUOUS_PAIRS"
        return (playback, relay, candidates, excluded), None


def _clock_alignment(playback, relay):
    origins = [right.value - left.value for left, right in zip(playback, relay, strict=True)]
    origin = median(origins)
    return origin, [abs(value - origin) for value in origins]


def _compact_clock_proof(row, evidence):
    return {
        **evidence,
        "definition": {key: value for key, value in evidence["definition"].items() if key != "evidence_refs"},
        "artifact_ref": {"run_id": row["run_id"], "record_seq": row["record_seq"],
                         "record_id": row["record_ref"]["record_id"]},
    }


class _Anchors:
    def __init__(self, tolerance, *, compact_clocks=False):
        self.tolerance = tolerance
        self.pairs = _MobileLogPairs()
        self.results = {}
        self.published = {} if compact_clocks else None

    def publish(self, row, evidence):
        if self.published is None:
            return deepcopy(evidence)
        key = evidence["key"]
        if key in self.published:
            return self.published[key]
        self.published[key] = _compact_clock_proof(row, evidence)
        return evidence

    def observe(self, row):
        if self.tolerance is not None:
            self.pairs.observe(row, _anchor_group(row))

    def get(self, row):
        group = _anchor_group(row)
        if group is None:
            return None, "APP_ANCHOR_SCOPE_UNCONFIRMED"
        if self._tolerance(row["platform"]) is None:
            return None, "APP_ANCHOR_TOLERANCE_REQUIRED"
        if group not in self.results:
            self.results[group] = self._resolve(group)
        return self.results[group]

    def _tolerance(self, platform):
        return self.tolerance.get(platform) if isinstance(self.tolerance, dict) else self.tolerance

    def _resolve(self, group):
        match, error = self.pairs.match(group, group[1])
        if match is None:
            return None, error
        playback, relay, candidates, excluded = match
        cache = candidates["playback"]
        last_cache_reversal = cache.last_leading_negative_reversal_sequence

        origin, residuals = _clock_alignment(playback, relay)
        residuals.sort()
        tolerance = self._tolerance(group[1])
        if residuals[-1] > tolerance:
            return None, "APP_ANCHOR_RESIDUAL_EXCEEDED"
        pairs = [{"playback_clock": left.field_ref, "playback_body": left.body_ref,
                  "relay_clock": right.field_ref, "relay_body": right.body_ref}
                 for left, right in zip(playback, relay, strict=True)]
        definition = {
            "description": "UTC of the app record or reception clock from its matched playback and relay",
            "scope": {"app_evidence_scope": group[0], "platform": group[1], "recording_label": group[2]},
            "time_basis": "app_record",
            "formula": "(A + elapsed_ms) / 1000",
            "A_ms": origin,
            "pair_count": len(pairs),
            "evidence_refs": pairs,
            "anchor_tolerance_ms": tolerance,
            "max_residual_ms": residuals[-1],
            "p95_residual_ms": residuals[math.ceil(0.95 * len(residuals)) - 1],
            "excluded_leading_relay_count": excluded,
            "first_matched_elapsed_ms": playback[0].value,
            "first_matched_playback_sequence": playback[0].sequence,
            "original_order_confirmed": {kind: log.original_order_confirmed for kind, log in candidates.items()},
        }
        if last_cache_reversal is not None:
            definition["ios_leading_negative_cache_conflict"] = {
                "reversal_count": cache.leading_negative_reversal_count,
                "last_reversal_playback_sequence": last_cache_reversal,
            }
        definition["excluded_cache_count"] = sum(
            _ios_cache_reason(elapsed, sequence, definition) is not None
            for sequence, elapsed in cache.negative_playback_clocks
        )
        anchor = {key: value for key, value in relay[0].field_ref.items()
                  if key in ("source_input_ref", "source_file_ref", "run_id", "record_id",
                             "profile_id", "profile_revision", "snapshot_id")}
        evidence = {
            "key": f"fimi.app_record.{_key([group, definition, anchor])}",
            "time_basis": "UTC", "unit": "s", "definition": definition, "anchor_record_ref": anchor,
        }
        return evidence, None


@dataclass
class _Value:
    column: str
    value: object = None
    status: str = "valid"
    direct: bool = False
    reason: str | None = None
    unit: str | None = None
    time_basis: str | None = None
    coordinate_frame: str | None = None
    basis: dict | None = None
    rule: str = "preserve"
    context: dict = field(default_factory=dict)
    extra_refs: tuple[dict, ...] = ()


def _unavailable(column, reason, **kwargs):
    return _Value(column, status="unavailable", reason=reason, **kwargs)


def _format_value(row, observation, value, basis_kind, formula, params, *, height_ref=None):
    sources = observation["source_fields"]
    basis = {
        "basis_kind": basis_kind, "formula": formula, "params": params, "height_ref": height_ref,
        "status": "confirmed", "platform": row["platform"], "profile_id": row["profile_id"],
        "profile_revision": row["profile_revision"],
        "source_format": [{"field_path": source["field_path"], "value_type": source["value_type"]}
                          for source in sources],
    }
    return {"value": value, "norm_status": "confirmed", "basis_id": f"fimi.format.{_key(basis)}",
            "value_basis": basis}


def _relative_basis(row, origin, source_field, divisor):
    source_id = _identity(row["record_ref"]["locator"])
    ref = row["record_ref"]
    scope = {"source_input_ref": source_id[0], "source_file_ref": source_id[1],
             "session_id": ref.get("session_id"), "boot_id": ref.get("boot_id")}
    definition = {
        "description": f"The {origin} counter in its documented source units",
        "scope": scope, "origin": origin, "source_field": source_field, "divisor": divisor,
        "profile_id": row["profile_id"], "profile_revision": row["profile_revision"],
        "evidence_refs": [{"source_input_ref": source_id[0], "source_file_ref": source_id[1]}],
    }
    return _basis("time", "s", definition, time_basis="relative",
                  reference_key=f"fimi.{origin}.{_key(scope)}")


def _semantic_matches(semantics, name, expected):
    for source in semantics:
        if source is not None and (not isinstance(source, dict) or source.get(name) not in (*expected, None)):
            return False
    return True


def _unit_matches(semantics, expected):
    return _semantic_matches(semantics, "unit", expected)


def _elapsed(row, observation, origin, divisor, input_limits=None):
    column = TARGET_COLUMNS[observation["common_field"]]
    source = observation["source_fields"][0]
    raw = source.get("value")
    kwargs = {"unit": "s", "time_basis": "relative", "rule": f"{origin}_elapsed"}
    units = {1: ("s", "second", "seconds"), 10: ("0.1 s", "decisecond"), 1000: ("ms", "millisecond", "milliseconds")}
    semantics = (source.get("source_semantics"), observation.get("source_semantics"))
    clocks = ("elapsed", "relative", "app_record") if origin == "app_log" else ("elapsed", "relative")
    if not _unit_matches(semantics, units[divisor]) or not _semantic_matches(semantics, "time_basis", clocks):
        return _unavailable(column, "SOURCE_SEMANTICS_CONFLICT", **kwargs)
    if input_limits is None:
        value = _decimal_value(raw)
    else:
        value = raw if source.get("value_encoding") == "native" and _int_range(raw, *input_limits) else None
    if value is None:
        return _unavailable(column, "FIMI_INVALID_ELAPSED", **kwargs)
    value /= divisor
    context = {"origin": origin, "source_divisor": divisor, "elapsed_seconds": value}
    if value < 0:
        return _unavailable(column, "FIMI_NEGATIVE_ELAPSED", context=context, **kwargs)
    basis = _relative_basis(row, origin, source["field_path"], divisor)
    return _Value(column, value=value, basis=basis, context=context, **kwargs)


def _decimal_value(raw):
    if isinstance(raw, str) and len(raw) <= 128 and DECIMAL_TEXT.fullmatch(raw):
        try:
            decimal = Decimal(raw)
            value = _number(float(decimal))
        except (InvalidOperation, OverflowError):
            return None
        if value != 0 or decimal.is_zero():
            return value
    return None


def _is_wgs84(value):
    return isinstance(value, str) and value.upper().replace(" ", "").rstrip("\x00") in (
        "WGS84", "WGS-84", "EPSG:4326",
    )


def _rational(value):
    if isinstance(value, dict):
        numerator, denominator = value.get("numerator"), value.get("denominator")
        if _int_range(numerator, 0, 2**32 - 1) and _int_range(denominator, 1, 2**32 - 1):
            return Fraction(numerator, denominator)
    return None


def _dms(value, direction, positive, negative):
    if not isinstance(value, list) or len(value) != 3 or direction not in (positive, negative):
        return None
    degrees, minutes, seconds = (_rational(component) for component in value)
    if degrees is None or minutes is None or seconds is None or minutes >= 60 or seconds >= 60:
        return None
    return float((degrees + minutes / 60 + seconds / 3600) * (-1 if direction == negative else 1))


def _scoped_spatial_basis(row, role, definition):
    source, file = _identity(row["record_ref"]["locator"])
    source_ref = {"source_input_ref": source, "source_file_ref": file}
    scope = {**source_ref, "profile_id": row["profile_id"], "profile_revision": row["profile_revision"],
             "record_structure": row["record_ref"]["structure"]["record_structure"],
             "observation_role": role}
    if coordinate_role := definition.get("coordinate_role"):
        scope["coordinate_role"] = coordinate_role
    if digest := row["record_ref"]["source"].get("source_sha256"):
        scope["source_sha256"] = digest
    return {**definition, "scope": scope, "evidence_refs": [source_ref]}


def _position(row, observation, media, *, proof=None, home=False):
    column, limit, _, directions = GEO_FIELDS[observation["common_field"]]
    sources = observation["source_fields"]
    structure = row["record_ref"]["structure"].get("record_structure")
    native_layout = structure in (BOX_ATTITUDE, FC_YAW, FC_VELOCITY)
    datum, datum_pointer = _present(row, "GPS.GPSMapDatum") if media else (None, None)
    if media:
        value = _dms(sources[0].get("value"), sources[1].get("value"), *directions)
        datum_known = datum is not None and _is_wgs84(datum.get("value"))
    else:
        value = _number(sources[0].get("value")) if sources[0].get("value_encoding") == "native" else None
        semantic_sources = (sources[0].get("source_semantics", {}), observation.get("source_semantics", {}))
        declared = [semantics[key] for semantics in semantic_sources for key in ("crs", "coordinate_frame")
                    if key in semantics and semantics[key] is not None]
        declared_wgs84 = all(_is_wgs84(item) for item in declared)
        if proof and not declared_wgs84:
            return _unavailable(column, "SOURCE_SEMANTICS_CONFLICT", rule="degree")
        datum_known = (not native_layout and (bool(declared) or proof is not None) and declared_wgs84)
        for semantics in semantic_sources:
            if semantics.get("unit") not in (None, "deg", "degree", "degrees"):
                return _unavailable(column, "SOURCE_SEMANTICS_CONFLICT", rule="degree")

    rule = "exif_dms" if media else "degree"
    if value is None or not -limit <= value <= limit:
        return _unavailable(column, "FIMI_COORDINATE_RANGE_OR_TYPE", rule=rule)
    formula = "(d + m/60 + s/3600) times direction" if media else "raw"
    params = {"unit": "degree"}
    if media:
        params.update(rational="numerator/denominator", positive=directions[0], negative=directions[1])
    context = {
        "decimal_degrees": value, "datum_status": "confirmed" if datum_known else "unconfirmed",
        "fimi": {column: _format_value(row, observation, value, "position", formula, params)},
    }
    if media:
        context["coordinate_role"] = "media_exif_gps"
    if home or (structure in NATIVE_TRACK_ROWS and not datum_known):
        if not _original_order_known(row):
            return _unavailable(column, "FIMI_ORIGINAL_RECORD_ORDER_UNCONFIRMED", unit="deg", context=context,
                                rule=rule)
        coordinate_role = HOME_POINT if home else "gnss_position"
        if structure in (BOX_ATTITUDE, FC_YAW):
            coordinate_role = ("secondary_control_frame_position"
                               if sources[0]["field_path"] in ("lat_alt", "lon_alt") else "control_frame_position")
        if not _semantic_matches(semantic_sources, "coordinate_role", (coordinate_role,)):
            return _unavailable(column, "SOURCE_SEMANTICS_CONFLICT", rule=rule)
        context["coordinate_role"] = coordinate_role
        if structure in (BOX_ATTITUDE, FC_YAW):
            return _unavailable(column, "FIMI_CONTROL_COORDINATE_NOT_NAVIGATION", unit="deg",
                                context=context, rule="control_coordinate_withheld")
        definition = _scoped_spatial_basis(row, _group(observation)[0], {
            "description": "Reported FIMI angular coordinates",
            "datum_status": context["datum_status"], "coordinate_role": coordinate_role, "formula": formula,
        })
        frame = "WGS84" if datum_known else "GNSS_NATIVE"
        if datum_known:
            definition["crs"] = "EPSG:4326"
        else:
            definition["source_only"] = True
        if proof:
            definition["physical_evidence"] = context["physical_evidence"] = dict(proof)
        basis = _basis("position", "deg", definition, coordinate_frame=frame)
        return _Value(column, value=value, status="valid" if datum_known else "preserved",
                      unit="deg", coordinate_frame=frame, basis=basis, rule="reported_gnss_degrees", context=context)
    if not datum_known:
        context["fimi"][column]["norm_status"] = "unconfirmed"
        evidence = ()
        if media and datum is not None and isinstance(datum.get("value"), str):
            context["reported_datum"] = datum["value"]
            evidence = (_reference(row, pointer=datum_pointer),)
        return _unavailable(column, "FIMI_POSITION_DATUM_UNCONFIRMED", unit="deg", coordinate_frame="GNSS_NATIVE",
                            rule=rule, context=context, extra_refs=evidence)
    if not media and proof is None:
        return _Value(column, value=value, direct=True, coordinate_frame="WGS84", rule=rule, context=context)

    scope = {"profile_id": row["profile_id"], "profile_revision": row["profile_revision"],
             "platform": row["platform"]}
    evidence = ()
    if media:
        description = "EXIF DMS in documented WGS84"
        evidence = (_reference(row, pointer=datum_pointer),)
        evidence_refs = list(evidence)
    else:
        description = "FIMI decimal degrees with source-scoped WGS84 evidence"
        source, file = _identity(row["record_ref"]["locator"])
        scope.update(source_input_ref=source, source_file_ref=file,
                     source_sha256=row["record_ref"]["source"]["source_sha256"])
        evidence_refs = [{"source_input_ref": source, "source_file_ref": file}]
        context["physical_evidence"] = dict(proof)
    definition = {
        "description": description,
        "crs": "EPSG:4326",
        "scope": scope,
        "evidence_refs": evidence_refs,
        "formula": formula,
    }
    if proof is not None:
        definition["physical_evidence"] = dict(proof)
    basis = _basis("position", "deg", definition, coordinate_frame="WGS84")
    return _Value(column, value=value, unit="deg", coordinate_frame="WGS84", basis=basis,
                  rule=rule, context=context, extra_refs=evidence)


def _motion(row, observation, structure, path, proofs):
    common = observation["common_field"]
    column = MOTION_COLUMNS[common]
    platform = row["platform"]
    speed_field = "groupSpeed" if platform == "android" else "groundSpeed"
    proof = None
    qualifiers = {}
    fc_motion = FC_MOTION.get(common)
    if fc_motion and (structure, path) == fc_motion[:2]:
        unit, qualifiers = fc_motion[2:]
        source_unit, divisor, rule = f"0.01 {unit}", 100, "mobile_fc_motion"
    elif common == "horizontal_speed" and path == speed_field:
        unit, source_unit, divisor, rule = "m/s", "0.01 m/s", 100, "mobile_horizontal_speed"
    elif common == "vertical_speed" and path == "downVelocity":
        proof = proofs.get("up_positive_vertical")
        if proof is None:
            return _unavailable(column, "FIMI_VERTICAL_DIRECTION_UNCONFIRMED", unit="m/s",
                                rule="mobile_vertical_speed")
        unit, source_unit, divisor, rule = "m/s", "0.01 m/s", 100, "mobile_vertical_speed"
        qualifiers = {"axis": "up"}
    elif common == "heading" and path == "headingAngle":
        proof = proofs.get("clockwise_true_north_heading")
        if platform != "ios" and proof is None:
            return _unavailable(column, "FIMI_HEADING_REFERENCE_UNCONFIRMED", unit="deg",
                                rule="mobile_heading")
        unit, source_unit, divisor, rule = "deg", "0.1 deg", 10, "mobile_heading"
        qualifiers = {"reference": "true_north"}
        if proof is not None:
            qualifiers["direction"] = "clockwise"
    elif common in ATTITUDE_AXES and path == f"{common}Angle":
        proof = proofs.get("box_signed_attitude")
        if proof is None:
            return _unavailable(column, "FIMI_ATTITUDE_AXIS_UNCONFIRMED", unit="deg", rule="mobile_attitude")
        unit, source_unit, divisor, rule = "deg", "0.1 deg", 10, "mobile_attitude"
        qualifiers = {"axis": ATTITUDE_AXES[common], "direction": "right_hand"}
    else:
        return _unavailable(column, "FIMI_NORMALIZATION_RULE_UNCONFIRMED", rule="unconfirmed")

    source = observation["source_fields"][0]
    declared = source.get("source_semantics", {})
    semantics = (declared, observation.get("source_semantics"))
    if (declared.get("unit") != source_unit or not _unit_matches(semantics, (source_unit,))
            or common == "heading" and platform == "ios" and declared.get("reference") != "true_north"
            or fc_motion and any(declared.get(key) != value for key, value in qualifiers.items())
            or any(not _semantic_matches(semantics, key, (value,)) for key, value in qualifiers.items())):
        return _unavailable(column, "SOURCE_SEMANTICS_CONFLICT", unit=unit, rule=rule)

    raw = source.get("value")
    if source.get("value_encoding") != "native" or not _int_range(raw, -2**15, 2**15 - 1):
        return _unavailable(column, "FIMI_INVALID_MOTION_VALUE", unit=unit, rule=rule)
    if common == "yaw" and not -18000 <= raw <= 18000:
        return _unavailable(column, "FIMI_INVALID_MOTION_VALUE", unit=unit, rule=rule)
    if common == "horizontal_speed" and raw < 0:
        return _unavailable(column, "FIMI_NEGATIVE_HORIZONTAL_SPEED", unit=unit, rule=rule)
    context = {"source_unit": source_unit, "source_divisor": divisor, **qualifiers}
    if proof is not None:
        context["physical_evidence"] = dict(proof)
    return _Value(column, value=raw / divisor, unit=unit, rule=rule, context=context)


def _height(row, observation, *, relative=False, media=False, proof=None):
    sources = observation["source_fields"]
    if media:
        value = _rational(sources[0].get("value"))
        ref = sources[1].get("value")
        if value is None or not _int_range(ref, 0, 1):
            return _unavailable("height_m", "FIMI_INVALID_EXIF_HEIGHT", rule="exif_height")
        value = float(-value if ref == 1 else value)
    else:
        value = _number(sources[0].get("value")) if sources[0].get("value_encoding") == "native" else None
    rule = "exif_height" if media else "height_m"
    semantics = (sources[0].get("source_semantics"), observation.get("source_semantics"))
    height_kind = (semantics[0] or {}).get("height_kind")
    if (not _unit_matches(semantics, ("m", "meter", "meters"))
            or height_kind not in (None, "barometric", "gnss")
            or not _semantic_matches(semantics, "height_kind", (height_kind,))
            or (relative or proof is not None)
            and not _semantic_matches(semantics, "height_ref", ("relative", "takeoff_relative"))
            or (relative or proof is not None) and (
                not _semantic_matches(semantics, "reference", ("takeoff",))
                or not _semantic_matches(semantics, "axis", ("up",))
            )):
        return _unavailable("height_m", "SOURCE_SEMANTICS_CONFLICT", rule=rule)
    if value is None:
        return _unavailable("height_m", "FIMI_INVALID_HEIGHT", rule=rule)
    if proof is not None:
        source, file = _identity(row["record_ref"]["locator"])
        evidence = {key: proof[key] for key in ("evidence_id", "evidence_sha256")}
        reference = {"source_input_ref": source, "source_file_ref": file}
        basis = _basis("height", "m", {
            "description": "FIMI mobile height verified against the BOX takeoff origin",
            "origin_kind": "takeoff", "axis": "up", "formula": "raw",
            "scope": {**reference, "profile_id": row["profile_id"],
                      "profile_revision": row["profile_revision"],
                      "source_sha256": row["record_ref"]["source"]["source_sha256"]},
            "evidence_refs": [reference], "physical_evidence": evidence,
        })
        context = {"height_ref": "takeoff_relative", "axis": "up", "physical_evidence": evidence}
        return _Value("height_m", value=value, unit="m", basis=basis,
                      rule="reviewed_mobile_takeoff_height", context=context)
    height_ref = "relative" if relative else "unknown"
    context = {"height_value_m": value, "height_ref": height_ref}
    if not relative:
        context["origin_status"] = "unconfirmed"
        params = {"unit": "m"}
        formula = "raw"
        if media:
            params.update(rational="numerator/denominator", ref_0=1, ref_1=-1)
            formula = "rational times direction"
        context["fimi"] = {"height_value_m": _format_value(
            row, observation, value, "height", formula, params, height_ref=height_ref,
        )}
        context["fimi"]["height_value_m"]["norm_status"] = "unconfirmed"
        if height_kind is not None:
            context["height_kind"] = height_kind
        layout = row["record_ref"]["structure"]["record_structure"]
        if not media and layout in NATIVE_HEIGHT_ROWS and _original_order_known(row):
            definition = _scoped_spatial_basis(row, _group(observation)[0], {
                "description": "Reported FIMI height in metres with unconfirmed reference",
                "origin_status": "unconfirmed", "source_only": True, "formula": formula,
            })
            if height_kind is not None:
                definition["height_kind"] = height_kind
            return _Value("height_m", value=value, status="preserved", unit="m", basis=_basis("height", "m", definition),
                          rule=rule, context=context)
        return _unavailable("height_m", "FIMI_HEIGHT_DATUM_UNCONFIRMED", unit="m", rule=rule, context=context)

    return _Value("height_m", value=value, direct=True, rule=rule, context=context)


def _still_capture_time(row):
    column, rule = "media_start_utc_s", "still_capture_time"
    offset, offset_path = _present(row, "Exif.OffsetTimeOriginal")
    raw_offset = offset.get("value") if offset is not None else None
    if raw_offset in (None, "", "      ", "   :  "):
        return _unavailable(column, "missing_timezone", rule=rule)
    match = EXIF_UTC_OFFSET.fullmatch(raw_offset) if isinstance(raw_offset, str) else None
    if match is None or _field_kind(offset) != "string" or offset.get("value_encoding") != "native":
        return _unavailable(column, "FIMI_INVALID_CAPTURE_TIME_OFFSET", rule=rule)
    date, date_path = _present(row, "Exif.DateTimeOriginal")
    try:
        local = datetime.strptime(date["value"], "%Y:%m:%d %H:%M:%S")
    except (KeyError, TypeError, ValueError):
        return _unavailable(column, "FIMI_INVALID_CAPTURE_DATE", rule=rule)
    sign, hours, minutes = match.groups()
    offset_seconds = (int(hours) * 3600 + int(minutes) * 60) * (-1 if sign == "-" else 1)
    utc_seconds = (local - datetime(1970, 1, 1)).total_seconds() - offset_seconds
    evidence = (_anchor_reference(row, date, date_path), _anchor_reference(row, offset, offset_path))
    basis = _basis("time", "s", {
        "origin": "unix_epoch", "time_role": "still_capture",
        "formula": "EXIF local calendar time minus EXIF UTC offset",
        "evidence_refs": list(evidence),
    }, time_basis="UTC", anchor_record_ref=_reference(row, pointer=date_path))
    context = {"time_role": "still_capture", "recorded_local_time": date["value"],
               "recorded_utc_offset": raw_offset, "utc_offset_s": offset_seconds}
    return _Value(column, value=utc_seconds, unit="s", time_basis="UTC", basis=basis,
                  rule=rule, context=context, extra_refs=evidence)


def _app_time(row, result, observation, anchors):
    elapsed = observation["source_fields"][0].get("value")
    evidence, reason = anchors.get(row)
    definition = evidence["definition"] if evidence else {}
    cache_conflict = definition.get("ios_leading_negative_cache_conflict")
    ref = row["record_ref"]
    sequence = ref["structure"].get("decoded_source_sequence", ref["source_sequence"])
    elapsed_field, pointer = _present(row, "경과시간")
    if not _int_range(elapsed, -2**31, 2**31 - 1):
        reason = "APP_ANCHOR_ELAPSED_UNCONFIRMED"
    elif result.reason == "SOURCE_SEMANTICS_CONFLICT":
        reason = "APP_ANCHOR_ELAPSED_UNCONFIRMED"
    elif row["platform"] == "ios" and elapsed <= -10000:
        reason = "APP_ANCHOR_IOS_CACHE_EXCLUDED"
    elif not _original_order_known(row):
        reason = "APP_ANCHOR_ORIGINAL_ORDER_UNCONFIRMED"
    elif (elapsed_field is None or elapsed_field != observation["source_fields"][0]
          or not _within(row, elapsed_field)):
        reason = "APP_ANCHOR_INVALID_LOCATOR"
    elif row["platform"] == "ios":
        reason = _ios_cache_reason(elapsed, sequence, definition) or reason
    context = {"app_record_time_status": "unconfirmed", "app_record_time_utc_s": None}
    projected = {"value": None, "norm_status": "unconfirmed", "basis_id": None}
    if reason is None and evidence is not None:
        # Keep derived app UTC and its evidence in the log clock quality context.
        context = {
            "app_record_time_status": "confirmed",
            "app_record_time_utc_s": (definition["A_ms"] + elapsed) / 1000,
            "app_record_time_basis": "app_record",
            "app_record_time_evidence": anchors.publish(row, evidence),
        }
        projected = {
            "value": context["app_record_time_utc_s"], "norm_status": "confirmed",
            "basis_id": evidence["key"], "time_basis": "app_record",
            "source_ref": _anchor_reference(row, elapsed_field, pointer),
        }
    else:
        context["app_record_time_reason_code"] = reason
        if cache_conflict and reason in {"APP_ANCHOR_IOS_CACHE_EXCLUDED",
                                        "APP_ANCHOR_IOS_NEGATIVE_CACHE_CLOCK_CONFLICT",
                                        "APP_ANCHOR_IOS_NEGATIVE_CACHE_UNCONFIRMED"}:
            context["app_record_time_cache_exclusion"] = {
                **cache_conflict, "playback_sequence": sequence,
                "first_matched_playback_sequence": definition["first_matched_playback_sequence"],
            }
    context["fimi"] = {"sample_time_abs": projected}
    result.context.update(context)
    return reason


def _convert(row, observation, anchors, proofs):
    common = observation["common_field"]
    platform = row["platform"]
    structure = row["record_ref"]["structure"].get("record_structure")
    paths = tuple(item["field_path"] for item in observation["source_fields"])
    if observation["presence"] == "explicit_null":
        return [_Value(TARGET_COLUMNS[common], status="source_null", rule="source_null")], None
    if (common == "app_version" and platform == "android" and structure == INSTALL_CACHE
            and paths == ("install_version_code",)):
        value = observation["raw_value"]
        rule = "android_install_version_code"
        if row["record_ref"]["locator_space"] != "source" or not _original_order_known(row):
            return [_unavailable("app_version", "FIMI_INSTALL_CACHE_SOURCE_UNCONFIRMED", rule=rule)], None
        if observation["raw_value_encoding"] != "native" or not _int_range(value, 1, 2**31 - 1):
            return [_unavailable("app_version", "FIMI_INSTALL_VERSION_CODE_UNCONFIRMED", rule=rule)], None
        source = observation["source_fields"][0]
        context = {"version_kind": "versionCode", "raw_version_code": value,
                   "source_field_location": source["locator"]}
        return [_Value("app_version", value=str(value), rule=rule, context=context)], None
    if (platform in MOBILE and structure in (FC_POSITION, FC_YAW, FC_VELOCITY)
            and common in MOTION_COLUMNS and len(paths) == 1):
        return [_motion(row, observation, structure, paths[0], proofs)], None

    if common == "on_ground" and platform == "aircraft" and structure == BOX_POSITION and paths == ("in_air",):
        value = observation["raw_value"]
        rule = "box_in_air_inversion"
        if observation["raw_value_encoding"] != "native" or not _int_range(value, 0, 1):
            return [_unavailable("on_ground", "FIMI_IN_AIR_CODE_UNCONFIRMED", rule=rule)], None
        return [_Value("on_ground", value=1 - value, rule=rule, context={"raw_in_air": value})], None

    if common == "flight_state" and platform in MOBILE and structure == FC_HEART and paths == ("flightPhase",):
        for kind, value in BOX_GROUND_STATES.items():
            if kind in proofs:
                return [_Value("on_ground", value=value, rule="reviewed_box_ground_state",
                               context={"raw_flight_phase": observation["raw_value"],
                                        "box_ground_evidence": proofs[kind]})], None

    if (common in ("raw_boot_elapsed", "raw_sample_time") and platform == "aircraft"
            and structure in BOX_TIME_ROWS and paths == ("ts",)):
        utc = _unavailable("sample_time_utc_s", "FIMI_FC_UTC_UNCONFIRMED", rule="fc_relative_only")
        utc.context["fimi"] = {"sample_time_abs": {"value": None, "norm_status": "unconfirmed",
                                                  "basis_id": None}}
        if common == "raw_sample_time":
            return [utc], None
        return [_elapsed(row, observation, "fc_boot", 1000, (0, 2**32 - 1)), utc], None
    if (common == "media_starttime" and platform == "aircraft" and structure == MEDIA
            and paths == ("Exif.DateTimeOriginal",)):
        return [_still_capture_time(row)], None
    if platform in MOBILE:
        fc_limits = (-2**15, 2**15 - 1) if platform == "android" else (0, 2**16 - 1)
        boot_field = "startUpTime" if platform == "android" else "startupTime"
        if common == "raw_boot_elapsed":
            if structure == FC_HEART and paths == (boot_field,):
                return [_elapsed(row, observation, "fc_boot", 10, fc_limits)], None
            if structure == SETTING and paths == ("startupTime",):
                divisor = 10 if platform == "android" else 1
                return [_elapsed(row, observation, "fc_boot_setting", divisor)], None
        if common == "raw_flight_elapsed":
            if structure == FC_HEART and paths == ("flightTime",):
                return [_elapsed(row, observation, "fc_flight", 10, fc_limits)], None
            if structure in FC_LOG_ROWS and paths == ("fc_flight_time",):
                return [_elapsed(row, observation, "fc_flight", 10, (0, 2**16 - 1))], None
        if common == "raw_sample_time" and structure == FC_HEART and paths == (boot_field,):
            return [_unavailable("sample_time_utc_s", "FIMI_FC_UTC_UNCONFIRMED",
                                 rule="fc_relative_only")], None
        if common == "raw_sample_time" and structure == FC_POSITION and paths == ("경과시간",):
            # Its paired position and verified app clock are resolved together.
            return [_unavailable("sample_time_utc_s", "APP_ANCHOR_ELAPSED_UNCONFIRMED", unit="s",
                                 time_basis="UTC", rule="app_position_sample_time",
                                 context={"clock_role": "app_record"})], None
        if common == "raw_log_elapsed" and structure in PLAYBACK_ROWS and paths == ("경과시간",):
            result = _elapsed(row, observation, "app_log", 1000, (-2**31, 2**31 - 1))
            return [result], _app_time(row, result, observation, anchors)
    if common in GEO_FIELDS:
        field_name = "latitude" if common == "raw_latitude" else "longitude"
        if (structure in (BOX_POSITION, FC_HOME) and paths == (f"home_{field_name[:3]}",)
                and observation["role"] == f"{HOME_POINT}.{common}"):
            return [_position(row, observation, media=False, proof=proofs.get("home_wgs84"), home=True)], None
        if (platform in MOBILE and structure == FC_YAW
                and paths in ((field_name[:3],), (f"{field_name[:3]}_alt",))):
            return [_position(row, observation, media=False)], None
        if platform in MOBILE and structure == FC_VELOCITY and paths == (field_name[:3],):
            return [_position(row, observation, media=False)], None
        if platform == "aircraft" and structure == BOX_ATTITUDE and paths in (
                (field_name[:3],), (f"{field_name[:3]}_alt",)):
            # Keep the attitude frame's datum separate from the navigation frame.
            return [_position(row, observation, media=False)], None
        if ((platform == "aircraft" and structure == BOX_POSITION and paths == (field_name[:3],)) or
                (platform in MOBILE and structure == FC_POSITION and paths == (field_name,))):
            return [_position(row, observation, media=False, proof=proofs.get("wgs84"))], None
        if platform == "aircraft" and structure == MEDIA and paths == GEO_FIELDS[common][2]:
            return [_position(row, observation, media=True)], None
    if common == "raw_altitude":
        if platform == "aircraft" and structure == BOX_ATTITUDE and paths == ("rel_alt",):
            return [_height(row, observation, relative=True)], None
        height = None
        if platform in MOBILE and structure == FC_POSITION and paths == ("height",):
            height = _height(row, observation, proof=proofs.get("takeoff_relative_height"))
        elif platform in MOBILE and (structure, paths) in (
            (FC_BAROMETRIC, ("baro_alt",)), (FC_VELOCITY, ("gnss_alt",)),
        ):
            height = _height(row, observation)
        elif platform == "aircraft" and structure == MEDIA and paths == ("GPS.GPSAltitude", "GPS.GPSAltitudeRef"):
            height = _height(row, observation, media=True)
        if height is not None:
            if height.basis is None:
                return [height], None
            return [height, _Value("height_ref", value=height.context["height_ref"], status=height.status, basis=height.basis,
                                   rule=height.rule, context=height.context)], None
    return [_unavailable(TARGET_COLUMNS[common], "FIMI_NORMALIZATION_RULE_UNCONFIRMED", rule="unconfirmed")], None



def _issue(row, prefix, issues, code, observation=None, *, severity="warning",
           stage="normalization", result_id=None, rule_id=None, causes=()):
    ref = row["record_ref"]
    issue = {
        "issue_id": f"{prefix}.issue.{len(issues)}",
        "stage": stage,
        "code": code,
        "severity": severity,
        "message": code.replace("_", " ").lower(),
        "record_id": ref["record_id"],
        "field_path": None,
        "locator": ref["locator"],
        "rule_id": rule_id,
        "cause_issue_ids": list(causes),
    }
    if observation:
        issue["observation_id"] = observation.get("observation_id")
        sources = observation.get("source_fields")
        if isinstance(sources, list) and sources and isinstance(sources[0], dict):
            source = sources[0]
            issue["field_path"] = source.get("field_path")
            issue["locator"] = source.get("locator") or ref["locator"]
            for key in ("parent_ref", "array_index"):
                if key in source:
                    issue[key] = source[key]
    if result_id:
        issue["result_id"] = result_id
    issues.append(issue)


def _check_observation(observation, snapshots):
    presence = observation.get("presence")
    sources = observation.get("source_fields")
    roles_valid = all(isinstance(observation.get(key), str) and observation[key]
                      for key in ("role", "observation_id", "mapping_rule_id", "mapping_condition_id"))
    if (not roles_valid or presence not in ("present", "explicit_null")
            or observation.get("mapping_status") not in ("mapped", "partial")
            or not isinstance(sources, list) or not sources):
        return "FIMI_INVALID_OBSERVATION"
    for source in sources:
        if not isinstance(source, dict):
            return "FIMI_OBSERVATION_SNAPSHOT_MISMATCH"
        name = source.get("field_path")
        if not isinstance(name, str) or not isinstance(source.get("value_type"), str):
            return "FIMI_INVALID_SOURCE_FIELD"
        signature = _json(source)
        if not any(signature == _json(candidate) for candidate in snapshots.get(name, ())):
            return "FIMI_OBSERVATION_SNAPSHOT_MISMATCH"
    if (not isinstance(observation.get("source_semantics", {}), dict)
            or any(not isinstance(source.get("source_semantics", {}), dict)
                   or not isinstance(source.get("parent_ref"), (dict, str, type(None)))
                   or (source.get("array_index") is not None
                       and not _int_range(source["array_index"], 0, 2**63 - 1)) for source in sources)):
        return "FIMI_INVALID_SOURCE_CONTEXT"
    if presence == "explicit_null":
        if (len(sources) != 1 or "raw_value" not in observation or observation["raw_value"] is not None
                or observation.get("raw_value_encoding") != "native"
                or sources[0].get("presence") != "explicit_null" or sources[0].get("field_status") != "ok"
                or sources[0].get("value_encoding") != "native"
                or "value" not in sources[0] or sources[0]["value"] is not None
                or observation.get("raw_type") != sources[0]["value_type"]):
            return "FIMI_INVALID_ORIGINAL_NULL"
        return None
    if observation["mapping_status"] == "partial" or any(
        source.get("field_status") != "ok" or source.get("presence") != "present" for source in sources
    ):
        return "FIMI_SOURCE_FIELD_UNAVAILABLE"
    if "raw_value" not in observation:
        return "FIMI_MISSING_RAW_VALUE"
    if any("value" not in source or source.get("value_encoding") not in (
        "native", "int_decimal", "ieee754_bits", "binary_base64", "component_object", "external_ref"
    ) for source in sources):
        return "FIMI_INVALID_SOURCE_FIELD"
    if len(sources) == 1:
        source = sources[0]
        value_type, encoding, value = source["value_type"], source["value_encoding"], source["value"]
    else:
        scopes = {(_json(source.get("parent_ref")), source.get("array_index")) for source in sources}
        if len(scopes) != 1:
            return "FIMI_INCONSISTENT_COMPONENT_SCOPE"
        value_type = "array"
        encoding = "native" if all(source["value_encoding"] == "native" for source in sources) else "component_object"
        value = [_component(source["value_encoding"], source["value"]) for source in sources]
    if observation.get("raw_type") != value_type:
        return "FIMI_OBSERVATION_TYPE_MISMATCH"
    if observation.get("raw_value_encoding") != encoding:
        return "FIMI_OBSERVATION_ENCODING_MISMATCH"
    if _json(observation["raw_value"]) != _json(value):
        return "FIMI_OBSERVATION_VALUE_MISMATCH"
    return None


def _valid_observation_layout(rules, observation, *, require_role=False):
    sources = observation["source_fields"]
    paths = tuple(field["field_path"] for field in sources)
    return any(
        rule.common_field == observation["common_field"]
        and (not require_role or observation["role"] == rule.role)
        and paths == tuple(path for path, _ in rule.inputs)
        and (observation["presence"] == "explicit_null"
             or all(_valid_type(field, value_type) for field, (_, value_type) in zip(sources, rule.inputs, strict=True)))
        for rule in rules
    )


def _group(observation):
    role = observation["role"]
    common = observation["common_field"]
    if role.endswith(f".{common}"):
        role = role[:-(len(common) + 1)]
    scopes = {(_json(field["parent_ref"]) if field.get("parent_ref") is not None else None, field.get("array_index"))
              for field in observation["source_fields"]}
    parent, element = next(iter(scopes)) if len(scopes) == 1 else (None, None)
    return role, parent, element


def _source_location(row):
    ref = row["record_ref"]
    return {**ref["locator"], "locator_space": ref.get("locator_space")}


def _share_box_home_clock(grouped):
    home_rows, boot = [], []
    for (table, role, _, _), occurrences in grouped.items():
        if table != "time_position":
            continue
        if role == HOME_POINT:
            home_rows.extend(occurrences)
        else:
            for columns in occurrences:
                clock = columns.get("boot_elapsed_s")
                if clock is not None and clock[0].value is not None:
                    boot.append(clock)
    if len(boot) == 1:
        for home in home_rows:
            if all(column in home and home[column][0].value is not None
                   for column in ("latitude_deg", "longitude_deg")):
                home["boot_elapsed_s"] = boot[0]


def _box_ground_speed(row, observations, fields):
    components, references, semantics = [], [], {}
    for common, path, axis in (("velocity_x", "vel_n", "north"), ("velocity_y", "vel_e", "east")):
        candidates = observations.get(common, ())
        if len(candidates) != 1 or len(fields.get(path, ())) != 1:
            return None
        index, observation = candidates[0]
        field, = observation["source_fields"]
        qualifiers = field.get("source_semantics", {})
        observation_semantics = observation.get("source_semantics", {})
        value = _number(observation["raw_value"]) if observation["raw_value_encoding"] == "native" else None
        if (field["field_path"] != path or value is None or qualifiers.get("unit") != "m/s"
                or qualifiers.get("axis") != axis or observation_semantics.get("unit", "m/s") != "m/s"
                or observation_semantics.get("axis", axis) != axis):
            return None
        components.append(value)
        references.append(_reference(row, pointer=f"/observations/{index}", observation=observation["observation_id"]))
        semantics[path] = {"unit": "m/s", "axis": axis}
    value = math.hypot(*components)
    if not math.isfinite(value):
        return None
    return value, references, {"operation": "hypot", "source_semantics": semantics}


def _set_bases(result, bases, links):
    if result.basis:
        ref = result.basis["basis_ref"]
        bases[ref] = result.basis
        link = {"time": "time_basis_ref", "position": "pos_basis_ref", "height": "height_basis_ref"}[
            result.basis["kind"]
        ]
        if links[link] is None or (result.column == "sample_time_utc_s" and result.time_basis == "UTC"):
            links[link] = ref
        return [ref]
    return []


def _bind_app_position_sample_time(grouped, sample, observation):
    coordinates = ("latitude_deg", "longitude_deg")
    if any(column not in grouped or grouped[column][0].value is None for column in coordinates):
        sample.reason = "FIMI_APP_POSITION_PAIR_UNAVAILABLE"
        return
    elapsed = grouped.get("log_elapsed_s")
    if elapsed is None or elapsed[1]["source_fields"] != observation["source_fields"]:
        return
    clock = elapsed[0]
    context = clock.context
    if clock.value is None or context.get("app_record_time_status") != "confirmed":
        sample.reason = context.get("app_record_time_reason_code") or clock.reason or sample.reason
        return

    proof = context["app_record_time_evidence"]
    sample.basis = _app_position_time_basis(proof)
    sample.context["app_anchor_key"] = proof["key"]
    sample.value, sample.status, sample.reason = context["app_record_time_utc_s"], "valid", None


def _app_position_time_basis(proof):
    # The relay is in another Common run. Keep its reference as basis evidence.
    definition = {key: value for key, value in proof["definition"].items() if key != "evidence_refs"}
    definition.update(
        evidence_refs=[proof["anchor_record_ref"]],
        app_anchor_key=proof["key"],
        manifest_path=f"/fimi_timing/app_record_anchors/{proof['key']}",
    )
    return _basis("time", "s", definition, time_basis="UTC", reference_key=proof["key"])


def _record_result(row, grouped, table, role, occurrence, result_id, prefix, bases, issues):
    values, quality = {}, {}
    links = dict.fromkeys(LINKS)
    links["session_key"] = _box_file_session_key(row, table) or row["record_ref"].get("session_id")
    # Common requires a coordinate pair. Keep an unmatched component in quality context.
    coordinates = [grouped[name][0] for name in ("latitude_deg", "longitude_deg") if name in grouped]
    conflicting_frames = (len(coordinates) == 2 and all(item.value is not None for item in coordinates)
                          and (coordinates[0].coordinate_frame != coordinates[1].coordinate_frame
                               or coordinates[0].basis != coordinates[1].basis))
    for column, paired in (("latitude_deg", "longitude_deg"), ("longitude_deg", "latitude_deg")):
        if column in grouped:
            value, _, _ = grouped[column]
            if value.value is not None and (conflicting_frames or paired not in grouped
                                            or grouped[paired][0].value is None):
                value.value = None
                value.direct = False
                value.basis = None
                value.unit = "deg"
                value.coordinate_frame = None
                value.status = "unavailable"
                value.reason = ("SOURCE_SEMANTICS_CONFLICT" if conflicting_frames
                                else "FIMI_PAIRED_COORDINATE_UNAVAILABLE")

    sample_time = grouped.get("sample_time_utc_s")
    app_position_sample = sample_time is not None and sample_time[0].rule == "app_position_sample_time"
    if app_position_sample:
        _bind_app_position_sample_time(grouped, *sample_time[:2])
    app_utc_stored = app_position_sample and sample_time[0].value is not None

    for column, (result, observation, index) in grouped.items():
        rule = f"fimi.normalize.{result.rule}"
        if result.direct:
            _issue(row, prefix, issues, "FIMI_FINAL_VALUE_IN_OBSERVATION", observation,
                   severity="info", rule_id=rule)
            continue
        values[column] = result.value
        quality[column] = {
            "status": result.status,
            "unit": result.unit,
            "time_basis": result.time_basis,
            "coordinate_frame": result.coordinate_frame,
            "basis_refs": _set_bases(result, bases, links),
            "rule_id": rule,
            "source_refs": [_reference(row, pointer=f"/observations/{index}",
                                       observation=observation["observation_id"]), *result.extra_refs],
            "context": result.context,
            "reason_code": result.reason,
        }
        if result.reason:
            _issue(row, prefix, issues, result.reason, observation, result_id=result_id, rule_id=rule)
        if result.context.get("app_record_time_status") == "confirmed" and not app_utc_stored:
            _issue(row, prefix, issues, "APP_RECORD_UTC_NO_FINAL_STORAGE_ROLE", observation,
                   severity="info", rule_id="fimi.normalize.app_clock_anchor")
    if not values:
        return None
    return {
        "result_id": result_id, "table": table, "occurrence": occurrence,
        "observation_role": role, "values": values, "quality": quality, "links": links,
        "source_location": _source_location(row),
    }


def _normalize(row, ordinal, run_id, config_hash, anchors, physical_evidence=None):
    ref = row["record_ref"]
    prefix = f"fimi.norm.{_key([run_id, ordinal, ref['record_id']])}"
    bases, records, issues = {}, [], []
    normalization = {"run_id": run_id, "version": VERSION, "config_hash": config_hash,
                     "status": "completed", "bases": [], "records": records,
                     "analysis_results": [], "issues": issues}
    output = {**row, "normalization": normalization}

    if _identity(ref["locator"]) is None:
        _issue(row, prefix, issues, "FIMI_MISSING_EVIDENCE_REFERENCE", severity="error",
               stage="normalization_input")
        normalization["status"] = "failed"
        return output

    original_order_known = _original_order_known(row)
    if not original_order_known:
        _issue(row, prefix, issues, "FIMI_ORIGINAL_RECORD_ORDER_UNCONFIRMED",
               stage="normalization_input", causes=_original_order_issues(row))

    proofs = {}
    hashed_source = ref["source"].get("source_sha256")
    if physical_evidence and original_order_known and isinstance(hashed_source, str):
        key = row["profile_id"], row["profile_revision"], hashed_source
        sequence = ref.get("source_sequence")
        for kind, receipt in physical_evidence.get(key, {}).items():
            sequences = receipt.get("source_sequences")
            if sequences is None or (type(sequence) is int and sequence in sequences):
                proofs[kind] = {"evidence_id": receipt["evidence_id"], "evidence_sha256": receipt["evidence_sha256"]}

    snapshots = _snapshot_fields(row)
    grouped = {}
    profile = row["profile_id"].removeprefix(f"{PROFILE_PREFIX}.")
    mapped_rows = profile_rules(profile, row["mapping_version"]) if _profile_confirmed(row) else {}
    structure = ref["structure"].get("record_structure")
    reviewed_ground = row["platform"] in MOBILE and structure == FC_HEART and BOX_GROUND_STATES.keys() & proofs.keys()
    verified_layout = (isinstance(structure, str) and structure in mapped_rows
                       and _layout_evidence_matches(ref["structure"], profile, row["platform"], snapshots))
    layout_rules = mapped_rows[structure] if verified_layout else ()
    box_speed_layout = (verified_layout and original_order_known and row["platform"] == "aircraft"
                        and structure in (BOX_POSITION, BOX_ATTITUDE)
                        and ref["structure"].get("checksum_status") == "verified")
    box_axes_by_group = defaultdict(lambda: defaultdict(list))
    observation_ids = Counter(item.get("observation_id") for item in
                              row["observations"] + row["analysis_observations"]
                              if isinstance(item.get("observation_id"), str))
    for index, observation in enumerate(row["observations"]):
        common = observation.get("common_field")
        box_axis = box_speed_layout and common in ("velocity_x", "velocity_y")
        if (not isinstance(common, str) or common not in TARGET_COLUMNS
                or (common == "flight_state" and not reviewed_ground)
                or (common in MOTION_COLUMNS and row["platform"] not in MOBILE and not box_axis)):
            _issue(row, prefix, issues, "FIMI_OUTSIDE_NORMALIZATION_RULES", observation, severity="info")
            continue
        failure = _check_observation(observation, snapshots)
        if not failure and observation_ids[observation["observation_id"]] != 1:
            failure = "FIMI_DUPLICATE_OBSERVATION_ID"
        home_fields = not failure and any(field["field_path"] in ("home_lat", "home_lon")
                                          for field in observation["source_fields"])
        if (not failure and verified_layout and not _valid_observation_layout(
            layout_rules, observation, require_role=structure == FC_HOME or home_fields
            or structure == FC_YAW and common in GEO_FIELDS
            or structure == FC_POSITION and common == "raw_sample_time",
        )):
            failure = "FIMI_OBSERVATION_PROFILE_MISMATCH"
        if not failure and verified_layout and ref["record_kind"] != RECORD_KINDS[structure]:
            failure = "FIMI_RECORD_KIND_MISMATCH"
        if not failure and verified_layout and common == "media_starttime":
            if not any(rule.common_field == common and rule.role == observation["role"]
                       and _condition(rule, ref, row["platform"], snapshots) for rule in layout_rules):
                failure = "FIMI_OBSERVATION_PROFILE_MISMATCH"
        if failure:
            _issue(row, prefix, issues, failure, observation, severity="error",
                   stage="normalization_input")
            continue
        if box_axis:
            box_axes_by_group[_group(observation)][common].append((index, observation))
            _issue(row, prefix, issues, "FIMI_FINAL_VALUE_IN_OBSERVATION", observation, severity="info")
            continue
        if verified_layout:
            results, anchor_issue = _convert(row, observation, anchors, proofs)
        else:
            results = [_unavailable(TARGET_COLUMNS[common], "FIMI_PROFILE_UNCONFIRMED", rule="unconfirmed")]
            anchor_issue = None
        if common == "app_version":
            table = "app_info"
        elif common == "media_starttime":
            table = "media"
        elif common in MOTION_COLUMNS or common in ("flight_state", "on_ground"):
            table = "behavior"
        else:
            table = "time_position"
        rows = grouped.setdefault((table, *_group(observation)), [])
        if rows and structure in BOX_TIME_ROWS and common in ("raw_boot_elapsed", "raw_sample_time"):
            previous = rows[-1].get("sample_time_utc_s")
            if (previous and previous[1]["common_field"] != common
                    and previous[1]["source_fields"] == observation["source_fields"]):
                if common == "raw_sample_time":
                    rows[-1]["sample_time_utc_s"] = results[0], observation, index
                results = [result for result in results if result.column != "sample_time_utc_s"]
        if not results:
            continue
        columns = {result.column for result in results}
        if not rows or columns.intersection(rows[-1]):
            rows.append({})
        for result in results:
            rows[-1][result.column] = result, observation, index
        if anchor_issue:
            _issue(row, prefix, issues, anchor_issue, observation, rule_id="fimi.normalize.app_clock_anchor")

    for group, axes in box_axes_by_group.items():
        speed = _box_ground_speed(row, axes, snapshots)
        if speed is not None:
            value, references, context = speed
            index, observation = axes["velocity_x"][0]
            result = _Value("horizontal_speed_m_s", value=value, unit="m/s", rule="box_horizontal_speed",
                            context=context, extra_refs=tuple(references[1:]))
            rows = grouped.setdefault(("behavior", *group), [{}])
            rows[0][result.column] = result, observation, index

    for observation in row["analysis_observations"]:
        # FIMI has no registered analysis keys.
        _issue(row, prefix, issues, "FIMI_NO_REGISTERED_ANALYSIS_RULE", observation, severity="info")

    if structure == BOX_POSITION:
        _share_box_home_clock(grouped)
    occurrences = Counter()
    for (table, role, _, _), repeated in grouped.items():
        for columns in repeated:
            occurrence = occurrences[table]
            result_id = f"{prefix}.{table}.{occurrence}"
            record = _record_result(row, columns, table, role, occurrence, result_id, prefix, bases, issues)
            if record is not None:
                records.append(record)
            occurrences[table] += 1

    normalization["bases"] = list(bases.values())
    if any(item["severity"] in ("warning", "error") for item in issues):
        normalization["status"] = "partial" if records else "failed"
    return output


def normalize_records(records: Iterable[dict], *, run_id: str | None = None,
                      anchor_tolerance_ms: int | float | Mapping[str, int | float | None] | None = None,
                      physical_evidence: Iterable = ()) -> Iterator[dict]:
    """Add normalization results to mapped records and retain their source observations."""
    validated = ((_validate(row), None) for row in records)
    yield from _normalize_records(validated, run_id, anchor_tolerance_ms, physical_evidence)


def _anchor_tolerances(value):
    if isinstance(value, Mapping):
        if set(value) - {"android", "ios"}:
            raise ValueError("App clock tolerances only accept android and ios keys.")
        result = {}
        for platform in ("android", "ios"):
            limit = value.get(platform)
            number = _number(limit)
            if limit is not None and (number is None or number < 0):
                raise ValueError("App clock tolerances must be finite nonnegative milliseconds or None.")
            result[platform] = number
        return result
    tolerance = value if type(value) is int else _number(value)
    return None if tolerance is not None and tolerance < 0 else tolerance


def _normalize_records(records, run_id, anchor_tolerance_ms, physical_evidence, *, compact_clocks=False,
                       handoff=None, cancel=None):
    if run_id is None:
        run_id = str(uuid4())
    if not isinstance(run_id, str) or not run_id:
        raise ValueError("A normalization run ID must be a nonempty string")
    tolerance = _anchor_tolerances(anchor_tolerance_ms)
    sources = index_physical_evidence(physical_evidence)
    config = {"version": VERSION, "anchor_tolerance_ms": tolerance}
    if handoff is not None and handoff.collects_sessions:
        config["session_tolerance_ms"] = handoff.session_tolerance_ms
    if sources:
        config["physical_evidence"] = [
            (scope, {kind: dict(proof) for kind, proof in definitions.items()})
            for scope, definitions in sorted(sources.items())
        ]
    config_hash = _key(config)
    for definitions in sources.values():
        for receipt in definitions.values():
            if "source_sequences" in receipt:
                receipt["source_sequences"] = frozenset(receipt["source_sequences"])

    anchors = _Anchors(tolerance, compact_clocks=compact_clocks)
    from .flight_correspondence import FlightCorrespondence
    flights = FlightCorrespondence()
    published_flights = set()

    def input_rows():
        source = handoff.rows(records) if handoff is not None else records
        for row, line in source:
            _cancel_if_requested(cancel)
            previous = row["normalization"]
            if run_id == row["run_id"] or (previous is not None and run_id == previous.get("run_id")):
                raise ValueError("Normalization requires a run ID distinct from previous stages.")
            yield row, line

    # Stream directly if anchor matching is disabled.
    if tolerance is None and compact_clocks and (handoff is None or not handoff.collects_sessions):
        for ordinal, (row, _) in enumerate(input_rows()):
            yield _normalize(row, ordinal, run_id, config_hash, anchors, sources)
        return

    with TemporaryFile(mode="w+t", encoding="utf-8", newline="\n") as spool:
        for row, line in input_rows():
            if line is None:
                spool.write(_json(row) + "\n")
            else:
                spool.write(line)
                if not line.endswith("\n"):
                    spool.write("\n")
            anchors.observe(row)
            flights.observe(row)
        flights.confirm(anchors)
        spool.seek(0)
        for ordinal, line in enumerate(spool):
            _cancel_if_requested(cancel)
            row = json.loads(line)
            output = _normalize(row, ordinal, run_id, config_hash, anchors, sources)
            if handoff is not None and (link := handoff.session_link(row)) is not None:
                output["normalization"]["session_link"] = link
            proof = flights.proof_for(row, output["normalization"].get("session_link"))
            if proof is not None:
                claim = {"key": proof["key"]}
                # Publish each source's full claim once; later rows carry a key.
                publication = (proof["key"], tuple(proof["device"]["identity"]))
                claim["device_identity"] = proof["device"]["identity"]
                if publication not in published_flights:
                    claim["proof"] = proof
                    published_flights.add(publication)
                output["normalization"]["flight_correspondence"] = claim
            yield output


def normalize_jsonl(sources: Sequence[Path] | Path, destination: Path, *,
                    run_id: str | None = None,
                    anchor_tolerance_ms: int | float | Mapping[str, int | float | None] | None = None,
                    physical_evidence: Iterable = (), cancel=None, _handoff=None) -> int:
    """Normalize mapped JSONL and publish the result atomically."""
    paths = [Path(sources)] if isinstance(sources, (str, os.PathLike)) else [Path(path) for path in sources]
    if not paths:
        raise ValueError("At least one mapped JSONL source is required")
    resolved = {path.resolve() for path in paths}
    if len(resolved) != len(paths):
        raise ValueError("Provide each mapped JSONL source once.")
    destination = Path(destination)
    if destination.resolve() in resolved:
        raise ValueError("Normalized output must differ from its mapped sources.")
    temporary = None
    count = 0
    versions = {path: _source_version(path.stat()) for path in paths}
    try:
        with (
            NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=destination.parent,
                               prefix=".fimi-normalization-", suffix=".jsonl.part", delete=False) as output,
            closing(_rows(paths, versions)) as records,
        ):
            temporary = Path(output.name)
            for row in _normalize_records(records, run_id, anchor_tolerance_ms,
                                          physical_evidence, compact_clocks=True, handoff=_handoff, cancel=cancel):
                output.write(_json(row) + "\n")
                count += 1
            output.flush()
            os.fsync(output.fileno())
        for path, version in versions.items():
            if _source_version(path.stat()) != version:
                raise ValueError(f"{path}: Mapped source changed before normalization completed")
        _cancel_if_requested(cancel)
        os.replace(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return count
