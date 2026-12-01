"""Step 6: the track of each session.

A track is the line of one source's positions in latitude, longitude and height, in UTC order. The plugins have
already put the time in UTC, latitude and longitude in degrees and the height in metres on its own reference;
the engine keeps those values and gives what every screen needs to scale its axes the same way.

A stream is the usable records of the session that share a kind of position (GNSS or local VIO), an
observation role, the role of the time_position row the record's position comes from (step 2), and a timeline:
UTC, or one relative clock (step 1) for records that have no UTC time. The track is drawn from one GNSS stream:
a UTC stream before a relative one, then the one with the most records (by role name when equal, a role-less
stream last). Streams equal in all that are put in order by what they hold: their points in order on their own
timeline (stretch, time, position, place in the file), compared as values only. The name of a relative clock
carries the input and file references a registration gives (step 1), so the same evidence registered again would
otherwise rank its streams, and draw its track, another way (issue #129); the name only parts streams of the same
points. A source may write its position in several streams, an app log, a flight file and a camera log for
one; they are not mixed, and two clocks are never mixed. A local (VIO) stream is never drawn: a session without a
usable GNSS stream has no track. Every stream not drawn, the VIO ones included, is listed in bounds.other_streams
with its kind, role, record count and, for a relative one, its clock, GNSS ones first, so a reader sees what the
track left out. A track on a relative clock names it in bounds.relative_clock; its times are seconds on that clock.

The records are put in order on their timeline (on a relative clock, stretch by stretch) and joined into line
segments. A new segment starts, and break_before says why, where

    reset         the relative clock was reset between the two records (a new stretch, step 1)
    time_reverse  the source wrote this record before the previous one although its time is later
    missing       a record with a time_position row of the same observation role that describes a position (a
                  coordinate, a height or a position or height basis) lies between the two without a usable
                  position of that stream (not judged for a stream without an observation role). A row with a
                  time alone, as a frame of another kind writes it, says nothing of the position
    gap           the two records are more than MAX_GAP_S apart

Copies (issue #158). A source may write one measurement twice, as an app does that receives one sample over two
links and logs both. A track record is a copy when a record before it in the track's order has the same time on
the same clock (the clock of a UTC time, the stretch of a relative clock) and states the same position: the
coordinates, the height, their bases and references, the status and the observation role, as COMMON holds them.
Equal times alone make no copy: another coordinate, height, basis, origin or clock is another measurement, and a
record whose clock is not named is compared with none. A copy stays a point of the track, in the segment it falls
in and without a break of its own, and keeps its row, its order, its time and its coordinates. It is no second
measurement, though: the breaks above are judged between measurements, so the record after a copy is compared
with the last measurement and not with the copy. A copy written later in its file than the measurement that
follows it in time made that measurement a time_reverse before. Nothing else is taken from the breaks: a record
without a usable position between two measurements is still missing, with or without a copy beside it, and the
gap, the reset and a true time_reverse are judged as before. bounds.summary.copies counts the copies; a copy is
found again as the track point with the time, clock and position of an earlier one.

Nothing is interpolated and no value is taken from another source. A coordinate is never taken from another
record; a height is, under the rule below, when a source writes its positions and its heights in different records.

Heights of another record (issue #148). A track point whose own record states no height takes the height of a
height record: a record of the same session that states a height of a known reference and no coordinate, in the
same COMMON run (a height basis is a row of one run) and on the same clock, where times of two records compare
(step 4: the clock of a UTC time, the stretch of a relative clock, so no reset lies between the two). Of the height
records no more than HEIGHT_JOIN_S from the point, the nearest one gives the height, with its reference and its
basis, as COMMON holds it. The point's record keeps what it is: norm_record.alt_record_id names the height record,
and the times of the two rows give how far apart they were. No height is taken, and the point stays without one,
when

    no_record        no height record of that clock lies within HEIGHT_JOIN_S: a gap is not filled with the last
                     value, however long the stream went on before
    several_streams  the height records within HEIGHT_JOIN_S are of two observation roles or two height origins:
                     which of them is the height of the point is not stated
    tie              two records are equally near and state different heights

Equally near, and within HEIGHT_JOIN_S, are judged on the times as their doubles can state them (issue #157). A
time of the source, 1428.169 s say, is stored as the double nearest to it, off by up to half a unit in its last
place (math.ulp), and a subtraction rounds once more. A point 60 ms after one height record and 60 ms before
another so computes 0.060000000000172804 and 0.05999999999994543: the difference is the rounding, not the source.
So the distance to the last height record at or before the point and the distance to the first one after it are
equal when they differ by no more than DISTANCE_PAIR_ULPS units in the last place of the largest of the three
times: the point's rounding moves the two distances apart by a whole unit, each record's by half, each
subtraction by half. A record is within HEIGHT_JOIN_S when its distance is no more than DISTANCE_ULPS such units
over it (the two times and the subtraction, half a unit each). Nothing is rounded to a number of digits, and at
these sizes (7e-13 s at 1428 s, 7e-7 s at a UTC time of today) no two times a source wrote apart are taken for
one. Two records on the same side of the point are compared as they are: rounding keeps their order. Records
equally near that state one height give it, and the earliest of them in time, file and source order is named.

A point with a height of its own keeps it, a height of an unknown reference too: no reference is given to it and
no other height replaces it. A height record of an unknown reference is no candidate. bounds.height_join counts
the points (joined, not_joined by reason), gives the largest time between a point and its height record
(max_apart_s) and the window (window_s); it is absent when no point lacks a height or the session has no height
record on the track's timeline.

Axis scaling. The coordinates are kept and only the lengths of the axes are scaled. theta is the mean latitude of
the track records (their sum over their count); lon_scale is cos(theta). A degree of latitude is
M_PER_DEG = pi * EARTH_RADIUS_M / 180 metres and a degree of longitude M_PER_DEG * cos(theta). bounds.axis_m gives
the lengths in metres the data spans: lon = longitude range * M_PER_DEG * cos(theta), lat = latitude range *
M_PER_DEG, alt = height range. A screen adds its margins to the ranges (a range of 0 gets its margin first) and
applies the same formulas: in 2D, height / width = (latitude range / longitude range) / cos(theta), so a degree of
latitude is 1 / cos(theta) times as long as a degree of longitude; in 3D, the three axis lengths. This is a local
spherical approximation; polar or long tracks need another projection.

Heights. A 3D track uses heights of one origin only. The origin of a height is its reference (height_ref) and
the COMMON value_basis it points to (the COMMON run and height basis id): two bases may share the reference
relative and still start from different points, so their numbers are not one scale (issue #87). The origin most
of the track's heights have (by name when equal) is used: its reference goes to bounds.height_ref and the basis to
bounds.height_basis. Heights of another origin or of an unknown reference are left out of alt_m and axis_m.alt,
and their number goes to bounds.heights_left_out; they stay in norm_record with their basis. No origin is moved
onto another. A height taken from another record counts as that record states it, with its origin. The rule and
the numbers are the same for every aircraft.

The takeoff point is the track record nearest in time to the takeoff of the session, the first record in the
air after one on the ground; the landing point is the one nearest to its landing, the first record on the ground
after the flight. A record more than TRANSITION_POINT_S away is not taken, so a session without the transition
(no on_ground records), or without a track record that close, has no point. On a relative clock the transition's
record must lie on the track's clock, and only points of its stretch are compared. flight_session.takeoff_record_id
and landing_record_id hold these points, not the transitions: the takeoff and landing records are in
flight_session.boundary, and a transition with no point near it on the track's timeline leaves its column empty.
On a UTC track that is also so when the transition's record has no UTC time (issue #129).
"""

