"""Step 4: event chains, step 5: who asked for and who carried out each action, step 7: the course of each action.

Every rule reads the events of step 4 and the sessions, links and tracks of steps 3 and 6; nothing a manufacturer
writes is interpreted, and the same rule holds for every aircraft.

Sessions. An event belongs to the session of its record. An event of a record outside every session belongs to
the nearest session of the same source (records.source_key: Evidence input, platform and plugin) whose span, widened by EVENT_ATTACH_S on both sides, holds its time, or
that has records of the same file (the same log of the app or the aircraft): a command written on the ground
before or after a flight is not lost. An event far from every session of its file and its source has none.

Clocks. Two times compare only on one clock: records of one Evidence input whose times come from COMMON time bases
of one clock (value_basis.uncertainty_json clock.id, else the basis_key itself). An app log and a camera log of one
phone keep two clocks; an aircraft and a phone too, which the clock offset of their link (step 1) brings together.
A clock that follows another within bounds (clock.follows, offset_min_s, offset_max_s: it reads the other plus an
offset between the two) places its times on the other clock as a range.

Chains. An action is one chain of events:

    request   a request, and what answers and follows it
    execute   an action a source reports (control.flight_action) that no request took
    capture   a media start, with its end

Inside one session the steps of a request are found in this order of grounds, the strongest first; matched_by names
the ground:

    request_id  equal link_key (control.link_key) anywhere in the session
    function    a reply within REPLY_WINDOW_S after the request, or a step within STEP_WINDOW_S after it and before
                the next request, that names the same function (as its function name or as the value of a field
                of its JSON object), or whose JSON object has a field of the same name and value as the request
                parameters, or whose function name or value equals the parameters of the request when they are one
                word (a JSON string that is no number)
    order       the reply is the only one between the request and the next request, within REPLY_WINDOW_S, on the
                clock of the request
    time        the first change of each state stream and the first action of each action stream within
                STEP_WINDOW_S after the request and before the next request

A step found by time is accepted, as a step of the request, when it is on the clock of the request and no other
request lies within STEP_WINDOW_S before it; otherwise it stays a candidate. time_ground records both. A step on a
clock that follows the request's clock is accepted when every time of its range lies in the window, before the
next request, with no other request within STEP_WINDOW_S before any of them (time_ground.clock_bound). Another
request does not count when it already has its execution in the same stream before the step (an accepted step, or
one found by request_id or function): the step is no longer the first change after it. A request
whose execution is found by request_id or function takes no step by time that is not accepted: the execution is
shown, and a change of another stream at that time is no part of it.

Across a linked pair of sessions (step 3, state linked) a request of the device session is joined to the aircraft
session: a request the aircraft recorded (the aircraft received it), a reply, a state change or an action there.

    request_id  equal link_key, at any time. A step an aircraft request took by time goes to the device request
                with its link_key.
    function    with a clock offset: within STEP_WINDOW_S after the request on the aircraft clock (device time +
                offset_s), the same function or a shared parameter field
    order       without a clock offset: the k-th request of a function name on the device and the k-th request of
                that name recorded by the aircraft, when both sides have as many
    time        with a clock offset: the first change of each aircraft stream within STEP_WINDOW_S after the request
                and before the next device request. The two clocks differ by the offset's error, so such a step is
                never accepted, and it is not taken when the execution is found by request_id or function.

A joined chain is an action of the aircraft session with link_id the link; its times are on the aircraft clock, and
device events have no place on it without an offset.

A capture of the aircraft session of a linked pair with an offset is the execution of a device request when the
request's execution (step 7, on the aircraft clock) starts within the capture and the two spans share more than half
of each: two records of one recording, whose starts may come in either order on the two clocks. It is matched by
time and accepted, time_ground.span gives the spans, link_keys.span names the ground. A request or a capture in two
such pairs stays as it is.

The reply of a request is the one reply its strongest ground finds; two or more on that ground are candidates, and
so are the replies in its window that no request took once every request has had its turn.
A capture start is ended by its own media end, by a media end with the same media_id or file_name (function), or
by the only end between it and the next start (order); two or more such ends are candidates.

    linked    every step was found by request_id, function or order, or by time and accepted
    pending   a step found by time was not accepted, or there are candidates (candidates lists them)
    unlinked  the chain has its first event only

Verdicts (step 5). The request stage and the execution stage are judged apart.

    request_verdict   user_request when a request has a reply, or a request recorded by the aircraft, found by
                      request_id, function or order, or a state change or action that holds as for execute_verdict:
                      either shows that the request reached the aircraft. Otherwise undetermined.
    execute_verdict   user_request when the request stage is user_request, no reply is a reject, and a state
                      change or action follows by request_id, function or order, or by time and accepted;
                      otherwise undetermined. A step found by time that was not accepted is kept in the chain
                      and judges nothing. An accepted step by time is attributed by its time, its clock and its
                      being the only candidate, not by what it does: on one clock, as the first change after the
                      only request before it, a state that the request's function has nothing to do with is
                      taken too. The verdict names whom the execution is attributed to under this rule; it does
                      not say that the command succeeded (issue #152 took back the limit of issue #101).
    aircraft_internal is not given: COMMON has no column for an internal reason of the aircraft, and an action
                      without a request is not taken for one.

An action without a request (execute, capture) is undetermined at both stages: a missing command record does not
show that nobody asked. confirmed_facts lists the events of each stage and the stretches of control input
during the execution; missing_links lists the stages that are missing and why.

Acquisition (step 0, step 3). What an action shows is bounded by the sides its session has: both for a session of a
linked pair, else the session's own side (aircraft_only, device_only), or none when its platform is not confirmed.

    both            as above
    aircraft_only   a request the aircraft recorded is what it received (step receive). Who sent it is not on record,
                    so both stages are undetermined and the request stage is missing: device_not_acquired when the
                    plugin has no device records, no_linked_device_session when the session is not linked to one.
                    The chain, its course and the aircraft's own steps are kept.
    device_only     a state change, an action or a capture the device recorded is what it received of the aircraft
                    (step status_report). The verdicts keep to what the device received, its replies and status
                    reports; the aircraft's own execution stage is missing (aircraft_not_acquired, or
                    no_linked_aircraft_session), and what is missing of the status reports is given as status_report.
    none            both stages are undetermined; the request stage is missing (platform_unconfirmed).

Course (step 7). The execution starts at the first state change or action of the chain that holds as in step 5
(found by request_id, function or order, or by time and accepted; the action itself for an execute chain, the media
start for a capture). A request chain without one has no execution: accepting a request does not show that it was
carried out, and a step found by time alone that was not accepted does not either. The execution ends at the earliest of

    capture_end   the end of the media, of a capture chain or of a capture a request chain took
    function_end  the next value of the state stream that started the execution, or its last record when the
                  stream stops, or when a value written over and over falls silent for more than STATE_GAP_S
                  before the next value; the next action of the same action stream; the next request with the
                  same function name
    flight_end    the first landing or motor stop of the session after the start. Not when the execution starts
                  with a state the request names (request_id or function) and that state is seen to end, nor for a
                  capture with an end, alone or held by a request chain: the state or the media shows how long the
                  function ran (a camera records on after a landing).

and, when none of those is seen, at position_end (the last track record of the session after the start) or
last_record (the last record of the session). movement measures the session's track between the two times: the
path along the track (within its segments), the straight distance and the height change (heights of the track's
origin, issue #87; a point's own or the one step 6 takes from a height record, issue #148). position_gap is 1 when the track has a break in the execution or leaves more than MAX_GAP_S of it
without a record, also when it has no record there at all.

Clocks of the course. The execution span is on UTC (the action's clock, moved by the clock offset of a linked
pair). A stretch of control input joins it only when both its first and its last record have a UTC time; a
stretch on a relative clock has no relation to the span that is checked here, so it stays an event and is not
taken as a fact of the execution (issue #85). Movement likewise reads only track records with a UTC
time: a track on a relative clock gives no movement and position_gap 1.
"""

