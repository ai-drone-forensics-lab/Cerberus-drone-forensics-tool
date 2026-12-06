"""Step 8: the flow of each session (issue #167).

The flow of a session is what its records show, put in time order: the events of step 4, the warning intervals, the
segments of its track (step 6) and its boundaries (step 3). It is a reading aid over rows the other steps made. It
adds no event, and nothing in it is a request, an execution, a cause or a compound event: a state that follows a
stretch of control input in the flow was recorded after it, no more. The chains and verdicts of steps 4 and 5 are
not read here and not changed.

Timelines. Two times are put in one order only on one timeline: UTC, or one relative clock stretch (step 1). The
items of a session on UTC and those on a relative clock are two flows of that session, each numbered by seq from 0;
no time of one is compared with a time of the other. On UTC a source may keep several clocks (step 4 chains); the
item names the clock of its record, and two items of two clocks stand in the order of the UTC each one states.

Items.

    event             an event whose session it is (step 4: the session of its record, or the session the event was
                      attached to; norm_record.session_id of record_id tells which). A state event and a stretch of
                      control input reach from their first to their last record (state_interval, the event value);
                      a capture reaches to the end of its media; any other event is one instant. A warning
                      observation is an item only when its warning_bits were not read: where they were, the
                      intervals of the active codes stand for it. detail names what step 9 read (issue #171): for
                      a state the common meaning of its value (semantic_key) when its codebook entry gives one,
                      for a stretch of control input that a definition was applied to its samples and how many
                      read neutral, non_neutral and unknown
    warning_interval  an interval of one active warning code
    track_segment     one line segment of the session's track, from its first to its last point. detail gives its
                      number, its points, why it starts (break_before), the path along its points and the straight
                      distance between its ends in metres, both computed from the coordinates as in step 6, and the
                      heights of the track's origin (step 6) in it: first, last, lowest and highest. Heights of
                      another origin or of an unknown reference are not in it
    boundary          a boundary of the session (step 3): takeoff, landing, motor_start, motor_stop,
                      first_observed, last_observed, key_start, key_end. detail.session is start or end for the
                      two the session's span rests on, so the last record the session has is the item with
                      detail.session end; a session without a landing has no landing item before it. A boundary
                      whose record has neither a UTC time nor relative seconds lies on no timeline and is no item;
                      flight_session.boundary keeps it, so such a session may have no end item

reading says what the item rests on, as event.meaning does:

    confirmed   COMMON fixes the reading for every aircraft: on_ground, motor_state 1 / 0, approve / reject, a
                capture, a boundary, a track segment
    reference   a codebook a plugin names gives the reading (event.reference, the definitions of a warning code).
                It is that codebook's meaning of a code, not a fact the engine observed
    unknown     the value is kept as COMMON holds it and its meaning is not read

Linked pairs. A linked pair with a clock offset (step 3) puts the UTC items of the device session into the flow of
the aircraft session as well, at their time plus the offset: placed_by link_offset, link_id the link, shift_s the
offset. The offset is a median of boundary differences or the best shift of two tracks. time_error_s of such an item
is the error of the measured relation of the two clocks (links.ClockRelation, issue #196) where that relation is
measured, its shift is the offset, the item lies on the device clock it holds for and no further than STATE_GAP_S
outside the times it was measured over; else it is NULL. An order between a placed item and an item of the aircraft
is established only where the two lie further apart than time_error_s, and not at all where it is NULL. An item on
its own clock has shift_s 0 and time_error_s 0. A pair without an offset, a pending pair and an unlinked one share no
flow, and the device session's own flow holds its own items only.
"""

from dataclasses import dataclass

from .events import CAPTURE, CONFIRMED, INPUT, STATE, STATE_GAP_S, UNKNOWN, WARNING, Event, WarningInterval
from .links import LINKED, MEASURED, Link, distance_m
from .records import UTC, Rec, line_key, order_key
from .sessions import Session
from .track import Track, height_origin

