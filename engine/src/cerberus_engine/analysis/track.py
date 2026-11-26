"""Step 6: the track of each session.

A track is the line of one source's positions in latitude, longitude and height, in UTC order. The plugins have
already put the time in UTC, latitude and longitude in degrees and the height in metres on its own reference;
the engine keeps those values and gives what every screen needs to scale its axes the same way.

A stream is the usable records of the session that share a kind of position (GNSS or local VIO) and an
observation role, the role of the time_position row the record's position comes from (step 2). The track is drawn from one GNSS stream, the one with the most records (by role name when
equal, a role-less stream last). A source may write its position in several streams, an app log, a flight file
and a camera log for one; they are not mixed. A local (VIO) stream is never drawn: a session without a usable
GNSS stream has no track. Every stream not drawn, the VIO ones included, is listed in bounds.other_streams with
its kind, role and record count, GNSS ones first, so a reader sees what the track left out.

The records are put in UTC order and joined into line segments. A new segment starts, and break_before says why,
where

    time_reverse  the source wrote this record before the previous one although its time is later
    missing       a record with a time_position row of the same observation role between the two had no usable
                  position of that stream (not judged for a stream without an observation role)
    gap           the two records are more than MAX_GAP_S apart

Nothing is interpolated and no value is taken from another record or source.

Axis scaling. The coordinates are kept and only the lengths of the axes are scaled. theta is the mean latitude of
the track records (their sum over their count); lon_scale is cos(theta). A degree of latitude is
M_PER_DEG = pi * EARTH_RADIUS_M / 180 metres and a degree of longitude M_PER_DEG * cos(theta). bounds.axis_m gives
the lengths in metres the data spans: lon = longitude range * M_PER_DEG * cos(theta), lat = latitude range *
M_PER_DEG, alt = height range. A screen adds its margins to the ranges (a range of 0 gets its margin first) and
applies the same formulas: in 2D, height / width = (latitude range / longitude range) / cos(theta), so a degree of
latitude is 1 / cos(theta) times as long as a degree of longitude; in 3D, the three axis lengths. This is a local
spherical approximation; polar or long tracks need another projection.

Heights. A 3D track uses heights of one reference only: the reference most of the track's heights have (by name
when equal), written to bounds.height_ref. Heights of another or of an unknown reference are left out of alt_m
and axis_m.alt. The rule and the numbers are the same for every aircraft.

The takeoff point is the track record nearest in time to the takeoff of the session, the first record in the
air after one on the ground; the landing point is the one nearest to its landing, the first record on the ground
after the flight. A record more than TRANSITION_POINT_S away is not taken, so a session without the transition
(no on_ground records), or without a track record that close, has no point.
"""

import bisect
import math
from collections import Counter
from dataclasses import dataclass, field

from .position import GNSS, VIO
from .records import Rec, order_key
from .sessions import Session

RULE_VERSION = "0.7.0"
MAX_GAP_S = 5.0
TRANSITION_POINT_S = 1.0
EARTH_RADIUS_M = 6_371_000.0
M_PER_DEG = math.pi * EARTH_RADIUS_M / 180.0    # metres of one degree of latitude
KIND_ORDER = (GNSS, VIO)            # the order streams are listed in; only a GNSS stream is drawn
MISSING, TIME_REVERSE, GAP = "missing", "time_reverse", "gap"
UNKNOWN_HEIGHT = "unknown"


@dataclass(frozen=True, slots=True)
class TrackPoint:
    rec: Rec
    segment_no: int
    break_before: str | None


@dataclass(slots=True)
class Track:
    session: Session
    pos_kind: str | None = None
    points: list[TrackPoint] = field(default_factory=list)
    takeoff: Rec | None = None
    landing: Rec | None = None
    lon_scale: float | None = None
    bounds: dict | None = None


def _usable(rec: Rec, kind: str) -> bool:
    return rec.utc_s is not None and rec.position is not None and rec.position.pos_kind == kind and rec.position.usable


def _role(rec: Rec) -> str | None:
    """Observation role of the record's position."""
    return rec.position.observation_role if rec.position is not None else None


@dataclass(frozen=True, slots=True)
class Stream:
    kind: str | None                # gnss, or None when the session has no usable GNSS position
    role: str | None
    records: list[Rec]              # the usable records of that kind and role
    others: list[dict]              # the streams not drawn: pos_kind, observation_role, records


