"""Step 10: what the observations of a session establish together, and what they cannot (issue #179).

The steps before keep each observation by itself: the intervals of a state, the readings of control input, the
warning intervals, the measurement series, the boundaries of a session. An assessment puts those of one session
together under one rule that is the same for every aircraft and says one of four things:

    observed       a flow of observations that the records establish, such as a mode that was left and entered
                   again. It is a statement about what was recorded and reported, not about what happened physically
    candidate      the conditions of a rule for an event are met: the event may have happened. It is not confirmed
    not_met        the rule was applied, nothing it requires is missing, and its conditions are not met: an
                   observation stands against it, or one it requires is not there. detail names which (impact only)
    insufficient   the rule could not be applied because something it requires is missing. missing_requirements
                   names what, and the evidence names the observations that are there

A rule that has nothing to be applied to gives no row: nothing is said, and no event is made to fit. The rules, what
each requires, what parts it and what it does not say are in docs/contracts/analysis-assessments.md. A rule reads
the common meaning of a state (semantic_key, events.py), the readings of control input and the measurement series
(observations.py), the boundaries of step 3 and the warning intervals; it reads no label of a codebook, no
manufacturer code and no threshold fitted to a case. A criterion that is not defined is not made up: what would need
it is named (no_criterion) and decides nothing.

Putting observations together. Evidence stands beside the anchor of an assessment only when their times compare:
the same source (records.source_key) and the same timeline and clock (records.line_key), in the same session. Nothing
is combined because two times are close. The observations of a linked session stand beside it only through the
measured relation of the two clocks (links.ClockRelation), and only where what is said holds for every shift within
its error: a time that lies inside a window for one shift and outside for another is not combined, and the reason
is kept (detail.cross_source). A link without a measured relation establishes no order. Only impact combines; the
other rules read one session and say so in limits. What lies between the last record of one state value and the
first record of the next is kept apart as a transition zone, where the state is not known:

    leaving    after the last record of the anchor's value, before the first record of what followed
    away       from the first to the last record of what was observed in between
    entering   after that, before the first record of the value that came back

Rules (rule_version 1 each).

    mode.reentry                    observed. On one stream of flight_mode or flight_task, in one session and with
                                    no confirmed reset in between: a mode K (semantic_key flight.mode.*), then
                                    records of another mode, then K again. Every value in between needs a
                                    semantic_key, else it is not known that K was left: insufficient. It says
                                    which mode the source reported, nothing about a target or a person
    control.input_while_mode_left   observed when, in the away zone of a mode.reentry, a control input sample on a
                                    clock that compares reads non_neutral; insufficient when no sample of the zone
                                    reads non_neutral and some are unknown (the reasons are named); no row when
                                    every sample reads neutral or there is none. A non_neutral sample is a
                                    recorded value outside the neutral band, not a person steering
    tracking.target_lost            candidate. On one stream of tracking_state or target_detection_state: an
                                    interval tracking.target_present followed by tracking.target_absent, in one
                                    session and with no reset between. It is what the tracker reported: not that
                                    the target left, and a target reported present again is not shown to be the
                                    same one (the contract carries no identity of a target). A stream none of
                                    whose values has a target key is insufficient
    record_end.without_landing      observed. The records of a session end while the aircraft was last observed in
                                    the air (boundary last_observed on on_ground) and no stream reports a landing
                                    phase at its end. The end of a record is not the end of a flight
    record_end.flight_phase         for a session without an on_ground end (one whose key ends, say): how its
                                    records end by the flight phase its source last reported, on each stream of
                                    flight_state or flight_substate that has a phase key and compares with the last
                                    record. observed with end_reading in_flight_phase (takeoff or airborne, last
                                    recorded no more than STATE_GAP_S before the end), landing_reported (a landing
                                    phase last, or before a preflight) or before_flight (preflight and no flight
                                    phase before it). insufficient when neither is shown: a flight phase and then
                                    preflight with no landing phase between (the last phase is not taken for a
                                    landing, and the flight phase is not drawn on to the end), a flight phase last
                                    recorded longer before the end, two streams that read the end two ways, codes
                                    without a phase key, no stream on the clock, or no record of a phase at all.
                                    A confirmed reset is not looked across
    impact (rule 4)                 candidate, not_met or insufficient; see Impact below

Impact (rule 4, issues #196 and #203). What is held against a threshold is the norm of acceleration a sensor measured
(quantity acceleration_norm of the common observation contract): a value of IMPACT_MIN_G or more. An aircraft that
holds its height reads 1 g, and one that holds it in a turn banked by an angle reads 1 / cos(angle), 2 g at 60
degrees; 5 g in flight would take a thrust of five times the weight, while a body that stops from 1 m/s within
20 ms already reads about 5 g. The value is an engine constant, set from that and not from the values of a case;
it is not validated on flight data and the row says so (limits). A series counts only when its reference is a
sensor that the plugin supports and its basis is not unconfirmed; a value in m/s2 is divided by standard gravity.
No criterion is set for a change of attitude (the contract carries no attitude), of height (no validated
threshold; the height series around the anchor is named as context) or for two sensors that differ (what another
sensor read around the peaks of one is named as context): detail.no_criterion says so, and none decides anything.
One record's value alone, or a record that ends, is no impact.

    run         the values of IMPACT_MIN_G or more of a session on one clock, each less than IMPACT_WINDOW_S after
                the one before. A sensor that keeps reading the threshold makes one run of a whole flight: a run
                is not an occurrence, and nothing is said of it as a whole
    episode     the peaks of a run in one reported state, no more than IMPACT_WINDOW_S before the last of them. A
                run is cut where what the streams that tell flight from ground report changes, and each part into
                stretches of the window counted back from its last peak. What stands for and against is weighed
                at each episode, so nothing further apart than the window is put together
    in the air  what each stream of on_ground, of a flight phase and of a flight mode last reported at or before
                the peaks of the episode, no longer than STATE_GAP_S before: in the air (on_ground 0, phase
                takeoff or airborne) supports; on the ground, a landing or preflight phase, or the automatic
                landing mode opposes. A stream of the other session of a linked pair is read at the first and at
                the last peak, where one interval holds the peak for every shift within the error of the clock
                relation
    beside it   one of: a second sensor with a value of IMPACT_MIN_G or more in the episode; on_ground changing to
                1 within IMPACT_WINDOW_S after the last peak, where it is not the ground a flight ends on anyway
                (below); the records of the session, or of a linked session, ending within IMPACT_WINDOW_S after
                the last peak with no landing shown (the anchors of record_end.*). Those of a linked session have
                to end after the last peak of the run as well, and both for every shift within the error: an end
                that may lie before the peak stands beside nothing

    candidate      a peak, in the air before it, something beside it, nothing against
    not_met        something against (detail.opposes), or nothing beside it (detail.unmet)
    insufficient   no stream tells flight from ground before the peak; what would stand beside the peak is in a
                   linked session whose clock relation is not measured or leaves the window or the order open; or
                   all that follows the peak is a ground contact that is not told from a landing

The ground after a peak. Every flight that lands ends on the ground, so on_ground changing to 1 stands beside a
peak only where it is told from that. It is not counted, and detail.not_counted names why, when a stream reported
a landing under way (the landing phase, or the automatic landing mode) from the peak to the contact
(landing_reported); when the run has gone on for longer than IMPACT_WINDOW_S (peaks_sustained: peaks that go on
until the aircraft is down end with the flight, they do not mark a moment before it); or when no stream reported a
flight phase before the peak (no_flight_phase_reported: nothing would have reported a landing). With the last
reason alone and nothing else beside the peak the row is insufficient.

Rows. An episode that is a candidate gets a row. Episodes of one part of a run that follow each other and read
the same without being a candidate are written as one row (detail.episode.episodes says how many), so a sensor
that reads the threshold for minutes gives a few rows and no occurrence. detail.run names the run of each row.

Where the records of a session end with no landing shown and no episode of its own lies within IMPACT_WINDOW_S
before the end, the end gets a row: candidate when an episode of a linked session that was not reported on the
ground or landing lies within the window before the end, with the peaks of its run over, for every shift within
the error; not_met when every such episode has something against it, when a verified series, its own or a
linked one, has values in the window and none reaches the threshold, or when those of a linked one reach it in a
run that goes on after the end (the end is not where its peaks stop); insufficient otherwise, naming what is
missing: no acceleration series, none verified, no value in the window before the end (a gap in the samples is not
read as a fall), or a clock relation that is not measured, does not hold for the clocks of the records, was
measured elsewhere (more than IMPACT_WINDOW_S outside the times it was measured over) or is too wide. A pair that is
combined gives a row in each session; both describe one occurrence, and each names the observation of the other
session through assessment_evidence.link_id with the shift and its error. detail.occurrence of a candidate names
the episode it is of (the session and the records of its first and last peak), the same in both rows: occurrences
are counted by it, not by rows.
"""

