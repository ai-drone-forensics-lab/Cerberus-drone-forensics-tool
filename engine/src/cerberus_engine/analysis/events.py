"""Step 4: the events of the records.

An event is one record that shows a request, a reply, a change of state, an action of the aircraft, a warning,
a capture or a stretch of control input. Which it is comes from COMMON alone, the same way for every aircraft:

    control.event_role    the role COMMON gives a control row by the columns it carries (migration 0002):
                          request → request, response → response, command_state → a state, action →
                          start (an action the source reports), control_input → control input. A mixed row gives
                          one event per role its columns show. A row without a role gives none.
    behavior state        flight_mode, flight_state, flight_substate, flight_task, motor_state, on_ground,
                          tracking_state, target_detection_state, and control.command_state
    behavior.warning_events_json  warning
    media                 capture, at the start time of the media record or, without one, at its end

The engine does not read what a manufacturer's text or code means. function_name and value keep the COMMON text
as it is and meaning is unknown, except where COMMON itself fixes the reading:

    request_result 1 / 0  approve / reject, in the true/false form of spec 9.5. A run that writes any other
                          scalar in request_result keeps a code there, so its replies stay response.
    on_ground             1 on the ground, 0 in the air
    motor_state 1 / 0     read only in a run that writes motor_state in that form alone (as in step 3)
    capture               the media times

States. The values of one column are followed in time order inside one stream: the records of one source (Evidence
input and platform) with the same observation role on one timeline, UTC or one relative clock stretch (step 1).
A new value is an event, with prev_record_id the last record of the value before it. A value seen again after more
than STATE_GAP_S without a record of the stream is an event too, without prev_record_id: the source did not write
the state in between. So is any value after a confirmed reset of a clock between the two records of one file (step
1, the seconds of one clock went back): the source restarted, and no change is drawn across the reset (issue #101).
A reset of another clock between them, a counter of another device written in the same file, parts nothing: COMMON
does not say that the stream's states belong to the boot of that counter, and two aircraft or a late record would
make the guess wrong (issue #115). So is a value seen again after a request that names it (shares a function with it as in
step 4 chains, on the clock of the stream) and lies between the two records: the state was asked for again in
between, and a gap of the stream's own length does not tell a restart from a late record. Repeats of one value are
no events otherwise. Records with neither a UTC time nor a relative time do not take part, nor does a record that
gives one stream two different values. Records of two timelines are never one stream, so no time is compared across
clocks; a record without a UTC time keeps utc_s NULL and its event is placed by norm_record.rel_s and rel_clock.

Control input. Records of one input stream (source, observation role and timeline) less than INPUT_GAP_S apart are
one stretch; its first record is the event and value says how far the stretch goes (until_rel_s on a relative
clock). The engine has no common neutral position or scale of the stick axes, so it reads no deflection from the
values.
"""

import json
import re
from bisect import bisect_right
from dataclasses import dataclass

from .common_db import EventRows
from .records import UTC, Rec, order_key, reset_between

RULE_VERSION = "0.4.0"
NUMBER = re.compile(r"[-+]?\d+(\.\d+)?")
STATE_GAP_S = 5.0
INPUT_GAP_S = 5.0
CONFIRMED, UNKNOWN = "confirmed", "unknown"
# kinds of event, by what the later steps do with them
REQUEST, REPLY, STATE, EXECUTE, WARNING, CAPTURE, INPUT = (
    "request", "reply", "state", "execute", "warning", "capture", "input")


@dataclass(slots=True, eq=False)
class Event:
    rec: Rec
    kind: str
    event_type: str
    rule_id: str                            # plugin_id@mapping_version of the COMMON run of the record
    function_name: str | None = None
    value: str | None = None
    meaning: str = UNKNOWN
    state_item: str | None = None
    prev: Rec | None = None                 # state: last record of the value before
    stream: tuple | None = None             # state, execute and input: the stream the event belongs to
    until: Rec | None = None                # state: last record of the value; input: last record of the stretch
    changed_at: Rec | None = None           # state: the record of the next value, when one follows
    link_key: str | None = None
    params: dict | None = None              # a request's parameters or a reply's value when it is a JSON object
    media_key: str | None = None            # capture: media_id, else file_name
    capture_start: float | None = None
    capture_end: float | None = None
    # step 4 chains, set by actions.py
    session: object | None = None
    action: object | None = None
    step: str | None = None
    step_no: int | None = None
    matched_by: str | None = None
    accepted: bool | None = None            # a step found by time: whether it counts as the execution
    time_ground: dict | None = None         # a step found by time: same_clock, sole_request, other_session
    event_id: int | None = None

    @property
    def utc_s(self) -> float | None:
        return self.rec.when