def track_stream(members: list[Rec]) -> Stream:
    """The GNSS stream a session's track is drawn from, and the streams it is preferred to."""
    counts = Counter((rec.position.pos_kind, _role(rec)) for rec in members
                     if any(_usable(rec, kind) for kind in KIND_ORDER))
    ranked = sorted(counts, key=lambda stream: (KIND_ORDER.index(stream[0]), -counts[stream],
                                                stream[1] is None, stream[1] or ""))
    if not ranked or ranked[0][0] != GNSS:
        return Stream(None, None, [], [])
    kind, role = ranked[0]
    records = [rec for rec in members if _usable(rec, kind) and _role(rec) == role]
    others = [{"pos_kind": k, "observation_role": r, "records": counts[(k, r)]} for k, r in ranked[1:]]
    return Stream(kind, role, records, others)


def _transition_point(samples: list[Rec], times: list[float], at: float | None) -> Rec | None:
    """The sample nearest to the time of a transition, the earlier one of two equally near; None when too far."""
    if at is None or not samples:
        return None
    index = bisect.bisect_left(times, at)
    best = min((i for i in (index - 1, index) if 0 <= i < len(samples)), key=lambda i: (abs(times[i] - at), i))
    return samples[best] if abs(times[best] - at) <= TRANSITION_POINT_S else None


def _heights(samples: list[Rec]) -> tuple[str | None, list[float]]:
    """The height reference of a track and the heights of that reference."""
    known = [(rec.position.height_ref, rec.position.alt_m) for rec in samples
             if rec.position.alt_m is not None and rec.position.height_ref not in (None, UNKNOWN_HEIGHT)]
    if not known:
        return None, []
    counts = Counter(ref for ref, _ in known)
    ref = min(counts, key=lambda name: (-counts[name], name))
    return ref, [alt for r, alt in known if r == ref]


def build_track(session: Session) -> Track:
    track = Track(session)
    stream = track_stream(session.members)
    if stream.kind is None:
        return track
    chosen = set(map(id, stream.records))
    track.pos_kind = stream.kind
    series = sorted((rec for rec in session.members if rec.utc_s is not None and (
                         id(rec) in chosen or (stream.role is not None and stream.role in rec.roles))),
                    key=lambda rec: (rec.utc_s, rec.file_ref, order_key(rec)))

    previous: Rec | None = None
    lost = False
    segment = 0
    for rec in series:
        if id(rec) not in chosen:
            lost = True         # read only once a track record precedes it
            continue
        reason = None
        if previous is not None:
            if rec.file_ref == previous.file_ref and order_key(rec) < order_key(previous):
                reason = TIME_REVERSE
            elif lost:
                reason = MISSING
            elif rec.utc_s - previous.utc_s > MAX_GAP_S:
                reason = GAP
            if reason is not None:
                segment += 1
        track.points.append(TrackPoint(rec, segment, reason))
        previous, lost = rec, False

    samples = [point.rec for point in track.points]
    times = [rec.utc_s for rec in samples]
    takeoff, landing = session.boundary("takeoff"), session.boundary("landing", last=True)
    if takeoff is not None:
        track.takeoff = _transition_point(samples, times, takeoff.rec.when)
    if landing is not None:
        track.landing = _transition_point(samples, times, landing.rec.when)

    lats = [rec.position.lat for rec in samples]
    lons = [rec.position.lon for rec in samples]
    mean_lat = sum(lats) / len(lats)
    track.lon_scale = math.cos(math.radians(mean_lat))
    height_ref, heights = _heights(samples)
    alt = [min(heights), max(heights)] if heights else None
    track.bounds = {
        "lat": [min(lats), max(lats)], "lon": [min(lons), max(lons)], "alt_m": alt, "height_ref": height_ref,
        "mean_lat": mean_lat, "m_per_deg": M_PER_DEG,
        "axis_m": {"lon": (max(lons) - min(lons)) * M_PER_DEG * track.lon_scale,
                   "lat": (max(lats) - min(lats)) * M_PER_DEG,
                   "alt": None if alt is None else alt[1] - alt[0]},
        "observation_role": stream.role, "other_streams": stream.others,
    }
    return track
