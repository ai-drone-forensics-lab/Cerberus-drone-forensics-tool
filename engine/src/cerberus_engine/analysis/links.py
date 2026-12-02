"""Step 3: whether an aircraft session and a device session are the same flight, and step 1: their clock offset.

The same grounds are checked for every aircraft, from COMMON values only. A pair is looked at when the two
sessions come from the same plugin and their times overlap or their session keys are equal. The grounds are
checked in this order and written to matched or mismatched:

    aircraft_serial  serial numbers the aircraft evidence carries against those in the device session; on a match
                     aircraft_serial_records names the records that carry it on each side (issue #109)
    group_key        equal session keys
    time_range       overlap of the two spans; spans that only touch (0 s shared) do not overlap (issue #101)
    boundary_order   only where both sessions have the same kind of boundary: motor start, takeoff, landing or
                     motor stop (behavior.on_ground, behavior.motor_state). The two clocks differ by one offset, so
                     the differences of the paired boundaries agree within BOUNDARY_TOLERANCE_S. Sessions without
                     those records are not checked on this; one pair alone is marked partial.
    position         GNSS samples of the two tracks taken within POSITION_PAIR_S of each other lie within
                     POSITION_AGREE_M (median). It agrees when at least POSITION_MIN_PAIRS such pairs do.
                     position.records holds the aircraft and device record_id of each pair (issue #109).

    linked    the times overlap, and the keys are equal or the positions agree; no ground disagrees; and no
              other candidate of either session competes with this one (see Candidates below). Keys that differ
              are no disagreement: an aircraft and a phone name the same flight in their own ways.
    unlinked  the serial numbers differ, or the keys are equal but the times do not overlap
    pending   everything else: only the times overlap, a candidate that competes, or the boundaries or the
              positions disagree

Candidates (issue #185). A pair whose own grounds would link it is held against the other candidates of its two
sessions, each on the timeline of the session they share. Only a candidate that competes holds the pair back:

    overlaps         its times are known on that timeline and overlap this pair's: which of the two the shared
                     session belongs to is not known. Both stay pending
    same_fixes       another aircraft session whose track holds the device session's own fixes (it fits them, at a
                     time the fixes do not settle) and fits them no more than TRACK_DISTINCT times worse than this
                     pair's track does: a device log records one aircraft, and which one is not settled. It holds
                     the pair back although its time is not known
    apart            its times are known there and lie apart from this pair's: one flight recorded as several
                     pieces (a video each), or one piece across two flights
    another_flight   its track was laid on the shared session's track and fitted at no shift
    same_recording   two device sessions that both are the aircraft's own fixes: one flight, two records
    distinct_fit     of two aircraft sessions that fit one device session's fixes, it fits more than
                     TRACK_DISTINCT times worse: another flight at the same place
    time_unknown     its times are not known on that timeline: its session has no UTC span, no relation of samples
                     and no track relation that holds, or it lies on another timeline of the shared session. Its
                     lack of time is no ground against this pair, so it holds nothing back. A device session whose
                     track holds the aircraft's fixes at a time not settled is read so too: one aircraft session
                     may be recorded by several device logs

A pair that is held back names the candidates that hold it back (overlaps, same_fixes) in mismatched.candidates; a
pair that links names the others it was held against, and how each was read, in matched.candidates. Each entry gives the session the shared
session's other candidate is (session_id), which session of the pair they share, the reading and its measure: the
overlap or the gap in seconds and the timeline for overlaps and apart, the scores of the fits, or why the time is
not known with the time relation the candidate has. A pair whose own grounds do not link it is not held against
its candidates and names none.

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

Relative time only. A source may have no UTC at all, an aircraft that counts seconds since it was switched on.
When a session of a pair has neither a UTC span nor a relation of samples, the pair is looked at only when the
GNSS fixes of the two tracks meet in space (at least POSITION_MIN_PAIRS device fixes within POSITION_AGREE_M of
an aircraft fix), and the two tracks are laid on each other over any shift (track_relation): each track is read
on the timeline that holds most of its fixes, UTC or one clock stretch. With no clock to go by, the two tracks
must be the same GNSS fixes (an app writes the fixes the aircraft sends), so a shift fits only within
TRACK_AGREE_M; a shift that fits, and that no shift far from it fits about as well, relates the two timelines.
The pair is then compared on the device track's timeline with the aircraft's times moved by it, on the grounds
above, and time_relation.track records the clocks, the shift, its score, fix pair count and, in records, the
aircraft and device record_id pairs the score was taken on, so the trace reaches them (issue #94). Without one (too
few fixes, no fit, or an ambiguous fit) the pair stays pending with matched.position_area. Such a pair
gets no offset_s, and no UTC is made for either session. As a candidate of another pair it is read as above: a
track that fitted at no shift is another flight, a device session that fits an aircraft session's track as another
one does (even ambiguously) is a second record of one recording, an aircraft session that fits a device session's
fixes far worse than another is another flight at the same place, an aircraft session that holds a device
session's fixes as well as this one does competes for it, and any other whose times are still not known holds no
pair back.

The relation of the two clocks (issue #196). offset_s says how far two clocks are apart and not how well that is
known, so nothing could be said of the order of a record of one session and a record of the other. Every linked
pair gets a clock relation: aircraft time = device time + shift_s, between the clock of the aircraft records and the
clock of the device records it was measured on (on UTC the clock COMMON names, else the relative clock stretch),
with the error of the shift, the times it was measured over and the record pairs it rests on. It is measured, not
assumed, and where it cannot be measured it says why (not_measured):

    track        the two GNSS tracks on the timeline the pair was compared on. Shifts from -SHIFT_RANGE_S to
                 +SHIFT_RANGE_S are scored in steps of SHIFT_STEP_S, and SHIFT_FINE_S around the best, by the mean
                 distance of the device fixes from the aircraft track at the shifted time. The mean and not the
                 median: a track that hovers most of the time has a median that hardly moves with the shift, and
                 the stretches where it moves are what tells the time. Every scored shift whose mean is within
                 TRACK_DISTINCT times the best fits as well as the best, so the true shift lies between the scored
                 shifts next below and next above them; error_s is the larger distance from shift_s to those two.
                 When the shifts that fit reach the end of what could be scored the tracks do not settle the time
                 (not_settled), and with fewer than POSITION_MIN_PAIRS fixes on the track nothing is scored
                 (no_track_pairs). shift_s is offset_s where the pair has one, else the best shift; no threshold
                 in metres decides it, so a slow flight whose offset the rule above refuses still has a relation,
                 with the error its tracks leave
    boundaries   where the tracks give none and offset_s came from boundaries: each paired boundary lies between
                 the last record of the state before and the first record of the new state on each side, so its
                 difference is known within those two steps. The true shift lies in every such interval; error_s
                 is how far from shift_s their common part reaches, or, when they have no common part, how far
                 the farthest of them does (consistent false). A boundary without the record before it bounds
                 nothing (boundary_step_unknown)

The relation is that of the records it was measured on: the fixes an app writes are the aircraft's own, received
later, so it holds for what the device received from the aircraft; a delay between an aircraft record and its
reception is part of shift_s, and a record the device makes by itself has no such delay, which is not measured.
A side whose fixes lie on two clocks is measured on the clock that holds most of them. offset_s, offset_records and
time_relation are made as before, and steps 4 and 5 read offset_s as before.
"""

