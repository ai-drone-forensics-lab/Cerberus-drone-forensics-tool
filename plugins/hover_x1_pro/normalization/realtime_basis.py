"""Bind reviewed realtime producers to the actual source firmware evidence."""

from copy import deepcopy
from dataclasses import dataclass
import hashlib
import re
import pickle
import tempfile

from cerberus_engine.normalization.columns import SOURCE_REF_KEYS
from cerberus_engine.normalization.validation import validate_mapped_input_record, validate_observation


_BINARY = "61ab69e660d9ff5ae066c3294c9d30cf22a181c73dce1a66ef04e2d239ed3b50"
_FIRMWARE = "ZZ_IMG_H141A_V8.4.15"
_CAPTAIN = "8687c19fbbc8f9554a3b4427775021137f721487748487545a94bb6d2e164c19"
_SEAL = object()


@dataclass(frozen=True, slots=True, init=False)
class RealtimeClockDefinition:
    binary_sha256: str
    firmware_version: str
    _seal: object


@dataclass(frozen=True, slots=True, init=False)
class RealtimeSampleDefinition:
    binary_sha256: str
    firmware_version: str
    _seal: object


def prepare_realtime_sample(binary, *, registered_sha256):
    """Verify the reviewed sample producer independently of the packet producer."""
    if (type(binary) is not bytes or registered_sha256 != _CAPTAIN
            or hashlib.sha256(binary).hexdigest() != _CAPTAIN):
        raise ValueError("The realtime sample producer fingerprint is not supported")
    result = object.__new__(RealtimeSampleDefinition)
    for key, value in (("binary_sha256", _CAPTAIN), ("firmware_version", _FIRMWARE), ("_seal", _SEAL)):
        object.__setattr__(result, key, value)
    return result


def prepare_realtime_clock(binary, *, registered_sha256):
    """Verify the reviewed producer bytes supplied by the execution caller."""
    if (type(binary) is not bytes or registered_sha256 != _BINARY
            or hashlib.sha256(binary).hexdigest() != _BINARY):
        raise ValueError("The packet clock producer fingerprint is not supported")
    result = object.__new__(RealtimeClockDefinition)
    for key, value in (("binary_sha256", _BINARY), ("firmware_version", _FIRMWARE), ("_seal", _SEAL)):
        object.__setattr__(result, key, value)
    return result


def _scope(row, source):
    validate_mapped_input_record(row)
    if (set(source) != SOURCE_REF_KEYS or source["observation_id"] is not None or source["path"] is not None
            or any(source[key] != row[key] for key in ("run_id", "profile_id", "profile_revision"))
            or source["record_id"] != row["record_ref"]["record_id"]
            or source["snapshot_id"] != row["record_ref"]["snapshot_id"]):
        raise ValueError("The packet evidence source index differs from its mapped record")


def _firmware_paths(row, source, version_evidence):
    _scope(row, source)
    evidence, evidence_source = version_evidence
    _scope(evidence, evidence_source)
    if (any(evidence_source[key] != source[key] for key in
            ("source_input_ref", "source_file_ref", "run_id", "profile_id", "profile_revision"))
            or evidence["record_ref"]["source"]["source_sha256"] != row["record_ref"]["source"]["source_sha256"]):
        raise ValueError("Firmware evidence belongs to another source execution")
    versions = [f"/parsed_snapshot/{section}/{index}/value" for section in ("fields", "captures", "auxiliary")
        for index, field in enumerate(evidence["parsed_snapshot"][section])
        if field["field_path"].endswith(".sw_version") and field.get("value") == _FIRMWARE
        and field["field_status"] == "ok" and field["presence"] == "present"
        and field.get("value_encoding") == "native"]
    def locate(node, pointer):
        found = []
        if node.get("node_kind") == "object":
            for index, member in enumerate(node["members"]):
                child, path = member["node"], pointer + f"/members/{index}/node"
                if (member["name"] == "sw_version" and child.get("field_status") == "ok"
                        and child.get("presence") == "present" and child.get("node_kind") == "string"
                        and child.get("value_encoding") == "native" and child.get("value") == _FIRMWARE):
                    found.append(path + "/value")
                found.extend(locate(child, path))
        elif node.get("node_kind") == "array":
            for index, child in enumerate(node["items"]):
                found.extend(locate(child, pointer + f"/items/{index}"))
        return found
    for section in ("fields", "captures", "auxiliary"):
        for index, field in enumerate(evidence["parsed_snapshot"][section]):
            if (field.get("value_encoding") == "component_object" and field["field_status"] == "ok"
                    and field["presence"] == "present" and field["field_path"].endswith(".payload")):
                versions.extend(locate(field["value"]["root"], f"/parsed_snapshot/{section}/{index}/value/root"))
    if not versions:
        raise ValueError("The original log does not confirm the supported firmware")
    return evidence, evidence_source, versions