import json
from dataclasses import dataclass, field

from .acquisition import (AIRCRAFT_NOT_ACQUIRED, AIRCRAFT_ONLY, BOTH, DEVICE_NOT_ACQUIRED, DEVICE_ONLY,
                          PLATFORM_UNCONFIRMED)
from .events import CAPTURE, EXECUTE, INPUT, REPLY, REQUEST, STATE, STATE_GAP_S, Event, shared
from .links import LINKED as LINK_LINKED
from .links import Link, distance_m
from .records import Rec, order_key, source_key
from .sessions import Session
from .track import MAX_GAP_S, Track, point_height

RULE_VERSION = "0.12.0"
NO_LINKED_DEVICE, NO_LINKED_AIRCRAFT = "no_linked_device_session", "no_linked_aircraft_session"
STATUS_REPORT = "status_report"
EVENT_ATTACH_S = 5.0
REPLY_WINDOW_S = 5.0
STEP_WINDOW_S = 5.0
LINKED, PENDING, UNLINKED = "linked", "pending", "unlinked"
USER_REQUEST, AIRCRAFT_INTERNAL, UNDETERMINED = "user_request", "aircraft_internal", "undetermined"
BY_REQUEST_ID, BY_FUNCTION, BY_ORDER, BY_TIME = "request_id", "function", "order", "time"
CAPTURE_END, FUNCTION_END, FLIGHT_END, POSITION_END, LAST_RECORD = (
    "capture_end", "function_end", "flight_end", "position_end", "last_record")
STEP_OF = {REQUEST: "request", REPLY: "receive", STATE: "state_change", EXECUTE: "execute", CAPTURE: "execute"}
FLIGHT_ENDS = ("landing", "motor_stop")


