"""Confirm takeoff-relative height origins from NEO flight-state transitions."""

from __future__ import annotations

from dataclasses import dataclass

from ..contracts import NeoParsedRecord


@dataclass(frozen=True, slots=True)
class HeightOrigin:
    baseline_dm: int
    source_record_id: str


@dataclass(frozen=True, slots=True)
class _FlightInterval:
    start: tuple[int, int]
    end: tuple[int, int] | None
    origin: HeightOrigin | None


@dataclass(frozen=True, slots=True)
class TakeoffOrigins:
    file_order: tuple[str, ...]
    intervals: tuple[_FlightInterval, ...]

    def _interval_for(self, record: NeoParsedRecord) -> _FlightInterval | None:
        try:
            order = (self.file_order.index(record.record_ref.source.source_file_id),
                     record.record_ref.source_sequence)
        except ValueError:
            return None
        for interval in self.intervals:
            if interval.start <= order and (interval.end is None or order < interval.end):
                return interval
        return None

    def in_flight(self, record: NeoParsedRecord) -> bool:
        return self._interval_for(record) is not None

    def for_record(self, record: NeoParsedRecord) -> HeightOrigin | None:
        interval = self._interval_for(record)
        return interval.origin if interval is not None else None


class TakeoffOriginCollector:
    def __init__(self, file_ids: tuple[str, ...] | None = None) -> None:
        self._discover_files = file_ids is None
        self.file_order = list(file_ids or ())
        self.osd: list[tuple[str, int, int, str]] = []
        self.states: list[tuple[tuple[int, int], str, int, int]] = []
        self._last_state: int | None = None

    def observe(self, record: NeoParsedRecord) -> None:
        ref = record.record_ref
        if (self._discover_files and ref.record_kind.startswith("dat.")
                and ref.source.source_file_id not in self.file_order):
            self.file_order.append(ref.source.source_file_id)
        if ref.source.source_file_id not in self.file_order or ref.ticket is None:
            return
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
            field = next((item for item in record.parsed_snapshot.fields
                          if item.field_path == "fmu_fly_core.flight_state"
                          and item.field_status == "ok" and item.presence == "present"), None)
            if field is not None and field.value in {0, 1, 2} and field.value != self._last_state:
                order = (self.file_order.index(ref.source.source_file_id), ref.source_sequence)
                self.states.append((order, ref.source.source_file_id, ref.ticket, field.value))
                self._last_state = field.value

    def finish(self) -> TakeoffOrigins:
        intervals: list[_FlightInterval] = []
        previous: int | None = None
        active: _FlightInterval | None = None
        for order, file_id, ticket, state in self.states:
            if state == 2 and previous in {0, 1}:
                candidates = (item for item in self.osd if item[0] == file_id
                              and abs(item[1] - ticket) <= 3_840_000)
                nearest = min(candidates, key=lambda item: abs(item[1] - ticket),
                              default=None)
                # The OSD source height is already close to its takeoff zero in
                # confirmed NEO flights. Use this sample only to verify the
                # origin, not as an offset to subtract from later samples.
                origin = (HeightOrigin(nearest[2], nearest[3])
                          if nearest is not None and abs(nearest[2]) <= 2 else None)
                active = _FlightInterval(order, None, origin)
            elif state in {0, 1} and active is not None:
                intervals.append(_FlightInterval(active.start, order, active.origin))
                active = None
            previous = state
        if active is not None:
            intervals.append(active)
        return TakeoffOrigins(tuple(self.file_order), tuple(intervals))
