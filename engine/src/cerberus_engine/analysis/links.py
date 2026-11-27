"""Step 3: whether an aircraft session and a device session are the same flight, and step 1: their clock offset.

The same grounds are checked for every aircraft, from COMMON values only. A pair is looked at when the two
sessions come from the same plugin and their times overlap or their session keys are equal. The grounds are
checked in this order and written to matched or mismatched:

    aircraft_serial  serial numbers the aircraft evidence carries against those in the device session
    group_key        equal session keys
    time_range       overlap of the two spans
    boundary_order   only where both sessions have the same kind of boundary: motor start, takeoff, landing or
                     motor stop (behavior.on_ground, behavior.motor_state). The two clocks differ by one offset, so
                     the differences of the paired boundaries agree within BOUNDARY_TOLERANCE_S. Sessions without
                     those records are not checked on this; one pair alone is marked partial.
    position         GNSS samples of the two tracks taken within POSITION_PAIR_S of each other lie within
                     POSITION_AGREE_M (median). It agrees when at least POSITION_MIN_PAIRS such pairs do.

    linked    the times overlap, and the keys are equal or the positions agree; no ground disagrees; and
              each other candidate of either session lies apart in time from this one: one flight recorded as
              several pieces (a video each), or one piece across two flights. Candidates that overlap each
              other leave both pending. Keys that differ are no disagreement: an aircraft and a phone name the
              same flight in their own ways.
    unlinked  the serial numbers differ, or the keys are equal but the times do not overlap
    pending   everything else: only the times overlap, several candidates, or the boundaries or the positions
              disagree

on_ground is not needed for a link.

The clock offset of a linked pair is aircraft time minus device time, so adding it to a device time gives the
aircraft time. It is stored with the link and applies to these two sessions only, and it comes from one of two
grounds, in this order:

    boundaries  the median of the boundary differences, when both sessions have a boundary of the same kind and
                neither has another candidate: a piece of a flight may hold a boundary of another flight
    tracks      the shift that lays the device GNSS track best on the aircraft GNSS track. Shifts from
                -SHIFT_RANGE_S to +SHIFT_RANGE_S are tried in steps of SHIFT_STEP_S, then SHIFT_FINE_S around
                the best; each is scored by the median distance between every device fix and the aircraft track
                at the shifted time (linear between two aircraft fixes at most MAX_GAP_S apart), with at least
                POSITION_MIN_PAIRS fixes. The shift is taken when the score at it is within POSITION_AGREE_M and
                rises by at least SHIFT_RISE_M on both sides within SHIFT_CHECK_S; a track that hardly moves
                gives no shift. matched.track_shift records it.

A linked pair with neither has no offset. offset_records lists the aircraft and device record_id pairs used.

Sessions without a UTC span. A session placed on a relative clock stretch (step 3) is compared on UTC only through
a time relation of that stretch: records that hold a UTC time and seconds on the stretch (step 1), at least
RELATION_MIN_SAMPLES of them, whose differences UTC minus seconds agree within RELATION_TOLERANCE_S. The relation
is their median difference; it maps the session's span, boundaries and track fixes for the grounds above and is
written to session_link.time_relation with its records, the seconds they cover and the largest residual. No UTC
is stored for the session, and such a pair gets no offset_s: the offset holds between two UTC clocks. Elapsed
seconds of two clocks are never subtracted from each other, and no clock is set to start at 0.
Without a relation (no samples, too few, or samples that disagree), the times cannot be compared: the pair is
looked at only when the GNSS fixes of the two tracks meet in space, at least POSITION_MIN_PAIRS device fixes
within POSITION_AGREE_M of an aircraft fix, and stays pending with time_relation status unconfirmed and the
count in matched.position_area. Position alone does not tell one flight at a place from another.
"""

import bisect
import math
import statistics
from collections import defaultdict
from dataclasses import dataclass, field

from .position import GNSS
from .records import UTC, Rec
from .sessions import Session
from .track import MAX_GAP_S, track_stream

