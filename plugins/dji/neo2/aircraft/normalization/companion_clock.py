"""Evidence-bound alignment of NEO2 perception elapsed seconds with DAT UTC."""

from __future__ import annotations

import math
import re
import statistics
from dataclasses import dataclass
from typing import Iterable

from ..contracts import Neo2ParsedRecord
from .clock import DatClock
from .flight_mode import mode_code


_TICKS_PER_SECOND = 3_840_000
_ELAPSED = re.compile(r"\d+(?:\.\d+)?\Z")
_CALIBRATION_WINDOW_S = 0.1
_START_WINDOW_S = 0.3
_MAX_SCATTER_S = 0.08
_MIN_CALIBRATION_SPAN_S = 60.0
# These are conservative estimate floors, not proven maximum clock errors.
_ALIGNMENT_UNCERTAINTY_FLOOR_S = 0.1
_EARLY_RANGE_PENALTY_S = 0.1


@dataclass(frozen=True, slots=True)
class _Marker:
    elapsed_s: float
    record_id: str
    file_id: str
    source_sha256: str


@dataclass(frozen=True, slots=True)
class _Transition:
    elapsed_s: float
    record_id: str
    before: int
    after: int


@dataclass(frozen=True, slots=True)
class _Pair:
    dat: _Transition
    log: _Marker


@dataclass(frozen=True, slots=True)
class _RoleAlignment:
    role: str
    file_id: str
    source_sha256: str
    offset_s: float
    uncertainty_s: float
    calibration_start_s: float
    verified_start_s: float
    verified_end_s: float
    evidence_record_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CompanionClockResolution:
    utc_s: float
    uncertainty_s: float
    dat_anchor_record_id: str
    alignment_record_ids: tuple[str, ...]
    offset_s: float
    alignment_uncertainty_s: float
    verified_start_s: float
    verified_end_s: float
    dat_segment_record_id: str | None = None


@dataclass(frozen=True, slots=True)
class CompanionClock:
    session_id: str
    evidence_id: str
    alignments: tuple[_RoleAlignment, ...]

    def resolve(self, record: Neo2ParsedRecord, dat_clock: DatClock
                ) -> tuple[CompanionClockResolution | None, str | None]:
        ref = record.record_ref
        role = _role(ref.record_kind)
        if (role is None or ref.session_id != self.session_id
                or ref.source.evidence_id != self.evidence_id):
            return None, "LOG_CLOCK_UNVERIFIED"
        elapsed = read_log_elapsed(record)
        if elapsed is None:
            return None, "LOG_ELAPSED_INVALID"
        alignment = next((item for item in self.alignments if item.role == role), None)
        if (alignment is None or ref.source.source_file_id != alignment.file_id
                or ref.source.source_sha256 != alignment.source_sha256):
            return None, "LOG_CLOCK_UNVERIFIED"
        if not alignment.verified_start_s <= elapsed <= alignment.verified_end_s:
            return None, "LOG_CLOCK_OUTSIDE_VERIFIED_RANGE"
        dat_time = dat_clock.resolve_ticket_seconds(elapsed + alignment.offset_s)
        if dat_time is None:
            return None, "DAT_CLOCK_UNANCHORED"
        uncertainty = (dat_time.uncertainty_s + alignment.uncertainty_s
                       + (_EARLY_RANGE_PENALTY_S
                          if elapsed < alignment.calibration_start_s else 0))
        return CompanionClockResolution(
            dat_time.utc_s, uncertainty, dat_time.anchor_record_id,
            alignment.evidence_record_ids, alignment.offset_s,
            alignment.uncertainty_s, alignment.verified_start_s,
            alignment.verified_end_s,
            dat_time.segment_record_id,
        ), None


def read_log_elapsed(record: Neo2ParsedRecord) -> float | None:
    """Read the preserved source prefix; reject a timestamp-like free-form token."""

    fields = [item for item in record.parsed_snapshot.auxiliary
              if item.field_path == "source.raw_time"
              and item.field_status == "ok" and item.presence == "present"]
    if len(fields) != 1 or type(fields[0].value) is not str:
        return None
    token = fields[0].value
    if _ELAPSED.fullmatch(token) is None:
        return None
    elapsed = float(token)
    return elapsed if math.isfinite(elapsed) else None