import bisect
import math
from collections import Counter
from dataclasses import dataclass, field, replace

from .position import GNSS, VIO
from .records import UTC, Rec, order_key
from .sessions import Session

RULE_VERSION = "0.13.0"
MAX_GAP_S = 5.0
TRANSITION_POINT_S = 1.0
HEIGHT_JOIN_S = 1.0                 # a height record this near a track point gives its height (issue #148)
DISTANCE_ULPS = 1.5                 # rounding of one distance between two times, in units in the last place
DISTANCE_PAIR_ULPS = 3.0            # rounding between the distances from one time to a time before and one after
NO_RECORD, SEVERAL_STREAMS, TIE = "no_record", "several_streams", "tie"
EARTH_RADIUS_M = 6_371_000.0
M_PER_DEG = math.pi * EARTH_RADIUS_M / 180.0    # metres of one degree of latitude
KIND_ORDER = (GNSS, VIO)            # the order streams are listed in; only a GNSS stream is drawn
MISSING, TIME_REVERSE, GAP, RESET = "missing", "time_reverse", "gap", "reset"
UNKNOWN_HEIGHT = "unknown"


@dataclass(frozen=True, slots=True)
class TrackPoint:
    rec: Rec
    segment_no: int
    break_before: str | None
    height: Rec | None = None       # the record the point's height is taken from when its own states none
    copy_of: Rec | None = None      # the measurement this point is a copy of: same clock, time and position


