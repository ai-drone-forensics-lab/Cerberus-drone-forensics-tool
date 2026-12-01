"""Evidence-bound GNSS UTC anchors for NEO DAT ticket timestamps."""

from __future__ import annotations

import bisect
import statistics
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable

from ..contracts import NeoParsedRecord


_CLOCK_PATHS = (
    "gnss_general_data_0.utc_date_0",
    "gnss_general_data_0.utc_time_0",
    "gnss_general_data_0.timestamp_0",
)
_TICKS_PER_MS = 3840
_MAX_TICKET_LOCAL_STEP_MS = 60


@dataclass(frozen=True, slots=True)
class _Anchor:
    file_id: str
    record_id: str
    byte_offset: int
    ticket: int
    local_ms: int
    utc_second: int


@dataclass(frozen=True, slots=True)
class ClockResolution:
    utc_s: float
    uncertainty_s: float
    anchor_record_id: str
    clock_id: str | None = None


@dataclass(frozen=True, slots=True)
class _Segment:
    file_id: str
    anchors: tuple[_Anchor, ...]
    tickets: tuple[int, ...]
    ticks_per_ms: float
    utc_offset_s: float
    uncertainty_s: float
    local_origin_ms: float | None = None

    def resolve(self, record: NeoParsedRecord) -> ClockResolution | None:
        ref = record.record_ref
        position = ref.locator.byte_offset
        if not (self.anchors[0].byte_offset <= position <= self.anchors[-1].byte_offset):
            return None
        if ref.ticket is None or not (self.anchors[0].ticket <= ref.ticket <= self.anchors[-1].ticket):
            return None
        return self.resolve_ticket(ref.ticket)

    def resolve_ticket(self, ticket: int) -> ClockResolution | None:
        if not self.tickets[0] <= ticket <= self.tickets[-1]:
            return None
        index = bisect.bisect_left(self.tickets, ticket)
        nearest = min((self.anchors[j] for j in (index - 1, index)
                       if 0 <= j < len(self.anchors)),
                      key=lambda anchor: abs(anchor.ticket - ticket))
        # A single affine fit per proven continuous segment avoids switching
        # between quantized/noisy local_ms anchors, which can reverse UTC.
        local_ms = ((self.local_origin_ms + (ticket - self.tickets[0]) / self.ticks_per_ms)
                    if self.local_origin_ms is not None else
                    nearest.local_ms + (ticket - nearest.ticket) / self.ticks_per_ms)
        return ClockResolution(local_ms / 1000 + self.utc_offset_s,
                               self.uncertainty_s, nearest.record_id,
                               f"dji.neo.dat:{self.file_id}:{self.anchors[0].record_id}")


@dataclass(frozen=True, slots=True)
class DatClock:
    segments: tuple[_Segment, ...]

    def resolve(self, record: NeoParsedRecord) -> ClockResolution | None:
        for segment in self.segments:
            if segment.file_id == record.record_ref.source.source_file_id:
                resolved = segment.resolve(record)
                if resolved is not None:
                    return resolved
        return None

    def resolve_ticket_seconds(self, elapsed_s: float) -> ClockResolution | None:
        """Resolve a nominal DAT ticket time in one unambiguous anchor segment."""

        if not 0 <= elapsed_s < 2**32 / 3_840_000:
            return None
        ticket = round(elapsed_s * 3_840_000)
        matches = [resolved for segment in self.segments
                   if (resolved := segment.resolve_ticket(ticket)) is not None]
        return matches[0] if len(matches) == 1 else None


