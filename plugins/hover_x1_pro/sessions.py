"""Resolve source sessions and observed flights without borrowing another input."""

from collections import defaultdict
from bisect import bisect_right
from copy import deepcopy
import math
import re
from uuid import NAMESPACE_URL, UUID, uuid5

from cerberus_engine.mapping.records import canonical
from cerberus_engine.normalization.validation import validate_observation


RULE_VERSION = "hover-session-v2"
_ACTIVE = frozenset(("taking_off", "flying_manual", "flying_traj", "flying", "fly_back", "landing"))
_GROUND = frozenset(("idle", "pre_takeoff"))
_ARCHIVE = re.compile(r"(?:^|/)remote_fly/[0-9]+(?:\.zip(?:\.contents)?)?(?=/|$)")
_PACKET = {"android": "FlightRealtimeLog", "ios": "H130PBFlightRealtimeLog"}


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _identity(kind, *parts):
    scope = parts[0]
    path = scope.get("logical_archive") or scope.get("logical_file")
    match = _ARCHIVE.search(path) if path else None
    label = match.group(0).lstrip("/") if match else path.rsplit("/", 1)[-1]
    return "hover:" + kind + ":" + label + ":" + str(
        uuid5(NAMESPACE_URL, RULE_VERSION + ":" + canonical(parts)))


def _fields(row):
    for section in ("fields", "captures", "auxiliary"):
        yield from row["parsed_snapshot"].get(section, ())


def _scalar(row, path):
    found = [field["value"] for field in _fields(row)
             if field["field_path"] == path and field.get("field_status") == "ok"
             and field.get("presence") == "present" and field.get("value_encoding") == "native"]
    return found[0] if len(found) == 1 else None


def _states(row):
    from .normalization import rules_for

    values = set()
    for observation in row["observations"]:
        if (observation["common_field"] != "flight_state" or observation.get("presence") != "present"
                or observation.get("raw_value_encoding") != "native"
                or not isinstance(observation.get("raw_value"), str)):
            continue
        try:
            validate_observation(row, observation)
            rules = rules_for(row, observation)
        except (ValueError, KeyError, TypeError):
            continue
        # Response snapshots remain facts, but cannot open or close a flight.
        if any(rule.column == "on_ground" for rule in rules) or (
                row["record_ref"].get("structure", {}).get("message_kind") in {
                    "Report captain info", "CaptainInfo", "HeartBeatInfo", "FlightRealtimeLog",
                    "H130PBCaptainInfo", "H130PBEventPb", "H130PBFlightRealtimeLog"}
                and any(rule.column == "flight_state" for rule in rules)):
            values.add(observation["raw_value"])
    return values


def _source_scope(row, source):
    path = row["record_ref"]["source"]["source_file"].replace("\\", "/").replace("!", "/")
    match = _ARCHIVE.search(path) if row["platform"] == "aircraft" else None
    if match:
        archive = path[:match.end()].removesuffix(".contents").removesuffix(".zip")
        scope = {"kind": "aircraft_log_archive", "source_input_ref": str(UUID(source["source_input_ref"])),
                 "logical_archive": archive}
    else:
        scope = {"kind": "source_file", "source_input_ref": str(UUID(source["source_input_ref"])),
                 "source_file_ref": str(UUID(source["source_file_ref"])),
                 "logical_file": path,
                 "source_sha256": row["record_ref"]["source"]["source_sha256"]}
    return scope


