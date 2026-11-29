"""Step 3: the flights of each source.

A source is one analysis group of one Evidence input and platform: the records of one plugin (the plugin_id of their
COMMON runs) from an aircraft, an Android phone or an iOS phone (records.source_key). An input whose extraction gave
records to two plugins has two sources, and a session takes the plugin of its own records, not of the record read
first (issue #145). The same COMMON columns are read for every aircraft, and nothing a single manufacturer writes is
interpreted here. Any of them is enough for a session; a source that has none has no session.

    session_key           records that share a key belong together. A key group is a session of its own, bounded
                          by its first and last record, and key groups that overlap each other are one session.
    behavior.on_ground    optional. 1 on the ground, 0 in the air.
    behavior.motor_state  optional, read only in the true/false form '1' running, '0' stopped (common_db).

Each state column is followed in source order inside one file. A stretch of active records (in the air, motor
running) is a run: it starts at the first such record and ends at the first inactive record after it. The start
is a takeoff or a motor start when an inactive record precedes it, the end a landing or a motor stop; a run that
opens or closes a file is bounded by first_observed or last_observed, with the column in "state". A confirmed
reset of a clock between two readings of the file (step 1) is treated the same way where the state changes
across it: no takeoff, landing or motor change is drawn across a reset, and the reading on its other side is kept
with the boundary (reset_record_id). The reset is one of the readings' own clock: a counter of another device in the
same file that restarts between them parts nothing (issue #115). Runs of one source that overlap, a motor run around
a flight among them, are one session.

A landing is the first record the source wrote on the ground (on_ground 1) after a run in the air: a change of that
state, not a landing procedure. How the flight ended (a landing manoeuvre, a hand catch, a direct change from flying
to idle) is in the state events around it (step 4), whose texts the engine does not read; a run whose end the file
does not show ends as last_observed, an end not observed (issue #115). The same holds for takeoff and the motor.

Where a source has runs and keys, a key group that overlaps exactly one session of runs is part of it. A key
group that overlaps several is split by them. A key group that overlaps no run but a key group already part of one
session of runs is part of that session too, since key groups that overlap are one session (issue #101).

A session starts at its earliest boundary and ends at its latest, whichever column the boundaries came from, so
start, end and duration mean the same for a source with on_ground records and for one without: the stretch its
records cover. Takeoff and landing are kept in the boundary list, where a reader finds the time in the air.

Nothing is joined because of a shared file or serial number, and the sessions of two sources are never merged
here; pairing an aircraft session with a device session is the job of links.py. The acquisition of a session is
aircraft_only or device_only by its source here, and links.py makes it both for a linked pair.

Records are put in a session by their key when the key group is part of it, by their UTC time when it falls inside
the span of exactly one session of their source, and, without a time, by their place between the first and last
record of a flight in the same file. A UTC time inside the spans of several sessions (one session's span can hold
a shorter one) gives no session: the record is put in none and counted (issue #97).

Times. A run or a key group has a span on one timeline: UTC when its records have UTC times, else one relative clock
stretch (step 1) when they all lie on it. Two of them overlap when their spans on the same timeline overlap; when
they share no timeline, when they cover the same stretch of one file in source order (a key group by the records
it has in that file). So a key group and the runs of its own file are one session although no UTC time is known.
A session without a UTC span keeps the span of its relative clock stretch (rel_clock, rel_start_s, rel_end_s), and
its duration is measured there; no UTC time is made of it. Records without a UTC time are placed by their seconds
in the span of a session on their own clock stretch.
"""

import bisect
from dataclasses import dataclass, field

from .records import UTC, Rec, order_key, source_key, time_key

RULE_VERSION = "0.9.0"
CONFIRMED, UNCONFIRMED = "confirmed", "unconfirmed"
ON_GROUND, MOTOR_STATE = "on_ground", "motor_state"
TRANSITIONS = {ON_GROUND: ("takeoff", "landing"), MOTOR_STATE: ("motor_start", "motor_stop")}
ACQUISITION = {"aircraft": "aircraft_only", "android": "device_only", "ios": "device_only"}