import bisect
import math
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from .position import GNSS
from .records import UTC, Rec, line_key
from .sessions import Session
from .track import MAX_GAP_S, track_stream

# 0.14.0: the measured relation of the two clocks of a linked pair (#196); 0.13.0: a candidate whose time is not
# known holds no pair back (#185)
RULE_VERSION = "0.14.0"
RELATION_MIN_SAMPLES = 2
RELATION_TOLERANCE_S = 1.0
TRACK_CELL_M = 5.0          # fixes this close vote for a shift between two tracks
TRACK_AGREE_M = 1.0         # median distance of a track relation: the two tracks are the same GNSS fixes
TRACK_SAMPLE = 100          # device fixes that vote and score the shifts while one is looked for
TRACK_DISTINCT = 2.0        # a fit stands apart from another fit that scores more than this many times worse
LINKED, PENDING, UNLINKED = "linked", "pending", "unlinked"
# how another candidate of one session of a pair stands to it (see Candidates above); only OVERLAPS holds it back
OVERLAPS, SAME_FIXES, APART, ANOTHER_FLIGHT, SAME_RECORDING, DISTINCT_FIT, TIME_UNKNOWN = (
    "overlaps", "same_fixes", "apart", "another_flight", "same_recording", "distinct_fit", "time_unknown")
HOLDS_BACK = (OVERLAPS, SAME_FIXES)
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
MEASURED, NOT_MEASURED = "measured", "not_measured"         # status of a clock relation
BY_TRACK, BY_BOUNDARIES = "track", "boundaries"             # how it was measured