def build_packet_clock_overrides(definition, row, source, *, version_evidence):
    """Confirm only the packet boot clock; child sample clocks remain separate."""
    if not isinstance(definition, RealtimeClockDefinition) or getattr(definition, "_seal", None) is not _SEAL:
        raise ValueError("A verified packet clock definition is required")
    evidence, evidence_source, versions = _firmware_paths(row, source, version_evidence)
    platform = row["platform"]
    wrapper = "FlightRealtimeLog" if platform == "android" else "H130PBFlightRealtimeLog"
    if (row["profile_id"] not in {"hover.x1_pro.ios.app_log", "hover.x1_pro.android.app_log"} or row["profile_revision"] != "1"
            or row["record_ref"]["record_kind"] != "realtime_packet"
            or row["record_ref"]["structure"].get("message_kind") != wrapper):
        raise ValueError("This record is not the supported original realtime packet")
    observations = [item for item in row["observations"] if item["common_field"] == "raw_boot_elapsed"]
    if len(observations) != 1:
        raise ValueError("The packet needs exactly one original boot clock observation")
    observation = observations[0]
    validate_observation(row, observation)
    if (len(observation["source_fields"]) != 1 or observation["presence"] != "present"
            or observation["source_fields"][0]["field_path"] != wrapper + ".boot_timestamp"):
        raise ValueError("A child or unrelated timestamp cannot replace the packet clock")
    refs = [{**deepcopy(evidence_source), "path": versions[0]},
            {**deepcopy(source), "observation_id": observation["observation_id"]}]
    sequence, evidence_sequence = row["record_seq"], evidence["record_seq"]
    overrides = [{"profile_id": row["profile_id"], "profile_revision": "1",
        "source_input_ref": source["source_input_ref"], "source_file_ref": source["source_file_ref"],
        "source_sha256": row["record_ref"]["source"]["source_sha256"], "common_field": "raw_boot_elapsed",
        "source_field": wrapper + ".boot_timestamp", "confirmed": True,
        "parameters": {"source_unit": "ms", "origin": "boot"}, "evidence_refs": refs,
        "scope": {"segment_key": "ios.packet_monotonic." + str(sequence),
            "record_seq_first": sequence, "record_seq_last": sequence,
            "definition_evidence_seq_first": min(sequence, evidence_sequence),
            "definition_evidence_seq_last": max(sequence, evidence_sequence)},
        "source_definition": {"kind": "h130_packet_boot_clock", "firmware_version": _FIRMWARE,
            "binary_sha256": definition.binary_sha256, "clock_api": "clock_gettime(CLOCK_MONOTONIC)",
            "unit": "ms", "suspend_time_included": False, "packet_assignment_va": "0x4da1bc",
            "clock_function_va": "0x1de1b0", "child_timestamp_inheritance": False}}]
    wall = [item for item in row["observations"] if item["common_field"] == "raw_sample_time"
            and len(item["source_fields"]) == 1
            and item["source_fields"][0]["field_path"] == wrapper + ".timestamp"]
    if len(wall) == 1 and wall[0].get("presence") == "present":
        value = wall[0].get("raw_value")
        if wall[0].get("raw_value_encoding") == "native" and type(value) is int and 0 < value <= 253402300799999:
            validate_observation(row, wall[0])
            overrides.append({"profile_id": row["profile_id"], "profile_revision": "1",
                "source_input_ref": source["source_input_ref"], "source_file_ref": source["source_file_ref"],
                "source_sha256": row["record_ref"]["source"]["source_sha256"], "common_field": "raw_sample_time",
                "source_field": wrapper + ".timestamp", "confirmed": True,
                "parameters": {"source_unit": "ms", "epoch": "unix"},
                "evidence_refs": [{**deepcopy(evidence_source), "path": versions[0]},
                    {**deepcopy(source), "observation_id": wall[0]["observation_id"]}],
                "scope": {"segment_key": "packet.wallclock." + str(sequence),
                    "record_seq_first": sequence, "record_seq_last": sequence,
                    "definition_evidence_seq_first": min(sequence, evidence_sequence),
                    "definition_evidence_seq_last": max(sequence, evidence_sequence)},
                "source_definition": {"kind": "h130_packet_wall_clock", "firmware_version": _FIRMWARE,
                    "binary_sha256": definition.binary_sha256, "clock_api": "gettimeofday",
                    "unit": "ms", "formula": "tv_sec*1000+tv_usec/1000", "epoch_ms_function_va": "0x340e84",
                    "packet_assignment_va": "0x4da1ac", "timestamp_member_offset": "0x60",
                    "layout_library_sha256": "92f4d7e2a50710881fc55cce9f556e78542047dfd05ae6aa67fc305a882499aa",
                    "source_role": "packet_creation_time", "child_timestamp_inheritance": False}})
    return {"overrides": overrides}