# 0.3.0: time_error_s of an item placed by a link, from the measured clock relation (#196); 0.2.0: detail of a
# state and of a control input stretch (#171)
RULE_VERSION = "0.3.0"
EVENT, WARNING_INTERVAL, TRACK_SEGMENT, BOUNDARY = "event", "warning_interval", "track_segment", "boundary"
KIND_ORDER = (BOUNDARY, TRACK_SEGMENT, EVENT, WARNING_INTERVAL)     # the order of items that start at one time
REFERENCE = "reference"
OWN_CLOCK, LINK_OFFSET = "own_clock", "link_offset"


@dataclass(slots=True, eq=False)
class FlowItem:
    session: Session
    timeline: str
    from_at: float
    to_at: float
    kind: str
    item: str                       # event_type, warning code, "segment" or the kind of boundary
    rec: Rec                        # the first record of the item
    until: Rec                      # its last record
    reading: str
    event: Event | None = None
    interval: WarningInterval | None = None
    link: Link | None = None        # a device item placed on the aircraft clock by the offset of this link
    shift_s: float = 0.0
    detail: dict | None = None
    seq: int = 0

    @property
    def placed_by(self) -> str:
        return OWN_CLOCK if self.link is None else LINK_OFFSET

    @property
    def time_error_s(self) -> float | None:
        """The error of the item's time on the timeline of the flow: none on its own clock; for an item placed by a
        link, that of the measured clock relation where it holds for the item (see Linked pairs above)."""
        if self.link is None:
            return 0.0
        relation = self.link.relation
        if (relation is None or relation.status != MEASURED or relation.shift_s != self.shift_s
                or line_key(self.rec) != relation.device):
            return None
        low, high = relation.device_span
        if self.from_at - self.shift_s < low - STATE_GAP_S or self.to_at - self.shift_s > high + STATE_GAP_S:
            return None
        return relation.error_s

    @property
    def clock(self) -> str | None:
        """The clock that gives the item's time on UTC; a relative clock is named by the timeline."""
        return self.rec.clock if self.rec.line == UTC else None


def _span(first: Rec, last: Rec) -> tuple[float, float]:
    """The time an item covers on the timeline of its first record."""
    if last.line != first.line or last.at < first.at:
        return first.at, first.at
    return first.at, last.at


def _event_item(event: Event) -> FlowItem | None:
    rec = event.rec
    if event.session is None or rec.line is None or (event.kind == WARNING and event.bits is not None):
        return None
    start, end = rec.at, rec.at
    until = rec
    if event.kind in (STATE, INPUT) and event.until is not None:
        until = event.until
        start, end = _span(rec, until)
    elif event.kind == CAPTURE and rec.utc_s is not None and rec.end_utc_s is not None and rec.end_utc_s >= rec.utc_s:
        end = rec.end_utc_s
    reading = CONFIRMED if event.meaning == CONFIRMED else REFERENCE if event.reference is not None else UNKNOWN
    detail = None
    if event.semantic_key is not None:
        detail = {"semantic_key": event.semantic_key}
    elif event.kind == INPUT and any(found is not None for part in event.parts or () for found in part.definitions):
        counts = [part.counts()[:3] for part in event.parts]
        detail = {"samples": sum(part.records for part in event.parts), "parts": len(event.parts),
                  **{name: sum(found[number] for found in counts)
                     for number, name in enumerate(("neutral", "non_neutral", "unknown"))}}
    return FlowItem(event.session, rec.line, start, end, EVENT, event.event_type, rec, until, reading, event=event,
                    detail=detail)