RULE_VERSION = "0.8.0"
RELATION_MIN_SAMPLES = 2
RELATION_TOLERANCE_S = 1.0
LINKED, PENDING, UNLINKED = "linked", "pending", "unlinked"
DEVICE_PLATFORMS = ("android", "ios")
PAIRED_BOUNDARIES = ("motor_start", "takeoff", "landing", "motor_stop")
LAST_BOUNDARIES = ("landing", "motor_stop")         # of several in a session, the last one is paired
BOUNDARY_TOLERANCE_S = 5.0
POSITION_PAIR_S = 1.0
POSITION_AGREE_M = 50.0
POSITION_MIN_PAIRS = 10
SHIFT_RANGE_S = 30.0
SHIFT_STEP_S = 0.5
SHIFT_FINE_S = 0.05
SHIFT_CHECK_S = 5.0
SHIFT_RISE_M = 1.0
EARTH_RADIUS_M = 6371008.8


@dataclass(slots=True)
class Link:
    aircraft: Session
    device: Session
    state: str
    matched: dict = field(default_factory=dict)
    mismatched: dict = field(default_factory=dict)
    candidate_count: int = 0
    offset_s: float | None = None
    offset_records: list[list[int]] | None = None
    time_relation: dict | None = None   # how a session without a UTC span was compared (None: both on UTC)
    link_id: int | None = None          # session_link row, once written


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(a))


Fix = tuple[float, float, float, int]      # utc_s, lat, lon, record_id


@dataclass(frozen=True, slots=True)
class TrackShift:
    offset_s: float
    records: list[list[int]]
    summary: dict


@dataclass(frozen=True, slots=True)
class Relation:
    """UTC = seconds + offset_s on one relative clock stretch, from records that hold both."""
    clock: str
    offset_s: float
    records: list[int]
    rel_range: tuple[float, float]
    residual_s: float

    def as_json(self) -> dict:
        return {"status": "confirmed", "clock": self.clock, "utc_minus_rel_s": round(self.offset_s, 6),
                "records": self.records, "rel_range_s": list(self.rel_range),
                "residual_max_s": round(self.residual_s, 6), "tolerance_s": RELATION_TOLERANCE_S}


def relations(recs: list[Rec]) -> tuple[dict[str, Relation], dict[str, dict]]:
    """Time relations of the relative clock stretches, and why the other stretches with samples have none."""
    samples: dict[str, list[Rec]] = defaultdict(list)
    for rec in recs:
        if rec.utc_s is not None and rec.rel_clock is not None:
            samples[rec.rel_clock].append(rec)
    found, refused = {}, {}
    for clock, group in samples.items():
        diffs = [rec.utc_s - rec.rel_s for rec in group]
        spread = max(diffs) - min(diffs)
        if len(group) < RELATION_MIN_SAMPLES or spread > RELATION_TOLERANCE_S:
            refused[clock] = {"samples": len(group), "spread_s": round(spread, 6)}
            continue
        offset = statistics.median(diffs)
        found[clock] = Relation(clock, offset, sorted(rec.record_id for rec in group),
                                (min(rec.rel_s for rec in group), max(rec.rel_s for rec in group)),
                                max(abs(d - offset) for d in diffs))
    return found, refused


def _on_utc(rec: Rec, relation: Relation | None) -> float | None:
    """The UTC time of a record, or its seconds mapped by the relation of its clock stretch."""
    if rec.when is not None:
        return rec.when
    if relation is not None and rec.rel_clock == relation.clock:
        return rec.rel_s + relation.offset_s
    return None


def _fixes(session: Session, relation: Relation | None = None) -> list[Fix]:
    """The GNSS records of the stream the session's track is drawn from (track.py), in time order: on UTC, or
    mapped by the relation of their clock stretch. A stream on a clock without a relation gives none."""
    stream = track_stream(session.members)
    if stream.kind != GNSS:
        return []
    if stream.timeline == UTC:
        return sorted((rec.utc_s, rec.position.lat, rec.position.lon, rec.record_id) for rec in stream.records)
    return sorted((_on_utc(rec, relation), rec.position.lat, rec.position.lon, rec.record_id)
                  for rec in stream.records if _on_utc(rec, relation) is not None)


