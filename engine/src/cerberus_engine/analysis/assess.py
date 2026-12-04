"""Step 10: what the observations of a session establish together, and what they cannot (issue #179).

The steps before keep each observation by itself: the intervals of a state, the readings of control input, the
warning intervals, the measurement series, the boundaries of a session. An assessment puts those of one session
together under one rule that is the same for every aircraft and says one of three things:

    observed       a flow of observations that the records establish, such as a mode that was left and entered
                   again. It is a statement about what was recorded and reported, not about what happened physically
    candidate      the conditions of a rule for an event are met: the event may have happened. It is not confirmed
    insufficient   the rule could not be applied because something it requires is missing. missing_requirements
                   names what, and the evidence names the observations that are there

A rule that is not met gives no row: nothing is said, and no event is made to fit. The rules, what each requires,
what parts it and what it does not say are in docs/contracts/analysis-assessments.md. A rule reads the common
meaning of a state (semantic_key, events.py), the readings of control input and the measurement series (observations
.py), the boundaries of step 3 and the warning intervals; it reads no label of a codebook, no manufacturer code and
no threshold fitted to a case. A criterion that the spec does not define is not made up: the rule that would need
it is reported as insufficient.

Putting observations together. Evidence stands beside the anchor of an assessment only when their times compare:
the same source (records.source_key) and the same timeline and clock (events.line_key), in the same session. Nothing
is combined because two times are close. The observations of a linked session are not combined: the error of the
clock offset of a link is not measured (step 3), so no order between the two is established; the assessment says so
in limits. What lies between the last record of one state value and the first record of the next is kept apart as
a transition zone, where the state is not known:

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
    impact                          candidate, never met: the spec defines no criterion for a change of
                                    acceleration, attitude or height, and the engine fits none. Where a session's
                                    records end with no landing shown (record_end.without_landing, or a flight
                                    phase reported under record_end.flight_phase) it is insufficient: it names the
                                    criterion and each series it would need that is not there, with those that
                                    are. One record's value, or a record that ends, is no impact
"""

from collections import Counter
from dataclasses import dataclass, field

from .events import STATE, STATE_GAP_S, STREAM_END, Event, WarningInterval, line_key
from .links import LINKED, Link
from .observations import NEUTRAL, NON_NEUTRAL, ControlPart, Series
from .records import Rec, source_key
from .sessions import Session

RULE_VERSION = "0.2.0"       # 0.2.0: record_end.flight_phase, impact 2 (#181)
OBSERVED, CANDIDATE, INSUFFICIENT = "observed", "candidate", "insufficient"
MODE_REENTRY, INPUT_WHILE_LEFT, TARGET_LOST, RECORD_END, RECORD_PHASE, IMPACT = (
    "mode.reentry", "control.input_while_mode_left", "tracking.target_lost", "record_end.without_landing",
    "record_end.flight_phase", "impact")
RULES = {MODE_REENTRY: "1", INPUT_WHILE_LEFT: "1", TARGET_LOST: "1", RECORD_END: "1", RECORD_PHASE: "1", IMPACT: "2"}
MODE_COLUMNS = ("flight_mode", "flight_task")
TRACKING_COLUMNS = ("tracking_state", "target_detection_state")
MODE, PHASE = "flight.mode.", "flight.phase."
PRESENT, ABSENT = "tracking.target_present", "tracking.target_absent"
PHASE_COLUMNS = ("flight_state", "flight_substate")
FLIGHT_PHASES = ("flight.phase.takeoff", "flight.phase.airborne")
LANDING_PHASES = ("flight.phase.landing", "flight.phase.landed", "flight.phase.ground")
# how record_end.flight_phase reads the end of a session's records
IN_FLIGHT, LANDING_REPORTED, BEFORE_FLIGHT = "in_flight_phase", "landing_reported", "before_flight"
IMPACT_QUANTITIES = ("acceleration_norm", "height")     # the series a criterion for an impact would be held against
RESET = "reset"
LEAVING, AWAY, ENTERING = "leaving", "away", "entering"
# what an assessment does not say, by rule
LIMITS = {
    MODE_REENTRY: ["reported_mode_only", "no_statement_on_a_target", "no_statement_on_an_operator"],
    INPUT_WHILE_LEFT: ["recorded_value_outside_the_neutral_band", "no_statement_on_an_operator"],
    TARGET_LOST: ["tracker_report_only", "no_identity_of_a_target"],
    RECORD_END: ["end_of_record_not_end_of_flight", "no_impact_judged"],
    RECORD_PHASE: ["end_of_record_not_end_of_flight", "reported_phase_only", "no_impact_judged"],
    IMPACT: ["no_criterion_in_the_spec"],
}
NOT_COMBINED = "linked_session_not_combined"        # limit of an assessment whose session has a linked pair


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

    def assess(self) -> list[Assessment]:
        found: list[Assessment] = []
        for session in self.sessions:
            made = [*self._modes(session), *self._targets(session), *self._record_end(session)]
            for item in made:
                item.limits = [*LIMITS[item.rule_id], *([NOT_COMBINED] if id(session) in self.linked else [])]
            found += made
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
        return [ended, self._impact(session, end.rec, last_record, measured)]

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
            return [ended, self._impact(session, end.rec, last_record, measured)]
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

    @staticmethod
    def _impact(session: Session, rec: Rec, last_record: Evidence, measured: list[Evidence]) -> Assessment:
        """impact, which no criterion defines: what is missing to judge one at the end of a session's records."""
        there = sorted({item.series.head.quantity for item in measured})
        return Assessment(
            session, IMPACT, INSUFFICIENT, rec, rec,
            missing=[{"requirement": "criterion", "of": ["acceleration", "attitude", "height"]},
                     *({"requirement": "measurement", "quantity": quantity} for quantity in IMPACT_QUANTITIES
                       if quantity not in there)],
            detail={"series": there}, evidence=[last_record, *measured])

def _readings(found: Counter) -> dict:
    """samples, neutral, non_neutral and unknown of control input samples counted by their reading."""
    unknown = sum(count for name, count in found.items() if name not in (NEUTRAL, NON_NEUTRAL))
    return {"samples": sum(found.values()), "neutral": found[NEUTRAL], "non_neutral": found[NON_NEUTRAL],
            "unknown": unknown}


def _with(evidence: Evidence, **detail) -> Evidence:
    evidence.detail = {**(evidence.detail or {}), **detail}
    return evidence


def assess(sessions: list[Session], events: list[Event], parts: list[ControlPart], series: list[Series],
           intervals: list[WarningInterval], links: list[Link]) -> list[Assessment]:
    """The assessments of every session (see the rules above)."""
    return Assessor(sessions, events, parts, series, intervals, links).assess()