def build_dat_clock(records: Iterable[NeoParsedRecord]) -> DatClock:
    """Fit only continuous, self-consistent clocks; keep all records unmodified."""

    by_file: dict[str, list[_Anchor]] = {}
    for record in records:
        anchor = _read_anchor(record)
        if anchor is not None:
            by_file.setdefault(anchor.file_id, []).append(anchor)
    segments: list[_Segment] = []
    for anchors in by_file.values():
        group: list[_Anchor] = []
        lower = float("-inf")
        upper = float("inf")
        for anchor in anchors:
            candidate_lower = anchor.utc_second - anchor.local_ms / 1000
            candidate_upper = candidate_lower + 1
            previous = group[-1] if group else None
            ticket_local_step_ms = (abs(
                (anchor.ticket - previous.ticket) / _TICKS_PER_MS
                - (anchor.local_ms - previous.local_ms)
            ) if previous is not None else 0)
            discontinuity = previous is not None and (
                anchor.local_ms <= previous.local_ms
                or anchor.ticket <= previous.ticket
                or anchor.utc_second < previous.utc_second
                or anchor.local_ms - previous.local_ms > 10_000
                or ticket_local_step_ms > _MAX_TICKET_LOCAL_STEP_MS
                or max(lower, candidate_lower) >= min(upper, candidate_upper)
            )
            if discontinuity:
                fitted = _fit(group)
                if fitted is not None:
                    segments.append(fitted)
                group = []
                lower, upper = float("-inf"), float("inf")
            group.append(anchor)
            lower = max(lower, candidate_lower)
            upper = min(upper, candidate_upper)
        fitted = _fit(group)
        if fitted is not None:
            segments.append(fitted)
    return DatClock(tuple(segments))


def _read_anchor(record: NeoParsedRecord) -> _Anchor | None:
    if (record.record_ref.record_kind != "dat.gnss_general_data_0"
            or record.parsed_snapshot.parse_status not in {"ok", "partial"}
            or record.record_ref.ticket is None):
        return None
    fields = {field.field_path: field for field in record.parsed_snapshot.context_inputs
              if field.field_status == "ok" and field.presence == "present"}
    if not all(path in fields and type(fields[path].value) is int for path in _CLOCK_PATHS):
        return None
    satellite_count = next((field.value for field in record.parsed_snapshot.fields
                            if field.field_path == "gnss_general_data_0.total_svs_num_0"
                            and field.field_status == "ok" and field.presence == "present"), None)
    # A zero-satellite timestamp can be an old device-clock value. It must not
    # become a GNSS UTC anchor merely because its date and counter are coherent.
    if type(satellite_count) is not int or satellite_count <= 0:
        return None
    date, time, local_ms = (fields[path].value for path in _CLOCK_PATHS)
    try:
        if not (2020_0101 <= date <= 2100_1231 and 0 <= time <= 235959):
            return None
        utc = datetime.strptime(f"{date:08d}{time:06d}", "%Y%m%d%H%M%S")
        utc_second = int(utc.replace(tzinfo=timezone.utc).timestamp())
    except ValueError:
        return None
    ref = record.record_ref
    return _Anchor(ref.source.source_file_id, ref.record_id, ref.locator.byte_offset,
                   ref.ticket, local_ms, utc_second)


def _fit(anchors: list[_Anchor]) -> _Segment | None:
    if len(anchors) < 11 or anchors[-1].utc_second - anchors[0].utc_second < 2:
        return None
    lower = max(anchor.utc_second - anchor.local_ms / 1000 for anchor in anchors)
    upper = min(anchor.utc_second + 1 - anchor.local_ms / 1000 for anchor in anchors)
    if not (0 < upper - lower <= 0.5):
        return None
    stride = 10
    rates = [(anchors[index + stride].ticket - anchor.ticket)
             / (anchors[index + stride].local_ms - anchor.local_ms)
             for index, anchor in enumerate(anchors[:-stride])
             if anchors[index + stride].local_ms > anchor.local_ms]
    if not rates:
        return None
    rate = statistics.median(rates)
    if not 3800 <= rate <= 3880:
        return None
    first = anchors[0]
    residual_ms = sorted(abs(anchor.ticket - first.ticket
                             - rate * (anchor.local_ms - first.local_ms)) / rate
                         for anchor in anchors)
    p95_ms = residual_ms[int(0.95 * (len(residual_ms) - 1))]
    if p95_ms > 100:
        return None
    origin = statistics.median(anchor.local_ms - (anchor.ticket - first.ticket) / rate
                               for anchor in anchors)
    max_residual_ms = max(abs(anchor.local_ms - origin
                              - (anchor.ticket - first.ticket) / rate) for anchor in anchors)
    return _Segment(first.file_id, tuple(anchors), tuple(a.ticket for a in anchors),
                    rate, (lower + upper) / 2,
                    (upper - lower) / 2 + max_residual_ms / 1000,
                    origin)
