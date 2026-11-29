"""Reviewed evidence for the units and reference frames of FIMI records."""

from dataclasses import dataclass
import re

from plugins.fimi_x8_se.mapping.rules import PROFILE_PREFIX


_SHA256 = re.compile(r"[0-9a-f]{64}")
_BOX_PROFILE = f"{PROFILE_PREFIX}.aircraft.blackbox"
_MOBILE_PLAYBACK = frozenset(f"{PROFILE_PREFIX}.{platform}.playback_encrypted"
                             for platform in ("android", "ios"))
BOX_GROUND_STATES = {"box_airborne": 0, "box_grounded": 1}
_PROFILES = {
    "wgs84": frozenset((_BOX_PROFILE, f"{PROFILE_PREFIX}.android.playback_encrypted",
                        f"{PROFILE_PREFIX}.ios.playback_encrypted")),
    "home_wgs84": _MOBILE_PLAYBACK | {_BOX_PROFILE},
    "up_positive_vertical": frozenset(f"{PROFILE_PREFIX}.{platform}.playback_encrypted"
                                      for platform in ("android", "ios")),
    "takeoff_relative_height": frozenset(f"{PROFILE_PREFIX}.{platform}.playback_encrypted"
                                         for platform in ("android", "ios")),
    "clockwise_true_north_heading": frozenset((f"{PROFILE_PREFIX}.android.playback_encrypted",)),
    "box_signed_attitude": frozenset(f"{PROFILE_PREFIX}.{platform}.playback_encrypted"
                                     for platform in ("android", "ios")),
    **dict.fromkeys(BOX_GROUND_STATES, _MOBILE_PLAYBACK),
}


@dataclass(frozen=True, slots=True)
class PhysicalEvidence:
    """A reviewed claim for one original file or a set of its records."""

    kind: str
    profile_id: str
    profile_revision: str
    source_sha256: str
    evidence_id: str
    evidence_sha256: str
    source_sequences: tuple[int, ...] = ()


def index_physical_evidence(items):
    """Index the supplied evidence and reject invalid or conflicting entries."""
    indexed = {}
    for item in items:
        if (not isinstance(item, PhysicalEvidence) or not isinstance(item.kind, str)
                or not isinstance(item.profile_id, str) or item.profile_id not in _PROFILES.get(item.kind, ())
                or item.profile_revision != "1" or not isinstance(item.evidence_id, str)
                or not item.evidence_id.strip()
                or not all(isinstance(value, str) and _SHA256.fullmatch(value)
                           for value in (item.source_sha256, item.evidence_sha256))):
            raise ValueError("Invalid FIMI physical evidence or unsupported evidence scope.")
        sequences = item.source_sequences
        record_scope_required = item.kind in BOX_GROUND_STATES or item.kind in ("home_wgs84", "takeoff_relative_height") or (
            item.kind == "wgs84" and item.profile_id == _BOX_PROFILE)
        if (not isinstance(sequences, tuple)
                or any(type(sequence) is not int or sequence < 0 for sequence in sequences)
                or record_scope_required and not sequences):
            raise ValueError("Invalid original-record sequence scope for FIMI physical evidence.")
        scope = indexed.setdefault((item.profile_id, item.profile_revision, item.source_sha256), {})
        receipt = {"evidence_id": item.evidence_id.strip(), "evidence_sha256": item.evidence_sha256}
        if sequences:
            receipt["source_sequences"] = tuple(sorted(set(sequences)))
        if scope.setdefault(item.kind, receipt) != receipt:
            raise ValueError("Conflicting FIMI physical evidence for one original and profile.")
    for scope in indexed.values():
        if BOX_GROUND_STATES.keys() <= scope.keys():
            airborne = scope["box_airborne"]["source_sequences"]
            grounded = scope["box_grounded"]["source_sequences"]
            if not set(airborne).isdisjoint(grounded):
                raise ValueError("Conflicting FIMI on-ground evidence for one original record.")
    return indexed
