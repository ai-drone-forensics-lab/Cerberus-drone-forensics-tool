"""Validate FIMI source references, observations and native clock evidence."""

import base64
import binascii
from collections import defaultdict
from dataclasses import dataclass, field
import hashlib
import json
import math
import re
from statistics import median
from plugins.fimi_x8_se.mapping.mapper import _component, _layout_evidence_matches, _valid_type, _value_kind
from plugins.fimi_x8_se.mapping.rules import FC_POSITION, PROFILE_PREFIX, RECORD_KINDS, RULES, profile_rules


BOX_POSITION = "BOX / 0x0A / 431B"


FC_HEART = "playback / 0C:01 / FcHeart"


PLAYBACK_RELAY = "playback / 0E:05 / Relay"


RELAY = "relay / 0E:05 / 19B"


MOBILE = frozenset(("android", "ios"))


_JSON_ENCODER = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _json(value):
    return _JSON_ENCODER.encode(value)


def _same_json_value(left, right):
    if type(left) is type(right):
        if type(left) in (str, bool) or left is None:
            return left == right
        if type(left) is int and -(2**63) <= left <= 2**64 - 1 and -(2**63) <= right <= 2**64 - 1:
            return left == right
        if type(left) is float and math.isfinite(left) and math.isfinite(right):
            return left == right and (left != 0 or math.copysign(1, left) == math.copysign(1, right))
        if type(left) is list:
            return len(left) == len(right) and all(
                _same_json_value(a, b) for a, b in zip(left, right)
            )
        if (type(left) is dict and all(type(key) is str for key in left)
                and all(type(key) is str for key in right)):
            return left.keys() == right.keys() and all(
                _same_json_value(value, right[key]) for key, value in left.items()
            )
    return _json(left) == _json(right)


def _key(value):
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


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


def _semantic_matches(semantics, name, expected):
    for source in semantics:
        if source is not None and (not isinstance(source, dict) or source.get(name) not in (*expected, None)):
            return False
    return True


def _unit_matches(semantics, expected):
    return _semantic_matches(semantics, "unit", expected)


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
        if not any(_same_json_value(source, candidate) for candidate in snapshots.get(name, ())):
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
    if not _same_json_value(observation["raw_value"], value):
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
