"""Bind reviewed 8.0.503 producers to exact source files and session versions."""

from copy import deepcopy
from dataclasses import dataclass
import hashlib
import math
import re
from uuid import UUID

from cerberus_engine.mapping.models import MappingResult, ObservationDraft
from cerberus_engine.normalization.context import native
from cerberus_engine.normalization.conversions import ConversionError, numeric
from .source_definitions import VerifiedSource, _verified


HASHES = {
    "dsp": "da1f19ccdbce4a22c81a109b6e9172cadf67b6860c9d8a2961b7ab7fa833c7cb",
    "fcs": "10c6fc22dc0c4c4021bad7fba1deea2c40f76b1460c7bf32c2b7505496a5d0eb",
    "captain": "8687c19fbbc8f9554a3b4427775021137f721487748487545a94bb6d2e164c19",
    "waypoint": "d2c6c308131a0f5141096fe4fd1c4e7865bac5a990401fb56c3a3dfddbc4e456",
    "control_engine": "61ab69e660d9ff5ae066c3294c9d30cf22a181c73dce1a66ef04e2d239ed3b50",
}
VERSION_HASH = "55a831957b2a3f1674a0a31546b0b9c8290ba0e42f56adfd63cace8c79fa5891"
_SEAL = object()


@dataclass(frozen=True, slots=True, init=False)
class FirmwareDefinition:
    _seal: object
    hashes: tuple


@dataclass(frozen=True, slots=True, init=False)
class FirmwareBinding:
    source: VerifiedSource
    version: VerifiedSource
    _seal: object
    association: dict | None


def prepare_firmware(binaries):
    """Accept only the exact reviewed production binaries, never replay substitutes."""
    if not {"dsp", "captain", "waypoint", "control_engine"} <= set(binaries) or set(binaries) - set(HASHES):
        raise ValueError("The four field-producing binaries are required")
    for name, (content, registered_sha256) in binaries.items():
        if (type(content) is not bytes or registered_sha256 != HASHES[name]
                or hashlib.sha256(content).hexdigest() != HASHES[name]):
            raise ValueError("Unsupported or changed firmware producer: " + name)
    result = object.__new__(FirmwareDefinition)
    object.__setattr__(result, "_seal", _SEAL)
    object.__setattr__(result, "hashes", tuple((name, HASHES[name]) for name in sorted(binaries)))
    return result


def _check(definition):
    if not isinstance(definition, FirmwareDefinition) or getattr(definition, "_seal", None) is not _SEAL:
        raise ValueError("Verified production firmware is required")


def bind_source(definition, source, version):
    """Require the registered target and its own matching session version."""
    _check(definition)
    for item in (source, version):
        _verified(item, VerifiedSource)
    if (source.kind != "target" or version.kind != "session_version" or version.sha256 != VERSION_HASH
            or source.input_source_id != version.input_source_id or not source.source_group
            or source.source_group != version.source_group):
        raise ValueError("The target lacks its matching registered session build")
    result = object.__new__(FirmwareBinding)
    for name, value in (("source", source), ("version", version), ("_seal", _SEAL), ("association", None)):
        object.__setattr__(result, name, value)
    return result


def bind_media_source(definition, source, version, recording_log, log_bytes):
    """Link an external media CSV through its recorded UUID in the session log."""
    _check(definition)
    for item in (source, version, recording_log):
        _verified(item, VerifiedSource)
    match = re.search(r"(HOVER_X1PRO_[0-9]+)-([0-9a-f]+-[0-9a-f]+)\.csv$", source.logical_path)
    if (not match or type(log_bytes) is not bytes or hashlib.sha256(log_bytes).hexdigest() != recording_log.sha256
            or source.kind != "target" or version.kind != "session_version" or version.sha256 != VERSION_HASH
            or len({item.input_source_id for item in (source, version, recording_log)}) != 1
            or not recording_log.source_group or recording_log.source_group != version.source_group):
        raise ValueError("The media CSV lacks a verified recording/session association")
    witness = re.search(rb'file_uuid\s*\{\s*uuid:\s*"' + re.escape(match[2].encode()) + rb'"', log_bytes)
    if witness is None or match[1].encode() not in log_bytes:
        raise ValueError("The CSV recording identity is absent from the registered session log")
    result = object.__new__(FirmwareBinding)
    association = {"recording_uuid": match[2], "recording_name": match[1], "log": recording_log.reference(),
                   "byte_offset": witness.start(), "byte_length": witness.end() - witness.start()}
    for name, value in (("source", source), ("version", version), ("_seal", _SEAL), ("association", association)):
        object.__setattr__(result, name, value)
    return result