@dataclass(frozen=True, slots=True)
class Reading:
    """One state column of one record: active is in the air for on_ground, running for motor_state."""

    rec: Rec
    column: str
    active: bool


@dataclass(slots=True, eq=False)
class Run:
    column: str
    first: Rec                  # first active record
    before: Rec | None          # last inactive record before it; None when the file starts active or after a reset
    last: Rec                   # last active record
    after: Rec | None           # first inactive record after it; None when the file ends active or at a reset
    reset_before: Rec | None = None     # a run that starts at a reset: the last reading before the reset
    reset_after: Rec | None = None      # a run a reset ends: the first reading after the reset

    @property
    def file_ref(self) -> str | None:
        return self.first.file_ref

    @property
    def lo(self) -> float | None:
        return self.first.when

    @property
    def hi(self) -> float | None:
        return (self.after or self.last).when

    @property
    def orders(self) -> tuple[tuple, tuple]:
        return order_key(self.first), order_key(self.after or self.last)

    @property
    def span(self) -> tuple[str, float, float] | None:
        """(timeline, start, end) when the first record and the end of the run lie on one timeline."""
        end = self.after or self.last
        if self.first.line is None or end.line != self.first.line:
            return None
        return self.first.line, self.first.at, end.at

    @property
    def file_orders(self) -> dict[str, tuple[tuple, tuple]]:
        return {self.first.file_ref: self.orders}


@dataclass(slots=True, eq=False)
class KeyGroup:
    key: str
    records: list[Rec]
    first: Rec = field(init=False)
    last: Rec = field(init=False)
    lo: float | None = field(init=False)
    hi: float | None = field(init=False)
    span: tuple[str, float, float] | None = field(init=False)
    file_orders: dict[str, tuple[tuple, tuple]] = field(init=False)

    def __post_init__(self) -> None:
        # UTC times place a group; without them, one relative clock stretch does, when all its timed records lie on it
        timed = [rec for rec in self.records if rec.when is not None]
        key = lambda rec: (rec.when, order_key(rec))       # noqa: E731
        lines = {rec.line for rec in self.records if rec.line is not None}
        if not timed and len(lines) == 1:
            timed, key = [rec for rec in self.records if rec.line is not None], time_key
        if timed:
            self.first = min(timed, key=key)
            self.last = max(timed, key=key)
            self.span = (self.first.line, self.first.at, self.last.at)
        else:
            ordered = sorted(self.records, key=order_key)
            self.first, self.last, self.span = ordered[0], ordered[-1], None
        utc = self.span is not None and self.span[0] == UTC
        self.lo, self.hi = (self.span[1], self.span[2]) if utc else (None, None)
        self.file_orders = {}
        for rec in self.records:
            low, high = self.file_orders.get(rec.file_ref, (order_key(rec), order_key(rec)))
            self.file_orders[rec.file_ref] = (min(low, order_key(rec)), max(high, order_key(rec)))


@dataclass(slots=True)
class Boundary:
    kind: str                   # takeoff, landing, motor_start, motor_stop, first_observed, last_observed,
    rec: Rec                    # key_start, key_end
    prev: Rec | None = None     # last record of the state before a transition
    state: str | None = None    # first_observed and last_observed: the column, on_ground or motor_state
    reset: Rec | None = None    # first_observed and last_observed at a reset: the reading across it

    def as_json(self) -> dict:
        entry = {"kind": self.kind, "utc_s": self.rec.when, "record_id": self.rec.record_id}
        if self.rec.when is None and self.rec.rel_clock is not None:
            entry["rel_s"], entry["rel_clock"] = self.rec.rel_s, self.rec.rel_clock
        if self.prev is not None:
            entry["prev_record_id"], entry["prev_utc_s"] = self.prev.record_id, self.prev.when
            if self.prev.when is None and self.prev.rel_clock is not None:
                entry["prev_rel_s"] = self.prev.rel_s
        if self.state is not None:
            entry["state"] = self.state
        if self.reset is not None:
            entry["reset_record_id"], entry["reset_rel_clock"] = self.reset.record_id, self.reset.rel_clock
        return entry