@dataclass(frozen=True, slots=True)
class ClockRelation:
    """How the two clocks of a linked pair correspond: aircraft time = device time + shift_s, each on the clock named
    (records.line_key), with the error of the shift; or why it is not measured."""

    status: str
    reason: str | None = None                   # not_measured: why
    method: str | None = None
    shift_s: float | None = None
    error_s: float | None = None
    aircraft: tuple | None = None               # the clock of the aircraft records it was measured on
    device: tuple | None = None
    aircraft_span: tuple[float, float] | None = None    # the times it was measured over, on each clock
    device_span: tuple[float, float] | None = None
    records: tuple = ()                         # the aircraft and device record_id of each pair it rests on
    detail: dict = field(default_factory=dict)

    def as_json(self) -> dict:
        if self.status != MEASURED:
            return {"status": self.status, "reason": self.reason, **self.detail}

        def side(key: tuple, span: tuple[float, float]) -> dict:
            return {"timeline": key[0], "clock": key[1] if len(key) > 1 else None,
                    "from_at": span[0], "to_at": span[1]}

        return {"status": self.status, "method": self.method, "aircraft_minus_device_s": round(self.shift_s, 6),
                "error_s": round(self.error_s, 6), "aircraft": side(self.aircraft, self.aircraft_span),
                "device": side(self.device, self.device_span), "pairs": len(self.records),
                "records": [list(pair) for pair in self.records], **self.detail}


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
    relation: ClockRelation | None = None   # the measured relation of the two clocks, of a linked pair
    # the other candidates the pair was held against: (shared session, the other Link, reading, its measure)
    candidates: list = field(default_factory=list)

    def grounds(self) -> tuple[dict, dict]:
        """matched and mismatched as stored, with the candidates named by their sessions once those have their ids:
        the ones that hold the pair back under mismatched, the others under matched (see Candidates above)."""
        matched, mismatched = dict(self.matched), dict(self.mismatched)
        for shared, other, reading, measure in self.candidates:
            session = other.aircraft if shared == "device" else other.device
            entry = {"session_id": session.session_id, "shared": shared, "reading": reading, **measure}
            (mismatched if reading in HOLDS_BACK else matched).setdefault("candidates", []).append(entry)
        return matched, mismatched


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
        return {"status": "confirmed", "method": "samples", "clock": self.clock,
                "utc_minus_rel_s": round(self.offset_s, 6),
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


def _own(rec: Rec, line: str) -> float | None:
    """The time of a record on one of its own timelines: UTC, or a relative clock stretch it lies on."""
    if line == UTC:
        return rec.when
    return rec.rel_s if rec.rel_clock == line else None


@dataclass(frozen=True, slots=True)
class View:
    """A session read on the timeline its pair is compared on: its times on source, plus shift."""
    source: str
    shift: float = 0.0

    def at(self, rec: Rec) -> float | None:
        own = _own(rec, self.source)
        return None if own is None else own + self.shift


def _utc_view(session: Session, relation: Relation | None) -> View | None:
    """The session on UTC: its own UTC span, or its clock stretch mapped by a relation of samples."""
    if session.lo is not None and session.hi is not None:
        return View(UTC)
    if relation is not None and session.rel_clock == relation.clock:
        return View(relation.clock, relation.offset_s)
    return None


def _track_records(session: Session) -> list[Rec]:
    stream = track_stream(session.members)
    return stream.records if stream.kind == GNSS else []


def _track_line(session: Session) -> str | None:
    """The timeline that holds most fixes of the session's track: UTC, or one relative clock stretch."""
    counts = Counter(rec.line for rec in _track_records(session) if rec.line is not None)
    return min(counts, key=lambda line: (-counts[line], line)) if counts else None


def _fixes(session: Session, view: View) -> list[Fix]:
    """The GNSS fixes of the stream the session's track is drawn from (track.py) on a view, in time order."""
    fixes = []
    for rec in _track_records(session):
        at = view.at(rec)
        if at is not None:
            fixes.append((at, rec.position.lat, rec.position.lon, rec.record_id))
    return sorted(fixes)


def _area(aircraft: Session, device: Session) -> dict | None:
    """Device GNSS fixes within POSITION_AGREE_M of an aircraft GNSS fix, whatever their times."""
    a_records, d_records = _track_records(aircraft), _track_records(device)
    if not a_records or not d_records:
        return None
    cell = POSITION_AGREE_M / (math.pi * EARTH_RADIUS_M / 180.0)       # degrees of latitude per cell
    grid: dict[tuple[int, int], list[tuple[float, float]]] = defaultdict(list)
    for rec in a_records:
        grid[(math.floor(rec.position.lat / cell), math.floor(rec.position.lon / cell))].append(
            (rec.position.lat, rec.position.lon))
    near = 0
    for rec in d_records:
        lat, lon = rec.position.lat, rec.position.lon
        i, j = math.floor(lat / cell), math.floor(lon / cell)
        span = max(1, math.ceil(1 / max(math.cos(math.radians(lat)), 1e-6)))   # a cell is narrower in longitude
        if any(distance_m(lat, lon, a_lat, a_lon) <= POSITION_AGREE_M
               for di in (-1, 0, 1) for dj in range(-span, span + 1) for a_lat, a_lon in grid.get((i + di, j + dj), ())):
            near += 1
    if near < POSITION_MIN_PAIRS:
        return None
    return {"near_fixes": near, "device_fixes": len(d_records), "within_m": POSITION_AGREE_M}


def _position(aircraft: list[Fix], device: list[Fix]) -> dict | None:
    if not aircraft or not device:
        return None
    times = [fix[0] for fix in aircraft]
    distances, records = [], []
    for utc_s, lat, lon, record_id in device:
        index = bisect.bisect_left(times, utc_s)
        near = [aircraft[i] for i in (index - 1, index) if 0 <= i < len(aircraft)]
        best = min(near, key=lambda fix: abs(fix[0] - utc_s))
        if abs(best[0] - utc_s) <= POSITION_PAIR_S:
            distances.append(distance_m(lat, lon, best[1], best[2]))
            records.append([best[3], record_id])
    if not distances:
        return None
    # the aircraft and device records of each pair, so the trace reaches them (issue #109)
    return {"pairs": len(distances), "median_m": round(statistics.median(distances), 1), "records": records}


def _shift_distances(aircraft: list[Fix], times: list[float], device: list[Fix],
                     shift: float) -> tuple[list[float], list[list[int]], tuple[float, float]] | None:
    """The distance of each device fix from the aircraft track when shift is added to its time, the record pairs,
    and the times of the first and the last device fix that fall on the track; None when fewer than
    POSITION_MIN_PAIRS do."""
    distances, records, span = [], [], []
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
        span.append(utc_s)
    if len(distances) < POSITION_MIN_PAIRS:
        return None
    return distances, records, (span[0], span[-1])


def _shift_cost(aircraft: list[Fix], times: list[float], device: list[Fix],
                shift: float) -> tuple[float, list[list[int]]] | None:
    """Median distance of the device fixes from the aircraft track when shift is added to their times, and the
    record pairs; None when fewer than POSITION_MIN_PAIRS device fixes fall on the track."""
    found = _shift_distances(aircraft, times, device, shift)
    return None if found is None else (statistics.median(found[0]), found[1])


def clock_fit(aircraft: list[Fix], device: list[Fix], given: float | None = None) -> tuple[dict | None, str | None]:
    """How far two tracks on one timeline settle the difference of their clocks, aircraft time = device time + shift
    (see The relation of the two clocks above): the shift (given, when the pair already has one), its error, the
    record pairs at it and the scores, or None and why."""
    times = [fix[0] for fix in aircraft]
    scores: dict[float, float] = {}
    steps = round(SHIFT_RANGE_S / SHIFT_STEP_S)
    for k in range(-steps, steps + 1):
        found = _shift_distances(aircraft, times, device, k * SHIFT_STEP_S)
        if found is not None:
            scores[k * SHIFT_STEP_S] = statistics.fmean(found[0])
    if not scores:
        return None, "no_track_pairs"
    centre = min(scores, key=lambda shift: (scores[shift], abs(shift)))
    fine_steps = round(SHIFT_STEP_S / SHIFT_FINE_S)
    for k in range(-fine_steps, fine_steps + 1):
        shift = round(centre + k * SHIFT_FINE_S, 2)
        found = _shift_distances(aircraft, times, device, shift)
        if found is not None:
            scores[shift] = statistics.fmean(found[0])
    best = min(scores, key=lambda shift: (scores[shift], abs(shift)))
    fits = [shift for shift, score in scores.items() if score <= TRACK_DISTINCT * scores[best]]
    below = max((shift for shift in scores if shift < min(fits)), default=None)
    above = min((shift for shift in scores if shift > max(fits)), default=None)
    if below is None or above is None:      # the shifts that fit reach the end of what could be scored
        return None, "not_settled"
    shift = best if given is None else given
    at_shift = _shift_distances(aircraft, times, device, shift)
    if at_shift is None:
        return None, "no_track_pairs"
    return {"shift_s": shift, "error_s": round(max(abs(shift - below), abs(above - shift)), 6),
            "records": at_shift[1], "device_span": at_shift[2],
            "fit": {"best_shift_s": best, "best_mean_m": round(scores[best], 3),
                    "mean_m": round(statistics.fmean(at_shift[0]), 3), "fits_from_s": min(fits),
                    "fits_to_s": max(fits), "next_below_s": below, "next_above_s": above,
                    "shifts_scored": len(scores)}}, None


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


def track_relation(aircraft: list[Fix], device: list[Fix]) -> tuple[TrackShift | None, str | None, dict]:
    """The shift between two tracks on clocks with no known relation: aircraft time = device time + shift.

    With no clock to go by, the two tracks must be the same GNSS fixes, as an app writes the fixes the aircraft
    sends; another flight at the same place lies metres off. Every shift is possible: each of up to TRACK_SAMPLE
    device fixes votes, once per whole second, for the shifts that put an aircraft fix within TRACK_CELL_M of it,
    and every shift with at least POSITION_MIN_PAIRS votes is scored on those fixes (median distance from the
    aircraft track at the shifted time, _shift_cost). The best is refined in steps of SHIFT_FINE_S within a second
    and scored on all device fixes; it is the relation when that median is within TRACK_AGREE_M. A hovering
    aircraft can make another shift fit as well: when a shift more than SHIFT_RANGE_S away also scores within
    TRACK_AGREE_M and at most twice the best, the fixes do not tell the times apart and the relation is ambiguous.
    None, with the reason and the scores a reader needs, when the tracks are too short, nothing fits or it is
    ambiguous.
    """
    if len(aircraft) < POSITION_MIN_PAIRS or len(device) < POSITION_MIN_PAIRS:
        return None, "too_few_fixes", {}
    sample = device[::max(1, len(device) // TRACK_SAMPLE)]
    cell_lat = TRACK_CELL_M / (math.pi * EARTH_RADIUS_M / 180.0)
    cell_lon = cell_lat / max(math.cos(math.radians(aircraft[0][1])), 1e-6)
    grid: dict[tuple[int, int], set[int]] = defaultdict(set)      # whole seconds of the aircraft fixes per cell
    for at, lat, lon, _ in aircraft:
        grid[(math.floor(lat / cell_lat), math.floor(lon / cell_lon))].add(math.floor(at))
    votes: Counter = Counter()
    for dt, lat, lon, _ in sample:
        i, j = math.floor(lat / cell_lat), math.floor(lon / cell_lon)
        seconds = set().union(*(grid.get((i + di, j + dj), ()) for di in (-1, 0, 1) for dj in (-1, 0, 1)))
        votes.update({second - math.floor(dt) for second in seconds})
    times = [fix[0] for fix in aircraft]
    scores: dict[int, float] = {}
    for shift, count in votes.items():
        if count >= POSITION_MIN_PAIRS:
            found = _shift_cost(aircraft, times, sample, float(shift))
            if found is not None:
                scores[shift] = found[0]
    if not scores:
        return None, "no_fit", {}
    centre = min(scores, key=lambda shift: (scores[shift], abs(shift)))
    fine = {}
    for k in range(-round(1.0 / SHIFT_FINE_S), round(1.0 / SHIFT_FINE_S) + 1):
        shift = round(centre + k * SHIFT_FINE_S, 2)
        found = _shift_cost(aircraft, times, device, shift)
        if found is not None:
            fine[shift] = found
    if not fine:
        return None, "no_fit", {"closest_median_m": round(scores[centre], 2), "closest_shift_s": float(centre)}
    best = min(fine, key=lambda shift: (fine[shift][0], abs(shift)))
    cost, records = fine[best]
    if cost > TRACK_AGREE_M:
        return None, "no_fit", {"closest_median_m": round(cost, 2), "closest_shift_s": round(best, 3)}
    others = [score for shift, score in scores.items() if abs(shift - best) > SHIFT_RANGE_S]
    second = min(others) if others else None
    if second is not None and second <= TRACK_AGREE_M and second <= TRACK_DISTINCT * cost:
        return None, "ambiguous", {"best_median_m": round(cost, 2), "best_shift_s": round(best, 3),
                                   "other_median_m": round(second, 2)}
    return TrackShift(best, records, {"aircraft_minus_device_s": round(best, 3), "median_m": round(cost, 2),
                                      "pairs": len(records),
                                      "next_median_m": None if second is None else round(second, 2),
                                      "shifts_scored": len(scores)}), None, {}


def _span(session: Session, view: View) -> tuple[float, float] | None:
    """The span of a session on its pair's timeline: its UTC span, its relative span, else the times of its track."""
    if view.source == UTC and session.lo is not None and session.hi is not None:
        return session.lo + view.shift, session.hi + view.shift
    if view.source == session.rel_clock and session.rel_lo is not None:
        return session.rel_lo + view.shift, session.rel_hi + view.shift
    times = [fix[0] for fix in _fixes(session, view)]
    return (times[0], times[-1]) if times else None


def _apart(a: tuple | None, b: tuple | None) -> bool:
    """Two spans of one side that do not overlap: pieces of one flight, or two flights."""
    if a is None or b is None:
        return False
    return a[1] <= b[0] or b[1] <= a[0]


def _boundary(session: Session, kind: str, last: bool, view: View):
    """The first (or last) boundary of a kind whose record has a time on the view."""
    found = [b for b in session.boundaries if b.kind == kind and view.at(b.rec) is not None]
    if not found:
        return None
    return max(found, key=lambda b: view.at(b.rec)) if last else min(found, key=lambda b: view.at(b.rec))


def _boundaries(aircraft: Session, device: Session, a_view: View,
                d_view: View) -> tuple[dict, list[list[int]], dict]:
    """Differences aircraft minus device of the boundaries both sessions observed, the record pairs, and the two
    boundaries of each kind."""
    diffs, pairs, found = {}, [], {}
    for kind in PAIRED_BOUNDARIES:
        last = kind in LAST_BOUNDARIES
        a, d = _boundary(aircraft, kind, last, a_view), _boundary(device, kind, last, d_view)
        if a is not None and d is not None:
            diffs[kind] = a_view.at(a.rec) - d_view.at(d.rec)
            pairs.append([a.rec.record_id, d.rec.record_id])
            found[kind] = (a, d)
    return diffs, pairs, found


def _view_key(rec: Rec, view: View) -> tuple:
    """The clock a record is read on in a view: on UTC the clock that gives its time, else the view's clock stretch."""
    return line_key(rec) if view.source == UTC else (view.source,)


def _clock_fixes(session: Session, view: View) -> tuple[list[Fix], tuple | None]:
    """The GNSS fixes of the session's track on a view that lie on one clock, the one that holds most of them, and
    that clock."""
    recs = [rec for rec in _track_records(session) if view.at(rec) is not None]
    counts = Counter(_view_key(rec, view) for rec in recs)
    if not counts:
        return [], None
    key = min(counts, key=lambda found: (-counts[found], tuple(str(part) for part in found)))
    return sorted((view.at(rec), rec.position.lat, rec.position.lon, rec.record_id)
                  for rec in recs if _view_key(rec, view) == key), key


def _clock_relation(link: Link, pair: "_Pair", bounds: dict) -> ClockRelation:
    """The measured relation of the two clocks of a linked pair (see The relation of the two clocks above). bounds
    holds the paired boundaries when the pair's offset_s came from them."""
    a_view, d_view = pair.a_view, pair.d_view
    base = d_view.shift - a_view.shift          # between the two own clocks, before what is measured here
    a_fixes, a_key = _clock_fixes(link.aircraft, a_view)
    d_fixes, d_key = _clock_fixes(link.device, d_view)
    reason = "no_track_pairs"
    if a_fixes and d_fixes:
        found, reason = clock_fit(a_fixes, d_fixes, link.offset_s)
        if found is not None:
            shift, (low, high) = found["shift_s"], found["device_span"]     # on the timeline of the pair
            return ClockRelation(
                MEASURED, None, BY_TRACK, base + shift, found["error_s"], a_key, d_key,
                (low + shift - a_view.shift, high + shift - a_view.shift), (low - d_view.shift, high - d_view.shift),
                tuple(tuple(records) for records in found["records"]), {"fit": found["fit"]})
    if not bounds:
        return ClockRelation(NOT_MEASURED, reason)
    intervals, entries, records, keys = [], {}, [], set()
    a_times, d_times = [], []
    for kind, (a, d) in bounds.items():
        a_at, d_at = a_view.at(a.rec), d_view.at(d.rec)
        a_prev = None if a.prev is None else a_view.at(a.prev)
        d_prev = None if d.prev is None else d_view.at(d.prev)
        if a_prev is None or d_prev is None or a_prev > a_at or d_prev > d_at:
            return ClockRelation(NOT_MEASURED, "boundary_step_unknown", detail={"boundary": kind, "track": reason})
        diff = a_at - d_at
        # the change lies between the record before and the boundary record on each side
        intervals.append((diff - (a_at - a_prev), diff + (d_at - d_prev)))
        entries[kind] = {"diff_s": round(diff, 6), "aircraft_step_s": round(a_at - a_prev, 6),
                         "device_step_s": round(d_at - d_prev, 6)}
        records += [(a.rec.record_id, d.rec.record_id), (a.prev.record_id, d.prev.record_id)]
        keys.add((_view_key(a.rec, a_view), _view_key(d.rec, d_view)))
        a_times.append(a_at - a_view.shift)
        d_times.append(d_at - d_view.shift)
    if len(keys) != 1:
        return ClockRelation(NOT_MEASURED, "several_clocks", detail={"track": reason})
    low, high = max(low for low, _ in intervals), min(high for _, high in intervals)
    consistent = low <= high
    if not consistent:      # the boundaries do not agree within their steps: as far as the farthest of them reaches
        low, high = min(low for low, _ in intervals), max(high for _, high in intervals)
    (a_key, d_key), shift = next(iter(keys)), link.offset_s
    return ClockRelation(
        MEASURED, None, BY_BOUNDARIES, base + shift, max(abs(shift - low), abs(high - shift)), a_key, d_key,
        (min(a_times), max(a_times)), (min(d_times), max(d_times)), tuple(records),
        {"boundaries": entries, "consistent": consistent, "track": reason})


def _time_grounds(link: Link) -> dict:
    """What a pair has of a time relation, in brief: each side's status and method, and why one does not hold."""
    if not link.time_relation:
        return {}
    return {"relation": {side: {key: entry[key] for key in ("status", "method", "reason") if key in entry}
                         for side, entry in link.time_relation.items()}}


def _relation_entry(session: Session, relation: Relation | None, refused: dict) -> dict | None:
    """How a session without a UTC span was put on UTC for the pair: its relation, or why it has none."""
    if session.lo is not None or session.rel_clock is None:
        return None
    if relation is not None:
        return relation.as_json()
    return {"status": "unconfirmed", "method": "samples", "clock": session.rel_clock,
            **({"samples": refused[session.rel_clock]} if session.rel_clock in refused else {"samples": None})}


@dataclass(slots=True)
class _Pair:
    """The timeline a link was compared on: the views of its two sessions and their spans there."""
    a_view: View
    d_view: View
    a_span: tuple[float, float] | None
    d_span: tuple[float, float] | None
    a_fixes: list[Fix]
    d_fixes: list[Fix]

    def aircraft_on_device(self) -> tuple | None:
        """The aircraft span on the device session's own timeline, where the device's other candidates lie."""
        return None if self.a_span is None else (self.a_span[0] - self.d_view.shift, self.a_span[1] - self.d_view.shift)

    def device_on_aircraft(self) -> tuple | None:
        return None if self.d_span is None else (self.d_span[0] - self.a_view.shift, self.d_span[1] - self.a_view.shift)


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
    carried: dict[str, dict[str, list[int]]] = {}      # input -> serial hash -> its records that carry it
    for rec in recs:
        for serial in serials.get(rec.record_id, ()):
            carried.setdefault(rec.input_ref, {}).setdefault(serial, []).append(rec.record_id)
    rel = {id(s): found.get(s.rel_clock) for s in sessions if s.lo is None and s.rel_clock is not None}
    utc_views = {id(s): _utc_view(s, rel.get(id(s))) for s in sessions}
    links: list[Link] = []
    pairs: dict[int, _Pair] = {}
    linkable: list[tuple[Link, dict, list[list[int]], dict]] = []
    for aircraft in (s for s in sessions if s.platform == "aircraft"):
        for device in (s for s in sessions if s.platform in DEVICE_PLATFORMS and s.plugin_id == aircraft.plugin_id):
            a_view, d_view = utc_views[id(aircraft)], utc_views[id(device)]
            same_key = aircraft.group_key is not None and aircraft.group_key == device.group_key
            relation = {side: entry for side, entry in (
                ("aircraft", _relation_entry(aircraft, rel.get(id(aircraft)), refused)),
                ("device", _relation_entry(device, rel.get(id(device)), refused))) if entry is not None}
            area = None
            if a_view is None or d_view is None:
                # a side has no UTC: look for the relation of the two tracks where they meet in space
                area = _area(aircraft, device)
                if area is None and not same_key:
                    continue
                a_line, d_line = _track_line(aircraft), _track_line(device)
                if area is not None and a_line is not None and d_line is not None:
                    fit, reason, detail = track_relation(_fixes(aircraft, View(a_line)), _fixes(device, View(d_line)))
                    if fit is not None:
                        a_view, d_view = View(a_line, -fit.offset_s), View(d_line)
                        # the record pairs the relation rests on, kept apart from offset_records (issue #94)
                        relation["track"] = {"status": "confirmed", "method": "track", "aircraft_clock": a_line,
                                             "device_clock": d_line, **fit.summary, "records": fit.records}
                    else:
                        relation["track"] = {"status": "unconfirmed", "method": "track", "reason": reason, **detail}
            timed = a_view is not None and d_view is not None
            pair = None
            if timed:
                pair = _Pair(a_view, d_view, _span(aircraft, a_view), _span(device, d_view), [], [])
            overlap = None
            if pair is not None and pair.a_span is not None and pair.d_span is not None:
                overlap = min(pair.a_span[1], pair.d_span[1]) - max(pair.a_span[0], pair.d_span[0])
            # two spans that only touch share no time (issue #101): such a pair is apart, not a candidate
            if not same_key and area is None and (overlap is None or overlap <= 0):
                continue
            link = Link(aircraft, device, PENDING, time_relation=relation or None)
            if area is not None and not timed:
                link.matched["position_area"] = area
            own = own_serials.get(aircraft.input_ref, set())
            seen = set().union(*(serials.get(rec.record_id, set()) for rec in device.members))
            if own and seen:
                if own & seen:
                    both = own & seen
                    link.matched["aircraft_serial"] = sorted(masks[h] for h in both)
                    # the records that carry the shared serial on each side, so the trace reaches them (issue #109)
                    link.matched["aircraft_serial_records"] = {
                        "aircraft": sorted({r for h in both for r in carried.get(aircraft.input_ref, {}).get(h, ())}),
                        "device": sorted(rec.record_id for rec in device.members
                                         if serials.get(rec.record_id, set()) & both)}
                else:
                    link.mismatched["aircraft_serial"] = {"aircraft": sorted(masks[h] for h in own),
                                                          "device": sorted(masks[h] for h in seen)}
            if same_key:
                link.matched["group_key"] = aircraft.group_key
            if overlap is not None:
                if overlap > 0:
                    link.matched["time_range"] = {"overlap_s": round(overlap, 3)}
                else:
                    link.mismatched["time_range"] = {"gap_s": round(max(-overlap, 0.0), 3)}
            diffs, boundary_pairs, bounds = (_boundaries(aircraft, device, pair.a_view, pair.d_view) if pair
                                             else ({}, [], {}))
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
            if overlap is not None and overlap > 0:
                pair.a_fixes, pair.d_fixes = _fixes(aircraft, pair.a_view), _fixes(device, pair.d_view)
                position = _position(pair.a_fixes, pair.d_fixes)
                if position is not None:
                    side = link.matched if position["median_m"] <= POSITION_AGREE_M else link.mismatched
                    side["position"] = position
            agree = link.matched.get("position", {}).get("pairs", 0) >= POSITION_MIN_PAIRS
            if "aircraft_serial" in link.mismatched or "time_range" in link.mismatched:
                link.state = UNLINKED
            elif "time_range" in link.matched and (same_key or agree) and not link.mismatched:
                linkable.append((link, diffs, boundary_pairs, bounds))
            if pair is not None:
                pairs[id(link)] = pair
            links.append(link)

    open_links = [link for link in links if link.state != UNLINKED]
    for link in links:
        link.candidate_count = sum(1 for other in open_links if other.device is link.device)

    def reading(link: Link, other: Link, shared: str) -> tuple[str, dict]:
        """How another candidate of the shared session (device: another aircraft session for the pair's device
        session; aircraft: another device session for its aircraft session) stands to the pair, on that session's
        timeline, and the measure of it (see Candidates above). OVERLAPS and SAME_FIXES hold the pair back."""
        track = (other.time_relation or {}).get("track")
        if track is not None and track.get("reason") == "no_fit":
            return ANOTHER_FLIGHT, {"track": "no_fit"}
        own = (link.time_relation or {}).get("track") or {}
        fits = (track or {}).get("status") == "confirmed" or (track or {}).get("reason") == "ambiguous"
        theirs_m = (track or {}).get("median_m", (track or {}).get("best_median_m"))
        if shared == "aircraft" and own.get("status") == "confirmed" and fits:
            # two logs of one phone that both are the aircraft's own fixes: one flight, two records
            return SAME_RECORDING, {"track_median_m": theirs_m}
        if shared == "device" and own.get("status") == "confirmed" and fits and theirs_m > TRACK_DISTINCT * own["median_m"]:
            # the other aircraft fits this phone's fixes far worse: another flight at the place
            return DISTINCT_FIT, {"track_median_m": theirs_m, "own_median_m": own["median_m"]}
        mine, theirs = pairs[id(link)], pairs.get(id(other))
        if theirs is None:              # the candidate's times were not placed on any timeline with the shared session
            if shared == "device" and fits:
                # another aircraft whose track holds this device's own fixes: a device log records one aircraft
                return SAME_FIXES, {"track_median_m": theirs_m,
                                    **({"own_median_m": own["median_m"]} if "median_m" in own else {})}
            return TIME_UNKNOWN, {"time": "not_placed", **_time_grounds(other)}
        view = "d_view" if shared == "device" else "a_view"
        timeline = getattr(mine, view).source
        if getattr(theirs, view).source != timeline:
            return TIME_UNKNOWN, {"time": "another_timeline", "timeline": getattr(theirs, view).source}
        if shared == "device":          # the two aircraft sessions on the device session's timeline
            span, own_span = theirs.aircraft_on_device(), mine.aircraft_on_device()
        else:                           # the two device sessions on the aircraft session's timeline
            span, own_span = theirs.device_on_aircraft(), mine.device_on_aircraft()
        if span is None:
            return TIME_UNKNOWN, {"time": "no_span", "timeline": timeline}
        if _apart(span, own_span):
            return APART, {"timeline": timeline,
                           "gap_s": round(max(span[0] - own_span[1], own_span[0] - span[1]), 3)}
        return OVERLAPS, {"timeline": timeline,
                          "overlap_s": round(min(span[1], own_span[1]) - max(span[0], own_span[0]), 3)}

    for link, diffs, boundary_pairs, bounds in linkable:
        other_aircraft = [o for o in open_links if o.device is link.device and o is not link]
        other_devices = [o for o in open_links if o.aircraft is link.aircraft and o is not link]
        link.candidates = ([("device", other, *reading(link, other, "device")) for other in other_aircraft]
                           + [("aircraft", other, *reading(link, other, "aircraft")) for other in other_devices])
        if all(found not in HOLDS_BACK for _, _, found, _ in link.candidates):
            link.state = LINKED
            pair = pairs[id(link)]
            by_boundaries = False
            if link.time_relation is not None:
                pass            # an offset holds between two UTC clocks; the relation is kept instead
            elif diffs and not other_aircraft and not other_devices:
                link.offset_s = statistics.median(diffs.values())
                link.offset_records = boundary_pairs
                by_boundaries = True
            else:       # a linked pair overlaps in time, so the fixes of both sessions have been read
                shift = track_offset(pair.a_fixes, pair.d_fixes)
                if shift is not None:
                    link.offset_s, link.offset_records = shift.offset_s, shift.records
                    link.matched["track_shift"] = shift.summary
            link.relation = _clock_relation(link, pair, bounds if by_boundaries else {})

    for link in links:
        if link.state == LINKED:
            link.aircraft.acquisition = link.device.acquisition = "both"
    return links