@dataclass(slots=True, eq=False)
class Action:
    session: Session                            # the session whose clock the action's times are on
    anchor: Event
    chain: str                                  # request, execute or capture
    events: list[Event] = field(default_factory=list)
    link: Link | None = None                    # a chain joined across a linked pair
    other: Session | None = None                # the device session of such a chain
    link_state: str = UNLINKED
    link_keys: dict = field(default_factory=dict)
    candidates: list[tuple[str, list[Event]]] = field(default_factory=list)
    request_verdict: str = UNDETERMINED
    execute_verdict: str = UNDETERMINED
    missing: list[dict] = field(default_factory=list)
    exec_from: float | None = None
    exec_to: float | None = None
    end_kind: str | None = None
    movement: dict | None = None
    position_gap: int | None = None
    inputs: list[tuple[Event, float]] = field(default_factory=list)
    action_id: int | None = None

    @property
    def function_name(self) -> str | None:
        return self.anchor.function_name

    def shift(self, session: object) -> float | None:
        """What turns a time of a session into a time on the action's clock; None when there is no such thing."""
        if session is self.session:
            return 0.0
        if self.link is not None and session is self.other and self.link.offset_s is not None:
            return self.link.offset_s
        return None

    def at(self, event: Event) -> float | None:
        shift = self.shift(event.session)
        return None if shift is None or event.utc_s is None else event.utc_s + shift

    def add(self, event: Event, matched_by: str | None) -> None:
        event.action, event.matched_by = self, matched_by
        self.events.append(event)

    def facts(self) -> dict:
        """confirmed_facts: the events of each stage, and the control input during the execution."""
        stages: dict[str, list] = {}
        for event in self.events:
            stages.setdefault(event.step, []).append(self._fact(event))
        if self.inputs:
            stages["control_input"] = [{"event_id": e.event_id, "record_id": e.rec.record_id, "utc_s": e.utc_s,
                                        "until_utc_s": e.until.when, "platform": e.rec.platform}
                                       for e, _ in self.inputs]
        return stages

    def _fact(self, event: Event) -> dict:
        fact = {"event_id": event.event_id, "record_id": event.rec.record_id, "utc_s": event.utc_s,
                "event_type": event.event_type, "platform": event.rec.platform}
        if event.session is not self.session and self.at(event) is not None:
            fact["action_clock_s"] = self.at(event)
        for name in ("matched_by", "function_name", "state_item", "value", "accepted", "time_ground"):
            value = getattr(event, name)
            if value is not None:
                fact[name] = value
        return fact


def _same_function(request: Event, other: Event) -> dict | None:
    """The function name, the parameter fields or the one-word parameter a request and another event share."""
    return shared(request, other.function_name, other.value, other.params)


def _shown(action: Action) -> bool:
    """The execution is found by request_id or function."""
    return any(e.kind in (STATE, EXECUTE) and e.matched_by in (BY_REQUEST_ID, BY_FUNCTION) for e in action.events)


def _same_clock(a: Rec, b: Rec) -> bool:
    return a.clock is not None and a.clock == b.clock


def _on_clock(rec: Rec, of: Rec, bounds: dict) -> tuple[float, float] | None:
    """Where the time of rec lies on the clock of `of`: (earliest, latest). The same clock gives the time itself;
    a clock that follows the other within known bounds (value_basis.uncertainty_json.clock) gives the range the
    bounds leave; any other pair of clocks gives None."""
    if rec.when is None:
        return None
    if _same_clock(rec, of):
        return rec.when, rec.when
    bound = bounds.get(rec.clock)
    if bound is not None and of.clock is not None and bound[0] == of.clock:     # rec's clock = of's + offset
        return rec.when - bound[2], rec.when - bound[1]
    bound = bounds.get(of.clock)
    if bound is not None and rec.clock is not None and bound[0] == rec.clock:   # of's clock = rec's + offset
        return rec.when + bound[1], rec.when + bound[2]
    return None


def _session_of(events: list[Event], sessions: list[Session]) -> None:
    member = {id(rec): session for session in sessions for rec in session.members}
    by_source: dict[tuple, list[Session]] = {}
    files: dict[int, set] = {}
    for session in sessions:
        if session.lo is not None:
            by_source.setdefault(session.source, []).append(session)
            files[id(session)] = {rec.file_ref for rec in session.members if rec.file_ref is not None}
    for event in events:
        event.session = member.get(id(event.rec))
        if event.session is None and event.utc_s is not None:
            near = []
            for session in by_source.get(source_key(event.rec), []):
                if (session.lo - EVENT_ATTACH_S <= event.utc_s <= session.hi + EVENT_ATTACH_S
                        or event.rec.file_ref in files[id(session)]):
                    near.append((max(session.lo - event.utc_s, event.utc_s - session.hi, 0.0), session.lo, session))
            if near:
                event.session = min(near, key=lambda item: item[:2])[2]


def _sorted(events: list[Event]) -> list[Event]:
    return sorted(events, key=lambda e: (e.utc_s is None, e.utc_s or 0.0, e.rec.file_ref, order_key(e.rec)))


