"""File-scoped BOX counter continuity, recomputed from the sealed mapped input."""

from plugins.fimi_x8_se.mapping.rules import BOX_TIME_ROWS, PROFILE_PREFIX, profile_rules
from plugins.fimi_x8_se.mapping.mapper import _layout_evidence_matches
from plugins.fimi_x8_se.normalization.validation import (
    _check_observation,
    _identity,
    _original_order_known,
    _profile_confirmed,
    _reference,
    _snapshot_fields,
    _valid_observation_layout,
)


class BoxBootEvidence:
    def __init__(self):
        self.files = {}

    def observe(self, row):
        if row["platform"] != "aircraft":
            return
        ref = row["record_ref"]
        structure = ref["structure"]
        layout = structure.get("record_structure")
        identity = _identity(ref["locator"])
        if identity is None or not row["profile_id"].endswith(".aircraft.blackbox"):
            return
        state = self.files.setdefault(
            identity,
            {
                "eligible": True,
                "count": 0,
                "last_seen_sequence": None,
                "trailing": False,
                "excluded_boundary_spans": [],
            },
        )
        digest = ref["source"].get("source_sha256")
        sequence = ref["source_sequence"]
        if (
            not _profile_confirmed(row)
            or not _original_order_known(row)
            or type(sequence) is not int
            or sequence < 0
            or not isinstance(digest, str)
            or len(digest) != 64
        ):
            state["eligible"] = False
            return
        if state["last_seen_sequence"] is not None and sequence != state["last_seen_sequence"] + 1:
            state["eligible"] = False
        if "sha256" in state and digest != state["sha256"]:
            state["eligible"] = False
        state.update(last_seen_sequence=sequence, sha256=digest)
        if layout == "BOX / 원시 구간":
            reason = structure.get("boundary_status")
            if reason == "box_leading_bytes" and state["count"] == 0 and not state["trailing"]:
                pass
            elif reason in ("box_truncated_header", "box_truncated_frame") and state["count"] > 0:
                state["trailing"] = True
            else:
                state["eligible"] = False
            state["excluded_boundary_spans"].append({"reason": reason, "record": _reference(row)})
            return
        if (
            layout not in BOX_TIME_ROWS
            or state["trailing"]
            or structure.get("file_complete") is False
        ):
            state["eligible"] = False
            return
        fields = _snapshot_fields(row)
        profile = row["profile_id"].removeprefix(PROFILE_PREFIX + ".")
        rules = profile_rules(profile, row["mapping_version"])
        if not _layout_evidence_matches(structure, profile, row["platform"], fields):
            state["eligible"] = False
            return
        observations = [
            (i, o)
            for i, o in enumerate(row["observations"])
            if o["common_field"] == "raw_boot_elapsed"
            and o["role"] == "state_sample.raw_boot_elapsed"
            and not _check_observation(o, fields)
            and _valid_observation_layout(rules[layout], o)
            and o.get("raw_value_encoding") == "native"
        ]
        if len(observations) != 1:
            state["eligible"] = False
            return
        i, observation = observations[0]
        tick = observation["raw_value"]
        if (
            type(tick) is not int
            or not 0 <= tick < 2**32
            or not isinstance(digest, str)
            or len(digest) != 64
        ):
            state["eligible"] = False
            return
        if state["count"]:
            if tick < state["last_tick"]:
                state["eligible"] = False
        else:
            state.update(
                first_tick=tick,
                first_sequence=sequence,
                sha256=digest,
                first_record=_reference(row, pointer=f"/observations/{i}"),
            )
        state.update(
            last_tick=tick,
            last_sequence=sequence,
            last_record=_reference(row, pointer=f"/observations/{i}"),
        )
        state["count"] += 1

    def proof_for(self, row):
        identity = _identity(row["record_ref"]["locator"])
        state = self.files.get(identity)
        if (
            state is None
            or not state["eligible"]
            or state["count"] < 2
            or row["record_ref"]["source"].get("source_sha256") != state["sha256"]
        ):
            return None
        return {
            "rule": "fimi.box_monotonic_file_boot.v1",
            "identity": list(identity),
            "sha256": state["sha256"],
            "count": state["count"],
            "boot_span_s": [state["first_tick"] / 1000, state["last_tick"] / 1000],
            "source_sequence_span": [state["first_sequence"], state["last_sequence"]],
            "boundary_records": [state["first_record"], state["last_record"]],
            "excluded_boundary_spans": state["excluded_boundary_spans"],
        }