def _segments(session: Session, track: Track) -> list[FlowItem]:
    groups: dict[int, list] = {}
    for point in track.points:
        groups.setdefault(point.segment_no, []).append(point)
    origin = None
    if track.bounds is not None and track.bounds.get("height_basis") is not None:
        basis = track.bounds["height_basis"]
        origin = (track.bounds["height_ref"], basis["common_run_id"], basis["basis_id"])
    items = []
    for number, points in sorted(groups.items()):
        first, last = points[0].rec, points[-1].rec
        kept = [first]
        for point in points[1:]:        # a point with the time of the one before adds no length (step 6 summary)
            if point.rec.at != kept[-1].at:
                kept.append(point.rec)
        path = sum(distance_m(a.position.lat, a.position.lon, b.position.lat, b.position.lon)
                   for a, b in zip(kept, kept[1:]))
        straight = distance_m(first.position.lat, first.position.lon, last.position.lat, last.position.lon)
        heights = [point.rec.position.alt_m for point in points
                   if origin is not None and point.rec.position.alt_m is not None
                   and height_origin(point.rec) == origin]
        detail = {"segment_no": number, "points": len(points), "break_before": points[0].break_before,
                  "path_m": round(path, 1), "straight_m": round(straight, 1), "height": None}
        if heights:
            detail["height"] = {"height_ref": origin[0], "first_m": heights[0], "last_m": heights[-1],
                                "min_m": min(heights), "max_m": max(heights), "points": len(heights)}
        start, end = _span(first, last)
        items.append(FlowItem(session, first.line, start, end, TRACK_SEGMENT, "segment", first, last, CONFIRMED,
                              detail=detail))
    return items


def _boundaries(session: Session) -> list[FlowItem]:
    items = []
    for boundary in session.boundaries:
        rec = boundary.rec
        if rec.line is None:
            continue
        detail = None
        if boundary is session.start or boundary is session.end:
            detail = {"session": "start" if boundary is session.start else "end"}
            if session.start is session.end:
                detail["session"] = "start_and_end"
        items.append(FlowItem(session, rec.line, rec.at, rec.at, BOUNDARY, boundary.kind, rec, rec, CONFIRMED,
                              detail=detail))
    return items


def build_flows(sessions: list[Session], tracks: dict[int, Track], events: list[Event],
                intervals: list[WarningInterval], links: list[Link]) -> list[FlowItem]:
    """The flow items of every session, numbered on each timeline. tracks maps id(session) to its track; the events
    carry the session step 4 gave them."""
    own: dict[int, list[FlowItem]] = {id(session): [] for session in sessions}
    for session in sessions:
        own[id(session)] += _boundaries(session)
        track = tracks.get(id(session))
        if track is not None and track.points:
            own[id(session)] += _segments(session, track)
    for event in events:
        item = _event_item(event)
        if item is not None and id(item.session) in own:
            own[id(item.session)].append(item)
    for interval in intervals:
        session = interval.members[0].session if interval.members else None
        if session is None or id(session) not in own or interval.rec.line is None:
            continue
        start, end = _span(interval.rec, interval.until)
        own[id(session)].append(FlowItem(session, interval.rec.line, start, end, WARNING_INTERVAL, interval.code,
                                         interval.rec, interval.until, REFERENCE, interval=interval))

    flows: list[FlowItem] = []
    for session in sessions:
        items = list(own[id(session)])
        for link in links:
            if link.state != LINKED or link.offset_s is None or link.aircraft is not session:
                continue
            for item in own[id(link.device)]:
                if item.timeline != UTC:
                    continue        # the offset holds between two UTC clocks
                items.append(FlowItem(session, UTC, item.from_at + link.offset_s, item.to_at + link.offset_s,
                                      item.kind, item.item, item.rec, item.until, item.reading, item.event,
                                      item.interval, link, link.offset_s, item.detail))
        items.sort(key=lambda i: (i.timeline, i.from_at, KIND_ORDER.index(i.kind), i.link is not None,
                                  i.rec.file_ref, order_key(i.rec), i.item))
        number: dict[str, int] = {}
        for item in items:
            item.seq = number.get(item.timeline, 0)
            number[item.timeline] = item.seq + 1
        flows += items
    return flows
