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
"""

import bisect
import math
import statistics
from dataclasses import dataclass, field

from .position import GNSS
from .sessions import Session
from .track import MAX_GAP_S, track_stream

RULE_VERSION = "0.7.0"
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


def _fixes(session: Session) -> list[Fix]:
    """The GNSS records of the stream the session's track is drawn from (track.py), in time order."""
    stream = track_stream(session.members)
    if stream.kind != GNSS:
        return []
    return sorted((rec.utc_s, rec.position.lat, rec.position.lon, rec.record_id) for rec in stream.records)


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


def _apart(a: Session, b: Session) -> bool:
    """Two sessions of one side whose spans do not overlap: pieces of one flight, or two flights."""
    if None in (a.lo, a.hi, b.lo, b.hi):
        return False
    return a.hi <= b.lo or b.hi <= a.lo


def _boundaries(aircraft: Session, device: Session) -> tuple[dict, list[list[int]]]:
    """Differences aircraft minus device of the boundaries both sessions observed, and the record pairs."""
    diffs, pairs = {}, []
    for kind in PAIRED_BOUNDARIES:
        last = kind in LAST_BOUNDARIES
        a, d = aircraft.boundary(kind, last=last), device.boundary(kind, last=last)
        if a is not None and d is not None:
            diffs[kind] = a.rec.when - d.rec.when
            pairs.append([a.rec.record_id, d.rec.record_id])
    return diffs, pairs


def build_links(sessions: list[Session], serials: dict[int, set[str]], own_serials: dict[str, set[str]],
                masks: dict[str, str]) -> list[Link]:
    """Links between the aircraft sessions and the device sessions of each plugin.

    serials maps a record_id to the hashes of the aircraft serial numbers it carries, own_serials an input to
    every such hash in that evidence (it is read for aircraft inputs: one aircraft evidence is one aircraft,
    whichever record names it), and masks a hash to its masked form. The acquisition of both sessions of a linked
    pair becomes both.
    """
    fixes: dict[int, list[Fix]] = {}
    links: list[Link] = []
    linkable: list[tuple[Link, dict, list[list[int]]]] = []
    for aircraft in (s for s in sessions if s.platform == "aircraft"):
        for device in (s for s in sessions if s.platform in DEVICE_PLATFORMS and s.plugin_id == aircraft.plugin_id):
            timed = None not in (aircraft.lo, aircraft.hi, device.lo, device.hi)
            overlap = min(aircraft.hi, device.hi) - max(aircraft.lo, device.lo) if timed else None
            same_key = aircraft.group_key is not None and aircraft.group_key == device.group_key
            if not same_key and (overlap is None or overlap < 0):
                continue
            link = Link(aircraft, device, PENDING)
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
            diffs, pairs = _boundaries(aircraft, device)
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
                        fixes[id(session)] = _fixes(session)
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
        if (all(_apart(other, link.aircraft) for other in other_aircraft)
                and all(_apart(other, link.device) for other in other_devices)):
            link.state = LINKED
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
