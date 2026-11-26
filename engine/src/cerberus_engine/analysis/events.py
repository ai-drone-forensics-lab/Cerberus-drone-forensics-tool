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

States. The values of one column are followed in UTC order inside one stream: the records of one source (Evidence
input and platform) with the same observation role. A new value is an event, with prev_record_id the last record
of the value before it. A value seen again after more than STATE_GAP_S without a record of the stream is an event
too, without prev_record_id: the source did not write the state in between. Repeats of one value are no events.
Records without a UTC time do not take part, nor does a record that gives one stream two different values.

Control input. Records of one input stream (source and observation role) less than INPUT_GAP_S apart are one
stretch; its first record is the event and value says how far the stretch goes. The engine has no common neutral
position or scale of the stick axes, so it reads no deflection from the values.
"""

import json
from dataclasses import dataclass

from .common_db import EventRows
from .records import Rec, order_key

RULE_VERSION = "0.1.0"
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


def _time_order(rec: Rec) -> tuple:
    return rec.when, rec.file_ref, order_key(rec)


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


def state_events(readings: list[tuple]) -> list[Event]:
    """Events of the state readings of all runs."""
    streams: dict[tuple, list[tuple]] = {}
    for reading in readings:
        rec, column, role = reading[:3]
        if rec.when is not None:
            streams.setdefault((rec.input_ref, rec.platform, column, role), []).append(reading)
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
            if current is not None and value == current.value and rec.when - last.when <= STATE_GAP_S:
                current.until = last = rec
                continue
            prev = last if current is not None and value != current.value else None
            if current is not None and value != current.value:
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
        if rec.when is not None:
            streams.setdefault((rec.input_ref, rec.platform, "control_input", role), []).append((rec, rule_id))
    events = []
    for stream, group in streams.items():
        group.sort(key=lambda item: _time_order(item[0]))
        current: Event | None = None
        count = 0
        for rec, rule_id in group:
            if current is not None and rec.when - current.until.when <= INPUT_GAP_S:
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
    return json.dumps({"records": count, "until_record_id": event.until.record_id, "until_utc_s": event.until.when},
                      separators=(",", ":"))