@dataclass(slots=True, eq=False)
class Session:
    input_ref: str
    plugin_id: str
    platform: str | None
    runs: list[Run]
    groups: list[KeyGroup]
    boundaries: list[Boundary] = field(default_factory=list)
    members: list[Rec] = field(default_factory=list)
    lo: float | None = None             # the span records are placed in
    hi: float | None = None
    start: Boundary | None = None
    end: Boundary | None = None
    group_key: str | None = None
    model: str | None = None
    acquisition: str | None = None      # by the source; both once linked (links.py)
    session_id: int | None = None
    line: str | None = None             # utc, or the relative clock stretch of a session without a UTC span
    rel_lo: float | None = None         # the span on that stretch
    rel_hi: float | None = None

    @property
    def source(self) -> tuple[str, str | None, str]:
        """The source of the session's records (records.source_key)."""
        return self.input_ref, self.platform, self.plugin_id

    @property
    def start_utc_s(self) -> float | None:
        return None if self.start is None else self.start.rec.when

    @property
    def end_utc_s(self) -> float | None:
        return None if self.end is None else self.end.rec.when

    @property
    def rel_clock(self) -> str | None:
        return self.line if self.line not in (None, UTC) else None

    @property
    def rel_start_s(self) -> float | None:
        return self.start.rec.at if self.rel_clock and self.start.rec.line == self.rel_clock else None

    @property
    def rel_end_s(self) -> float | None:
        return self.end.rec.at if self.rel_clock and self.end.rec.line == self.rel_clock else None

    @property
    def duration_s(self) -> float | None:
        start, end = self.start_utc_s, self.end_utc_s
        if start is None or end is None:
            start, end = self.rel_start_s, self.rel_end_s
        return end - start if start is not None and end is not None and end >= start else None

    @property
    def time_status(self) -> str:
        return CONFIRMED if self.start_utc_s is not None and self.end_utc_s is not None else UNCONFIRMED

    def boundary(self, kind: str, *, last: bool = False) -> Boundary | None:
        """The first (or last) boundary of a kind that has a time."""
        found = [b for b in self.boundaries if b.kind == kind and b.rec.when is not None]
        if not found:
            return None
        return max(found, key=lambda b: b.rec.when) if last else min(found, key=lambda b: b.rec.when)

    def boundary_on(self, kind: str, line: str, *, last: bool = False) -> Boundary | None:
        """The first (or last) boundary of a kind whose record lies on a timeline."""
        found = [b for b in self.boundaries if b.kind == kind and b.rec.line == line]
        if not found:
            return None
        return max(found, key=lambda b: b.rec.at) if last else min(found, key=lambda b: b.rec.at)


def find_runs(readings: list[Reading]) -> list[Run]:
    """Runs of one source. Readings are followed in source order inside each file, one column at a time.

    A reading on another stretch of a clock than the last reading of that clock in the file has a reset of the
    clock before it (step 1: the seconds of one clock went back). No transition is drawn across a reset (issue
    #96): an active reading before it and an inactive one after it are no landing or motor stop, the run ends at
    its last active record as last_observed; an inactive reading before it and an active one after it are no
    takeoff or motor start, the run begins as first_observed. Either keeps the reading on the other side of the
    reset. A run active on both sides goes on, as the state did not change. Readings on two different clocks, or
    without relative seconds, show no reset; a reset is never inferred from clock names alone."""
    by_file: dict[tuple[str, str], list[Reading]] = {}
    for reading in readings:
        by_file.setdefault((reading.rec.file_ref, reading.column), []).append(reading)
    runs = []
    for (_, column), group in by_file.items():
        group.sort(key=lambda reading: order_key(reading.rec))
        previous: Reading | None = None
        first = before = start_reset = None
        stretches: dict[str, int] = {}          # the stretch of each clock at its last reading in the file
        for reading in group:
            rec = reading.rec
            reset = False
            if rec.rel_base is not None:
                seen = stretches.get(rec.rel_base)
                stretches[rec.rel_base] = rec.rel_seg
                reset = seen is not None and seen != rec.rel_seg and previous is not None
            if reading.active and first is None:
                first = rec
                before = None if previous is None or reset else previous.rec
                start_reset = previous.rec if reset else None
            elif not reading.active and first is not None:
                runs.append(Run(column, first, before, previous.rec, None if reset else rec, start_reset,
                                rec if reset else None))
                first = None
            previous = reading
        if first is not None:
            runs.append(Run(column, first, before, previous.rec, None, start_reset))
    return runs