@dataclass(slots=True)
class Track:
    session: Session
    pos_kind: str | None = None
    points: list[TrackPoint] = field(default_factory=list)
    takeoff: Rec | None = None
    landing: Rec | None = None
    lon_scale: float | None = None
    bounds: dict | None = None


def timeline(rec: Rec) -> str | None:
    """The timeline a track point is put on: UTC for a record with its own UTC time, else its relative clock (all
    stretches of one counter; resets split the line). A media record with an end time only is no point."""
    if rec.utc_s is not None:
        return UTC
    return rec.rel_base if rec.when is None else None


def _usable(rec: Rec, kind: str) -> bool:
    return (timeline(rec) is not None and rec.position is not None and rec.position.pos_kind == kind
            and rec.position.usable)


def _role(rec: Rec) -> str | None:
    """Observation role of the record's position."""
    return rec.position.observation_role if rec.position is not None else None


@dataclass(frozen=True, slots=True)
class Stream:
    kind: str | None                # gnss, or None when the session has no usable GNSS position
    role: str | None
    records: list[Rec]              # the usable records of that kind and role
    others: list[dict]              # the streams not drawn: pos_kind, observation_role, records
    timeline: str | None = None     # utc, or the relative clock the stream's times are on


def _content(records: list[Rec]) -> list[tuple]:
    """What a stream holds, as COMMON gives it: its points in order on their own timeline (stretch, time, position,
    place in the file). No id of an input, a file or a record is in it, so two registrations of one evidence give
    the same content. It only puts streams in a fixed order; no time or place of two streams is compared for meaning."""
    def number(value: float | int | None) -> tuple[bool, float | int]:
        return value is None, 0 if value is None else value

    return sorted((rec.rel_seg, rec.at, *(number(value) for value in (p.lat, p.lon, p.x_m, p.y_m, p.alt_m)),
                   number(rec.order)) for rec in records for p in (rec.position,))


def track_stream(members: list[Rec]) -> Stream:
    """The GNSS stream a session's track is drawn from, and the streams it is preferred to. A stream on UTC goes
    before one on a relative clock; streams of two clocks are two streams. Streams equal in kind, timeline, count
    and role go by their content, and by name only when that is the same too (issue #129)."""
    streams: dict[tuple, list[Rec]] = {}
    for rec in members:
        if any(_usable(rec, kind) for kind in KIND_ORDER):
            streams.setdefault((rec.position.pos_kind, _role(rec), timeline(rec)), []).append(rec)
    ranked = sorted(streams, key=lambda stream: (KIND_ORDER.index(stream[0]), stream[2] != UTC, -len(streams[stream]),
                                                 stream[1] is None, stream[1] or "", _content(streams[stream]),
                                                 stream[2]))
    if not ranked or ranked[0][0] != GNSS:
        return Stream(None, None, [], [])
    kind, role, line = ranked[0]
    others = [{"pos_kind": k, "observation_role": r, "records": len(streams[(k, r, t)]),
               **({} if t == UTC else {"relative_clock": t})} for k, r, t in ranked[1:]]
    return Stream(kind, role, streams[ranked[0]], others, line)


def _transition_point(samples: list[Rec], times: list[float], at: float | None) -> Rec | None:
    """The sample nearest to the time of a transition, the earlier one of two equally near; None when too far."""
    if at is None or not samples:
        return None
    index = bisect.bisect_left(times, at)
    best = min((i for i in (index - 1, index) if 0 <= i < len(samples)), key=lambda i: (abs(times[i] - at), i))
    return samples[best] if abs(times[best] - at) <= TRANSITION_POINT_S else None


def _relative_transition(samples: list[Rec], session: Session, kind: str, base: str, *, last: bool) -> Rec | None:
    """The track point nearest to a transition on a relative clock: the transition's record lies on the track's
    clock, and only points of the same stretch (no reset between them) are compared."""
    found = [b for b in session.boundaries if b.kind == kind and b.rec.when is None and b.rec.rel_base == base]
    if not found:
        return None
    pick = max if last else min
    boundary = pick(found, key=lambda b: (_stretch_order(b.rec), b.rec.rel_s))
    same = [rec for rec in samples if rec.rel_clock == boundary.rec.rel_clock]
    return _transition_point(same, [rec.rel_s for rec in same], boundary.rec.rel_s)