def _chain_requests(session: Session, events: list[Event], bounds: dict) -> list[Action]:
    """Request chains inside one session."""
    taken: set[int] = set()
    actions = []
    requests = [e for e in events if e.kind == REQUEST]
    timed_requests = [e for e in requests if e.utc_s is not None]
    replies = [e for e in events if e.kind == REPLY]
    steps = [e for e in events if e.kind in (STATE, EXECUTE)]
    chains: dict[int, Action] = {}

    # request_id: events with the link_key of a request, anywhere in the session
    for request in requests:
        if id(request) in taken:
            continue
        action = Action(session, request, "request")
        action.add(request, None)
        taken.add(id(request))
        chains[id(request)] = action
        actions.append(action)
        if request.link_key is None:
            continue
        for other in events:
            if id(other) not in taken and other.link_key == request.link_key and other.kind in (REQUEST, REPLY,
                                                                                                STATE, EXECUTE):
                action.add(other, BY_REQUEST_ID)
                taken.add(id(other))
                action.link_keys["request_id"] = request.link_key

    def next_request(request: Event) -> float | None:
        later = [e.utc_s for e in timed_requests if e is not request and e.utc_s > request.utc_s]
        return min(later) if later else None

    def has_reply(action: Action) -> bool:
        return any(e.kind == REPLY for e in action.events)

    def window(request: Event) -> list[Event]:
        return [e for e in replies if id(e) not in taken and e.utc_s is not None
                and request.utc_s <= e.utc_s <= request.utc_s + REPLY_WINDOW_S]

    # function, then order, for the reply of each timed request
    for request in timed_requests:
        action = chains[id(request)]
        if has_reply(action):
            continue
        same = [(e, _same_function(request, e)) for e in window(request)]
        same = [(e, key) for e, key in same if key is not None]
        if len(same) == 1:
            action.add(same[0][0], BY_FUNCTION)
            taken.add(id(same[0][0]))
            action.link_keys.update(same[0][1])
        elif len(same) > 1:
            action.candidates.append(("receive", [e for e, _ in same]))
    for request in timed_requests:
        action = chains[id(request)]
        if has_reply(action) or action.candidates:
            continue
        until = next_request(request)
        found = window(request)
        before_next = [e for e in found if until is None or e.utc_s < until]
        if len(before_next) == 1 and _same_clock(request.rec, before_next[0].rec):
            action.add(before_next[0], BY_ORDER)
            taken.add(id(before_next[0]))
            action.link_keys["order"] = "reply_after_request"
    # what is left in the window, once every request has had its reply, is a candidate
    for request in timed_requests:
        action = chains[id(request)]
        if not has_reply(action) and not action.candidates and window(request):
            action.candidates.append(("receive", window(request)))

    # state changes and actions after each timed request
    def placed(request: Event, step: Event) -> tuple[float, float]:
        """The step's time on the request's clock, as a range; a clock that does not compare keeps its own time."""
        return _on_clock(step.rec, request.rec, bounds) or (step.utc_s, step.utc_s)

    def settled(other: Event, step: Event) -> bool:
        """The other request already has its execution in the step's stream, before the step: a later value of
        that stream is no longer its first one, so it does not compete for the step."""
        return any(e.kind in (STATE, EXECUTE) and e.stream == step.stream and e.utc_s is not None
                   and e.utc_s <= step.utc_s and (e.accepted or e.matched_by in (BY_REQUEST_ID, BY_FUNCTION))
                   for e in chains[id(other)].events)

    for request in timed_requests:
        action = chains[id(request)]
        until = next_request(request)
        first: dict[tuple, Event] = {}
        for step in steps:
            if id(step) in taken or step.utc_s is None or step.stream in first:
                continue
            low, high = placed(request, step)
            if high >= request.utc_s and low <= request.utc_s + STEP_WINDOW_S and (until is None or low < until):
                first[step.stream] = step
        by_time = []
        for step in first.values():
            key = _same_function(request, step)
            if key is not None:
                action.add(step, BY_FUNCTION)
                action.link_keys.update(key)
                taken.add(id(step))
            else:
                by_time.append(step)
        shown = _shown(action)
        for step in by_time:
            same = _same_clock(request.rec, step.rec)
            on_clock = _on_clock(step.rec, request.rec, bounds)
            low, high = on_clock or (step.utc_s, step.utc_s)
            # every time the clock bound leaves is in the window, before the next request
            inside = on_clock is not None and request.utc_s <= low and high <= request.utc_s + STEP_WINDOW_S and (
                until is None or high < until)
            sole = sum(1 for e in timed_requests if low - STEP_WINDOW_S <= e.utc_s <= high
                       and (e is request or not settled(e, step))) == 1
            if shown and not (inside and sole):
                continue                    # the execution is shown; the step stays free for a later request
            action.add(step, BY_TIME)
            step.time_ground = {"same_clock": same, "sole_request": sole}
            if on_clock is not None and not same:
                step.time_ground["clock_bound"] = {"earliest_s": round(low, 3), "latest_s": round(high, 3),
                                                   "inside": inside}
            step.accepted = inside and sole
            taken.add(id(step))
    return actions


def _join_pair(link: Link, actions: list[Action], events_of: dict[int, list[Event]]) -> None:
    """Join the request chains of a device session with what its linked aircraft session recorded."""
    aircraft, device = link.aircraft, link.device
    offset = link.offset_s
    on_device = sorted((a for a in actions if a.session is device and a.chain == "request"),
                       key=lambda a: (a.anchor.utc_s is None, a.anchor.utc_s or 0.0))
    on_aircraft = [a for a in actions if a.session is aircraft and a.chain == "request"]
    loose = [e for e in events_of.get(id(aircraft), []) if e.action is None and e.kind in (REPLY, STATE, EXECUTE)]
    joined: set[int] = set()

    def bind(action: Action) -> None:
        if action.link is None:
            action.link, action.other, action.session = link, device, aircraft

    def merge(action: Action, recorded: Action, matched_by: str, keys: dict) -> None:
        bind(action)
        for event in recorded.events:
            event.action = action
            action.events.append(event)
        recorded.anchor.matched_by = matched_by
        action.candidates.extend(recorded.candidates)
        for name, value in recorded.link_keys.items():
            action.link_keys.setdefault(f"aircraft_{name}", value)
        action.link_keys.update(keys)
        joined.add(id(recorded))

    _join_keys(on_device, on_aircraft, events_of.get(id(aircraft), []), bind, merge, joined)
    loose = [e for e in loose if e.action is None]
    if offset is None:
        _join_order(on_device, on_aircraft, merge, joined)
    else:
        _join_window(on_device, on_aircraft, loose, offset, bind, merge, joined)
    actions[:] = [a for a in actions if id(a) not in joined]