def _overlap(a, b) -> bool:
    """Two pieces of evidence cover the same time on one timeline, or, without a shared timeline, the same stretch
    of one file in source order."""
    span_a, span_b = a.span, b.span
    if span_a is not None and span_b is not None and span_a[0] == span_b[0]:
        return span_a[1] <= span_b[2] and span_b[1] <= span_a[2]
    orders_b = b.file_orders
    for file_ref, (low, high) in a.file_orders.items():
        other = orders_b.get(file_ref)
        if other is not None and low <= other[1] and other[0] <= high:
            return True
    return False


def _joined(items: list) -> list[list]:
    """Items put together wherever two of them overlap."""
    joined: list[list] = []
    for item in items:
        touching = [group for group in joined if any(_overlap(item, other) for other in group)]
        merged = [item]
        for group in touching:
            merged.extend(group)
            joined.remove(group)
        joined.append(merged)
    return joined


def _finish(session: Session) -> None:
    for run in sorted(session.runs, key=lambda run: (run.lo is None, run.lo or 0.0)):
        begin, finish = TRANSITIONS[run.column]
        session.boundaries.append(Boundary(begin, run.first, run.before) if run.before is not None
                                  else Boundary("first_observed", run.first, state=run.column, reset=run.reset_before))
        session.boundaries.append(Boundary(finish, run.after, run.last) if run.after is not None
                                  else Boundary("last_observed", run.last, state=run.column, reset=run.reset_after))
    for group in session.groups:
        session.boundaries.append(Boundary("key_start", group.first))
        session.boundaries.append(Boundary("key_end", group.last))
    known = [(item.lo, item.hi) for item in (*session.runs, *session.groups)
             if item.lo is not None and item.hi is not None]
    if known:
        session.lo, session.hi = min(lo for lo, _ in known), max(hi for _, hi in known)
        session.line = UTC
    else:
        # without a UTC span, the span of one relative clock stretch, when every timed item lies on it
        spans = [item.span for item in (*session.runs, *session.groups) if item.span is not None]
        if spans and len({line for line, _, _ in spans}) == 1:
            session.line = spans[0][0]
            session.rel_lo, session.rel_hi = min(lo for _, lo, _ in spans), max(hi for _, _, hi in spans)
    line = session.line

    def placed(b: Boundary) -> tuple[bool, float, tuple]:
        """Whether the boundary has a time on the session's timeline (UTC when it has none), the time, the order."""
        if line is None or line == UTC:
            return b.rec.when is not None, b.rec.when or 0.0, order_key(b.rec)
        on = b.rec.line == line
        return on, b.rec.at if on else 0.0, order_key(b.rec)

    session.boundaries.sort(key=lambda b: (not placed(b)[0], *placed(b)[1:]))
    # The earliest and the latest boundary, of whatever kind. A boundary with a time goes before one without.
    session.start = min(session.boundaries, key=lambda b: (not placed(b)[0], *placed(b)[1:]))
    session.end = max(session.boundaries, key=placed)