def build_sample_overrides(definition, row, source, *, version_evidence):
    """Bind the sample's own epoch clock and quaternion-derived angle units."""
    if not isinstance(definition, RealtimeSampleDefinition) or getattr(definition, "_seal", None) is not _SEAL:
        raise ValueError("A verified realtime sample definition is required")
    evidence, evidence_source, versions = _firmware_paths(row, source, version_evidence)
    platform = row["platform"]
    wrapper = "FlightRealtimeLog" if platform == "android" else "H130PBFlightRealtimeLog"
    if (row["profile_id"] not in {"hover.x1_pro.ios.app_log", "hover.x1_pro.android.app_log"} or row["profile_revision"] != "1"
            or row["record_ref"]["record_kind"] != "realtime_sample"
            or row["record_ref"]["structure"].get("message_kind") != wrapper):
        raise ValueError("This record is not the supported original realtime sample")
    axes = {"roll": "FCNavigationInfo.q: asin(clamp(2*(w*x+y*z),-1,1)); source axes retained",
        "pitch": "FCNavigationInfo.q: atan2(2*(w*y-x*z),1-2*(x*x+y*y)); source axes retained",
        "yaw": "FCNavigationInfo.q: atan2(2*(w*z-x*y),1-2*(x*x+z*z)); source axes retained"}
    parameters = {"timestamp": ("raw_sample_time", {"source_unit": "ms", "epoch": "unix"}),
        **{key: (key, {"source_unit": "rad", "axis_definition": axes[key]}) for key in axes},
        "motors_rpm": ("motor_rpm", {"source_unit": "rpm", "structure_confirmed": True}),
        "heading": ("heading", {"source_unit": "deg",
            "axis_definition": "FCNavigationInfo.drone_geo_yaw_deg; source geographic yaw retained"})}
    overrides = []
    for observation in row["observations"]:
        validate_observation(row, observation)
        if len(observation["source_fields"]) != 1:
            continue
        field = observation["source_fields"][0]
        match = re.fullmatch(re.escape(wrapper) + r"\.realtime_info\[[0-9]+\]\.(timestamp|roll|pitch|yaw|heading|motors_rpm\[[0-9]+\])",
                             field["field_path"])
        tail = match[1].split("[")[0] if match else None
        if not match or observation["common_field"] != parameters[tail][0]:
            continue
        if observation["presence"] != "present" or field["field_status"] != "ok":
            continue
        sequence, version_sequence = row["record_seq"], evidence["record_seq"]
        overrides.append({"profile_id": row["profile_id"], "profile_revision": "1",
            "source_input_ref": source["source_input_ref"], "source_file_ref": source["source_file_ref"],
            "source_sha256": row["record_ref"]["source"]["source_sha256"], "confirmed": True,
            "common_field": observation["common_field"], "source_field": field["field_path"],
            "parameters": deepcopy(parameters[tail][1]),
            "evidence_refs": [{**deepcopy(evidence_source), "path": versions[0]},
                              {**deepcopy(source), "observation_id": observation["observation_id"]}],
            "scope": {"segment_key": "ios.sample_producer." + str(sequence),
                "record_seq_first": sequence, "record_seq_last": sequence,
                "definition_evidence_seq_first": min(sequence, version_sequence),
                "definition_evidence_seq_last": max(sequence, version_sequence)},
            "source_definition": {"kind": "h130_realtime_sample", "firmware_version": _FIRMWARE,
                "binary_sha256": definition.binary_sha256, "producer_va": "0x48e700",
                "epoch_ms_function_va": "0x496280", "quaternion_angles_va": "0x495e44",
                "heading_source": "FCNavigationInfo.drone_geo_yaw_deg",
                "motor_component_order": "original repeated-field index; physical motor placement is not inferred",
                "child_timestamp_inheritance": False}})
    return {"overrides": overrides}


def _contains_firmware(value):
    if isinstance(value, dict):
        return any(_contains_firmware(item) for item in value.values())
    if isinstance(value, (tuple, list)):
        return any(_contains_firmware(item) for item in value)
    return isinstance(value, str) and value == _FIRMWARE