def _object(text: str | None) -> dict | None:
    if text is None or not text.startswith("{"):
        return None
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def text_value(text: str | None) -> str | None:
    """The parameters of a request when they are one word: a JSON string that is no number. A number (1, 0, ...)
    is too common a value to name a function."""
    if text is None:
        return None
    try:
        value = json.loads(text)
    except ValueError:
        return None
    if not isinstance(value, str) or not value or NUMBER.fullmatch(value):
        return None
    return value


def shared(request: Event, function_name: str | None, value: str | None, params: dict | None) -> dict | None:
    """The function name, the parameter fields or the one-word parameter a request shares with an event of that
    function name, value and JSON object (step 4 chains, the function ground)."""
    if request.function_name is not None and request.function_name == function_name:
        return {"function_name": request.function_name}
    if request.function_name is not None and params and request.function_name in params.values():
        return {"function_name": request.function_name}
    if request.params and params:
        fields = {name: v for name, v in request.params.items() if name in params and params[name] == v}
        if fields:
            return {"parameters": fields}
    word = text_value(request.value) if request.kind == REQUEST else None
    if word is not None and word in (function_name, value):
        return {"parameter_value": word}
    return None


def _time_order(rec: Rec) -> tuple:
    return rec.at, rec.file_ref, order_key(rec)


def _stream(rec: Rec, column: str, role: str | None) -> tuple:
    """A stream of one source, column and role on the record's timeline; a UTC stream keeps its four parts."""
    key = (rec.input_ref, rec.platform, column, role)
    return key if rec.line == UTC else (*key, rec.line)


def _clock(rec: Rec) -> str | None:
    """The clock a request and a state record are compared on: the UTC clock of the source, or the relative one."""
    return rec.clock if rec.line == UTC else rec.line


def run_events(rows: EventRows, by_source: dict[str, Rec], rule_id: str) -> tuple[list[Event], list[tuple], list[tuple]]:
    """Events of one COMMON run that stand on one record, and the state and input readings that become events
    once every run is read (a stream may span runs of one source)."""
    events: list[Event] = []
    states: list[tuple] = []       # (rec, column, role, value, defined, link_key, rule_id)
    inputs: list[tuple] = []       # (rec, role, rule_id)
    for row in rows.control:
        rec = by_source[row.source_record_id]
        for role in row.roles:
            if role == "request" and (row.request_command is not None or row.request_parameters_json is not None):
                events.append(Event(rec, REQUEST, "request", rule_id, row.request_command,
                                    row.request_parameters_json, link_key=row.link_key,
                                    params=_object(row.request_parameters_json)))
            elif role == "response" and row.request_result is not None:
                event_type, meaning = "response", UNKNOWN
                if rows.boolean_results and row.request_result in ("1", "0"):
                    event_type, meaning = ("approve" if row.request_result == "1" else "reject"), CONFIRMED
                events.append(Event(rec, REPLY, event_type, rule_id, row.request_command, row.request_result,
                                    meaning, link_key=row.link_key, params=_object(row.request_result)))
            elif role == "action" and row.flight_action is not None:
                events.append(Event(rec, EXECUTE, "start", rule_id, row.flight_action, link_key=row.link_key,
                                    stream=(rec.input_ref, rec.platform, "flight_action", row.observation_role)))
            elif role == "control_input":
                inputs.append((rec, row.observation_role, rule_id))
    for row in rows.states:
        states.append((by_source[row.source_record_id], row.column, row.observation_role, row.value, row.defined,
                       row.link_key, rule_id))
    for record_id, role, warning in rows.warnings:
        events.append(Event(by_source[record_id], WARNING, "warning", rule_id, value=warning))
    for media in rows.media:
        rec = by_source[media.source_record_id]
        events.append(Event(rec, CAPTURE, "capture", rule_id, media.media_type, media.file_name or media.media_id,
                            CONFIRMED, media_key=media.media_id or media.file_name,
                            capture_start=media.start_utc_s, capture_end=media.end_utc_s))
    return events, states, inputs