def _area(aircraft: Session, device: Session) -> dict | None:
    """Device GNSS fixes within POSITION_AGREE_M of an aircraft GNSS fix, whatever their times."""
    a_stream, d_stream = track_stream(aircraft.members), track_stream(device.members)
    if a_stream.kind != GNSS or d_stream.kind != GNSS:
        return None
    cell = POSITION_AGREE_M / (math.pi * EARTH_RADIUS_M / 180.0)       # degrees of latitude per cell
    grid: dict[tuple[int, int], list[tuple[float, float]]] = defaultdict(list)
    for rec in a_stream.records:
        grid[(math.floor(rec.position.lat / cell), math.floor(rec.position.lon / cell))].append(
            (rec.position.lat, rec.position.lon))
    near = 0
    for rec in d_stream.records:
        lat, lon = rec.position.lat, rec.position.lon
        i, j = math.floor(lat / cell), math.floor(lon / cell)
        span = max(1, math.ceil(1 / max(math.cos(math.radians(lat)), 1e-6)))   # a cell is narrower in longitude
        if any(distance_m(lat, lon, a_lat, a_lon) <= POSITION_AGREE_M
               for di in (-1, 0, 1) for dj in range(-span, span + 1) for a_lat, a_lon in grid.get((i + di, j + dj), ())):
            near += 1
    if near < POSITION_MIN_PAIRS:
        return None
    return {"near_fixes": near, "device_fixes": len(d_stream.records), "within_m": POSITION_AGREE_M}


def _position(aircraft: list[Fix], device: list[Fix]) -> dict | None:
    if not aircraft or not device:
        return None
    times = [fix[0] for fix in aircraft]
    distances = []
    for utc_s, lat, lon, _ in device:
        index = bisect.bisect_left(times, utc_s)
        near = [aircraft[i] for i in (index - 1, index) if 0 <= i < len(aircraft)]
        best = min(near, key=lambda fix: abs(fix[0] - utc_s))
        if abs(best[0] - utc_s) <= POSITION_PAIR_S:
            distances.append(distance_m(lat, lon, best[1], best[2]))
    if not distances:
        return None
    return {"pairs": len(distances), "median_m": round(statistics.median(distances), 1)}


def _shift_cost(aircraft: list[Fix], times: list[float], device: list[Fix],
                shift: float) -> tuple[float, list[list[int]]] | None:
    """Median distance of the device fixes from the aircraft track when shift is added to their times, and the
    record pairs; None when fewer than POSITION_MIN_PAIRS device fixes fall on the track."""
    distances, records = [], []
    for utc_s, lat, lon, record_id in device:
        at = utc_s + shift
        index = bisect.bisect_right(times, at)
        if index == 0 or index == len(times):
            continue
        (t0, lat0, lon0, r0), (t1, lat1, lon1, r1) = aircraft[index - 1], aircraft[index]
        if t1 - t0 > MAX_GAP_S:
            continue
        w = (at - t0) / (t1 - t0)             # t0 <= at < t1
        distances.append(distance_m(lat, lon, lat0 + (lat1 - lat0) * w, lon0 + (lon1 - lon0) * w))
        records.append([r0 if w <= 0.5 else r1, record_id])
    if len(distances) < POSITION_MIN_PAIRS:
        return None
    return statistics.median(distances), records


def track_offset(aircraft: list[Fix], device: list[Fix]) -> TrackShift | None:
    """The shift that lays the device track best on the aircraft track, when the tracks show one."""
    times = [fix[0] for fix in aircraft]
    steps = round(SHIFT_RANGE_S / SHIFT_STEP_S)
    coarse: dict[float, float] = {}
    for k in range(-steps, steps + 1):
        found = _shift_cost(aircraft, times, device, k * SHIFT_STEP_S)
        if found is not None:
            coarse[k * SHIFT_STEP_S] = found[0]
    if not coarse:
        return None
    centre = min(coarse, key=lambda shift: (coarse[shift], abs(shift)))
    fine = {}
    fine_steps = round(SHIFT_STEP_S / SHIFT_FINE_S)
    for k in range(-fine_steps, fine_steps + 1):
        shift = round(centre + k * SHIFT_FINE_S, 2)
        found = _shift_cost(aircraft, times, device, shift)
        if found is not None:
            fine[shift] = found
    best = min(fine, key=lambda shift: (fine[shift][0], abs(shift)))
    cost, records = fine[best]
    left = [value for shift, value in coarse.items() if best - SHIFT_CHECK_S <= shift < best]
    right = [value for shift, value in coarse.items() if best < shift <= best + SHIFT_CHECK_S]
    if not left or not right or cost > POSITION_AGREE_M:
        return None
    rise = min(max(left), max(right)) - cost
    if rise < SHIFT_RISE_M:
        return None
    return TrackShift(best, records, {"shift_s": best, "median_m": round(cost, 2), "pairs": len(records),
                                     "rise_m": round(rise, 2)})