def _stretch_order(rec: Rec) -> tuple:
    """Stretches of one clock in a track: the clock's shared stretch first, then each file's later ones."""
    return rec.rel_seg != 0, rec.file_ref if rec.rel_seg else "", rec.rel_seg


def height_origin(rec: Rec) -> tuple[str | None, str | None, str | None]:
    """The origin of a record's height: its reference, COMMON run and height basis id."""
    return rec.position.height_ref, getattr(rec, "run_ref", None), rec.position.height_basis_ref


def point_height(point: TrackPoint) -> tuple[float, tuple] | None:
    """The height of a track point and its origin: its own, else that of the record it takes it from."""
    source = point.rec if point.rec.position.alt_m is not None else point.height
    return None if source is None else (source.position.alt_m, height_origin(source))


def _heights(points: list[TrackPoint]) -> tuple[tuple | None, list[float], int]:
    """The height origin of a track, the heights of that origin, and how many heights of other origins (or of an
    unknown reference) are left out."""
    with_height = [found for found in map(point_height, points) if found is not None]
    known = [(origin, alt) for alt, origin in with_height if origin[0] not in (None, UNKNOWN_HEIGHT)]
    if not known:
        return None, [], len(with_height)
    counts = Counter(origin for origin, _ in known)
    origin = min(counts, key=lambda key: (-counts[key], tuple(str(part) for part in key)))
    heights = [alt for key, alt in known if key == origin]
    return origin, heights, len(with_height) - len(heights)


def _compare_key(rec: Rec, line: str) -> tuple | None:
    """Where the time of a record on a track's timeline compares with another's, and a height basis is the same
    row: the COMMON run and the clock (of a UTC time, or the stretch of a relative clock)."""
    clock = rec.clock if line == UTC else rec.rel_clock
    return None if clock is None else (rec.run_ref, clock)


def _ulp(*times: float) -> float:
    """The unit in the last place of the largest of some times: the step between the doubles of that size."""
    return math.ulp(max(abs(time) for time in times))


def _nearest(at: float, near: list[Rec]) -> list[Rec]:
    """Of height records in time order, those nearest to a time: the last ones at or before it, the first ones
    after it, or both when the two distances are equal as far as the doubles can say (issue #157)."""
    before = [other for other in near if other.at <= at]
    after = near[len(before):]
    last = [other for other in before if other.at == before[-1].at]
    first = [other for other in after if other.at == after[0].at]
    if not last or not first:
        return last or first
    back, ahead = at - last[0].at, first[0].at - at
    if abs(back - ahead) <= DISTANCE_PAIR_ULPS * _ulp(at, last[0].at, first[0].at):
        return last + first
    return last if back < ahead else first


def join_heights(points: list[TrackPoint], members: list[Rec], line: str) -> tuple[list[TrackPoint], dict | None]:
    """The track points, each without a height of its own with the height record it takes one from (issue #148),
    and bounds.height_join; None when no point lacks a height or no height record is on the timeline."""
    lacking = [point for point in points if point.rec.position.alt_m is None]
    streams: dict[tuple, list[Rec]] = {}
    for rec in members:
        p = rec.position
        if (p is not None and p.pos_kind is None and p.alt_m is not None
                and p.height_ref not in (None, UNKNOWN_HEIGHT) and timeline(rec) == line):
            key = _compare_key(rec, line)
            if key is not None:
                streams.setdefault(key, []).append(rec)
    if not lacking or not streams:
        return points, None
    times: dict[tuple, list[float]] = {}
    for key, records in streams.items():
        records.sort(key=lambda rec: (rec.at, rec.file_ref, order_key(rec)))
        times[key] = [rec.at for rec in records]

    joined: list[TrackPoint] = []
    refused: Counter = Counter()
    apart = 0.0
    for point in points:
        rec = point.rec
        if rec.position.alt_m is not None:
            joined.append(point)
            continue
        key = _compare_key(rec, line)
        records = streams.get(key, [])
        edge = HEIGHT_JOIN_S + DISTANCE_ULPS * _ulp(rec.at, HEIGHT_JOIN_S) * 2      # wide enough for every record
        low = bisect.bisect_left(times.get(key, []), rec.at - edge)
        high = bisect.bisect_right(times.get(key, []), rec.at + edge)
        near = [other for other in records[low:high]
                if abs(other.at - rec.at) <= HEIGHT_JOIN_S + DISTANCE_ULPS * _ulp(rec.at, other.at)]
        reason = None
        if not near:
            reason = NO_RECORD
        elif len({(other.position.observation_role, height_origin(other)) for other in near}) > 1:
            reason = SEVERAL_STREAMS
        else:
            nearest = _nearest(rec.at, near)                # in time, file and source order
            if len({other.position.alt_m for other in nearest}) > 1:
                reason = TIE
            else:
                joined.append(replace(point, height=nearest[0]))
                apart = max(apart, abs(nearest[0].at - rec.at))
                continue
        refused[reason] += 1
        joined.append(point)
    taken = sum(1 for point in joined if point.height is not None)
    return joined, {"joined": taken, "max_apart_s": apart if taken else None, "window_s": HEIGHT_JOIN_S,
                    "not_joined": dict(sorted(refused.items()))}