def bind_mapper(definition, bindings, base_mapper):
    """Map the original waypoint clock without assigning its unit in mapping."""
    _check(definition)
    index = {binding.source.file_id: binding for binding in bindings}
    def mapper(record):
        result = base_mapper(record)
        binding = index.get(str(record.file_ref))
        if (binding is None or str(record.input_source_id) != binding.source.input_source_id
                or not record.execution or record.execution.profile_id != "hover.x1_pro.aircraft.waypoint"):
            return result
        clocks = [item for item in record.fields if item.field_path == "t"]
        if len(clocks) != 1 or clocks[0].value_state not in {"present", "null"}:
            return result
        observations = tuple(item for item in result.observations if item.common_field != "raw_boot_elapsed")
        clock = ObservationDraft("raw_boot_elapsed", clocks[0],
            source_semantics={"source_definition_id": "hover.firmware.8.0.503", "source_role": "recorded_navigation_sample"})
        return MappingResult((clock, *observations), result.issues)
    return mapper


def _parameters(row, observation):
    profile, key = row["profile_id"], observation["common_field"]
    dataset = row["record_ref"].get("locator", {}).get("dataset")
    if profile == "hover.x1_pro.aircraft.ffc_log":
        profile = {"sensor_gps": "hover.x1_pro.aircraft.ffc_sensor_gps",
                   "drone_fusion": "hover.x1_pro.aircraft.ffc_drone_fusion",
                   "fusion_gps": "hover.x1_pro.aircraft.ffc_fusion_gps"}.get(dataset, profile)
    path = observation["source_fields"][0]["field_path"]
    if key in {"raw_latitude", "raw_longitude"} and (
            profile in {"hover.x1_pro.aircraft.ffc_sensor_gps", "hover.x1_pro.aircraft.ffc_fusion_gps", "hover.x1_pro.aircraft.trajectory"}
            or profile in {"hover.x1_pro.android.app_log", "hover.x1_pro.ios.app_log"}
            and row["record_ref"]["record_kind"] == "realtime_sample"):
        return {"source_unit": "deg", "crs": "GNSS_NATIVE_UNVERIFIED"}
    if profile == "hover.x1_pro.aircraft.app_log" and row["record_ref"]["record_kind"] == "trajectory_log_sample":
        # This is the printed FlightTrajectoryData object, not the logger's
        # header clock. It uses the same fields as the reviewed CSV writer.
        if (path, key) == ("utc_time", "raw_sample_time"):
            return {"source_unit": "ms", "epoch": "unix"}
        if key in {"raw_latitude", "raw_longitude"} and path in {"latitude", "longitude"}:
            return {"source_unit": "deg", "crs": "GNSS_NATIVE_UNVERIFIED"}
        if (path, key) == ("altitude", "raw_altitude"):
            return {"source_unit": "m", "direction": "up", "absolute_height": True,
                    "reference_kind": "gnss_hmsl", "source_height_kind": "gnss_hmsl"}
        if (path, key) == ("presentation_time", "raw_log_elapsed"):
            return {"source_unit": "ms", "origin": "log"}
        if (path, key) == ("flight_time", "raw_flight_elapsed"):
            return {"source_unit": "s", "origin": "flight"}
    if key in {"raw_position_x", "raw_position_y", "raw_position_z"}:
        if profile in {"hover.x1_pro.aircraft.ffc_drone_fusion", "hover.x1_pro.aircraft.waypoint"}:
            return {"source_unit": "m", "source_origin": "arming_preparation_reset"}
        if profile in {"hover.x1_pro.android.app_log", "hover.x1_pro.ios.app_log"}:
            return {"source_unit": "m", "source_origin": "app_ecl_z" if key == "raw_position_z" else "app_state_dependent_xy"}
    if profile == "hover.x1_pro.aircraft.ffc_drone_fusion":
        if key in {"roll", "pitch", "yaw"} and path == key:
            return {"source_unit": "deg", "axis_definition":
                "Hamilton xyzw; Rz(yaw) Ry(pitch) Rx(roll); right-handed body FRD; local fusion frame"}
        if key.startswith("velocity_") and path == key:
            return {"source_unit": "m_s", "frame": "FFC_LOCAL", "direction": "down" if key == "velocity_z" else "up"}
    if profile == "hover.x1_pro.aircraft.ffc_sensor_gps":
        if (path, key) == ("veld", "vertical_speed"):
            return {"source_unit": "m_s", "direction": "down"}
        if key == "raw_altitude":
            return {"source_height_kind": "gnss_ellipsoid"}
    if profile == "hover.x1_pro.aircraft.waypoint":
        if (path, key) == ("t", "raw_boot_elapsed"):
            return {"source_unit": "ms", "origin": "boot"}
        if (path, key) == ("yaw", "yaw"):
            return {"source_unit": "rad", "axis_definition": "Quaternion2Yaw; source local navigation frame"}
    if profile == "hover.x1_pro.aircraft.trajectory":
        if key == "horizontal_speed":
            return {"source_unit": "m_s", "direction": "up"}
        if key == "raw_sample_time":
            return {"source_unit": "ms", "epoch": "unix"}
        if key in {"raw_flight_elapsed", "raw_log_elapsed"}:
            return {"source_unit": "s" if key == "raw_flight_elapsed" else "ms",
                    "origin": "flight" if key == "raw_flight_elapsed" else "log"}
        if key in {"raw_latitude", "raw_longitude"}:
            return {"source_unit": "deg", "crs": "EPSG:4326"}
        if key == "raw_altitude":
            return {"source_unit": "m", "direction": "up", "absolute_height": True,
                    "reference_kind": "gnss_hmsl", "source_height_kind": "gnss_hmsl"}
    if profile in {"hover.x1_pro.android.app_log", "hover.x1_pro.ios.app_log"} and row["record_ref"]["record_kind"] == "realtime_sample":
        if key in {"horizontal_speed", "vertical_speed", "velocity_x", "velocity_y", "velocity_z"}:
            return {"source_unit": "m_s", "frame": "FFC_LOCAL",
                    "direction": "down" if key in {"vertical_speed", "velocity_z"} else "up"}
        if key == "raw_altitude":
            return {"source_height_kind": "gnss_hmsl"}
    return None