def _join_keys(on_device, on_aircraft, recorded_events, bind, merge, joined) -> None:
    """request_id across a linked pair. A step an aircraft request took by time only goes to the device request
    whose link_key it carries: an equal link_key is the stronger ground."""
    for action in on_device:
        key = action.anchor.link_key
        if key is None:
            continue
        for recorded in on_aircraft:
            if id(recorded) not in joined and recorded.anchor.link_key == key:
                merge(action, recorded, BY_REQUEST_ID, {"request_id": key})
        for event in recorded_events:
            if event.link_key != key or event.kind not in (REPLY, STATE, EXECUTE) or event.action is action:
                continue
            if event.action is not None:
                if event.matched_by != BY_TIME or event.action.chain != "request":
                    continue
                event.action.events.remove(event)
                event.time_ground = event.accepted = None
            bind(action)
            action.add(event, BY_REQUEST_ID)
            action.link_keys["request_id"] = key


def _join_order(on_device, on_aircraft, merge, joined) -> None:
    """Without a clock offset: the k-th request of a function name on both sides, when both have as many."""
    names = {a.anchor.function_name for a in on_device if a.anchor.function_name is not None and a.link is None}
    for name in sorted(names):
        mine = [a for a in on_device if a.anchor.function_name == name and a.link is None]
        theirs = sorted((a for a in on_aircraft if id(a) not in joined and a.anchor.function_name == name),
                        key=lambda a: (a.anchor.utc_s is None, a.anchor.utc_s or 0.0))
        if len(mine) == len(theirs):
            for rank, (action, recorded) in enumerate(zip(mine, theirs)):
                merge(action, recorded, BY_ORDER, {"function_name": name, "order": rank})


def _join_window(on_device, on_aircraft, loose, offset, bind, merge, joined) -> None:
    """With a clock offset: function and time within STEP_WINDOW_S after the request on the aircraft clock."""
    timed = [a for a in on_device if a.anchor.utc_s is not None]
    for index, action in enumerate(timed):
        lo = action.anchor.utc_s + offset
        hi = lo + STEP_WINDOW_S
        until = timed[index + 1].anchor.utc_s + offset if index + 1 < len(timed) else None
        recorded = [a for a in on_aircraft if id(a) not in joined and a.anchor.utc_s is not None
                    and lo <= a.anchor.utc_s <= hi and _same_function(action.anchor, a.anchor) is not None]
        if len(recorded) == 1:
            merge(action, recorded[0], BY_FUNCTION, _same_function(action.anchor, recorded[0].anchor))
        elif len(recorded) > 1:
            action.candidates.append(("receive", [a.anchor for a in recorded]))
        near = [e for e in loose if e.action is None and e.utc_s is not None and lo <= e.utc_s <= hi
                and (until is None or e.utc_s < until)]
        answers = [e for e in near if e.kind == REPLY and _same_function(action.anchor, e) is not None]
        if len(answers) == 1:
            bind(action)
            action.add(answers[0], BY_FUNCTION)
            action.link_keys.update(_same_function(action.anchor, answers[0]))
        elif len(answers) > 1:
            action.candidates.append(("receive", answers))
        first: dict[tuple, Event] = {}
        for event in _sorted(near):
            if event.kind in (STATE, EXECUTE) and event.stream not in first:
                first[event.stream] = event
        by_time = []
        for event in first.values():
            key = _same_function(action.anchor, event)
            if key is not None:
                bind(action)
                action.add(event, BY_FUNCTION)
                action.link_keys.update(key)
            else:
                by_time.append(event)
        if _shown(action):
            continue                        # never accepted across the pair, so no part of a shown execution
        for event in by_time:
            bind(action)
            action.add(event, BY_TIME)
            event.time_ground, event.accepted = {"other_session": True}, False


def _chain_executes(session: Session, events: list[Event]) -> list[Action]:
    actions = []
    for event in events:
        if event.kind == EXECUTE and event.action is None:
            action = Action(session, event, "execute")
            action.add(event, None)
            actions.append(action)
    return actions


def _chain_captures(session: Session, events: list[Event]) -> list[Action]:
    captures = [e for e in events if e.kind == CAPTURE and e.action is None]
    starts = [e for e in captures if e.capture_start is not None]
    ends = [e for e in captures if e.capture_start is None and e.capture_end is not None]
    taken: set[int] = set()
    actions = []
    for index, start in enumerate(starts):
        action = Action(session, start, "capture")
        action.add(start, None)
        actions.append(action)
        if start.capture_end is not None:
            continue
        same = [e for e in ends if id(e) not in taken and start.media_key is not None and e.media_key == start.media_key]
        if len(same) == 1:
            action.add(same[0], BY_FUNCTION)
            taken.add(id(same[0]))
            action.link_keys["media_key"] = start.media_key
            continue
        following = starts[index + 1].capture_start if index + 1 < len(starts) else None
        after = [e for e in ends if id(e) not in taken and e.capture_end >= start.capture_start
                 and (following is None or e.capture_end < following)]
        if len(after) == 1:
            action.add(after[0], BY_ORDER)
            taken.add(id(after[0]))
            action.link_keys["order"] = "end_after_start"
        elif after:
            action.candidates.append(("execute", after))
    return actions