def build_track(session: Session) -> Track:
    track = Track(session)
    stream = track_stream(session.members)
    if stream.kind is None:
        return track
    chosen = set(map(id, stream.records))
    track.pos_kind = stream.kind
    line = stream.timeline
    series = sorted((rec for rec in session.members if timeline(rec) == line and (
                         id(rec) in chosen or (stream.role is not None and stream.role in rec.roles))),
                    key=lambda rec: ((False, "", 0) if line == UTC else _stretch_order(rec), rec.at, rec.file_ref,
                                     order_key(rec)))

    previous: Rec | None = None     # the last measurement; a copy of one is not compared with what follows
    lost = False
    segment = 0
    now: float | None = None
    measured: dict[tuple, Rec] = {}     # the measurements at the time `now`, by clock and position
    for rec in series:
        if id(rec) not in chosen:
            lost = True         # read only once a track record precedes it
            continue
        if rec.at != now:
            now, measured = rec.at, {}
        clock = rec.clock if line == UTC else rec.rel_clock
        if clock is not None:
            original = measured.setdefault((clock, rec.position), rec)
            if original is not rec:     # issue #158: the same measurement written again
                track.points.append(TrackPoint(rec, segment, None, copy_of=original))
                continue
        reason = None
        if previous is not None:
            if line != UTC and rec.rel_clock != previous.rel_clock:
                reason = RESET
            elif rec.file_ref == previous.file_ref and order_key(rec) < order_key(previous):
                reason = TIME_REVERSE
            elif lost:
                reason = MISSING
            elif rec.at - previous.at > MAX_GAP_S:
                reason = GAP
            if reason is not None:
                segment += 1
        track.points.append(TrackPoint(rec, segment, reason))
        previous, lost = rec, False

    track.points, height_join = join_heights(track.points, session.members, line)
    samples = [point.rec for point in track.points]
    if line == UTC:
        times = [rec.utc_s for rec in samples]
        takeoff, landing = session.boundary("takeoff"), session.boundary("landing", last=True)
        if takeoff is not None:
            track.takeoff = _transition_point(samples, times, takeoff.rec.when)
        if landing is not None:
            track.landing = _transition_point(samples, times, landing.rec.when)
    else:
        track.takeoff = _relative_transition(samples, session, "takeoff", line, last=False)
        track.landing = _relative_transition(samples, session, "landing", line, last=True)

    lats = [rec.position.lat for rec in samples]
    lons = [rec.position.lon for rec in samples]
    mean_lat = sum(lats) / len(lats)
    track.lon_scale = math.cos(math.radians(mean_lat))
    origin, heights, left_out = _heights(track.points)
    height_ref = None if origin is None else origin[0]
    alt = [min(heights), max(heights)] if heights else None
    track.bounds = {
        "lat": [min(lats), max(lats)], "lon": [min(lons), max(lons)], "alt_m": alt, "height_ref": height_ref,
        "height_basis": None if origin is None else {"common_run_id": origin[1], "basis_id": origin[2]},
        "heights_left_out": left_out,
        "mean_lat": mean_lat, "m_per_deg": M_PER_DEG,
        "axis_m": {"lon": (max(lons) - min(lons)) * M_PER_DEG * track.lon_scale,
                   "lat": (max(lats) - min(lats)) * M_PER_DEG,
                   "alt": None if alt is None else alt[1] - alt[0]},
        "observation_role": stream.role, "other_streams": stream.others,
    }
    if line != UTC:
        track.bounds["relative_clock"] = line      # the track's times are seconds on this clock, not UTC
    if height_join is not None:
        track.bounds["height_join"] = height_join
    track.bounds["summary"] = summary(track)
    return track