class CompanionClockCollector:
    """Collect semantic transition pairs during the existing parsed prepass."""

    def __init__(self, session_id: str, evidence_id: str) -> None:
        self.session_id = session_id
        self.evidence_id = evidence_id
        self.transitions: list[_Transition] = []
        self.markers: dict[tuple[str, str], list[_Marker]] = {}
        self.previous_mode: int | None = None
        self.previous_ticket: int | None = None
        self.dat_order_valid = True
        self.last_log_elapsed: dict[str, float] = {}
        self.invalid_roles: set[str] = set()

    def observe(self, record: Neo2ParsedRecord) -> None:
        ref = record.record_ref
        if (ref.session_id != self.session_id
                or ref.source.evidence_id != self.evidence_id):
            return
        if ref.record_kind == "dat.osd_general_data":
            mode = next((item.value for item in record.parsed_snapshot.fields
                         if item.field_path == "osd_general_data.mode1"
                         and item.field_status == "ok"
                         and item.presence == "present"
                         and type(item.value) is int), None)
            mode = mode_code(mode)
            if mode is None or ref.ticket is None:
                return
            if self.previous_ticket is not None and ref.ticket <= self.previous_ticket:
                self.dat_order_valid = False
            if self.previous_mode is not None and mode != self.previous_mode:
                self.transitions.append(_Transition(
                    ref.ticket / _TICKS_PER_SECOND, ref.record_id,
                    self.previous_mode, mode,
                ))
            self.previous_mode, self.previous_ticket = mode, ref.ticket
            return
        role = _role(ref.record_kind)
        elapsed = read_log_elapsed(record) if role is not None else None
        if elapsed is None:
            return
        previous = self.last_log_elapsed.get(role)
        if previous is not None and elapsed < previous - 5:
            self.invalid_roles.add(role)
        self.last_log_elapsed[role] = elapsed
        marker_kind = None
        if ref.record_kind == "focus_track.state":
            values = {item.field_path: item.value for item in record.parsed_snapshot.captures
                      if item.field_status == "ok" and item.presence == "present"}
            if values.get("focus_track.state") == "StateTracking":
                marker_kind = {"process": "start", "post-process": "stop"}.get(
                    values.get("focus_track.phase"))
        elif ref.record_kind == "target_manager.sot_index":
            if any(item.field_path == "sot.result_text"
                   and item.value == "Success to start ML SOT"
                   for item in record.parsed_snapshot.captures):
                marker_kind = "start"
        elif ref.record_kind == "target_manager.mot_success":
            marker_kind = "mot"
        elif ref.record_kind == "target_manager.stop_command":
            marker_kind = "stop"
        if marker_kind is not None:
            self.markers.setdefault((role, marker_kind), []).append(
                _Marker(elapsed, ref.record_id, ref.source.source_file_id,
                        ref.source.source_sha256))

    def finish(self, dat_clock: DatClock) -> CompanionClock:
        if not self.dat_order_valid:
            return CompanionClock(self.session_id, self.evidence_id, ())
        alignments = []
        for role in ("focus_track", "target_manager"):
            if role in self.invalid_roles:
                continue
            calibration: list[_Pair] = []
            if role == "target_manager":
                calibration.extend(_pair(
                    (item for item in self.transitions
                     if (item.before, item.after) == (26, 12)),
                    self.markers.get((role, "mot"), ()), _CALIBRATION_WINDOW_S))
            calibration.extend(_pair(
                (item for item in self.transitions
                 if (item.before, item.after) == (26, 6)),
                self.markers.get((role, "stop"), ()), _CALIBRATION_WINDOW_S))
            calibration.sort(key=lambda item: item.dat.elapsed_s)
            if (len(calibration) < 2
                    or len({(item.log.file_id, item.log.source_sha256)
                            for item in calibration}) != 1
                    or calibration[-1].dat.elapsed_s - calibration[0].dat.elapsed_s
                    < _MIN_CALIBRATION_SPAN_S
                    or any(dat_clock.resolve_ticket_seconds(item.dat.elapsed_s) is None
                           for item in calibration)):
                continue
            offsets = [item.dat.elapsed_s - item.log.elapsed_s for item in calibration]
            offset = statistics.median(offsets)
            scatter = max(abs(value - offset) for value in offsets)
            if scatter > _MAX_SCATTER_S:
                continue
            starts = _pair(
                (item for item in self.transitions if item.after == 26),
                self.markers.get((role, "start"), ()), _START_WINDOW_S)
            starts = [item for item in starts
                      if item.log.file_id == calibration[0].log.file_id
                      and item.log.source_sha256 == calibration[0].log.source_sha256
                      and dat_clock.resolve_ticket_seconds(item.dat.elapsed_s) is not None]
            verified_start = min((item.log.elapsed_s for item in starts),
                                 default=calibration[0].log.elapsed_s)
            verified_start = min(verified_start, calibration[0].log.elapsed_s)
            evidence = tuple(dict.fromkeys(
                record_id for pair in calibration + starts
                for record_id in (pair.dat.record_id, pair.log.record_id)))
            alignments.append(_RoleAlignment(
                role, calibration[0].log.file_id,
                calibration[0].log.source_sha256, offset,
                max(_ALIGNMENT_UNCERTAINTY_FLOOR_S, scatter + 0.02),
                calibration[0].log.elapsed_s, verified_start,
                calibration[-1].log.elapsed_s, evidence,
            ))
        return CompanionClock(self.session_id, self.evidence_id, tuple(alignments))


def _role(kind: str) -> str | None:
    return next((role for role in ("focus_track", "target_manager")
                 if kind.startswith(f"{role}.")), None)


def _pair(transitions: Iterable[_Transition], markers: Iterable[_Marker],
          window_s: float) -> list[_Pair]:
    available = list(markers)
    pairs = []
    for transition in transitions:
        matches = [item for item in available
                   if abs(item.elapsed_s - transition.elapsed_s) <= window_s]
        if not matches:
            continue
        chosen = min(matches, key=lambda item: abs(item.elapsed_s - transition.elapsed_s))
        pairs.append(_Pair(transition, chosen))
        available.remove(chosen)
    return pairs