import json
from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import dataclass, field

from .events import STATE, STATE_GAP_S, STREAM_END, Event, WarningInterval
from .links import LINKED, MEASURED, Link
from .observations import NEUTRAL, NON_NEUTRAL, ControlPart, Series
from .records import UTC, Rec, line_key, source_key
from .sessions import Session

# 0.4.0: impact 4, episodes no longer than the window and of one reported state, the ground a flight ends on told
# from a contact after a peak (#203); 0.3.0: impact 3, evidence for and against, the observations of a linked
# session through the measured clock relation (#196); 0.2.0: record_end.flight_phase, impact 2 (#181)
RULE_VERSION = "0.4.0"
OBSERVED, CANDIDATE, NOT_MET, INSUFFICIENT = "observed", "candidate", "not_met", "insufficient"
SUPPORTS, OPPOSES, CONTEXT = "supports", "opposes", "context"       # what an observation does for a rule
MODE_REENTRY, INPUT_WHILE_LEFT, TARGET_LOST, RECORD_END, RECORD_PHASE, IMPACT = (
    "mode.reentry", "control.input_while_mode_left", "tracking.target_lost", "record_end.without_landing",
    "record_end.flight_phase", "impact")
RULES = {MODE_REENTRY: "1", INPUT_WHILE_LEFT: "1", TARGET_LOST: "1", RECORD_END: "1", RECORD_PHASE: "1", IMPACT: "4"}
MODE_COLUMNS = ("flight_mode", "flight_task")
TRACKING_COLUMNS = ("tracking_state", "target_detection_state")
MODE, PHASE = "flight.mode.", "flight.phase."
PRESENT, ABSENT = "tracking.target_present", "tracking.target_absent"
PHASE_COLUMNS = ("flight_state", "flight_substate")
FLIGHT_PHASES = ("flight.phase.takeoff", "flight.phase.airborne")
LANDING_PHASES = ("flight.phase.landing", "flight.phase.landed", "flight.phase.ground")
# how record_end.flight_phase reads the end of a session's records
IN_FLIGHT, LANDING_REPORTED, BEFORE_FLIGHT = "in_flight_phase", "landing_reported", "before_flight"
RESET = "reset"
ON_GROUND = "on_ground"
PREFLIGHT, LANDING_MODE = "flight.phase.preflight", "flight.mode.auto_land"
LANDING_UNDER_WAY = ("flight.phase.landing", LANDING_MODE)      # a landing reported while it goes on
ACCELERATION, HEIGHT = "acceleration_norm", "height"
# impact, rule 4 (see Impact above). Engine constants, the same for every aircraft; a row carries them in parameters
IMPACT_MIN_G = 5.0                      # a norm of acceleration held to be a peak
STANDARD_GRAVITY_M_S2 = 9.80665         # one g, for a series in m/s2
IMPACT_WINDOW_S = STATE_GAP_S           # how far apart two observations of one occurrence may lie
G_PER_UNIT = {"g": 1.0, "m/s2": 1.0 / STANDARD_GRAVITY_M_S2}
PARAMETERS = {IMPACT: {"acceleration_min_g": IMPACT_MIN_G, "standard_gravity_m_s2": STANDARD_GRAVITY_M_S2,
                       "window_s": IMPACT_WINDOW_S, "state_hold_s": STATE_GAP_S}}
NO_CRITERION = {"attitude_change": "no_attitude_in_the_contract", "height_change": "no_validated_threshold",
                "sensor_disagreement": "no_validated_criterion"}
# why on_ground changing to 1 after a peak does not stand beside it (see The ground after a peak above)
GROUND_OF_LANDING, GROUND_OF_SUSTAINED, GROUND_UNTOLD = (
    "landing_reported", "peaks_sustained", "no_flight_phase_reported")
EPISODE, RECORD_END_ANCHOR = "acceleration_episode", "record_end"
LEAVING, AWAY, ENTERING = "leaving", "away", "entering"
# what an assessment does not say, by rule
LIMITS = {
    MODE_REENTRY: ["reported_mode_only", "no_statement_on_a_target", "no_statement_on_an_operator"],
    INPUT_WHILE_LEFT: ["recorded_value_outside_the_neutral_band", "no_statement_on_an_operator"],
    TARGET_LOST: ["tracker_report_only", "no_identity_of_a_target"],
    RECORD_END: ["end_of_record_not_end_of_flight", "no_impact_judged"],
    RECORD_PHASE: ["end_of_record_not_end_of_flight", "reported_phase_only", "no_impact_judged"],
    IMPACT: ["candidate_not_confirmed", "threshold_not_validated_on_flight_data",
             "no_criterion_for_attitude_or_height", "no_statement_on_cause_or_damage",
             "a_row_is_not_an_occurrence"],
}
# limit of an assessment whose session has a linked pair, under a rule that reads one session
NOT_COMBINED = "linked_session_not_combined"


@dataclass(slots=True, eq=False)
class Evidence:
    """One observation an assessment rests on: a row another step made, and what of it lies in the assessment."""

    role: str
    kind: str                       # state_interval, control_input_part, warning_interval, measurement_series, boundary
    rec: Rec                        # its first record
    until: Rec                      # its last record
    event: Event | None = None
    part: ControlPart | None = None
    interval: WarningInterval | None = None
    series: Series | None = None
    detail: dict | None = None
    bearing: str | None = None      # supports, opposes or context, under a rule that weighs evidence
    link: Link | None = None        # the observation is of the other session of this linked pair
    shift_s: float | None = None    # what moves its times onto the clock of the assessment, and the error of that
    time_error_s: float | None = None


@dataclass(slots=True, eq=False)
class Run:
    """The values of IMPACT_MIN_G or more of a session on one clock, each less than IMPACT_WINDOW_S after the one
    before (see Impact above)."""

    first: Rec
    last: Rec
    peaks: int

    def facts(self) -> dict:
        return {"peaks": self.peaks, "from_at": self.first.at, "to_at": self.last.at}


@dataclass(slots=True, eq=False)
class Episode:
    """The peaks of a run in one reported state, no more than IMPACT_WINDOW_S before the last of them."""

    session: Session
    peaks: list                     # (record, value in g, series), in time order
    run: Run
    part: int = 0                   # the part of the run it is cut from: one reported state
    episodes: int = 1               # more than one: episodes that follow each other and read the same, as one row

    @property
    def first(self) -> Rec:
        return self.peaks[0][0]

    @property
    def last(self) -> Rec:
        return self.peaks[-1][0]

    @property
    def sensor_names(self) -> list[str]:
        return sorted({_sensor(group) for _, _, group in self.peaks})

    @property
    def sensors(self) -> int:
        return len(self.sensor_names)

    def facts(self) -> dict:
        highest = max(self.peaks, key=lambda peak: peak[1])
        return {"peaks": len(self.peaks), "sensors": self.sensors, "max_g": round(highest[1], 6),
                "max_record_id": highest[0].record_id, "from_at": self.first.at, "to_at": self.last.at,
                **({"episodes": self.episodes} if self.episodes > 1 else {})}


@dataclass(slots=True, eq=False)
class Weighed:
    """What stands for and against an impact at one episode, before it is written as a row."""

    episode: Episode
    status: str
    supports: list
    opposes: list
    unmet: list
    not_counted: list
    missing: list
    cross: list
    evidence: list                  # what stands beside the peaks, and what was reported before them

    def reading(self) -> tuple:
        """What two episodes share when they say the same of the same sensors."""
        return (self.status, self.episode.sensor_names, self.supports, self.opposes, self.unmet,
                [entry["reasons"] for entry in self.not_counted], [entry["requirement"] for entry in self.missing])


@dataclass(slots=True, eq=False)
class RecordEnd:
    """The end of a session's records with no landing shown: the anchor of record_end.* that impact is held to."""

    session: Session
    rec: Rec                        # the record of the boundary
    kind: str                       # the boundary
    state: str | None
    last: Rec                       # the last record of the session on the clock of rec: where its records end