def build_firmware_config(definition, mapped_sources, *, bindings=(), base_config=None):
    """Add static definitions; retain independent GPS-reference and clock evidence."""
    _check(definition)
    index = {}
    for binding in bindings:
        if not isinstance(binding, FirmwareBinding) or getattr(binding, "_seal", None) is not _SEAL:
            raise ValueError("A verified source binding is required")
        index[binding.source.file_id] = binding
    config = deepcopy(native(base_config or {"overrides": []}))
    entries = config.setdefault("overrides", [])
    existing = {}
    for item in entries:
        key = (str(UUID(item["source_file_ref"])), item["profile_id"], item["profile_revision"],
               item["common_field"], item.get("source_field"))
        existing.setdefault(key, []).append(item)
    mobile = {(UUID(item["source_file_ref"]).hex, item["profile_id"], item.get("source_sha256"))
              for item in entries if item.get("source_definition", {}).get("firmware_version") == "ZZ_IMG_H141A_V8.4.15"
              and item["source_definition"].get("binary_sha256") in {HASHES["captain"], HASHES["control_engine"]}}
    grouped = {}
    bounds = {}
    for row, source in mapped_sources:
        file_id = str(UUID(source["source_file_ref"]))
        binding = index.get(file_id)
        digest = row["record_ref"]["source"]["source_sha256"]
        if row["platform"] == "aircraft":
            if binding is None:
                continue
            if UUID(source["source_input_ref"]) != UUID(binding.source.input_source_id) or digest != binding.source.sha256:
                raise ValueError("The firmware rule target differs from the verified acquisition")
        elif (UUID(file_id).hex, row["profile_id"], digest) not in mobile:
            continue
        bound_key = (file_id, row["profile_id"])
        first, last = bounds.get(bound_key, (row["record_seq"], row["record_seq"]))
        bounds[bound_key] = min(first, row["record_seq"]), max(last, row["record_seq"])
        proof = {"kind": "hover.production_firmware.8.0.503", "binary_sha256": dict(definition.hashes),
                 "source_local_axes_preserved": True, "absolute_north_claimed": False,
                 "body_frame": "FRD", "source_attitude_order": "ZYX" if row["platform"] == "aircraft" else "ZXY",
                 "actual_takeoff_origin_claimed": False,
                 "user_datum_configuration": "unconfirmed", "geoid_model": "unconfirmed"}
        if binding:
            proof["session_version"] = binding.version.reference()
            if binding.association:
                proof["recording_association"] = deepcopy(binding.association)
        for observation in row["observations"]:
            if len(observation["source_fields"]) != 1:
                continue
            params = _parameters(row, observation)
            if params is None:
                continue
            path = observation["source_fields"][0]["field_path"]
            key = (file_id, row["profile_id"], row["profile_revision"], observation["common_field"], path)
            matching = existing.get(key, ())
            if matching:
                for item in matching:
                    item["parameters"].update(params)
                    item["source_definition"]["firmware_evidence"] = deepcopy(proof)
                continue
            if observation["common_field"] == "raw_altitude" and not params.get("absolute_height"):
                continue
            if key not in grouped:
                grouped[key] = {"profile_id": row["profile_id"], "profile_revision": row["profile_revision"],
                    "source_input_ref": source["source_input_ref"], "source_file_ref": source["source_file_ref"],
                    "source_sha256": digest, "common_field": observation["common_field"], "source_field": path,
                    "confirmed": True, "parameters": params,
                    "evidence_refs": [{**deepcopy(source), "observation_id": observation["observation_id"], "path": None}],
                    "scope": {"segment_key": "firmware.8.0.503.static",
                        "record_seq_first": row["record_seq"], "record_seq_last": row["record_seq"]},
                    "source_definition": proof}
            grouped[key]["scope"]["record_seq_last"] = row["record_seq"]
    for key, item in grouped.items():
        first, last = bounds[key[:2]]
        item["scope"].update(record_seq_first=first, record_seq_last=last)
    entries.extend(grouped.values())
    return config


def local_position_to_ne(x, y, *, delta_rad, local_anchor, ne_anchor, orientation_valid, same_segment):
    """Apply Rz(-delta) only with explicit simultaneous anchors and segment validity."""
    if orientation_valid is not True or same_segment is not True or local_anchor is None or ne_anchor is None:
        raise ConversionError("NORMALIZATION_COORDINATE_BASIS_UNCONFIRMED", "Confirmed orientation and simultaneous same-segment XY anchors are required")
    delta = numeric(delta_rad)
    dx, dy = numeric(x) - numeric(local_anchor[0]), numeric(y) - numeric(local_anchor[1])
    cosine, sine = math.cos(delta), math.sin(delta)
    return (numeric(ne_anchor[0]) + cosine * dx + sine * dy,
            numeric(ne_anchor[1]) - sine * dx + cosine * dy)
