"""Confirm takeoff-relative height origins from NEO2 flight-state transitions."""

from __future__ import annotations

from dataclasses import dataclass
from statistics import median

from ..contracts import Neo2ParsedRecord


@dataclass(frozen=True, slots=True)
class HeightOrigin:
    baseline_dm: int
    source_record_id: str
    source_file_id: str


@dataclass(frozen=True, slots=True)
class _FlightInterval:
    start: tuple[int, int]
    end: tuple[int, int] | None
    origin: HeightOrigin | None


@dataclass(frozen=True, slots=True)
class TakeoffOrigins:
    file_order: tuple[str, ...]
    intervals: tuple[_FlightInterval, ...]

    def for_record(self, record: Neo2ParsedRecord) -> HeightOrigin | None:
        try:
            order = (self.file_order.index(record.record_ref.source.source_file_id),
                     record.record_ref.source_sequence)
        except ValueError:
            return None
        for interval in self.intervals:
            if interval.start <= order and (interval.end is None or order < interval.end):
                origin = interval.origin
                return origin if origin is not None and origin.source_file_id == record.record_ref.source.source_file_id else None
        return None


class TakeoffOriginCollector:
    def __init__(self, file_ids: tuple[str, ...] | None = None) -> None:
        self._discover_files = file_ids is None
        self.file_order = list(file_ids or ())
        self.osd: list[tuple[str, int, int, str]] = []
        self.states: list[tuple[tuple[int, int], str, int, int]] = []
        self._last_state: int | None = None
        self._last_ticket: dict[str, int] = {}
        self._state_file: str | None = None

    def observe(self, record: Neo2ParsedRecord) -> None:
        ref = record.record_ref
        if (self._discover_files and ref.record_kind.startswith("dat.")
                and ref.source.source_file_id not in self.file_order):
            self.file_order.append(ref.source.source_file_id)
        if ref.source.source_file_id not in self.file_order or ref.ticket is None:
            return
        file_id = ref.source.source_file_id
        order = (self.file_order.index(file_id), ref.source_sequence)
        if ref.ticket < self._last_ticket.get(file_id, ref.ticket):
            self.states.append((order, file_id, ref.ticket, -1))
            self._last_state = None
        self._last_ticket[file_id] = ref.ticket
        if record.parsed_snapshot.parse_status not in {"ok", "partial"}:
            return
        if ref.record_kind == "dat.osd_general_data":
            field = next((item for item in record.parsed_snapshot.fields
                          if item.field_path == "osd_general_data.relative_height"
                          and item.field_status == "ok" and item.presence == "present"
                          and type(item.value) is int), None)
            if field is not None:
                self.osd.append((ref.source.source_file_id, ref.ticket,
                                 field.value, ref.record_id))
        elif ref.record_kind == "dat.fmu_fly_core":
            if self._state_file != file_id:
                self._last_state = None
                self._state_file = file_id
            field = next((item for item in record.parsed_snapshot.fields
                          if item.field_path == "fmu_fly_core.flight_state"
                          and item.field_status == "ok" and item.presence == "present"), None)
            if field is not None and field.value in {0, 1, 2} and field.value != self._last_state:
                order = (self.file_order.index(ref.source.source_file_id), ref.source_sequence)
                self.states.append((order, ref.source.source_file_id, ref.ticket, field.value))
                self._last_state = field.value
            elif field is None or field.value not in {0, 1, 2}:
                self.states.append((order, file_id, ref.ticket, -1))
                self._last_state = None

    def finish(self) -> TakeoffOrigins:
        intervals: list[_FlightInterval] = []
        previous: int | None = None
        active: _FlightInterval | None = None
        previous_file = None
        for order, file_id, ticket, state in self.states:
            if previous_file is not None and file_id != previous_file:
                if active is not None:
                    intervals.append(_FlightInterval(active.start, order, active.origin))
                active = None
                previous = None
            previous_file = file_id
            if state == -1:
                if active is not None:
                    intervals.append(_FlightInterval(active.start, order, active.origin))
                active = None
                previous = None
                continue
            if state == 2 and previous in {0, 1}:
                candidates = sorted(
                    (item for item in self.osd if item[0] == file_id
                     and abs(item[1] - ticket) <= 1_920_000),
                    key=lambda item: abs(item[1] - ticket))[:5]
                heights = [item[2] for item in candidates]
                baseline = median(heights) if heights else None
                stable = (len(candidates) >= 3 and max(heights) - min(heights) <= 5
                          and baseline is not None and abs(baseline) <= 10)
                origin = (HeightOrigin(round(baseline), candidates[0][3], file_id)
                          if stable else None)
                active = _FlightInterval(order, None, origin)
            elif state in {0, 1} and active is not None:
                intervals.append(_FlightInterval(active.start, order, active.origin))
                active = None
            previous = state
        if active is not None:
            intervals.append(active)
        return TakeoffOrigins(tuple(self.file_order), tuple(intervals))
