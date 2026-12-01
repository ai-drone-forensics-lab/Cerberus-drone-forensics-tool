"""Join witnessed BOX takeoff heights to positions without inventing a datum."""

from bisect import bisect_left
from collections import defaultdict
from hashlib import sha256
from math import isfinite

from plugins.fimi_x8_se.mapping.mapper import _layout_evidence_matches
from plugins.fimi_x8_se.mapping.rules import PROFILE_PREFIX, RECORD_KINDS, profile_rules
from plugins.fimi_x8_se.normalization.rules import BOX_ATTITUDE, FC_POSITION
from plugins.fimi_x8_se.normalization.validation import (
    BOX_POSITION, _check_observation, _identity, _original_order_known,
    _profile_confirmed, _reference, _snapshot_fields, _valid_observation_layout, _within,
)


WINDOW_MS = 250


def _observation(row, common, fields, rules, profile, layout):
    candidates = [item for item in row["observations"]
                  if item.get("common_field") == common and item.get("role") == "state_sample." + common]
    if len(candidates) != 1:
        return None
    observation = candidates[0]
    rule_id = f"{row['mapping_version']}.{profile}.{sha256(layout.encode()).hexdigest()[:12]}.{common}"
    if (observation.get("mapping_rule_id") != rule_id
            or observation.get("mapping_condition_id") != rule_id + ".verified_structure"
            or _check_observation(observation, fields)
            or not _valid_observation_layout(rules, observation)
            or not all(_within(row, source) for source in observation["source_fields"])
            or observation.get("raw_value_encoding") != "native"):
        return None
    return observation


class BoxHeightEvidence:
    """Trusted receipts originate only in the hash-checked mapped source pass.

    Samples are indexed by original file and native boot counter. A reset,
    conflicting height at the same tick, or a missing nearby sample withholds
    the join. The original height records remain unchanged in Common.
    """

    def __init__(self, boot_evidence):
        self.boot_evidence = boot_evidence
        self.samples = defaultdict(dict)
        self.times = {}

    def observe(self, row):
        ref = row["record_ref"]
        layout = ref["structure"].get("record_structure")
        if (row["platform"] != "aircraft" or layout != BOX_ATTITUDE
                or ref["structure"].get("checksum_status") != "verified"
                or ref["record_kind"] != RECORD_KINDS.get(layout)
                or not _profile_confirmed(row) or not _original_order_known(row)):
            return
        identity = _identity(ref["locator"])
        if identity is None:
            return
        fields = _snapshot_fields(row)
        profile = row["profile_id"].removeprefix(PROFILE_PREFIX + ".")
        rules = profile_rules(profile, row["mapping_version"]).get(layout, ())
        if not _layout_evidence_matches(ref["structure"], profile, row["platform"], fields):
            return
        clock = _observation(row, "raw_boot_elapsed", fields, rules, profile, layout)
        height = _observation(row, "raw_altitude", fields, rules, profile, layout)
        if clock is None or height is None:
            return
        tick, value = clock["raw_value"], height["raw_value"]
        if (type(tick) is not int or not 0 <= tick < 2**32
                or type(value) not in (int, float) or not isfinite(value)):
            return
        source = height["source_fields"]
        if len(source) != 1 or source[0]["field_path"] != "rel_alt":
            return
        for item in (height, source[0]):
            semantics = item.get("source_semantics", {})
            if (semantics.get("unit") != "m" or semantics.get("height_ref") != "relative"
                    or semantics.get("reference") != "takeoff"):
                return
        receipt = {"value_m": value, "source_sha256": ref["source"].get("source_sha256"),
                   "identity": identity, "source_boot_ms": tick,
                   "source_ref": _reference(row, pointer=f"/observations/{row['observations'].index(height)}/source_fields/0",
                                            observation=height["observation_id"])}
        samples = self.samples[identity]
        if tick in samples and (samples[tick] is None or samples[tick]["value_m"] != value):
            samples[tick] = None
        else:
            samples.setdefault(tick, receipt)

    def nearest(self, identity, digest, boot_ms):
        state = self.boot_evidence.files.get(identity)
        if (state is None or not state["eligible"] or state["count"] < 2
                or state["sha256"] != digest or not isfinite(boot_ms)):
            return None
        samples = self.samples.get(identity)
        if not samples:
            return None
        if identity not in self.times:
            self.times[identity] = sorted(samples)
        times = self.times[identity]
        index = bisect_left(times, boot_ms)
        candidates = [times[i] for i in (index - 1, index) if 0 <= i < len(times)]
        distance = min(abs(tick - boot_ms) for tick in candidates)
        if distance > WINDOW_MS:
            return None
        nearest = [samples[tick] for tick in candidates if abs(abs(tick - boot_ms) - distance) <= 1e-6]
        if any(item is None or item["source_sha256"] != digest for item in nearest):
            return None
        if len({item["value_m"] for item in nearest}) != 1:
            return None
        return {**nearest[0], "target_boot_ms": boot_ms, "apart_s": distance / 1000,
                "window_s": WINDOW_MS / 1000, "rule": "fimi.same_flight_box_takeoff_height.v1"}

    def for_row(self, row, flight, app_clock):
        layout = row["record_ref"]["structure"].get("record_structure")
        if row["platform"] == "aircraft" and layout == BOX_POSITION:
            ref = row["record_ref"]
            fields = _snapshot_fields(row)
            profile = row["profile_id"].removeprefix(PROFILE_PREFIX + ".")
            rules = profile_rules(profile, row["mapping_version"]).get(layout, ())
            if (not _original_order_known(row) or not _profile_confirmed(row)
                    or ref["structure"].get("checksum_status") != "verified"
                    or ref["record_kind"] != RECORD_KINDS[layout]
                    or not _layout_evidence_matches(ref["structure"], profile, row["platform"], fields)):
                return None
            clock = _observation(row, "raw_boot_elapsed", fields, rules, profile, layout)
            if clock is None or type(clock["raw_value"]) is not int:
                return None
            return self.nearest(_identity(ref["locator"]), ref["source"].get("source_sha256"), clock["raw_value"])
        if row["platform"] not in ("android", "ios") or layout != FC_POSITION or flight is None or app_clock is None:
            return None
        boot = app_clock["utc_s"] - flight["utc_minus_boot_s"]
        if not flight["clock_valid_boot_span_s"][0] <= boot <= flight["clock_valid_boot_span_s"][1]:
            return None
        found = self.nearest(tuple(flight["aircraft"]["identity"]), flight["aircraft"]["sha256"], boot * 1000)
        if found is not None:
            found.update(flight_key=flight["key"], clock_uncertainty_s=flight["receipt_uncertainty_s"])
        return found