class HoverSessionResolver:
    """Index original source order before routing or replaying any Common row."""

    def __init__(self):
        self._files = defaultdict(list)
        self._assignments = {}
        self._seen = set()
        self._sealed = False

    def register_evidence(self, row, source, *, target_status="parsed"):
        if self._sealed:
            raise ValueError("Session evidence is already sealed")
        if target_status != "parsed" or not row["profile_id"].startswith("hover.x1_pro."):
            return
        ref = row["record_ref"]
        identity = ref["record_id"]
        if identity in self._seen:
            raise ValueError("Duplicate session evidence record")
        self._seen.add(identity)
        if (source["record_id"] != identity or source["profile_id"] != row["profile_id"]
                or source["profile_revision"] != row["profile_revision"] or source["run_id"] != row["run_id"]):
            raise ValueError("Session evidence must match its actual mapped source")
        packet = _PACKET.get(row["platform"])
        timestamp = _scalar(row, packet + ".timestamp") if packet and ref["record_kind"] == "realtime_packet" else None
        boot = _scalar(row, packet + ".boot_timestamp") if timestamp is not None else None
        offset = ref["locator"].get("byte_offset")
        position = offset if type(offset) is int and offset >= 0 else ref["source_sequence"]
        states = _states(row)
        sample_times = [observation["raw_value"] for observation in row["observations"]
                        if observation["common_field"] == "raw_sample_time"
                        and observation.get("presence") == "present"
                        and observation.get("raw_value_encoding") == "native"
                        and _number(observation.get("raw_value"))]
        event = {"id": identity, "parent": ref.get("parent_record_id"),
                 "position": position, "sequence": ref["source_sequence"],
                 "states": states, "timestamp": timestamp if _number(timestamp) else None,
                 "boot": boot if _number(boot) and boot >= 0 else None,
                 "sample_time": sample_times[0] if len(sample_times) == 1 else None,
                 "scope": _source_scope(row, source), "source": dict(source),
                 "packet": ref["record_kind"] == "realtime_packet"}
        self._files[(source["source_input_ref"], source["source_file_ref"], row["platform"])].append(event)

    @staticmethod
    def _source_assignment(scope, reset=None, *, reason="FLIGHT_BOUNDARY_NOT_OBSERVED"):
        return {"session_key": _identity("source-session", scope, reset["record_id"] if reset else None),
                "rule_id": RULE_VERSION, "scope_kind": "source_session", "source_scope": scope,
                "start_boundary_observed": False, "end_boundary_observed": False,
                "start_ref": None, "end_ref": None, "clock_reset_ref": reset,
                "reason_code": reason}

    def seal_evidence(self):
        if self._sealed:
            return
        for events in self._files.values():
            events.sort(key=lambda event: (event["position"], event["sequence"], event["id"]))
            current = None
            previous_state = None
            previous_packet = None
            reset = None
            packets = {}
            clock_states = {}
            for event in events:
                source_assignment = self._source_assignment(event["scope"], reset)
                parent = self._assignments.get(event["parent"])
                if parent is not None:
                    self._assignments[event["id"]] = parent
                    continue
                fingerprint = ((event["timestamp"], event["boot"], tuple(sorted(event["states"])))
                               if event["packet"] and event["timestamp"] is not None else None)
                if fingerprint is not None and fingerprint in packets:
                    self._assignments[event["id"]] = packets[fingerprint]
                    continue
                if (event["timestamp"] is not None and previous_packet is not None
                        and event["timestamp"] < previous_packet[0]):
                    assignment = self._source_assignment(event["scope"], reset,
                        reason="OUT_OF_ORDER_REALTIME_PACKET")
                    self._assignments[event["id"]] = assignment
                    if fingerprint is not None:
                        packets[fingerprint] = assignment
                    continue
                if (event["timestamp"] is not None and event["boot"] is not None and previous_packet is not None
                        and event["timestamp"] > previous_packet[0] and event["boot"] < previous_packet[1]):
                    reset = event["source"]
                    current, previous_state = None, None
                    source_assignment = self._source_assignment(event["scope"], reset,
                        reason="DEVICE_BOOT_CLOCK_RESET")
                if event["timestamp"] is not None and event["boot"] is not None:
                    if previous_packet is None or event["timestamp"] >= previous_packet[0]:
                        previous_packet = (event["timestamp"], event["boot"])
                states = event["states"]
                if len(states) > 1 or states and not states <= _ACTIVE | _GROUND:
                    current, previous_state = None, None
                    assignment = self._source_assignment(event["scope"], reset,
                        reason="FLIGHT_STATE_AMBIGUOUS")
                else:
                    state = next(iter(states), None)
                    if state in _GROUND:
                        if current is not None:
                            current.update(end_boundary_observed=True, end_ref=event["source"])
                        current = None
                        previous_state = state
                    elif state in _ACTIVE:
                        if current is None:
                            observed = previous_state in _GROUND or state == "taking_off"
                            current = {"session_key": _identity("flight", event["scope"],
                                reset["record_id"] if reset else None, event["id"]),
                                "rule_id": RULE_VERSION, "scope_kind": "flight", "source_scope": event["scope"],
                                "start_boundary_observed": observed, "end_boundary_observed": False,
                                "start_ref": event["source"], "end_ref": None, "clock_reset_ref": reset,
                                "reason_code": None if observed else "FLIGHT_START_OUTSIDE_INPUT"}
                        previous_state = state
                    assignment = current or source_assignment
                self._assignments[event["id"]] = assignment
                if fingerprint is not None:
                    packets[fingerprint] = assignment
                    old = clock_states.get(event["timestamp"])
                    clock_states[event["timestamp"]] = (self._source_assignment(event["scope"], reset,
                        reason="FLIGHT_STATE_AMBIGUOUS") if old is not None
                        and old["session_key"] != assignment["session_key"] else assignment)
            timestamps = sorted(clock_states)
            by_id = {event["id"]: event for event in events}
            for event in events:
                parent = by_id.get(event["parent"])
                sample_time = event["sample_time"]
                if (parent is None or parent["timestamp"] is None or sample_time is None
                        or sample_time == parent["timestamp"]):
                    continue
                # Batched packets can contain historical samples from an earlier flight.
                index = bisect_right(timestamps, sample_time) - 1
                if index < 0 or sample_time > parent["timestamp"]:
                    assignment = self._source_assignment(event["scope"],
                        self._assignments[parent["id"]]["clock_reset_ref"],
                        reason="SAMPLE_CLOCK_STATE_UNCONFIRMED")
                    if index < 0:
                        # A historical batch predating the observed state timeline
                        # cannot share the file's current source-session key.
                        assignment["session_key"] = _identity("historical-sample-batch",
                            event["scope"], parent["id"], int(sample_time // 86400000))
                        assignment["scope_kind"] = "historical_sample_batch"
                        assignment["sample_epoch_day"] = int(sample_time // 86400000)
                    self._assignments[event["id"]] = assignment
                else:
                    self._assignments[event["id"]] = clock_states[timestamps[index]]
        self._files.clear()
        self._sealed = True

    def resolve(self, row):
        if not self._sealed:
            return None
        return deepcopy(self._assignments.get(row["record_ref"]["record_id"]))