def build_sessions(recs: list[Rec], readings: list[Reading]) -> tuple[list[Session], int]:
    """Sessions of every source, each with its member records, and the number of records left out because their
    UTC time lies in several sessions of their source."""
    sources: dict[tuple[str, str | None], list[Rec]] = {}
    for rec in recs:
        sources.setdefault(source_key(rec), []).append(rec)
    source_readings: dict[tuple[str, str | None], list[Reading]] = {}
    for reading in readings:
        source_readings.setdefault(source_key(reading.rec), []).append(reading)

    sessions: list[Session] = []
    several = 0
    for source, source_recs in sources.items():
        input_ref, platform, plugin_id = source
        flights = [Session(input_ref, plugin_id, platform, runs, [])
                   for runs in _joined(find_runs(source_readings.get(source, [])))]
        by_key: dict[str, list[Rec]] = {}
        for rec in source_recs:
            if rec.session_key is not None:
                by_key.setdefault(rec.session_key, []).append(rec)
        alone: list[KeyGroup] = []
        for group in (KeyGroup(key, members) for key, members in by_key.items()):
            hits = [flight for flight in flights if any(_overlap(group, run) for run in flight.runs)]
            if len(hits) == 1:
                hits[0].groups.append(group)
            elif not hits:
                alone.append(group)
        # a key group that overlaps a key group already part of a flight is part of it too, as overlapping key
        # groups are one session; one that overlaps several flights is split by them (issue #101)
        while alone:
            rest, joined = [], False
            for group in alone:
                hits = [flight for flight in flights if any(_overlap(group, other) for other in flight.groups)]
                if len(hits) == 1:
                    hits[0].groups.append(group)
                    joined = True
                elif not hits:
                    rest.append(group)
            alone = rest
            if not joined:
                break
        source_sessions = flights + [Session(input_ref, plugin_id, platform, [], groups) for groups in _joined(alone)]
        for session in source_sessions:
            _finish(session)
            session.acquisition = ACQUISITION.get(platform)
        several += _place(source_recs, source_sessions)
        for session in source_sessions:
            keys = {rec.session_key for rec in session.members if rec.session_key is not None}
            models = {rec.model for rec in session.members if rec.model is not None}
            session.group_key = next(iter(keys)) if len(keys) == 1 else None
            session.model = next(iter(models)) if len(models) == 1 else None
        source_models = {rec.model for rec in source_recs if rec.model is not None}
        if len(source_models) == 1:         # the one aircraft model this evidence names
            for session in source_sessions:
                session.model = session.model or next(iter(source_models))
        sessions.extend(source_sessions)
    sessions.sort(key=lambda s: (s.input_ref, s.lo is None, s.lo or 0.0, s.plugin_id, order_key(s.start.rec)))
    return sessions, several


def _holders(sessions: list[Session]) -> tuple[list[float], list[list[Session]], list[list[Session]]]:
    """The sessions whose UTC span holds a time: the ends of the spans in order, the sessions holding each end,
    and the sessions holding the whole stretch between two neighbouring ends."""
    spans = [s for s in sessions if s.lo is not None]
    points = sorted({x for s in spans for x in (s.lo, s.hi)})
    at = [[s for s in spans if s.lo <= p <= s.hi] for p in points]
    between = [[s for s in spans if s.lo <= a and b <= s.hi] for a, b in zip(points, points[1:])]
    return points, at, between


def _place(recs: list[Rec], sessions: list[Session]) -> int:
    """Put each record of a source in the session it belongs to, or in none. Gives the number of records whose UTC
    time lies in the span of several sessions and that nothing else places (issue #97): they are put in none."""
    by_key = {group.key: session for session in sessions for group in session.groups}
    points, at, between = _holders(sessions)
    several = 0
    for rec in recs:
        session = by_key.get(rec.session_key) if rec.session_key is not None else None
        if session is None and rec.when is not None:
            # every session whose span holds the time, not only the one that started last (issue #97)
            index = bisect.bisect_left(points, rec.when)
            if index < len(points) and points[index] == rec.when:
                holding = at[index]
            else:
                holding = between[index - 1] if 0 < index < len(points) else []
            if len(holding) == 1:
                session = holding[0]
            several += len(holding) > 1
        if session is None and rec.when is None and rec.rel_clock is not None:
            session = next((s for s in sessions if s.rel_clock == rec.rel_clock
                            and s.rel_lo <= rec.rel_s <= s.rel_hi), None)
        if session is None and rec.when is None:
            key = order_key(rec)
            for candidate in sessions:
                if any(run.file_ref == rec.file_ref and run.orders[0] <= key <= run.orders[1]
                       for run in candidate.runs):
                    session = candidate
                    break
        if session is not None:
            session.members.append(rec)
    return several