def _span(session: Session, relation: Relation | None) -> tuple[float, float] | None:
    """The UTC span of a session, or its relative span mapped by the relation of its clock stretch."""
    if session.lo is not None and session.hi is not None:
        return session.lo, session.hi
    if relation is not None and session.rel_clock == relation.clock:
        return session.rel_lo + relation.offset_s, session.rel_hi + relation.offset_s
    return None


def _apart(a: tuple | None, b: tuple | None) -> bool:
    """Two spans of one side that do not overlap: pieces of one flight, or two flights."""
    if a is None or b is None:
        return False
    return a[1] <= b[0] or b[1] <= a[0]


def _boundary(session: Session, kind: str, last: bool, relation: Relation | None):
    """A boundary of a session on UTC, else on its clock stretch when a relation maps it."""
    found = session.boundary(kind, last=last)
    if found is None and relation is not None and session.rel_clock == relation.clock:
        found = session.boundary_on(kind, relation.clock, last=last)
    return found


def _boundaries(aircraft: Session, device: Session, relations: dict | None = None) -> tuple[dict, list[list[int]]]:
    """Differences aircraft minus device of the boundaries both sessions observed, and the record pairs."""
    diffs, pairs = {}, []
    a_rel, d_rel = ((relations or {}).get(s.rel_clock) for s in (aircraft, device))
    for kind in PAIRED_BOUNDARIES:
        last = kind in LAST_BOUNDARIES
        a, d = _boundary(aircraft, kind, last, a_rel), _boundary(device, kind, last, d_rel)
        if a is not None and d is not None:
            diffs[kind] = _on_utc(a.rec, a_rel) - _on_utc(d.rec, d_rel)
            pairs.append([a.rec.record_id, d.rec.record_id])
    return diffs, pairs


def _relation_entry(session: Session, relation: Relation | None, refused: dict) -> dict | None:
    """How a session without a UTC span was put on UTC for the pair: its relation, or why it has none."""
    if session.lo is not None or session.rel_clock is None:
        return None
    if relation is not None:
        return relation.as_json()
    return {"status": "unconfirmed", "clock": session.rel_clock,
            **({"samples": refused[session.rel_clock]} if session.rel_clock in refused else {"samples": None})}