def _counts(event: Event) -> bool:
    """A step that holds: found by request_id, function or order, or by time and accepted."""
    return event.matched_by in (BY_REQUEST_ID, BY_FUNCTION, BY_ORDER) or (
        event.matched_by == BY_TIME and bool(event.accepted))


def _link_state(action: Action) -> str:
    if action.candidates or any(not _counts(e) for e in action.events if e is not action.anchor):
        return PENDING
    return LINKED if len(action.events) > 1 else UNLINKED


def _judge(action: Action) -> None:
    """Step 5."""
    if action.chain != "request":
        action.request_verdict = action.execute_verdict = UNDETERMINED
        action.missing.append({"step": "request", "reason": "no_request_record"})
        action.missing.append({"step": "internal_reason", "reason": "no_common_column"})
        return
    received = [e for e in action.events if e is not action.anchor and e.kind in (REPLY, REQUEST) and _counts(e)]
    executed = [e for e in action.events if e is not action.anchor and e.kind in (STATE, EXECUTE, CAPTURE)]
    carried = [e for e in executed if _counts(e)]       # a step by time judges when it was accepted (issue #152)
    if not received:
        action.missing.append({"step": "receive", "reason": "candidates" if action.candidates else "no_reply"})
    if not received and not carried:
        action.request_verdict = action.execute_verdict = UNDETERMINED
        action.missing.append({"step": "execute", "reason": "time_only" if executed else "no_execution_record"})
        return
    # a reply, or an execution that holds, shows that the request reached the aircraft
    action.request_verdict = USER_REQUEST
    if any(e.event_type == "reject" for e in received):
        action.execute_verdict = UNDETERMINED
        action.missing.append({"step": "execute", "reason": "rejected"})
    elif carried:
        action.execute_verdict = USER_REQUEST
    else:
        action.execute_verdict = UNDETERMINED
        action.missing.append({"step": "execute", "reason": "time_only" if executed else "no_execution_record"})


def _step(event: Event, anchor: Event, acquisition: str | None) -> str:
    """The step of an event in its action, by the sides of the action's session."""
    if event.kind == REQUEST:
        return "request" if event is anchor and acquisition != AIRCRAFT_ONLY else "receive"
    if acquisition == DEVICE_ONLY and event.kind in (STATE, EXECUTE, CAPTURE):
        return STATUS_REPORT            # what the device received of the aircraft
    return STEP_OF[event.kind]


def _limit(action: Action, condition: str | None) -> None:
    """Step 5 within the sides the session has (step 0); condition is that of the session's plugin."""
    acquisition = action.session.acquisition
    if acquisition == BOTH:
        return
    if acquisition == DEVICE_ONLY:
        for item in action.missing:
            if item["step"] == "execute":
                item["step"] = STATUS_REPORT
        action.missing.append({"step": "execute",
                               "reason": AIRCRAFT_NOT_ACQUIRED if condition == DEVICE_ONLY else NO_LINKED_AIRCRAFT})
        return
    # aircraft records alone, or records of no confirmed side: who sent a request is not on record
    action.request_verdict = action.execute_verdict = UNDETERMINED
    if acquisition == AIRCRAFT_ONLY:
        reason = DEVICE_NOT_ACQUIRED if condition == AIRCRAFT_ONLY else NO_LINKED_DEVICE
        dropped = ("request", "receive")        # the aircraft's request is the receive stage
    else:
        reason, dropped = PLATFORM_UNCONFIRMED, ("request",)
    action.missing = [{"step": "request", "reason": reason}] + [
        item for item in action.missing if item["step"] not in dropped]