class Bridge:
    """The times of the records of the other session of a linked pair, seen from one session: through the measured
    relation of the two clocks, where it holds for the clocks of the records and near the times it was measured
    over."""

    def __init__(self, link: Link, session: Session):
        self.link = link
        self.other = link.device if link.aircraft is session else link.aircraft
        relation = link.relation
        self.reason = None
        self._last: list = []            # the last record of the other session, once looked for
        if relation is None or relation.status != MEASURED:
            self.reason = "clock_relation_not_measured"
            self.why = None if relation is None else relation.reason
            return
        own_aircraft = link.aircraft is session
        self._own, self._other = ((relation.aircraft, relation.device) if own_aircraft
                                  else (relation.device, relation.aircraft))
        self._own_span, self._other_span = ((relation.aircraft_span, relation.device_span) if own_aircraft
                                            else (relation.device_span, relation.aircraft_span))
        self._shift = relation.shift_s if own_aircraft else -relation.shift_s       # own time = other time + shift
        self.error = relation.error_s

    def place(self, own: Rec, other: Rec) -> tuple[float | None, str | None]:
        """The time of a record of the other session minus that of a record of this one, on the clock of this one;
        or None and why the two are not put on one clock."""
        if self.reason is not None:
            return None, self.reason
        return self.apart(_time_on(own, self._own), _time_on(other, self._other))

    def own_time(self, rec: Rec) -> float | None:
        """The time of a record of this session on the clock the relation holds for."""
        return None if self.reason is not None else _time_on(rec, self._own)

    def other_time(self, rec: Rec) -> float | None:
        """The time of a record of the other session on the clock the relation holds for."""
        return None if self.reason is not None else _time_on(rec, self._other)

    def apart(self, own_at: float | None, other_at: float | None) -> tuple[float | None, str | None]:
        """place, of the times of the two records on the clocks the relation holds for."""
        if own_at is None or other_at is None:
            return None, "clock_not_related"
        if not (self._own_span[0] - IMPACT_WINDOW_S <= own_at <= self._own_span[1] + IMPACT_WINDOW_S
                and self._other_span[0] - IMPACT_WINDOW_S <= other_at <= self._other_span[1] + IMPACT_WINDOW_S):
            return None, "outside_measured_span"
        return other_at + self._shift - own_at, None

    def last_record(self) -> Rec | None:
        """The last record of the other session on the clock the relation holds for."""
        if self.reason is not None:
            return None
        if not self._last:
            timed = [(at, rec.record_id, rec) for rec in self.other.members
                     for at in (_time_on(rec, self._other),) if at is not None]
            self._last.append(max(timed, key=lambda found: found[:2])[2] if timed else None)
        return self._last[0]

    def entry(self, **facts) -> dict:
        """One entry of detail.cross_source: what of the other session was or was not put beside this one."""
        found = {"link_id": self.link.link_id, "session_id": self.other.session_id}
        if self.reason is None:
            found["time_error_s"] = round(self.error, 6)
        elif self.why is not None:
            facts = {**facts, "clock_relation": self.why}
        return {**found, **facts}


def _time_on(rec: Rec, key: tuple) -> float | None:
    """The time of a record on a clock (records.line_key of the records a relation was measured on)."""
    if key[0] == UTC:
        return rec.when if rec.when is not None and line_key(rec) == key else None
    return rec.rel_s if rec.rel_clock == key[0] else None


def _sensor(group: Series) -> str:
    return group.head.reference[1] or group.head.item


def _unverified(group: Series) -> str | None:
    """Why the values of an acceleration series are not held against the threshold; None when they are."""
    kind, _, status = group.head.reference
    if group.head.unit not in G_PER_UNIT:
        return "unit"
    if kind != "sensor":
        return f"reference_{kind}"
    if status != "supported":
        return f"reference_{status}"
    if (json.loads(group.head.basis) or {}).get("kind") == "unconfirmed":
        return "basis_unconfirmed"
    return None


def _flight_reading(event: Event) -> tuple[str | None, str | None]:
    """What a state interval says of flight or ground, and whether that supports or opposes an impact in the air."""
    key = event.semantic_key
    if event.state_item == ON_GROUND:
        return ("in_air", SUPPORTS) if str(event.value) == "0" else ("on_ground", OPPOSES)
    if key in FLIGHT_PHASES:
        return "flight_phase", SUPPORTS
    if key in LANDING_PHASES:
        return "landing_phase", OPPOSES
    if key == PREFLIGHT:
        return "preflight_phase", OPPOSES
    if key == LANDING_MODE:
        return "landing_mode", OPPOSES
    return None, None


@dataclass(slots=True, eq=False)
class Assessment:
    session: Session
    rule_id: str
    status: str
    rec: Rec                        # the first and the last record of what the assessment is about
    until: Rec
    missing: list = field(default_factory=list)
    detail: dict = field(default_factory=dict)
    evidence: list = field(default_factory=list)
    limits: list = field(default_factory=list)
    assessment_id: int | None = None

    @property
    def rule_version(self) -> str:
        return RULES[self.rule_id]

    @property
    def parameters(self) -> dict:
        return PARAMETERS.get(self.rule_id, {})


def comparable(a: Rec, b: Rec) -> bool:
    """The times of two records stand in one order: one source, one timeline and one clock."""
    return a.line is not None and source_key(a) == source_key(b) and line_key(a) == line_key(b)


def _state(event: Event, role: str) -> Evidence:
    detail = {"state_item": event.state_item, "value": event.value, "ended_by": event.ended_by}
    if event.semantic_key is not None:
        detail["semantic_key"] = event.semantic_key
    return Evidence(role, "state_interval", event.rec, event.until, event=event, detail=detail)


def _zones(low: float, first: float, last: float, high: float):
    """The zone of a time between the last record of a value (low) and its first record again (high), with the
    first and the last record of what was observed in between; None outside."""
    def zone(at: float) -> str | None:
        if first <= at <= last:
            return AWAY
        if low < at < first:
            return LEAVING
        if last < at < high:
            return ENTERING
        return None
    return zone