def build_links(sessions: list[Session], serials: dict[int, set[str]], own_serials: dict[str, set[str]],
                masks: dict[str, str], recs: list[Rec] = ()) -> list[Link]:
    """Links between the aircraft sessions and the device sessions of each plugin.

    serials maps a record_id to the hashes of the aircraft serial numbers it carries, own_serials an input to
    every such hash in that evidence (it is read for aircraft inputs: one aircraft evidence is one aircraft,
    whichever record names it), and masks a hash to its masked form. recs are all records of the run; those with
    a UTC time and seconds on a relative clock give the time relations. The acquisition of both sessions of a
    linked pair becomes both.
    """
    found, refused = relations(list(recs))
    rel = {id(s): found.get(s.rel_clock) for s in sessions if s.lo is None and s.rel_clock is not None}
    spans = {id(s): _span(s, rel.get(id(s))) for s in sessions}
    fixes: dict[int, list[Fix]] = {}
    links: list[Link] = []
    linkable: list[tuple[Link, dict, list[list[int]]]] = []
    for aircraft in (s for s in sessions if s.platform == "aircraft"):
        for device in (s for s in sessions if s.platform in DEVICE_PLATFORMS and s.plugin_id == aircraft.plugin_id):
            a_span, d_span = spans[id(aircraft)], spans[id(device)]
            timed = a_span is not None and d_span is not None
            overlap = min(a_span[1], d_span[1]) - max(a_span[0], d_span[0]) if timed else None
            same_key = aircraft.group_key is not None and aircraft.group_key == device.group_key
            relation = {side: entry for side, entry in (
                ("aircraft", _relation_entry(aircraft, rel.get(id(aircraft)), refused)),
                ("device", _relation_entry(device, rel.get(id(device)), refused))) if entry is not None}
            area = None
            if not same_key and not timed and any(e["status"] == "unconfirmed" for e in relation.values()):
                area = _area(aircraft, device)          # times cannot be compared: only where the fixes meet
                if area is None:
                    continue
            elif not same_key and (overlap is None or overlap < 0):
                continue
            link = Link(aircraft, device, PENDING, time_relation=relation or None)
            if area is not None:
                link.matched["position_area"] = area
            own = own_serials.get(aircraft.input_ref, set())
            seen = set().union(*(serials.get(rec.record_id, set()) for rec in device.members))
            if own and seen:
                if own & seen:
                    link.matched["aircraft_serial"] = sorted(masks[h] for h in own & seen)
                else:
                    link.mismatched["aircraft_serial"] = {"aircraft": sorted(masks[h] for h in own),
                                                          "device": sorted(masks[h] for h in seen)}
            if same_key:
                link.matched["group_key"] = aircraft.group_key
            if overlap is not None:
                if overlap >= 0:
                    link.matched["time_range"] = {"overlap_s": round(overlap, 3)}
                else:
                    link.mismatched["time_range"] = {"gap_s": round(-overlap, 3)}
            diffs, pairs = _boundaries(aircraft, device, found)
            if diffs:
                spread = max(diffs.values()) - min(diffs.values())
                entry = {"diff_s": {kind: round(value, 3) for kind, value in diffs.items()},
                         "spread_s": round(spread, 3)}
                if spread > BOUNDARY_TOLERANCE_S:
                    link.mismatched["boundary_order"] = entry
                elif len(diffs) > 1:
                    link.matched["boundary_order"] = entry
                else:                       # one boundary alone cannot disagree
                    link.matched["boundary_order"] = {**entry, "partial": True}
            if overlap is not None and overlap >= 0:
                for session in (aircraft, device):
                    if id(session) not in fixes:
                        fixes[id(session)] = _fixes(session, rel.get(id(session)))
                position = _position(fixes[id(aircraft)], fixes[id(device)])
                if position is not None:
                    side = link.matched if position["median_m"] <= POSITION_AGREE_M else link.mismatched
                    side["position"] = position
            agree = link.matched.get("position", {}).get("pairs", 0) >= POSITION_MIN_PAIRS
            if "aircraft_serial" in link.mismatched or "time_range" in link.mismatched:
                link.state = UNLINKED
            elif "time_range" in link.matched and (same_key or agree) and not link.mismatched:
                linkable.append((link, diffs, pairs))
            links.append(link)

    open_links = [link for link in links if link.state != UNLINKED]
    for link in links:
        link.candidate_count = sum(1 for other in open_links if other.device is link.device)
    for link, diffs, pairs in linkable:
        other_aircraft = [o.aircraft for o in open_links if o.device is link.device and o is not link]
        other_devices = [o.device for o in open_links if o.aircraft is link.aircraft and o is not link]
        if (all(_apart(spans[id(other)], spans[id(link.aircraft)]) for other in other_aircraft)
                and all(_apart(spans[id(other)], spans[id(link.device)]) for other in other_devices)):
            link.state = LINKED
            if link.time_relation is not None:
                continue        # an offset holds between two UTC clocks; the relation is kept instead
            if diffs and not other_aircraft and not other_devices:
                link.offset_s = statistics.median(diffs.values())
                link.offset_records = pairs
            else:       # a linked pair overlaps in time, so the fixes of both sessions have been read
                shift = track_offset(fixes[id(link.aircraft)], fixes[id(link.device)])
                if shift is not None:
                    link.offset_s, link.offset_records = shift.offset_s, shift.records
                    link.matched["track_shift"] = shift.summary

    for link in links:
        if link.state == LINKED:
            link.aircraft.acquisition = link.device.acquisition = "both"
    return links
