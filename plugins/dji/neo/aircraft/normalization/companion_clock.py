"""Evidence-bound alignment of NEO perception elapsed seconds with DAT UTC."""

from __future__ import annotations

import math
import re
import statistics
from dataclasses import dataclass
from typing import Iterable

from ..contracts import NeoParsedRecord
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
    raw_code: int | None = None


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
    dat_clock_id: str | None = None
    clock_bound_s: float | None = None


@dataclass(frozen=True, slots=True)
class CompanionClock:
    session_id: str
    evidence_id: str
    alignments: tuple[_RoleAlignment, ...]

    def resolve(self, record: NeoParsedRecord, dat_clock: DatClock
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
            alignment.verified_end_s, dat_time.clock_id,
            # One conservative relation for the complete verified range,
            # including its earlier interval; per-record uncertainty stays intact.
            dat_time.uncertainty_s + alignment.uncertainty_s + _EARLY_RANGE_PENALTY_S,
        ), None


def read_log_elapsed(record: NeoParsedRecord) -> float | None:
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
        self.controller_transitions: list[_Transition] = []
        self.previous_controller = None
        self.previous_controller_ticket = None
        self.controller_order_valid = True

    def observe(self, record: NeoParsedRecord) -> None:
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
        if ref.record_kind == 'dat.mr_controller':
            mode = next((f.value for f in record.parsed_snapshot.fields
                         if f.field_path == 'mr_controller.ctrl_mode'
                         and f.presence == 'present' and f.field_status == 'ok'
                         and type(f.value) is int), None)
            if mode is None or ref.ticket is None:
                return
            if ref.ticket == self.previous_controller_ticket and mode == self.previous_controller:
                return  # identical repeated samples are not new clock evidence
            if (self.previous_controller_ticket is not None
                    and ref.ticket <= self.previous_controller_ticket):
                self.controller_order_valid = False
            if self.previous_controller is not None and mode != self.previous_controller:
                self.controller_transitions.append(_Transition(
                    ref.ticket / _TICKS_PER_SECOND, ref.record_id,
                    self.previous_controller, mode))
            self.previous_controller, self.previous_controller_ticket = mode, ref.ticket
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
        if ref.record_kind == 'motion.ctrl_mode_transition':
            rhs = next((f.value for f in record.parsed_snapshot.captures
                        if f.field_path == 'motion.ctrl_mode_rhs'
                        and f.presence == 'present' and f.field_status == 'ok'
                        and type(f.value) is int), None)
            if rhs is not None:
                self.markers.setdefault(('motion', 'controller_rhs'), []).append(
                    _Marker(elapsed, ref.record_id, ref.source.source_file_id,
                            ref.source.source_sha256, rhs))
            return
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
        alignments = []
        for role in ("focus_track", "target_manager"):
            if not self.dat_order_valid or role in self.invalid_roles:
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
        motion = self._motion_alignment(dat_clock)
        if motion is not None:
            alignments.append(motion)
        return CompanionClock(self.session_id, self.evidence_id, tuple(alignments))

    def _motion_alignment(self, dat_clock):
        """File-bound empirical clock relation, not an arrow/enum interpretation.

        In the acquired NEO log, RHS equals the last controller sample before
        the nearby transition, not the DAT transition's new code. Require a
        diverse repeated pattern and independent holdouts, never a single match.
        """
        if not self.controller_order_valid or 'motion' in self.invalid_roles:
            return None
        pairs = []
        used = set()
        for marker in self.markers.get(('motion', 'controller_rhs'), ()):
            matches = [t for t in self.controller_transitions
                       if t.before == marker.raw_code and t.record_id not in used
                       and abs(t.elapsed_s - marker.elapsed_s) <= .5
                       and dat_clock.resolve_ticket_seconds(t.elapsed_s) is not None]
            if len(matches) == 1:
                used.add(matches[0].record_id)
                pairs.append(_Pair(matches[0], marker))
        if (len(pairs) < 10 or len({p.dat.before for p in pairs}) < 4
                or len({(p.log.file_id, p.log.source_sha256) for p in pairs}) != 1):
            return None
        pairs.sort(key=lambda p: p.dat.elapsed_s)
        calibration, holdouts = pairs[::2], pairs[1::2]
        if (pairs[-1].dat.elapsed_s - pairs[0].dat.elapsed_s < _MIN_CALIBRATION_SPAN_S
                or len(holdouts) < 5):
            return None
        offset = statistics.median(p.dat.elapsed_s - p.log.elapsed_s for p in calibration)
        residual = max(abs(p.dat.elapsed_s - p.log.elapsed_s - offset) for p in pairs)
        if residual > _MAX_SCATTER_S:
            return None
        evidence = tuple(dict.fromkeys(r for p in pairs for r in
                                      (p.dat.record_id, p.log.record_id)))
        return _RoleAlignment('motion', pairs[0].log.file_id,
            pairs[0].log.source_sha256, offset,
            max(_ALIGNMENT_UNCERTAINTY_FLOOR_S, residual + .02),
            pairs[0].log.elapsed_s, pairs[0].log.elapsed_s,
            pairs[-1].log.elapsed_s, evidence)


def _role(kind: str) -> str | None:
    return next((role for role in ("focus_track", "target_manager", "motion")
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