def build_realtime_config(mapped_sources, *, packet_definition=None, sample_definition=None, base_config=None):
    """Leave unsupported or absent evidence unconfirmed without inventing bases."""
    for definition, expected in ((packet_definition, RealtimeClockDefinition),
                                 (sample_definition, RealtimeSampleDefinition)):
        if definition is not None and (not isinstance(definition, expected)
                                      or getattr(definition, "_seal", None) is not _SEAL):
            raise ValueError("A verified realtime producer definition is required")
    config = deepcopy(dict(base_config or {}))
    overrides = config.setdefault("overrides", [])
    if packet_definition is None and sample_definition is None:
        return config
    sample_definitions = {}
    packet_entries = []
    firmware_sources = {}
    scope_fields = ("source_input_ref", "source_file_ref", "run_id", "profile_id", "profile_revision")
    with tempfile.TemporaryFile() as spool:
        for row, source in mapped_sources:
            if row["profile_id"] not in {"hover.x1_pro.ios.app_log", "hover.x1_pro.android.app_log"}:
                continue
            key = tuple(source[name] for name in scope_fields)
            if row["record_ref"]["record_kind"] in {"realtime_packet", "realtime_sample"}:
                pickle.dump((row, source), spool)
                if row["record_ref"]["record_kind"] == "realtime_packet":
                    wrapper = "FlightRealtimeLog" if row["platform"] == "android" else "H130PBFlightRealtimeLog"
                    fields = {f["field_path"]: f.get("value") for f in row["parsed_snapshot"]["fields"]
                              if f.get("presence") == "present" and f.get("value_encoding") == "native"}
                    boot, epoch = fields.get(wrapper + ".boot_timestamp"), fields.get(wrapper + ".timestamp")
                    if type(boot) is int and type(epoch) is int and boot >= 0 and epoch > 0:
                        packet_entries.append(dict(identity=row["record_ref"]["record_id"], sequence=row["record_seq"],
                            input_ref=source["source_input_ref"], file_ref=source["source_file_ref"],
                            boot_ms=boot, epoch_ms=epoch))
            elif key not in firmware_sources and _contains_firmware(row["parsed_snapshot"]):
                try:
                    _firmware_paths(row, source, (row, source))
                except ValueError:
                    continue
                firmware_sources[key] = row, source
        spool.seek(0)
        while True:
            try:
                row, source = pickle.load(spool)
            except EOFError:
                break
            firmware = firmware_sources.get(tuple(source[name] for name in scope_fields))
            if firmware is not None:
                _append_realtime_overrides(config, sample_definitions, row, source, firmware,
                                          packet_definition, sample_definition)
    from ..clock_scope import packet_scopes
    scopes = packet_scopes(packet_entries)
    for entry in overrides:
        if entry.get("source_definition", {}).get("kind") not in {"h130_packet_boot_clock", "h130_packet_wall_clock"}:
            continue
        identity = next((ref["record_id"] for ref in entry["evidence_refs"] if ref.get("observation_id")), None)
        if identity in scopes:
            entry["source_definition"]["clock_scope"] = scopes[identity]
    return config


def _append_realtime_overrides(config, sample_definitions, row, source, firmware,
                              packet_definition, sample_definition):
    overrides = config["overrides"]
    for row, source in ((row, source),):
        kind = row["record_ref"]["record_kind"]
        if row["profile_id"] not in {"hover.x1_pro.ios.app_log", "hover.x1_pro.android.app_log"} or kind not in {"realtime_packet", "realtime_sample"}:
            continue
        if (packet_definition if kind == "realtime_packet" else sample_definition) is None:
            continue
        addition = (build_packet_clock_overrides(packet_definition, row, source, version_evidence=firmware)
                    if kind == "realtime_packet" else
                    build_sample_overrides(sample_definition, row, source, version_evidence=firmware))
        for entry in addition["overrides"]:
            if kind == "realtime_packet":
                overrides.append(entry)
                continue
            key = tuple(entry[name] for name in ("profile_id", "profile_revision", "source_input_ref",
                "source_file_ref", "source_sha256", "common_field", "source_field"))
            previous = sample_definitions.get(key)
            if previous is None:
                entry["scope"]["segment_key"] = "sample_definition." + entry["source_field"]
                sample_definitions[key] = entry
                overrides.append(entry)
            else:
                previous["scope"]["record_seq_last"] = entry["scope"]["record_seq_last"]
                previous["scope"]["definition_evidence_seq_last"] = max(
                    previous["scope"]["definition_evidence_seq_last"], entry["scope"]["definition_evidence_seq_last"])
    return config