def _ends(action: Action, events_of: dict[int, list[Event]], track: Track | None) -> None:
    """Step 7: the execution span, how it ends, and the movement in it. Times are on the action's clock."""
    session = action.session
    own_end = False                     # a state the request names, seen to end: the flight end does not cut it
    if action.chain == "capture":
        start = action.anchor
        action.exec_from = start.capture_start
        end = start.capture_end if start.capture_end is not None else next(
            (e.capture_end for e in action.events if e is not start), None)
        found = [(end, CAPTURE_END)] if end is not None and end >= action.exec_from else []
        own_end = bool(found)           # the media shows its own end; a landing does not cut it
    else:
        # only a step that holds as the execution opens it (step 5); one found by time and not accepted does not
        opened = [e for e in action.events if e.kind in (STATE, EXECUTE, CAPTURE) and action.at(e) is not None
                  and (e.kind != CAPTURE or e.capture_start is not None) and (e is action.anchor or _counts(e))]
        if not opened:
            return
        first = min(opened, key=action.at)
        shift = action.shift(first.session)
        action.exec_from = action.at(first)
        found = []
        # a capture of the execution (a video of a recording) ends with its media; the flight end does not cut it
        for capture in (e for e in opened if e.kind == CAPTURE):
            end = capture.capture_end if capture.capture_end is not None else next(
                (e.capture_end for e in action.events if e.kind == CAPTURE and e.capture_start is None
                 and e.capture_end is not None), None)
            if end is not None:
                found.append((end + action.shift(capture.session), CAPTURE_END))
                own_end = True
        if first.kind == STATE:
            # the next value ends the state. A source that writes the state over and over (more than one record of
            # the value) and then falls silent for longer than STATE_GAP_S shows it only up to its last record; a
            # source that writes changes alone has one record of the value, and the next value is its end
            changed, last = first.changed_at, first.until
            repeated = last is not None and last is not first.rec
            silent = repeated and changed is not None and changed.when is not None and last.when is not None \
                and changed.when - last.when > STATE_GAP_S
            stop = last if silent or changed is None else changed
            if stop is not None and stop.when is not None and stop is not first.rec:
                found.append((stop.when + shift, FUNCTION_END))
                own_end = own_end or first.matched_by in (BY_REQUEST_ID, BY_FUNCTION)
        elif first.kind == EXECUTE:
            later = [e.utc_s + shift for e in events_of.get(id(first.session), []) if e.kind == EXECUTE
                     and e.stream == first.stream and e.utc_s is not None and e.utc_s > first.utc_s]
            if later:
                found.append((min(later), FUNCTION_END))
        anchor_shift = action.shift(action.anchor.session)
        if action.chain == "request" and action.function_name is not None and anchor_shift is not None:
            later = [e.utc_s + anchor_shift for e in events_of.get(id(action.anchor.session), [])
                     if e.kind == REQUEST and e.function_name == action.function_name and e.utc_s is not None
                     and action.anchor.utc_s is not None and e.utc_s > action.anchor.utc_s]
            later = [when for when in later if when > action.exec_from]
            if later:
                found.append((min(later), FUNCTION_END))
    flight = [] if own_end else [
        b.rec.when for b in session.boundaries if b.kind in FLIGHT_ENDS and b.rec.when is not None
        and b.rec.when > action.exec_from]
    if flight:
        found.append((min(flight), FLIGHT_END))
    found = [(when, kind) for when, kind in found if when >= action.exec_from]
    if found:
        action.exec_to, action.end_kind = min(found, key=lambda item: item[0])
    else:
        points = [] if track is None else [p.rec.when for p in track.points if p.rec.when >= action.exec_from]
        last = [rec.when for rec in session.members if rec.when is not None]
        if points:
            action.exec_to, action.end_kind = max(points), POSITION_END
        elif last and max(last) >= action.exec_from:
            action.exec_to, action.end_kind = max(last), LAST_RECORD
        else:
            action.exec_to, action.end_kind = action.exec_from, LAST_RECORD
    _movement(action, track)


def _movement(action: Action, track: Track | None) -> None:
    lo, hi = action.exec_from, action.exec_to
    points = [] if track is None else [p for p in track.points if p.rec.when is not None and lo <= p.rec.when <= hi]
    if not points:
        action.position_gap = 1
        return
    path = 0.0
    broken = False
    for before, point in zip(points, points[1:]):
        if point.segment_no != before.segment_no:
            broken = True
            continue
        path += distance_m(before.rec.position.lat, before.rec.position.lon, point.rec.position.lat,
                           point.rec.position.lon)
    first, last = points[0].rec, points[-1].rec
    height_ref = None if track.bounds is None else track.bounds.get("height_ref")
    basis = None if track.bounds is None else track.bounds.get("height_basis")
    origin = None if basis is None else (height_ref, basis["common_run_id"], basis["basis_id"])
    heights = [found for found in map(point_height, points)         # heights of the track's one origin (issue #87),
               if found is not None and found[1] == origin]         # a point's own or the one it takes (issue #148)
    action.movement = {
        "points": len(points), "from_record_id": first.record_id, "to_record_id": last.record_id,
        "path_m": round(path, 2),
        "straight_m": round(distance_m(first.position.lat, first.position.lon, last.position.lat,
                                       last.position.lon), 2),
        "height_ref": height_ref if heights else None,
        "height_change_m": round(heights[-1][0] - heights[0][0], 2) if heights else None,
        "height_min_m": min(h for h, _ in heights) if heights else None,
        "height_max_m": max(h for h, _ in heights) if heights else None,
    }
    edge = first.when - lo > MAX_GAP_S or hi - last.when > MAX_GAP_S
    action.position_gap = 1 if broken or edge else 0