class Assessor:
    """The observations of an analysis run, by session, and the rules over them."""

    def __init__(self, sessions: list[Session], events: list[Event], parts: list[ControlPart], series: list[Series],
                 intervals: list[WarningInterval], links: list[Link]):
        self.sessions = sessions
        self.states: dict[int, list[Event]] = {}
        for event in events:
            if event.kind == STATE and event.session is not None and event.rec.line is not None:
                self.states.setdefault(id(event.session), []).append(event)
        self.parts: dict[int, list[ControlPart]] = {}
        for part in parts:
            if part.event.session is not None:
                self.parts.setdefault(id(part.event.session), []).append(part)
        self.series: dict[int, list[Series]] = {}
        for group in series:
            if group.session is not None and group.timeline is not None:
                self.series.setdefault(id(group.session), []).append(group)
        self.warnings: dict[int, list[WarningInterval]] = {}
        for interval in intervals:
            session = interval.members[0].session if interval.members else None
            if session is not None:
                self.warnings.setdefault(id(session), []).append(interval)
        self.linked = {id(side) for link in links if link.state == LINKED for side in (link.aircraft, link.device)}
        self.bridges: dict[int, list[Bridge]] = {}
        for link in links:
            if link.state == LINKED:
                for side in (link.aircraft, link.device):
                    self.bridges.setdefault(id(side), []).append(Bridge(link, side))
        self.ends: dict[int, RecordEnd] = {}        # the record ends impact is held to, by session
        self.episodes: dict[int, list[Episode]] = {}
        self.told: dict[int, list] = {}             # the streams that tell flight from ground, by session
        self.linked_told: dict[int, list] = {}      # their intervals on the clock of a relation, by bridge
        self.times: dict[int, list] = {}            # the times of the values of a series

    def assess(self) -> list[Assessment]:
        made = {id(session): [*self._modes(session), *self._targets(session), *self._record_end(session)]
                for session in self.sessions}
        for session in self.sessions:
            self.episodes[id(session)] = self._episodes(session)
        found: list[Assessment] = []
        for session in self.sessions:       # impact reads the ends and the episodes of the linked sessions too
            rows = [*made[id(session)], *self._impacts(session)]
            for item in rows:
                alone = item.rule_id != IMPACT and id(session) in self.linked
                item.limits = [*LIMITS[item.rule_id], *([NOT_COMBINED] if alone else [])]
            found += rows
        return found

    def _streams(self, session: Session, columns: tuple[str, ...]) -> list[list[Event]]:
        """The state intervals of a session on each stream of the columns, in time order."""
        streams: dict[tuple, list[Event]] = {}
        for event in self.states.get(id(session), ()):
            if event.state_item in columns:
                streams.setdefault(event.stream, []).append(event)
        return [sorted(group, key=lambda e: (e.rec.at, e.rec.record_id)) for group in streams.values()]

    def _modes(self, session: Session) -> list[Assessment]:
        found = []
        for stream in self._streams(session, MODE_COLUMNS):
            for number, left in enumerate(stream):
                key = left.semantic_key
                follower = stream[number + 1] if number + 1 < len(stream) else None
                if (key is None or not key.startswith(MODE) or follower is None or follower.semantic_key == key
                        or left.next is not follower or left.ended_by == RESET):
                    continue
                between = []
                entered = None
                for event in stream[number + 1:]:       # records of the stream in a row, no reset among them
                    if event.semantic_key == key:
                        entered = event
                        break
                    between.append(event)
                    if event.ended_by in (RESET, STREAM_END) or event.next is None or event.next.session is not session:
                        break
                if entered is None:
                    continue
                found += self._reentry(session, key, left, between, entered)
        return found

    def _reentry(self, session: Session, key: str, left: Event, between: list[Event], entered: Event) -> list[Assessment]:
        low, first, last, high = left.until.at, between[0].rec.at, between[-1].until.at, entered.rec.at
        unread = [event for event in between if event.semantic_key is None]
        reentry = Assessment(
            session, MODE_REENTRY, INSUFFICIENT if unread else OBSERVED, left.until, entered.rec,
            missing=[{"requirement": "semantic_key", "state_item": event.state_item, "value": event.value}
                     for event in unread],
            detail={"semantic_key": key, "state_item": left.state_item, "away_from_at": first, "away_to_at": last,
                    "leaving_s": first - low, "entering_s": high - last},
            evidence=[_state(left, "left"), *(_state(event, "between") for event in between),
                      _state(entered, "entered")])
        zone = _zones(low, first, last, high)
        totals = {name: Counter() for name in (LEAVING, AWAY, ENTERING)}
        controls = []
        for part in self.parts.get(id(session), ()):
            if not comparable(part.rec, left.rec) or part.until.at <= low or part.rec.at >= high:
                continue
            counts = {name: Counter() for name in totals}
            for rec, label in part.labels:
                where = zone(rec.at)
                if where is not None:
                    counts[where][label] += 1
            if not any(counts.values()):
                continue
            for name in totals:
                totals[name] += counts[name]
            controls.append(Evidence("control_input", "control_input_part", part.rec, part.until, part=part,
                                     detail={name: _readings(found) for name, found in counts.items() if found}))
        reentry.evidence += controls
        for group in self.series.get(id(session), ()):
            if not comparable(group.values[0][0], left.rec):
                continue
            inside = [(rec, m.value) for rec, _, _, m in group.values if first <= rec.at <= last]
            if inside:
                lowest, highest = min(inside, key=lambda v: v[1]), max(inside, key=lambda v: v[1])
                reentry.evidence.append(Evidence(
                    "measurement", "measurement_series", inside[0][0], inside[-1][0], series=group,
                    detail={"zone": AWAY, "samples": len(inside), "first_value": inside[0][1],
                            "last_value": inside[-1][1], "min_value": lowest[1], "max_value": highest[1],
                            "min_record_id": lowest[0].record_id, "max_record_id": highest[0].record_id}))
        for interval in self.warnings.get(id(session), ()):
            if comparable(interval.rec, left.rec) and interval.until.at > low and interval.rec.at < high:
                reentry.evidence.append(Evidence("warning", "warning_interval", interval.rec, interval.until,
                                                 interval=interval, detail={"code": interval.code}))
        for event in self.states.get(id(session), ()):       # what the other state streams reported meanwhile
            if (event.stream != left.stream and event.semantic_key is not None and comparable(event.rec, left.rec)
                    and event.until.at > low and event.rec.at < high):
                reentry.evidence.append(_state(event, "during"))
        found = [reentry]
        away = totals[AWAY]
        unknown = {name: count for name, count in sorted(away.items()) if name not in (NEUTRAL, NON_NEUTRAL)}
        if not unread and controls and (away[NON_NEUTRAL] or unknown):
            found.append(Assessment(
                session, INPUT_WHILE_LEFT, OBSERVED if away[NON_NEUTRAL] else INSUFFICIENT, between[0].rec,
                between[-1].until,
                missing=[] if away[NON_NEUTRAL] else [{"requirement": "axis_definition", "unknown_reasons": unknown}],
                detail={"semantic_key": key, "state_item": left.state_item,
                        **{name: _readings(found) for name, found in totals.items() if found}},
                evidence=[_state(left, "left"), _state(entered, "entered"),
                          *(item for item in controls if AWAY in item.detail)]))
        return found

    def _targets(self, session: Session) -> list[Assessment]:
        found = []
        for stream in self._streams(session, TRACKING_COLUMNS):
            if not any(event.semantic_key in (PRESENT, ABSENT) for event in stream):
                values = sorted({event.value for event in stream})
                found.append(Assessment(
                    session, TARGET_LOST, INSUFFICIENT, stream[0].rec, stream[-1].until,
                    missing=[{"requirement": "semantic_key", "state_item": stream[0].state_item, "values": values[:20]}],
                    detail={"state_item": stream[0].state_item, "intervals": len(stream), "values": len(values)},
                    evidence=[_state(stream[0], "first"), *([_state(stream[-1], "last")] if len(stream) > 1 else [])]))
                continue
            for number, present in enumerate(stream[:-1]):
                absent = stream[number + 1]
                if (present.semantic_key != PRESENT or absent.semantic_key != ABSENT or present.next is not absent
                        or present.ended_by == RESET):
                    continue
                evidence = [_state(present, "present"), _state(absent, "absent")]
                again = stream[number + 2] if number + 2 < len(stream) else None
                if (again is not None and again.semantic_key == PRESENT and absent.next is again
                        and absent.ended_by != RESET):
                    evidence.append(_state(again, "present_again"))
                found.append(Assessment(
                    session, TARGET_LOST, CANDIDATE, present.until, absent.rec,
                    detail={"state_item": present.state_item, "window_s": absent.rec.at - present.until.at,
                            "present_again": len(evidence) == 3},
                    evidence=evidence))
        return found

    def _record_end(self, session: Session) -> list[Assessment]:
        """What is said of the end of a session's records: by on_ground where the session has such an end, else by
        the flight phase the source last reported (_phase_end)."""
        end = next((boundary for boundary in session.boundaries
                    if boundary.kind == "last_observed" and boundary.state == "on_ground"), None)
        if end is None:
            if any(boundary.kind == "landing" for boundary in session.boundaries):
                return []       # on_ground shows the landing
            return self._phase_end(session)
        if end.rec.line is None:
            return []
        at = end.rec.at
        last_states = self._last_states(session, end.rec)
        if any(event.semantic_key in LANDING_PHASES for event in last_states):
            return []       # a landing phase was reported at the end of a stream
        last_record = Evidence("last_record", "boundary", end.rec, end.rec,
                               detail={"kind": end.kind, "state": end.state})
        states = [_with(_state(event, "last_state"), before_end_s=at - event.until.at) for event in last_states]
        measured = self._measured(session, end.rec)
        ended = Assessment(session, RECORD_END, OBSERVED, end.rec, end.rec, detail={"boundary": end.kind},
                           evidence=[last_record, *states, *self._last_control(session, end.rec), *measured])
        self.ends[id(session)] = self._end(session, end.rec, end.kind, end.state)
        return [ended]

    def _phase_end(self, session: Session) -> list[Assessment]:
        """record_end.flight_phase: the end of a session without an on_ground end (its key ends, say), read from the
        flight phase its source last reported."""
        end = session.end
        if end is None or end.rec.line is None:
            return []
        at = end.rec.at
        streams = self._streams(session, PHASE_COLUMNS)
        near = [stream for stream in streams if comparable(stream[-1].rec, end.rec)]
        keyed = [stream for stream in near if any((event.semantic_key or "").startswith(PHASE) for event in stream)]
        last_record = Evidence("last_record", "boundary", end.rec, end.rec, detail={"kind": end.kind})
        evidence, missing, detail = [last_record], [], {"boundary": end.kind, "end_reading": None}
        found = [self._phase_reading(stream, at) for stream in keyed]
        readings = sorted({reading for reading, *_ in found if reading is not None})
        if not keyed:       # nothing to read: no record of a phase, none on this clock, or codes without a meaning
            evidence += [_with(_state(stream[-1], "last_phase"), before_end_s=max(at - stream[-1].until.at, 0.0))
                         for stream in near]
            missing = ([{"requirement": "semantic_key", "state_item": stream[-1].state_item, "value": stream[-1].value}
                        for stream in near]
                       or [{"requirement": "comparable_clock", "streams": len(streams)}] if streams
                       else [{"requirement": "flight_phase_record"}])
        else:
            for _, lacking, items, facts, _, _ in found:
                evidence += items
                missing += lacking
                detail = {**facts, **detail}
            if len(readings) > 1:       # two streams read the end two ways
                missing.insert(0, {"requirement": "agreement", "readings": readings})
        observed = len(readings) == 1 and not missing
        if observed:
            detail["end_reading"] = readings[0]
        flown = any(seen for *_, seen in found)
        since = next((rec for *_, rec, seen in found if seen and rec is not None and rec.at <= at), None)
        others = [event for event in self._last_states(session, end.rec) if event.state_item not in PHASE_COLUMNS]
        evidence += [_with(_state(event, "last_state"), before_end_s=at - event.until.at) for event in others]
        measured = self._measured(session, end.rec)
        ended = Assessment(
            session, RECORD_PHASE, OBSERVED if observed else INSUFFICIENT,
            end.rec if observed or since is None else since, end.rec, missing=missing, detail=detail,
            evidence=[*evidence, *self._last_control(session, end.rec), *measured])
        if flown and (not observed or readings == [IN_FLIGHT]):     # a flight phase was reported and no landing
            self.ends[id(session)] = self._end(session, end.rec, end.kind, None)
        return [ended]

    @staticmethod
    def _phase_reading(stream: list[Event], at: float) -> tuple:
        """How one phase stream of a session reads the end of its records at the time at: (reading or None, what is
        missing, its evidence, facts for the detail, the last record of a flight phase, whether one was reported)."""
        last = stream[-1]
        key = last.semantic_key
        gap = max(at - last.until.at, 0.0)
        items = [_with(_state(last, "last_phase"), before_end_s=gap)]
        facts = {"last_phase": key, "before_end_s": gap}
        if key is None or not key.startswith(PHASE):
            return None, [{"requirement": "semantic_key", "state_item": last.state_item, "value": last.value}], items, \
                facts, None, False
        if key in LANDING_PHASES:
            return LANDING_REPORTED, [], items, facts, None, False
        if key in FLIGHT_PHASES:
            if gap > STATE_GAP_S:       # the phase was last recorded too long before the end to be taken as held
                return None, [{"requirement": "phase_record_at_end", "last_phase": key, "before_end_s": gap}], items, \
                    facts, last.until, True
            return IN_FLIGHT, [], items, facts, last.until, True
        # preflight at the end: what the stream reported before it, as far back as no reset lies in between
        prior, unread = None, []
        for event in reversed(stream[:-1]):
            if event.ended_by == RESET:
                break
            if event.semantic_key in FLIGHT_PHASES or event.semantic_key in LANDING_PHASES:
                prior = event
                break
            if event.semantic_key is None:
                unread.append(event)
        lacking = [{"requirement": "semantic_key", "state_item": event.state_item, "value": event.value}
                   for event in unread]
        if prior is None:
            return (None if unread else BEFORE_FLIGHT), lacking, items, facts, None, False
        follower = stream[stream.index(prior) + 1]
        items.append(_with(_state(prior, "phase_before"), transition_s=follower.rec.at - prior.until.at))
        facts = {**facts, "previous_phase": prior.semantic_key, "transition_s": follower.rec.at - prior.until.at}
        if prior.semantic_key in LANDING_PHASES:
            return LANDING_REPORTED, [], items, facts, None, False
        # a flight phase, then preflight, and no landing phase in between: neither landed nor still flying is shown
        return None, [{"requirement": "landing_phase", "after": prior.semantic_key, "last_phase": key}, *lacking], \
            items, facts, prior.until, True

    def _last_states(self, session: Session, rec: Rec) -> list[Event]:
        """The last interval of each state stream of a session whose times compare with a record."""
        columns = tuple({event.state_item for event in self.states.get(id(session), ())})
        return [stream[-1] for stream in self._streams(session, columns) if comparable(stream[-1].rec, rec)]

    def _measured(self, session: Session, rec: Rec) -> list[Evidence]:
        """Each measurement series of a session on the clock of a record: its last and its highest value, and how
        long before the record."""
        found = []
        for group in self.series.get(id(session), ()):
            if not comparable(group.values[0][0], rec):
                continue
            highest = max(group.values, key=lambda v: v[3].value)
            found.append(Evidence(
                "measurement", "measurement_series", group.values[0][0], group.values[-1][0], series=group,
                detail={"quantity": group.head.quantity, "samples": len(group.values),
                        "last_value": group.values[-1][3].value, "last_before_end_s": rec.at - group.values[-1][0].at,
                        "max_value": highest[3].value, "max_before_end_s": rec.at - highest[0].at,
                        "max_record_id": highest[0].record_id}))
        return found

    def _last_control(self, session: Session, rec: Rec) -> list[Evidence]:
        parts = [part for part in self.parts.get(id(session), ()) if comparable(part.rec, rec)]
        if not parts:
            return []
        last = max(parts, key=lambda part: part.until.at)
        return [Evidence("last_control_input", "control_input_part", last.rec, last.until, part=last,
                         detail={**_readings(last.samples), "before_end_s": rec.at - last.until.at})]

    # ---------------------------------------------------------------- impact (rule 4)

    @staticmethod
    def _end(session: Session, rec: Rec, kind: str, state: str | None) -> RecordEnd:
        """The record end impact is held to: a state stream may stop a step before the other records of the session,
        so where the records end is read from the last record on the clock of the boundary."""
        last = max((member for member in session.members if comparable(member, rec)),
                   key=lambda member: (member.at, member.record_id), default=rec)
        return RecordEnd(session, rec, kind, state, last if last.at >= rec.at else rec)

    def _episodes(self, session: Session) -> list[Episode]:
        """The episodes of a session (see Impact above): the values of IMPACT_MIN_G or more of its verified
        acceleration series on each clock, in runs; each run cut where the reported state changes, and each part
        into stretches of IMPACT_WINDOW_S counted back from its last peak. In the order of clock, run and time."""
        peaks: dict[tuple, list] = {}
        for group in self.series.get(id(session), ()):
            if group.head.quantity != ACCELERATION or _unverified(group) is not None:
                continue
            scale = G_PER_UNIT[group.head.unit]
            for rec, _, _, measurement in group.values:
                if measurement.value * scale >= IMPACT_MIN_G:
                    peaks.setdefault(line_key(rec), []).append((rec, measurement.value * scale, group))
        found = []
        for on_clock in peaks.values():
            on_clock.sort(key=lambda peak: (peak[0].at, peak[0].record_id))
            runs = [[on_clock[0]]]
            for peak in on_clock[1:]:
                if peak[0].at - runs[-1][-1][0].at < IMPACT_WINDOW_S:
                    runs[-1].append(peak)
                else:
                    runs.append([peak])
            for members in runs:
                run = Run(members[0][0], members[-1][0], len(members))
                parts, reported = [], None
                for peak in members:
                    state = frozenset((event.stream, reading)
                                      for event, reading, _, _ in self._reported(session, peak[0]))
                    if parts and state == reported:
                        parts[-1].append(peak)
                    else:
                        parts.append([peak])
                        reported = state
                for number, part in enumerate(parts):
                    times = [peak[0].at for peak in part]
                    cut, end = [], len(part)
                    while end:
                        start = bisect_left(times, times[end - 1] - IMPACT_WINDOW_S, 0, end)
                        cut.append(Episode(session, part[start:end], run, number))
                        end = start
                    found += reversed(cut)
        return found

    def _impacts(self, session: Session) -> list[Assessment]:
        episodes = self.episodes[id(session)]
        rows: list[list[Weighed]] = []
        for episode in episodes:        # episodes that follow each other in a part and read the same: one row
            item = self._weigh(episode)
            last = rows[-1][-1] if rows else None
            if (last is not None and item.status != CANDIDATE and last.episode.run is episode.run
                    and last.episode.part == episode.part and last.reading() == item.reading()):
                rows[-1].append(item)
            else:
                rows.append([item])
        found = sorted((self._episode_row(group) for group in rows), key=lambda row: (row.rec.at, row.rec.record_id))
        end = self.ends.get(id(session))
        if end is not None and not any(self._ends_after(end, episode) for episode in episodes):
            found.append(self._end_impact(end))
        return found

    @staticmethod
    def _ends_after(end: RecordEnd, episode: Episode) -> bool:
        """The records of the episode's session end within IMPACT_WINDOW_S after its last peak."""
        return comparable(end.last, episode.last) and 0.0 <= end.last.at - episode.last.at <= IMPACT_WINDOW_S

    @staticmethod
    def _follows(apart: float, since_run: float, error: float) -> tuple[bool | None, str | None]:
        """Whether an end lies within IMPACT_WINDOW_S after the last peak of an episode and after the last peak of
        its run, given the end minus each and the error of the two clocks: True or False where that holds or
        fails for every shift within the error, None where the error leaves it open; and what fails or is open."""
        if apart - error > IMPACT_WINDOW_S:
            return False, "outside_window"
        if since_run + error < 0.0:
            return False, "end_before_last_peak"
        if since_run - error < 0.0:
            return None, "order_not_established"
        if apart + error > IMPACT_WINDOW_S:
            return None, "time_error_exceeds_window"
        return True, None

    def _told(self, session: Session) -> list[tuple[list[Event], list[float]]]:
        """The streams of a session that tell flight from ground, each in time order with the times its intervals
        begin."""
        found = self.told.get(id(session))
        if found is None:
            found = self.told[id(session)] = [
                (stream, [event.rec.at for event in stream])
                for stream in self._streams(session, (ON_GROUND, *PHASE_COLUMNS, *MODE_COLUMNS))]
        return found

    def _reported(self, session: Session, rec: Rec) -> list[tuple[Event, str, str, float]]:
        """What each stream of the session that tells flight from ground last reported at or before a record, no
        longer than STATE_GAP_S before: the interval, how it reads, what that does for an impact in the air, and
        how long before the record its last record lies."""
        found = []
        for stream, starts in self._told(session):
            if not comparable(stream[0].rec, rec):
                continue
            number = bisect_right(starts, rec.at) - 1
            if number < 0:
                continue
            last = stream[number]
            gap = max(rec.at - last.until.at, 0.0)
            if gap > STATE_GAP_S or (gap > 0.0 and last.ended_by == RESET):
                continue
            reading, bearing = _flight_reading(last)
            if reading is not None:
                found.append((last, reading, bearing, gap))
        return found

    def _state_before(self, session: Session, rec: Rec) -> list[Evidence]:
        """What each stream of the session that tells flight from ground last reported at or before a record."""
        return [_bear(_with(_state(event, "state_before_peak"), reading=reading, before_peak_s=gap), bearing)
                for event, reading, bearing, gap in self._reported(session, rec)]

    def _linked_told(self, bridge: Bridge) -> list[tuple]:
        """The intervals of the other session of a linked pair that tell flight from ground: the interval, how it
        reads, what that does, and the times of its first and last record on the clock of the relation."""
        found = self.linked_told.get(id(bridge))
        if found is None:
            found = self.linked_told[id(bridge)] = [
                (event, *_flight_reading(event), bridge.other_time(event.rec), bridge.other_time(event.until))
                for stream, _ in self._told(bridge.other) for event in stream
                if _flight_reading(event)[0] is not None]
        return found

    def _linked_state(self, bridge: Bridge, rec: Rec) -> tuple[list[Evidence], str | None]:
        """What the streams of the other session of a linked pair reported at a record of this one: the interval
        that holds the record for every shift within the error of the clock relation. Also why a stream that
        tells flight from ground could not be read, if one could not."""
        told = self._linked_told(bridge)
        if bridge.reason is not None:
            return [], bridge.reason if told else None
        own_at = bridge.own_time(rec)
        found, blocked = [], None
        for event, reading, bearing, start_at, end_at in told:
            start, reason = bridge.apart(own_at, start_at)
            end = None if reason is not None else bridge.apart(own_at, end_at)[0]
            if end is None:
                blocked = blocked or reason or "outside_measured_span"
                continue
            if start + bridge.error <= 0.0 <= end - bridge.error:
                item = _bear(_with(_state(event, "linked_state_at_peak"), reading=reading), bearing)
                item.link, item.time_error_s = bridge.link, bridge.error
                item.shift_s = rec.at + start - event.rec.at
                found.append(item)
            elif start - bridge.error <= 0.0 <= end + bridge.error:     # the error reaches over a change of state
                blocked = blocked or "time_error_spans_state_change"
        return found, None if found else blocked

    def _linked_states(self, bridge: Bridge, episode: Episode) -> tuple[list[Evidence], str | None]:
        """_linked_state at the first and at the last peak of an episode."""
        found, blocked = self._linked_state(bridge, episode.first)
        if episode.last is not episode.first:
            seen = {id(item.event) for item in found}
            later, reason = self._linked_state(bridge, episode.last)
            found += [item for item in later if id(item.event) not in seen]
            blocked = blocked or reason
        return found, None if found else blocked

    def _ground_contact(self, episode: Episode, states: list[Evidence]) -> tuple[list[Evidence], list[str] | None]:
        """on_ground changing to 1 within IMPACT_WINDOW_S after the last peak of an episode the stream read in the
        air: its evidence, and why it does not stand beside the peak (see The ground after a peak above; empty
        when it does). No evidence and None when there is no such contact."""
        session, last = episode.session, episode.last
        for stream, _ in self._told(session):
            if stream[0].state_item != ON_GROUND or not comparable(stream[0].rec, last):
                continue
            if not any(item.event.stream == stream[0].stream and item.detail["reading"] == "in_air" for item in states):
                continue
            touched = next((event for event in stream if str(event.value) != "0"
                            and last.at < event.rec.at <= last.at + IMPACT_WINDOW_S), None)
            if touched is None:
                continue
            found = [_with(_state(touched, "ground_contact_after_peak"), after_peak_s=touched.rec.at - last.at)]
            reasons = []
            under_way = any(item.event.semantic_key in LANDING_UNDER_WAY for item in states)    # at the peak already
            landing = None if under_way else self._landing_between(session, last, touched.rec)
            if landing is not None:
                found.append(_bear(_with(_state(landing, "landing_before_ground_contact"),
                                         before_contact_s=touched.rec.at - landing.rec.at), CONTEXT))
            if under_way or landing is not None:
                reasons.append(GROUND_OF_LANDING)
            if episode.run.last.at - episode.run.first.at > IMPACT_WINDOW_S:
                reasons.append(GROUND_OF_SUSTAINED)
            if not (under_way or landing is not None
                    or any(item.detail["reading"] == "flight_phase" for item in states)):
                reasons.append(GROUND_UNTOLD)
            _bear(found[0], CONTEXT if reasons else SUPPORTS)
            return found, reasons
        return [], None

    def _landing_between(self, session: Session, low: Rec, high: Rec) -> Event | None:
        """An interval of a landing under way that a stream of the session began after one record and no later
        than another."""
        for stream, starts in self._told(session):
            if stream[0].state_item == ON_GROUND or not comparable(stream[0].rec, low):
                continue
            for event in stream[bisect_right(starts, low.at):bisect_right(starts, high.at)]:
                if event.semantic_key in LANDING_UNDER_WAY:
                    return event
        return None

    def _around(self, group: Series, low: float, high: float) -> list:
        """The values of a series from one time to another."""
        times = self.times.get(id(group))
        if times is None:
            times = self.times[id(group)] = [value[0].at for value in group.values]
        return group.values[bisect_left(times, low):bisect_right(times, high)]

    def _other_sensors(self, episode: Episode) -> list[Evidence]:
        """For an episode of one sensor: what each other verified acceleration series of the session read from
        IMPACT_WINDOW_S before its first peak to IMPACT_WINDOW_S after its last. Named as context: no criterion
        is set for sensors that differ."""
        if episode.sensors > 1:
            return []
        first, last, own = episode.first, episode.last, _sensor(episode.peaks[0][2])
        found = []
        for group in self.series.get(id(episode.session), ()):
            if (group.head.quantity != ACCELERATION or _unverified(group) is not None or _sensor(group) == own
                    or not comparable(group.values[0][0], first)):
                continue
            inside = self._around(group, first.at - IMPACT_WINDOW_S, last.at + IMPACT_WINDOW_S)
            if inside:
                scale = G_PER_UNIT[group.head.unit]
                found.append(Evidence(
                    "other_sensor_around_peak", "measurement_series", inside[0][0], inside[-1][0], series=group,
                    bearing=CONTEXT, detail={"quantity": ACCELERATION, "sensor": _sensor(group), "samples": len(inside),
                                             "max_g": round(max(value[3].value for value in inside) * scale, 6)}))
        return found

    def _height_around(self, session: Session, low: Rec, high: Rec) -> list[Evidence]:
        """The height series of a session from IMPACT_WINDOW_S before a record to IMPACT_WINDOW_S after another:
        named as context, since no criterion is set for a change of height."""
        found = []
        for group in self.series.get(id(session), ()):
            if group.head.quantity != HEIGHT or not comparable(group.values[0][0], low):
                continue
            inside = [(value[0], value[3].value)
                      for value in self._around(group, low.at - IMPACT_WINDOW_S, high.at + IMPACT_WINDOW_S)]
            if inside:
                found.append(Evidence(
                    "height_around", "measurement_series", inside[0][0], inside[-1][0], series=group, bearing=CONTEXT,
                    detail={"quantity": HEIGHT, "samples": len(inside), "first_value": inside[0][1],
                            "last_value": inside[-1][1], "min_value": min(value for _, value in inside),
                            "max_value": max(value for _, value in inside),
                            "reference": group.head.reference[0], "reference_status": group.head.reference[2]}))
        return found

    @staticmethod
    def _peaks(episode: Episode, role: str) -> list[Evidence]:
        """The peaks of an episode, by series."""
        by_series: dict[int, list] = {}
        for peak in episode.peaks:
            by_series.setdefault(id(peak[2]), []).append(peak)
        found = []
        for peaks in by_series.values():
            highest = max(peaks, key=lambda peak: peak[1])
            found.append(Evidence(
                role, "measurement_series", peaks[0][0], peaks[-1][0], series=peaks[0][2], bearing=SUPPORTS,
                detail={"quantity": ACCELERATION, "unit": peaks[0][2].head.unit, "sensor": _sensor(peaks[0][2]),
                        "peaks": len(peaks), "max_g": round(highest[1], 6), "max_record_id": highest[0].record_id}))
        return found

    def _weigh(self, episode: Episode) -> Weighed:
        """What stands for and against an impact at an episode of the session's own acceleration series."""
        session, last = episode.session, episode.last
        states = self._state_before(session, episode.first)
        beside, found, cross, blocked_state, blocked_end, not_counted = [], [], [], [], [], []
        if episode.sensors > 1:
            beside.append("second_sensor")
        contact, reasons = self._ground_contact(episode, states)        # the ground after the peak
        found += contact
        if reasons:
            not_counted.append({"observation": "ground_contact_after_peak", "reasons": reasons,
                                "after_peak_s": round(contact[0].detail["after_peak_s"], 6)})
        elif contact:
            beside.append("ground_contact_after_peak")
        end = self.ends.get(id(session))
        if end is not None and self._ends_after(end, episode):
            beside.append("records_end_after_peak")
            found.append(Evidence("records_end_after_peak", "boundary", end.rec, end.last, bearing=SUPPORTS,
                                  detail={"kind": end.kind, "after_peak_s": end.last.at - last.at}))
        for bridge in self.bridges.get(id(session), ()):
            linked, reason = self._linked_states(bridge, episode)
            states += linked
            if linked:
                cross.append(bridge.entry(observation="state_at_peak", combined=True))
            elif reason is not None:
                blocked_state.append(bridge.entry(observation="state_at_peak", combined=False, reason=reason))
            other_end = self.ends.get(id(bridge.other))
            if other_end is None:
                continue
            ended = bridge.last_record() or other_end.last          # where the records of the other session end
            apart, reason = bridge.place(last, ended)               # the end minus the last peak of the episode
            follows, why = None, reason
            if reason is None:      # and minus the last peak of its run, which lies on the clock of that peak
                follows, why = self._follows(apart, apart - (episode.run.last.at - last.at), bridge.error)
            facts = {} if apart is None else {"apart_s": round(apart, 6)}
            if follows:
                beside.append("linked_records_end_after_peak")
                found.append(Evidence(
                    "linked_records_end_after_peak", "boundary", ended, ended, bearing=SUPPORTS,
                    link=bridge.link, shift_s=last.at + apart - ended.at, time_error_s=bridge.error,
                    detail={"kind": other_end.kind, "after_peak_s": apart}))
                cross.append(bridge.entry(observation="records_end", combined=True, **facts))
            elif follows is None:
                blocked_end.append(bridge.entry(observation="records_end", combined=False, reason=why, **facts))
            else:
                cross.append(bridge.entry(observation="records_end", combined=False, reason=why, **facts))
        in_air = any(item.bearing == SUPPORTS for item in states)
        supports = ["acceleration_peak", *(["in_air_before_peak"] if in_air else []), *beside]
        opposes = sorted({item.detail["reading"] for item in states if item.bearing == OPPOSES})
        missing = []
        if not states:
            missing.append({"requirement": "flight_state_before_peak",
                            **({"not_combined": blocked_state} if blocked_state else {})})
        if not beside and blocked_end:      # what could stand beside the peak is in a session that is not placed
            missing.append({"requirement": "clock_relation", "for": "linked_records_end", "not_combined": blocked_end})
        if not beside and reasons == [GROUND_UNTOLD]:   # the ground followed, and nothing tells it from a landing
            missing.append({"requirement": "flight_phase_before_ground_contact"})
        cross += blocked_state + blocked_end
        unmet = [] if beside else ["observation_beside_the_peak"]
        if opposes:
            status, missing = NOT_MET, []
        elif missing:
            status = INSUFFICIENT
        else:
            status = CANDIDATE if beside else NOT_MET
        return Weighed(episode, status, supports, opposes, unmet, not_counted, missing, cross, [*found, *states])

    def _episode_row(self, group: list[Weighed]) -> Assessment:
        """The row of an episode, or of episodes that follow each other in one part of a run and read the same."""
        head, episode = group[0], group[0].episode
        if len(group) > 1:
            episode = Episode(episode.session, [peak for item in group for peak in item.episode.peaks], episode.run,
                              episode.part, len(group))
        session, first, last = episode.session, episode.first, episode.last
        detail = {"anchor": EPISODE, "episode": episode.facts(), "run": episode.run.facts(),
                  "supports": head.supports, "opposes": head.opposes, "unmet": head.unmet,
                  "not_counted": head.not_counted, "no_criterion": NO_CRITERION, "cross_source": group[-1].cross}
        if head.status == CANDIDATE:
            detail["occurrence"] = _occurrence(episode)
        return Assessment(
            session, IMPACT, head.status, first, last, missing=head.missing, detail=detail,
            evidence=[*self._peaks(episode, "acceleration_peak"), *head.evidence, *self._other_sensors(episode),
                      *self._height_around(session, first, last)])

    def _end_impact(self, end: RecordEnd) -> Assessment:
        """impact at the end of a session's records with no landing shown and no episode of its own before it."""
        session, rec = end.session, end.last
        evidence = [Evidence("last_record", "boundary", end.rec, end.last, bearing=SUPPORTS,
                             detail={"kind": end.kind, **({} if end.state is None else {"state": end.state})})]
        supports, opposes, missing, cross, occurrences = ["records_end_without_landing"], [], [], [], []
        series = [group for group in self.series.get(id(session), ())
                  if group.head.quantity == ACCELERATION and comparable(group.values[0][0], rec)]
        reasons = {}
        for group in series:
            reason = _unverified(group)
            if reason is not None:
                reasons[_sensor(group)] = reason
                evidence.append(Evidence("unverified_acceleration", "measurement_series", group.values[0][0],
                                         group.values[-1][0], series=group, bearing=CONTEXT,
                                         detail={"quantity": ACCELERATION, "reason": reason,
                                                 "samples": len(group.values)}))
                continue
            scale = G_PER_UNIT[group.head.unit]
            inside = [(r, m.value * scale) for r, _, _, m in group.values if 0.0 <= rec.at - r.at <= IMPACT_WINDOW_S]
            if inside:      # values up to the end, and none is a peak: an episode before the end has its own row
                opposes.append("no_acceleration_peak_before_end")
                evidence.append(Evidence(
                    "acceleration_before_end", "measurement_series", inside[0][0], inside[-1][0], series=group,
                    bearing=OPPOSES, detail={"quantity": ACCELERATION, "sensor": _sensor(group),
                                             "samples": len(inside), "max_g": round(max(g for _, g in inside), 6)}))
            else:           # a gap in the samples before the end is not read as a fall
                before = [r for r, _, _, _ in group.values if r.at <= rec.at]
                missing.append({"requirement": "sample_in_window", "quantity": ACCELERATION, "sensor": _sensor(group),
                                "last_before_end_s": rec.at - before[-1].at if before else None})
                evidence.append(Evidence("acceleration_series", "measurement_series", group.values[0][0],
                                         group.values[-1][0], series=group, bearing=CONTEXT,
                                         detail={"quantity": ACCELERATION, "samples": len(group.values)}))
        if not series:
            missing.append({"requirement": "measurement", "quantity": ACCELERATION})
        elif len(reasons) == len(series):
            missing.append({"requirement": "verified_measurement", "quantity": ACCELERATION, "reasons": reasons})
        for bridge in self.bridges.get(id(session), ()):
            found = self._linked_peaks(bridge, rec)
            evidence += found["evidence"]
            supports += found["supports"]
            opposes += found["opposes"]
            missing += found["missing"]
            cross += found["cross"]
            occurrences += found["occurrence"]
        evidence += self._height_around(session, rec, rec)
        opposes = sorted(set(opposes))
        if opposes:
            status, missing = NOT_MET, []
        elif "linked_acceleration_peak" in supports:
            status, missing = CANDIDATE, []
        else:
            status = INSUFFICIENT
        unmet = [] if "linked_acceleration_peak" in supports else ["acceleration_peak"]
        detail = {"anchor": RECORD_END_ANCHOR, "supports": supports, "opposes": opposes, "unmet": unmet,
                  "no_criterion": NO_CRITERION, "cross_source": cross}
        if status == CANDIDATE:         # the episode of the linked session the end stands beside
            detail["occurrence"] = occurrences[0]
        return Assessment(session, IMPACT, status, end.rec, end.last, missing=missing, detail=detail,
                          evidence=evidence)

    def _linked_peaks(self, bridge: Bridge, rec: Rec) -> dict:
        """What the acceleration series of the other session of a linked pair say of the window before the end of
        this session's records: an episode within it, values within it and no peak, or why neither is read."""
        found = {"evidence": [], "supports": [], "opposes": [], "missing": [], "cross": [], "occurrence": []}
        other = bridge.other
        verified = [group for group in self.series.get(id(other), ())
                    if group.head.quantity == ACCELERATION and _unverified(group) is None]
        if not verified:
            return found
        before, open_reasons, past = [], [], set()
        for episode in self.episodes[id(other)]:        # in time order on each clock
            if line_key(episode.last) in past:          # later than a peak that lies after the end
                continue
            apart, reason = bridge.place(rec, episode.last)         # the last peak of the episode minus the end
            follows, why = None, reason
            if reason is None:      # the last peak of its run lies on the clock of that peak
                follows, why = self._follows(-apart, -apart - (episode.run.last.at - episode.last.at), bridge.error)
                if apart - bridge.error > 0.0:
                    past.add(line_key(episode.last))
            if follows:
                states = self._state_before(other, episode.first)       # on the clock of the episode itself
                against = sorted({item.detail["reading"] for item in states if item.bearing == OPPOSES})
                before.append((episode, apart, states, against))
            elif follows is None:
                open_reasons.append(why)
        # an episode on the ground or at a landing is not what the end stands beside while another is in the air
        clear = [entry for entry in before if not entry[3]]
        for episode, apart, states, against in clear or before:
            shift = rec.at + apart - episode.last.at
            for item in self._peaks(episode, "linked_acceleration_peak"):
                item.link, item.shift_s, item.time_error_s = bridge.link, shift, bridge.error
                item.detail["before_end_s"] = -apart
                found["evidence"].append(item)
            for item in states:
                item.link, item.shift_s, item.time_error_s = bridge.link, shift, bridge.error
                found["evidence"].append(item)
            found["opposes"] += against
            found["cross"].append(bridge.entry(observation="acceleration_peak", combined=True,
                                               apart_s=round(-apart, 6), episode=episode.facts()))
        if clear:
            found["occurrence"].append(_occurrence(clear[-1][0]))
            found["cross"] += [bridge.entry(observation="acceleration_peak", combined=False, reason="not_in_the_air",
                                            readings=against, apart_s=round(-apart, 6), episode=episode.facts())
                               for episode, apart, _, against in before if against]
        if before:
            found["supports"].append("linked_acceleration_peak")
            return found
        if open_reasons:
            reason = open_reasons[0]
        else:       # no episode can lie in the window: are there values in it for every shift within the error?
            reason = "no_sample_in_window"
            for group in verified:
                scale = G_PER_UNIT[group.head.unit]
                inside, failed = [], None
                why = bridge.place(rec, group.values[0][0])[1]
                if why is not None and why != "outside_measured_span":      # not measured, or another clock
                    reason = why
                    continue
                for r, _, _, m in group.values:
                    apart, why = bridge.place(rec, r)
                    if why is not None:     # outside the times the relation was measured over
                        failed = why
                    elif -IMPACT_WINDOW_S + bridge.error <= apart <= -bridge.error:
                        inside.append((r, m.value * scale))
                if inside:      # a value of the threshold here is of a run that goes on after the end
                    highest = max(g for _, g in inside)
                    found["opposes"].append("linked_peaks_go_on_after_end" if highest >= IMPACT_MIN_G
                                            else "no_linked_acceleration_peak_before_end")
                    found["evidence"].append(Evidence(
                        "linked_acceleration_before_end", "measurement_series", inside[0][0], inside[-1][0],
                        series=group, bearing=OPPOSES, link=bridge.link,
                        shift_s=rec.at + bridge.place(rec, inside[0][0])[0] - inside[0][0].at,
                        time_error_s=bridge.error,
                        detail={"quantity": ACCELERATION, "sensor": _sensor(group), "samples": len(inside),
                                "max_g": round(highest, 6)}))
                elif bridge.error * 2 > IMPACT_WINDOW_S:
                    reason = "time_error_exceeds_window"
                elif failed is not None and reason == "no_sample_in_window":
                    reason = failed
            if found["opposes"]:
                found["cross"].append(bridge.entry(observation="acceleration_series", combined=True))
                return found
        entry = bridge.entry(observation="acceleration_series", combined=False, reason=reason)
        found["cross"].append(entry)
        requirement = "sample_in_window" if reason == "no_sample_in_window" else "clock_relation"
        found["missing"].append({"requirement": requirement, "for": "linked_acceleration", "not_combined": [entry]})
        return found


def _readings(found: Counter) -> dict:
    """samples, neutral, non_neutral and unknown of control input samples counted by their reading."""
    unknown = sum(count for name, count in found.items() if name not in (NEUTRAL, NON_NEUTRAL))
    return {"samples": sum(found.values()), "neutral": found[NEUTRAL], "non_neutral": found[NON_NEUTRAL],
            "unknown": unknown}


def _occurrence(episode: Episode) -> dict:
    """What a candidate is of: the episode, by its session and the records of its first and last peak. The rows of
    a linked pair that describe one occurrence carry the same."""
    return {"session_id": episode.session.session_id, "first_record_id": episode.first.record_id,
            "last_record_id": episode.last.record_id}


def _with(evidence: Evidence, **detail) -> Evidence:
    evidence.detail = {**(evidence.detail or {}), **detail}
    return evidence


def _bear(evidence: Evidence, bearing: str) -> Evidence:
    evidence.bearing = bearing
    return evidence


def assess(sessions: list[Session], events: list[Event], parts: list[ControlPart], series: list[Series],
           intervals: list[WarningInterval], links: list[Link]) -> list[Assessment]:
    """The assessments of every session (see the rules above)."""
    return Assessor(sessions, events, parts, series, intervals, links).assess()
