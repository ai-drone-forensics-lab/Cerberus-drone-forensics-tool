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
input, platform and plugin, records.source_key) with the same observation role on one timeline: the UTC times of one
clock, or one relative clock stretch (step 1). Two clocks of one source may both give UTC; their times do not
compare, so they are two streams and no state, input stretch or warning interval runs from the records of one into
those of the other (issue #167). The clock is the one COMMON names for the record's time (value_basis clock.id,
else the basis key, as in step 4 chains), followed to the clock it says it follows (clock.follows): time bases that
follow one clock within bounds read that clock, each with its own error, and stay one stream; a plugin that
writes one clock under several names says so with clock.id.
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

State intervals (issue #167). A state event opens an interval: the records in a row of its stream that hold its
value. state_interval keeps what was observed of it and nothing more:

    record, until     the first and the last record that hold the value (event.record_id, until_record_id)
    records           how many records of the stream hold it; repeated_times of them have the time of the record
                      before, as a source writes that copies one measurement
    widest_step_s     the longest time between two of them in a row. Between two records the value is taken to be
                      held, an assumption that reaches no further than STATE_GAP_S: a longer silence ends the interval
    next              the event the next record of the stream opens, and its time (next_at)
    ended_by          changed      the next record holds another value, at most STATE_GAP_S after the last one. The
                                   value changed between the two records; when, is not observed
                      asked_again  the next record holds the same value after a request that names it
                      gap          the next record comes more than STATE_GAP_S after the last one, with the same
                                   value or another: the source wrote nothing of the state in between, so when the
                                   value ended is not known
                      reset        a confirmed reset of a clock lies before the next record
                      stream_end   the stream has no later record. On a relative clock every stretch is a stream
                                   of its own, so an interval before a reset of that clock ends this way

to_at is the last observation of the value, not the time it ended, and next_at is the first observation of what
followed; the change lies between them. An interval is an observation of the source, with or without a request: it
is no request, no execution and no action, and the chains of step 4 are made as before.

Control input. Records of one input stream (source, observation role and timeline) less than INPUT_GAP_S apart are
one stretch; its first record is the event and value says how far the stretch goes (until_rel_s on a relative
clock). A confirmed reset of a clock between two records starts a new stretch, as it does for a state.

Control axes (issue #167). COMMON holds the four axes as numbers (control_aileron, control_elevator, control_throttle,
control_rudder) and names neither a neutral position, a unit nor a direction for them: they are the source's own
scale. So the engine reads no deflection from the numbers alone and gives no verdict on whether a stick was moved
(activity undetermined). control_input_axis keeps the raw values of each axis over a stretch, as COMMON holds them:
the rows that hold a value, the lowest, the highest, the first and the last value, how many different values there
are, and how often the value differs from the one before. A value that never changes is a constant, not a neutral
stick. Rows with the time of the row before are counted (repeated_times), a copy of one sample as much as two samples
of one instant. Where a plugin gives the definition of an axis under the common observation contract (issue #171),
observations.py reads each sample against it; a stretch and its event are made as before either way.

Code meanings (issue #134, spec 9.6). A plugin may name the meaning of a reported code in a codebook, under the
common key code_meaning of the column's quality_json context: codebook, scope, code, label and basis, with enum and
evidence when it has them. The engine reads that key, and no key a plugin names for itself, the same way for every
aircraft. It is taken as the event's reference when codebook, scope and label are text, basis is one of BASES and
code is the value COMMON holds (as text: the code 11 for the value '11'); otherwise it is refused with a reason and
the event has none. Two readings of one record and column with different entries give none either (conflict). A
reference is the meaning of the code in that codebook: meaning keeps its reading (confirmed only where COMMON
itself fixes it), and no request, execution, actor or event is made of a label. A candidate a plugin has not
confirmed does not belong under code_meaning, and the engine reads nothing else.

State semantics (issue #171). A label is a codebook's own word, and the engine reads no meaning from it. Under the
contract common.observations.v1 an entry may name the meaning of its code in a vocabulary that is the same for every
aircraft: semantic_version 1 and semantic_key, a mode (flight.mode.*), a phase (flight.phase.*) or a tracking state
(tracking.*). The key is taken only from an entry that is taken as the reference and that the contract's
validate_semantic accepts (the code equal to the stored value, a ground of spec 9.6, evidence, scope and codebook).
Any other entry gives none, with the reason (semantic_refused); the reference is kept either way. A key says what
the source reported. It fills no on_ground, makes no boundary of a session and no event, and tracking.target_absent
is what a tracker reported, not a target that was physically lost. meaning and reading stay as they were: a key is
the reading of a codebook.

Warnings. A warning observation is one record that holds behavior.warning_events_json: an observation of the field,
not an occurrence of a warning (all of a stream's records are observations, the zero ones too). When the column's
quality_json context holds warning_bits (codebook, scope, basis, raw equal to the stored value, and active, one entry
per active code with the codebook's definitions of it, possibly none or several), the observation keeps the active
codes in its reference, and the records of one stream (source, observation role, timeline) give warning intervals:
one code active in records less than STATE_GAP_S apart, no reset between them. An interval ends when the next record
of the stream does not hold the code (cleared), comes more than STATE_GAP_S later (gap), lies across a reset (reset)
or has no usable warning_bits (unread), or when the stream ends (stream_end). A record whose codes are all clear
gives no interval. The definitions are kept as the codebook gives them: the engine evaluates no condition of a
definition and says nothing of what an app showed.

Warning conditions (issue #140, spec 9.6). warning_bits may carry conditions: what the plugin found when it held a
definition of an active code against the values of the same record (scope same_record, the only scope read here):
method, results (code, definition = position in that code's definitions, result satisfied, not_satisfied or unknown,
criteria and reason as given) and source_refs. The observation keeps them in its reference. In an interval, each
definition of the code is followed record by record: records in a row with one result of one method are one
condition stretch, and a record without a result for the definition is not_assessed. So one record's result is never
taken for the whole interval, and a change of the result, a missing result or the interval's end (cleared, gap,
reset, unread, stream_end) ends a stretch. A code without definitions has none. satisfied says the record's values
meet the definition's conditions as the method read them; it is not a warning an app showed or spoke, which COMMON
does not hold. Conditions that do not hold (a code that is not active, a definition outside the list, another
result, another scope) are refused as conditions_invalid; the bits are still taken.

Overlaps. A state event holds its value from its record to the last record of the value (until). Its overlaps are
the control input stretches and warning intervals of the same source on the same timeline (UTC, or one relative
clock stretch) whose times meet it; event_overlap keeps the shared time. Stretches of two sources, two clocks or two
stretches of a clock are never compared, and an overlap says that two things were recorded at one time, not that one
caused the other.

Compound events (issue #140, spec 11.10). A candidate such as a crash, a lost or reacquired target or an emergency is
made only from COMMON values whose meaning the spec fixes for every aircraft, and it would name the records that
support it, those against it and the links that are missing, on one source and one timeline. COMMON has no such
values for these events: a codebook label, a warning definition, a condition result or an overlap is none. So step
4 makes no compound event, and no request or action either. Where a plugin gives the common meaning of a state under
the contract of issue #171, step 10 (assess.py, issue #179) evaluates the rules the spec defines over it.
"""

import json
import re
from bisect import bisect_right
from dataclasses import dataclass, field

from . import contract
from .common_db import EventRows
from .records import UTC, Rec, order_key, reset_between, source_key, utc_clock

# 0.9.0: state semantics, the samples of a control input stretch (#171); 0.8.0: state intervals, control axes (#167)
RULE_VERSION = "0.9.0"
NUMBER = re.compile(r"[-+]?\d+(\.\d+)?")
STATE_GAP_S = 5.0
INPUT_GAP_S = 5.0
CONFIRMED, UNKNOWN = "confirmed", "unknown"
# how a codebook entry is supported (spec 9.6); none of them is an independently observed physical fact
BASES = ("reference_sdk_verified", "reference_app_supported", "cross_source_supported")
CLEARED, GAP, RESET, UNREAD, STREAM_END = "cleared", "gap", "reset", "unread", "stream_end"
CHANGED, ASKED_AGAIN = "changed", "asked_again"         # how a state interval ends, with GAP, RESET and STREAM_END
AXES = ("aileron", "elevator", "throttle", "rudder")    # COMMON control_<axis>
UNDETERMINED = "undetermined"                           # activity of a control axis: COMMON names no neutral position
# warning conditions (spec 9.6): results a plugin gives, and a record without one
RESULTS = ("satisfied", "not_satisfied", "unknown")
NOT_ASSESSED, SAME_RECORD = "not_assessed", "same_record"
# kinds of event, by what the later steps do with them
REQUEST, REPLY, STATE, EXECUTE, WARNING, CAPTURE, INPUT = (
    "request", "reply", "state", "execute", "warning", "capture", "input")
INPUT_KIND, WARNING_KIND = "control_input", "warning"     # event_overlap.other_kind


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
    reference: dict | None = None           # the codebook entry of the value (spec 9.6), or a warning's active codes
    refused: str | None = None              # why a code_meaning or warning_bits entry was not taken
    bits: dict | None = None                # warning: the checked warning_bits, with the definitions of each code
    # state: the interval the event opens (issue #167)
    records: int = 1                        # records of the stream that hold the value
    repeated: int = 0                       # those with the time of the record before
    widest_step: float = 0.0                # the longest time between two of them in a row
    ended_by: str | None = None             # changed, asked_again, gap, reset or stream_end
    next: "Event | None" = None             # the event the next record of the stream opens
    axes: dict | None = None                # input: the raw values of each control axis over the stretch
    # issue #171
    semantic_key: str | None = None         # state: the common meaning of the value, from its reference
    semantic_refused: str | None = None     # state: why the entry's semantic members were not taken
    samples: list | None = None             # input: (record, the four axes, occurrence of the control row), in order
    parts: list | None = None               # input: the samples under one definition of each axis (observations.py)
    event_id: int | None = None

    @property
    def utc_s(self) -> float | None:
        return self.rec.when


@dataclass(slots=True, eq=False)
class WarningInterval:
    """One code active in consecutive warning records of one stream."""

    rec: Rec                                # first record with the code active
    until: Rec                              # last record with it active
    code: str
    records: int
    reference: dict                         # codebook, scope, basis, definitions (and evidence when given)
    stream: tuple
    ended_by: str | None = None
    interval_id: int | None = None
    members: list = field(default_factory=list)     # the warning observations of the interval, in order


@dataclass(slots=True, eq=False)
class ConditionStretch:
    """Records in a row of an interval with one result of one method for one definition of its code."""

    interval: WarningInterval
    definition: int                         # position in the interval's definitions
    result: str                             # satisfied, not_satisfied, unknown or not_assessed
    method: str | None                      # None for not_assessed
    rec: Rec
    until: Rec
    records: int = 1


@dataclass(frozen=True, slots=True)
class Overlap:
    event: Event                            # a state event
    kind: str                               # control_input or warning
    other: object                           # the control input Event or the WarningInterval
    timeline: str
    from_at: float
    to_at: float


def _code_text(code: object) -> str | None:
    """A code as COMMON stores the value: the text of an integer, or the text itself."""
    if isinstance(code, bool):
        return None
    if isinstance(code, int):
        return str(code)
    return code if isinstance(code, str) else None


def _entry_head(entry: object) -> tuple[dict | None, str | None]:
    """The codebook, scope and basis of a code_meaning or warning_bits entry, or why it is refused."""
    if not isinstance(entry, dict):
        return None, "not_an_object"
    if not all(isinstance(entry.get(name), str) and entry[name] for name in ("codebook", "scope")):
        return None, "missing_field"
    if entry.get("basis") not in BASES:
        return None, "basis_not_accepted"
    head = {"codebook": entry["codebook"], "scope": entry["scope"], "basis": entry["basis"]}
    if isinstance(entry.get("evidence"), dict):
        head["evidence"] = entry["evidence"]
    return head, None


def code_reference(entry: object, value: str) -> tuple[dict | None, str | None]:
    """The reference of a state value from its code_meaning entry (spec 9.6), or why there is none."""
    head, refused = _entry_head(entry)
    if head is None:
        return None, refused
    if not isinstance(entry.get("label"), str) or not entry["label"]:
        return None, "missing_field"
    if _code_text(entry.get("code")) != value:
        return None, "code_differs"
    reference = {**head, "code": entry["code"], "label": entry["label"]}
    if isinstance(entry.get("enum"), str):
        reference["enum"] = entry["enum"]
    return reference, None


def semantic(entry: dict, value: str) -> tuple[str | None, str | None]:
    """The common meaning a code_meaning entry gives its code (see State semantics above): (semantic_key, None), or
    why its semantic members are not taken. An entry without them gives nothing and no reason."""
    if "semantic_version" not in entry and "semantic_key" not in entry:
        return None, None
    if type(entry.get("semantic_version")) is not int or entry["semantic_version"] != 1:
        return None, "unsupported_version"
    try:
        contract.v1.validate_semantic(entry, value)
    except (ValueError, TypeError):
        return None, "invalid"
    return entry["semantic_key"], None


def warning_bits(entry: object, stored: str) -> tuple[dict | None, str | None]:
    """The checked warning_bits of a warning_events_json value: its head and each active code with its
    definitions, or why the entry is refused."""
    head, refused = _entry_head(entry)
    if head is None:
        return None, refused
    try:
        value = json.loads(stored)
    except ValueError:
        value = stored
    if "raw" not in entry or entry["raw"] != value:
        return None, "raw_differs"
    active = entry.get("active")
    if not isinstance(active, list):
        return None, "active_invalid"
    codes: dict[str, list] = {}
    for item in active:
        if not isinstance(item, dict) or not isinstance(item.get("code"), str) or not item["code"]:
            return None, "active_invalid"
        definitions = item.get("definitions", [])
        if item["code"] in codes or not isinstance(definitions, list):
            return None, "active_invalid"
        codes[item["code"]] = definitions
    bits = {**head, "active": codes}
    if "conditions" in entry:
        conditions = _conditions(entry["conditions"], codes)
        if conditions is None:
            return bits, "conditions_invalid"
        bits["conditions"] = conditions
    return bits, None


def _conditions(entry: object, codes: dict[str, list]) -> dict | None:
    """The checked conditions of warning_bits (spec 9.6): method, scope, source_refs as given, and the result of each
    (code, definition) the plugin assessed. None when they do not hold."""
    if (not isinstance(entry, dict) or not isinstance(entry.get("method"), str) or not entry["method"]
            or entry.get("scope") != SAME_RECORD or not isinstance(entry.get("results"), list)):
        return None
    results: dict[tuple[str, int], dict] = {}
    for item in entry["results"]:
        # the code is text before it is looked up: a list or an object as a code is refused, not raised (#140)
        if not isinstance(item, dict) or not isinstance(item.get("code"), str) or item["code"] not in codes:
            return None
        definition = item.get("definition")
        if (isinstance(definition, bool) or not isinstance(definition, int)
                or not 0 <= definition < len(codes[item["code"]]) or item.get("result") not in RESULTS
                or (item["code"], definition) in results):
            return None
        result = {"result": item["result"]}
        criteria = item.get("criteria")
        if criteria is not None:
            if not isinstance(criteria, dict) or any(v is not None and not isinstance(v, bool) for v in criteria.values()):
                return None
            result["criteria"] = criteria
        if item.get("reason") is not None:
            if not isinstance(item["reason"], str):
                return None
            result["reason"] = item["reason"]
        results[(item["code"], definition)] = result
    checked = {"method": entry["method"], "scope": SAME_RECORD, "results": results}
    if isinstance(entry.get("source_refs"), list):
        checked["source_refs"] = entry["source_refs"]
    return checked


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
    """A stream of one source (records.source_key), column and role on the record's timeline: the UTC times of one
    clock, or one relative clock stretch."""
    return *source_key(rec), column, role, *line_key(rec)


def line_key(rec: Rec) -> tuple:
    """Where the times of two records compare: on UTC the clock that gives the time (records.utc_clock), else the
    relative clock stretch."""
    return (UTC, utc_clock(rec)) if rec.line == UTC else (rec.line,)


def _clock(rec: Rec) -> str | None:
    """The clock a request and a state record are compared on: the UTC clock of the source, or the relative one."""
    return rec.clock if rec.line == UTC else rec.line


def run_events(rows: EventRows, by_source: dict[str, Rec], rule_id: str) -> tuple[list[Event], list[tuple], list[tuple]]:
    """Events of one COMMON run that stand on one record, and the state and input readings that become events
    once every run is read (a stream may span runs of one source)."""
    events: list[Event] = []
    states: list[tuple] = []       # (rec, column, role, value, defined, link_key, rule_id, code_meaning entry)
    inputs: list[tuple] = []       # (rec, role, rule_id, the four axes of the row, the occurrence of the row)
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
                                    stream=(*source_key(rec), "flight_action", row.observation_role)))
            elif role == "control_input":
                inputs.append((rec, row.observation_role, rule_id, row.axes, row.occurrence))
    for row in rows.states:
        states.append((by_source[row.source_record_id], row.column, row.observation_role, row.value, row.defined,
                       row.link_key, rule_id, row.meaning))
    for record_id, role, warning, entry in rows.warnings:
        rec = by_source[record_id]
        event = Event(rec, WARNING, "warning", rule_id, value=warning, stream=_stream(rec, "warning", role))
        if entry is not None:
            event.bits, event.refused = warning_bits(entry, warning)
        if event.bits is not None:
            event.reference = {**_bits_head(event.bits), "active": list(event.bits["active"])}
            conditions = event.bits.get("conditions")
            if conditions is not None:
                event.reference["conditions"] = {
                    **{k: v for k, v in conditions.items() if k != "results"},
                    "results": [{"code": code, "definition": definition, **result}
                                for (code, definition), result in conditions["results"].items()]}
        events.append(event)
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
        entries: dict[int, list] = {}               # the code_meaning entries of a record's readings
        for reading in group:
            values.setdefault(id(reading[0]), set()).add(reading[3])
            entries.setdefault(id(reading[0]), []).append(reading[7])
        # a record that gives one stream two values gives it none; repeats of one value count once
        seen: set[int] = set()
        group = [reading for reading in group if len(values[id(reading[0])]) == 1
                 and not (id(reading[0]) in seen or seen.add(id(reading[0])))]
        group.sort(key=lambda reading: _time_order(reading[0]))
        current: Event | None = None
        last: Rec | None = None
        for rec, column, _, value, defined, link_key, rule_id, _ in group:
            # a confirmed reset between the two records: the source restarted, as after a gap (issue #101)
            reset = last is not None and reset_between(last, rec)
            if (current is not None and value == current.value and rec.at - last.at <= STATE_GAP_S
                    and not asked_again(last, rec, value) and not reset):
                current.records += 1
                current.repeated += rec.at == last.at
                current.widest_step = max(current.widest_step, rec.at - last.at)
                current.until = last = rec
                continue
            changed = current is not None and value != current.value and not reset
            prev = last if changed else None
            if changed:
                current.changed_at = rec
            before = current
            current = Event(rec, STATE, "state_change", rule_id, value=value,
                            meaning=CONFIRMED if defined else UNKNOWN, state_item=column, prev=prev, stream=stream,
                            until=rec, link_key=link_key, params=_object(value))
            if before is not None:      # how the interval before ended (see State intervals above)
                before.next = current
                before.ended_by = (RESET if reset else GAP if rec.at - last.at > STATE_GAP_S
                                   else CHANGED if value != before.value else ASKED_AGAIN)
            found = [entry for entry in entries[id(rec)] if entry is not None]
            if found and any(entry != found[0] for entry in found):
                current.refused = "conflict"
            elif found:
                current.reference, current.refused = code_reference(found[0], value)
                if current.reference is not None:
                    current.semantic_key, current.semantic_refused = semantic(found[0], value)
            events.append(current)
            last = rec
        if current is not None:
            current.ended_by = STREAM_END
    return events


def warning_intervals(events: list[Event]) -> list[WarningInterval]:
    """The intervals of each active warning code, stream by stream (see Warnings above). A code is named by its
    codebook and scope too: the same code of two codebooks is two codes."""
    streams: dict[tuple, list[Event]] = {}
    for event in events:
        if event.kind == WARNING and event.rec.line is not None:
            streams.setdefault(event.stream, []).append(event)
    intervals: list[WarningInterval] = []
    for stream, group in streams.items():
        group.sort(key=lambda e: _time_order(e.rec))
        open_: dict[tuple, WarningInterval] = {}
        last: Rec | None = None

        def close(keys, how: str) -> None:
            for key in list(keys):
                open_.pop(key).ended_by = how

        for event in group:
            rec = event.rec
            if last is not None and open_:
                if reset_between(last, rec):
                    close(open_, RESET)
                elif rec.at - last.at > STATE_GAP_S:
                    close(open_, GAP)
            if event.bits is None:
                close(open_, UNREAD)
                last = rec
                continue
            head = (event.bits["codebook"], event.bits["scope"])
            active = {(*head, code): definitions for code, definitions in event.bits["active"].items()}
            close([key for key in open_ if key not in active], CLEARED)
            for key, definitions in active.items():
                if key in open_:
                    open_[key].until = rec
                    open_[key].records += 1
                    open_[key].members.append(event)
                    continue
                reference = {**_bits_head(event.bits), "definitions": definitions}
                open_[key] = WarningInterval(rec, rec, key[2], 1, reference, stream, members=[event])
                intervals.append(open_[key])
            last = rec
        close(open_, STREAM_END)
    return intervals


def _bits_head(bits: dict) -> dict:
    """codebook, scope, basis and evidence of checked warning_bits."""
    return {k: v for k, v in bits.items() if k not in ("active", "conditions")}


def condition_stretches(intervals: list[WarningInterval]) -> list[ConditionStretch]:
    """The condition stretches of each definition of each interval (see Warning conditions above)."""
    stretches: list[ConditionStretch] = []
    for interval in intervals:
        for definition in range(len(interval.reference["definitions"])):
            current: ConditionStretch | None = None
            for event in interval.members:
                conditions = event.bits.get("conditions")
                found = None if conditions is None else conditions["results"].get((interval.code, definition))
                result, method = (NOT_ASSESSED, None) if found is None else (found["result"], conditions["method"])
                if current is not None and (current.result, current.method) == (result, method):
                    current.until = event.rec
                    current.records += 1
                    continue
                current = ConditionStretch(interval, definition, result, method, event.rec, event.rec)
                stretches.append(current)
    return stretches


def overlaps(events: list[Event], intervals: list[WarningInterval]) -> list[Overlap]:
    """The control input stretches and warning intervals each state event shares time with (see Overlaps above)."""
    others: dict[tuple, list[tuple[float, float, str, object]]] = {}

    def side(rec: Rec) -> tuple:
        return *source_key(rec), *line_key(rec)

    for event in events:
        if event.kind == INPUT and event.rec.line is not None and event.until.line == event.rec.line:
            others.setdefault(side(event.rec), []).append((event.rec.at, event.until.at, INPUT_KIND, event))
    for interval in intervals:
        if interval.until.line == interval.rec.line:
            others.setdefault(side(interval.rec), []).append((interval.rec.at, interval.until.at, WARNING_KIND,
                                                              interval))
    for group in others.values():
        group.sort(key=lambda item: item[0])
    starts = {key: [item[0] for item in group] for key, group in others.items()}
    found = []
    for event in events:
        if event.kind != STATE or event.rec.line is None or event.until.line != event.rec.line:
            continue
        key = side(event.rec)
        if key not in others:
            continue
        low, high = event.rec.at, event.until.at
        for start, end, kind, other in others[key][:bisect_right(starts[key], high)]:
            if end >= low:
                found.append(Overlap(event, kind, other, event.rec.line, max(start, low), min(end, high)))
    return found


def input_events(readings: list[tuple]) -> list[Event]:
    """One event per stretch of control input, with the raw values of its axes (see Control axes above)."""
    streams: dict[tuple, list[tuple]] = {}
    for rec, role, rule_id, axes, occurrence in readings:
        if rec.line is not None:
            streams.setdefault(_stream(rec, "control_input", role), []).append((rec, rule_id, axes, occurrence))
    events = []
    for stream, group in streams.items():
        group.sort(key=lambda item: _time_order(item[0]))
        current: Event | None = None
        for rec, rule_id, axes, occurrence in group:
            if (current is not None and rec.at - current.until.at <= INPUT_GAP_S
                    and not reset_between(current.until, rec)):
                current.until = rec
                current.samples.append((rec, axes, occurrence))
                continue
            current = Event(rec, INPUT, "control_input", rule_id, stream=stream, until=rec,
                            samples=[(rec, axes, occurrence)])
            events.append(current)
    for event in events:
        event.value = _stretch(event, len(event.samples))
        event.axes = axis_values([(rec.at, axes) for rec, axes, _ in event.samples])
    return events


def axis_values(rows: list[tuple]) -> dict:
    """The raw values of each control axis over the rows of a stretch, in time order: (time, the four axes of a row).
    An axis no row holds a value of is left out."""
    found = {}
    for number, axis in enumerate(AXES):
        held = [(at, axes[number]) for at, axes in rows if axes[number] is not None]
        if not held:
            continue
        values = [value for _, value in held]
        found[axis] = {
            "records": len(values), "min": min(values), "max": max(values), "first": values[0], "last": values[-1],
            "distinct": len(set(values)), "changes": sum(1 for a, b in zip(values, values[1:]) if a != b),
            "repeated_times": sum(1 for a, b in zip(held, held[1:]) if a[0] == b[0]),
        }
    return found


def _stretch(event: Event, count: int) -> str:
    value = {"records": count, "until_record_id": event.until.record_id, "until_utc_s": event.until.when}
    if event.until.line != UTC:
        value["until_rel_s"] = event.until.rel_s       # on the clock stretch of the event's record
    return json.dumps(value, separators=(",", ":"))