def _join_captures(actions: list[Action], links: list[Link]) -> list[Action]:
    """A capture of the aircraft session of a linked pair with a clock offset is the execution of a device request
    whose execution (step 7) starts within the capture and shares more than half of each of the two spans with it:
    two records of one recording. A request or a capture that more than one such pair takes stays as it is."""
    joined: set[int] = set()
    for link in links:
        if link.state != LINK_LINKED or link.offset_s is None:
            continue
        captures = [a for a in actions if a.chain == "capture" and a.session is link.aircraft and id(a) not in joined
                    and a.exec_from is not None and a.exec_to is not None and a.exec_to > a.exec_from]
        pairs = []
        for action in actions:
            if action.chain != "request" or action.exec_from is None or action.exec_to is None:
                continue
            if action.session is link.device and action.link is None:
                shift = link.offset_s
            elif action.link is link:
                shift = 0.0
            else:
                continue
            low, high = action.exec_from + shift, action.exec_to + shift
            for capture in captures:
                share = min(high, capture.exec_to) - max(low, capture.exec_from)
                if (capture.exec_from <= low <= capture.exec_to and high > low and share > (high - low) / 2
                        and share > (capture.exec_to - capture.exec_from) / 2):
                    pairs.append((action, capture, share, high - low))
        for action, capture, share, length in pairs:
            if sum(1 for p in pairs if p[0] is action) != 1 or sum(1 for p in pairs if p[1] is capture) != 1:
                continue
            if action.link is None:
                action.link, action.other, action.session = link, link.device, link.aircraft
            for event in capture.events:
                event.action = action
                action.events.append(event)
            start = capture.anchor
            start.matched_by, start.accepted = BY_TIME, True
            start.time_ground = {"other_session": True, "span": {
                "shared_s": round(share, 3), "execution_s": round(length, 3),
                "capture_s": round(capture.exec_to - capture.exec_from, 3)}}
            action.link_keys["span"] = "capture_holds_execution"
            joined.add(id(capture))
    return [a for a in actions if id(a) not in joined]


def build_actions(events: list[Event], sessions: list[Session], tracks: dict[int, Track],
                  links: list[Link], bounds: dict | None = None, conditions: dict | None = None) -> list[Action]:
    """Chains, verdicts and courses of every session. tracks maps id(session) to its track; bounds maps a clock to
    the clock it follows and the bounds of its offset (common_db.time_clocks); conditions maps a plugin to its
    acquisition condition (step 0)."""
    bounds = bounds or {}
    conditions = conditions or {}
    _session_of(events, sessions)
    events_of: dict[int, list[Event]] = {}
    for event in events:
        if event.session is not None:
            events_of.setdefault(id(event.session), []).append(event)
    for key in events_of:
        events_of[key] = _sorted(events_of[key])
    inputs_of: dict[tuple, list[Event]] = {}       # a stretch of control input may begin before the session
    for event in events:
        if event.kind == INPUT:
            inputs_of.setdefault(source_key(event.rec), []).append(event)

    actions: list[Action] = []
    for session in sessions:
        actions.extend(_chain_requests(session, events_of.get(id(session), []), bounds))
    for link in links:
        if link.state == LINK_LINKED:
            _join_pair(link, actions, events_of)
    for session in sessions:
        own = events_of.get(id(session), [])
        actions.extend(_chain_executes(session, own) + _chain_captures(session, own))

    def finish(action: Action) -> None:
        anchor = action.anchor
        rest = sorted((e for e in action.events if e is not anchor),
                      key=lambda e: (action.at(e) is None, action.at(e) or 0.0, e.rec.file_ref, order_key(e.rec)))
        action.events = [anchor, *rest]
        for number, event in enumerate(action.events):
            event.step = _step(event, anchor, action.session.acquisition)
            event.step_no = number
        action.missing, action.inputs = [], []
        action.exec_from = action.exec_to = action.end_kind = action.movement = action.position_gap = None
        action.link_state = _link_state(action)
        _judge(action)
        _limit(action, conditions.get(action.session.plugin_id))
        _ends(action, events_of, tracks.get(id(action.session)))
        if action.exec_from is not None:
            for side in (action.session, action.other):
                shift = None if side is None else action.shift(side)
                if shift is None:
                    continue
                for event in inputs_of.get(side.source, []):
                    if event.utc_s is None or event.until.when is None:
                        continue        # a stretch on a relative clock: no checked relation to the UTC span
                    if event.utc_s + shift <= action.exec_to and event.until.when + shift >= action.exec_from:
                        action.inputs.append((event, shift))

    for action in actions:
        finish(action)
    before = {id(a): len(a.events) for a in actions}
    actions = _join_captures(actions, links)
    for action in actions:
        if len(action.events) != before[id(action)]:
            finish(action)
    order = {id(session): number for number, session in enumerate(sessions)}
    actions.sort(key=lambda a: (order.get(id(a.session), 0), a.anchor.utc_s is None, a.anchor.utc_s or 0.0))
    return actions


def as_row(action: Action) -> dict:
    """Column values of the action row; event ids must be set."""
    return {
        "session_id": action.session.session_id,
        "link_id": None if action.link is None else action.link.link_id,
        "function_name": action.function_name,
        "link_state": action.link_state,
        "link_keys": action.link_keys or None,
        "candidates": [{"step": step, "event_ids": [e.event_id for e in found]} for step, found in action.candidates]
        if action.link_state == PENDING and action.candidates else None,
        "request_verdict": action.request_verdict,
        "execute_verdict": action.execute_verdict,
        "reason": None,
        "confirmed_facts": action.facts(),
        "missing_links": action.missing or None,
        "acquisition": action.session.acquisition,
        "rule_id": action.anchor.rule_id,
        "exec_from_utc_s": action.exec_from,
        "exec_to_utc_s": action.exec_to,
        "movement": action.movement,
        "end_kind": action.end_kind,
        "position_gap": action.position_gap,
    }


def dumps(value: object) -> str | None:
    return None if value is None else json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