def _near(point: Rec, homes: list[Rec]) -> Rec | None:
    """The home point in force at a track point: the last one stated at or before it on its timeline (on a relative
    clock, of its stretch), else the first one after it."""
    line = timeline(point)
    same = [home for home in homes
            if timeline(home) == line and (line == UTC or home.rel_clock == point.rel_clock)]
    before = [home for home in same if home.at <= point.at]
    return before[-1] if before else (same[0] if same else None)


def summary(track: Track) -> dict:
    """bounds.summary: what the observations of a session with a track give, from the track's GNSS points and the
    COMMON values of the session's records alone (issue #115). Nothing is computed that COMMON does not hold, and
    each value names the record it comes from.

        span                the time of the first and the last point on the track's timeline (bounds.relative_clock
                            when it is not UTC)
        fixes               the track's GNSS points; repeated_times of them have the time of the point before and
                            are counted once for the lengths below
        copies              the points among them that are a copy of an earlier measurement (issue #158: the same
                            clock, time and position); they are part of repeated_times and no point of a length
        segments            the line segments of the track (break_before)
        path_m              the length along the points within each segment, not across a break
        max_from_takeoff    the farthest point from the takeoff point of the track
        max_from_home       the farthest point from the home point in force (COMMON role home_point, spec 11.7)
        max_horizontal_speed the highest behavior.horizontal_speed_m_s of the session's records, as COMMON holds it
        missing             why a value is absent; not_in_common lists what COMMON has no column for (battery)
    """
    from .links import distance_m

    def apart(a: Rec, b: tuple[float, float]) -> float:
        return distance_m(a.position.lat, a.position.lon, b[0], b[1])

    kept: list[TrackPoint] = []
    for point in track.points:
        if kept and point.rec.at == kept[-1].rec.at and point.rec.rel_clock == kept[-1].rec.rel_clock:
            continue                # a copy has the time of its measurement, so it is left out here too
        kept.append(point)
    path = sum(apart(b.rec, (a.rec.position.lat, a.rec.position.lon))
               for a, b in zip(kept, kept[1:]) if a.segment_no == b.segment_no)
    out = {"span": [kept[0].rec.at, kept[-1].rec.at], "fixes": len(track.points),
           "repeated_times": len(track.points) - len(kept),
           "copies": sum(1 for point in track.points if point.copy_of is not None),
           "segments": track.points[-1].segment_no + 1,
           "path_m": round(path, 1), "max_from_takeoff": None, "max_from_home": None, "max_horizontal_speed": None,
           "missing": {}, "not_in_common": ["battery"]}
    if track.takeoff is not None:
        origin = (track.takeoff.position.lat, track.takeoff.position.lon)
        far = max(kept, key=lambda point: apart(point.rec, origin))
        out["max_from_takeoff"] = {"m": round(apart(far.rec, origin), 1), "record_id": far.rec.record_id,
                                   "takeoff_record_id": track.takeoff.record_id}
    else:
        out["missing"]["max_from_takeoff"] = "no_takeoff_point"
    homes = sorted((rec for rec in track.session.members if rec.home is not None and timeline(rec) is not None),
                   key=lambda rec: (rec.at, order_key(rec)))
    best = None
    for point in kept:
        home = _near(point.rec, homes)
        if home is not None and (best is None or apart(point.rec, home.home) > best[0]):
            best = (apart(point.rec, home.home), point.rec, home)
    if best is not None:
        out["max_from_home"] = {"m": round(best[0], 1), "record_id": best[1].record_id,
                                "home_record_id": best[2].record_id}
    else:
        out["missing"]["max_from_home"] = "no_home_point"
    speeds = [rec for rec in track.session.members if rec.speed is not None]
    if speeds:
        fastest = max(speeds, key=lambda rec: (rec.speed, -rec.record_id))
        out["max_horizontal_speed"] = {"m_s": fastest.speed, "record_id": fastest.record_id}
    else:
        out["missing"]["max_horizontal_speed"] = "no_common_value"
    return out