def state_events(readings: list[tuple], requests: list[Event] = ()) -> list[Event]:
    """Events of the state readings of all runs. requests are the request events of all runs."""
    streams: dict[tuple, list[tuple]] = {}
    for reading in readings:
        rec, column, role = reading[:3]
        if rec.line is not None:
            streams.setdefault(_stream(rec, column, role), []).append(reading)
    asked: dict[str, list[Event]] = {}              # timed requests by clock, in time order
    for request in requests:
        if request.kind == REQUEST and request.rec.line is not None and _clock(request.rec) is not None:
            asked.setdefault(_clock(request.rec), []).append(request)
    for group in asked.values():
        group.sort(key=lambda e: e.rec.at)
    times = {clock: [e.rec.at for e in group] for clock, group in asked.items()}

    def asked_again(before: Rec, rec: Rec, value: str) -> bool:
        """A request between two records of a stream, on their clock, that names the value."""
        clock = _clock(rec)
        if clock is None or _clock(before) != clock or clock not in asked:
            return False
        group, at = asked[clock], times[clock]
        params = _object(value)
        return any(before.at < e.rec.at < rec.at and shared(e, None, value, params) is not None
                   for e in group[bisect_right(at, before.at):bisect_right(at, rec.at)])

    events = []
    for stream, group in streams.items():
        values: dict[int, set[str]] = {}
        for reading in group:
            values.setdefault(id(reading[0]), set()).add(reading[3])
        # a record that gives one stream two values gives it none; repeats of one value count once
        seen: set[int] = set()
        group = [reading for reading in group if len(values[id(reading[0])]) == 1
                 and not (id(reading[0]) in seen or seen.add(id(reading[0])))]
        group.sort(key=lambda reading: _time_order(reading[0]))
        current: Event | None = None
        last: Rec | None = None
        for rec, column, _, value, defined, link_key, rule_id in group:
            # a confirmed reset between the two records: the source restarted, as after a gap (issue #101)
            reset = last is not None and reset_between(last, rec)
            if (current is not None and value == current.value and rec.at - last.at <= STATE_GAP_S
                    and not asked_again(last, rec, value) and not reset):
                current.until = last = rec
                continue
            changed = current is not None and value != current.value and not reset
            prev = last if changed else None
            if changed:
                current.changed_at = rec
            current = Event(rec, STATE, "state_change", rule_id, value=value,
                            meaning=CONFIRMED if defined else UNKNOWN, state_item=column, prev=prev, stream=stream,
                            until=rec, link_key=link_key, params=_object(value))
            events.append(current)
            last = rec
    return events


def input_events(readings: list[tuple]) -> list[Event]:
    """One event per stretch of control input."""
    streams: dict[tuple, list[tuple]] = {}
    for rec, role, rule_id in readings:
        if rec.line is not None:
            streams.setdefault(_stream(rec, "control_input", role), []).append((rec, rule_id))
    events = []
    for stream, group in streams.items():
        group.sort(key=lambda item: _time_order(item[0]))
        current: Event | None = None
        count = 0
        for rec, rule_id in group:
            if current is not None and rec.at - current.until.at <= INPUT_GAP_S:
                current.until = rec
                count += 1
                continue
            if current is not None:
                current.value = _stretch(current, count)
            current, count = Event(rec, INPUT, "control_input", rule_id, stream=stream, until=rec), 1
            events.append(current)
        if current is not None:
            current.value = _stretch(current, count)
    return events


def _stretch(event: Event, count: int) -> str:
    value = {"records": count, "until_record_id": event.until.record_id, "until_utc_s": event.until.when}
    if event.until.line != UTC:
        value["until_rel_s"] = event.until.rel_s       # on the clock stretch of the event's record
    return json.dumps(value, separators=(",", ":"))
