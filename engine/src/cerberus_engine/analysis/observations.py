"""Step 9: what a plugin hands over under the contract common.observations.v1 (issue #171).

COMMON has no column for a distance an aircraft reports, for the neutral position of a control axis, or for a meaning
of a state code that is the same for every aircraft. A plugin that has grounds for one of them hands it over in one
common form (issue #172). The engine reads that form alone and the same way for every aircraft: no key a plugin
names for itself, no manufacturer code and no plugin file.

The contract. Its text is docs/contracts/common-observations-v1.md, its form contracts/common/observations-v1.schema
.json, and contracts/common/observations_v1.py validates it for the producers and, here, for the engine (contract.py).
The envelope of a row is the value of the key common_observations beside the columns of its quality_json, written
when the row is stored: schema_version, measurements, control_axes and diagnostics. The engine reads it on
time_position, behavior and control rows. The meaning of a state code is the other part of the contract and stands
with the code's codebook entry (events.py, State semantics).

Reading. An envelope is read as a whole (read_envelope): the version, the form, the domain of each value, and that
every reference names the row's own COMMON run, record and source file and a time basis of that run. One that does
not hold is not used, in no part, and changes nothing else: observation_diagnostic says why (origin engine), next to
what the plugin itself reports in diagnostics (origin producer). A row without an envelope is read as before.

Measurements. A value is kept as given. The engine converts no unit, fills no time from a neighbour and takes no
reported value for one it computes: the path and the distances of step 6 stay computed from coordinates, in
flight_session.bounds and session_flow, and norm_record.alt_m is not set from a measurement. A value whose time_ref
is available stands at the time of its record, on the record's timeline, as step 1 read it from the COMMON columns;
the envelope gives no time of its own. Values stand in one measurement_series only when they may be compared: one
source (records.source_key), session, quantity, unit, value_kind, reference (kind, key and status), source fields,
basis, derivation, kind and status of the time, and one timeline and clock (events.line_key). So a height whose
reference is unconfirmed is a series of its own beside a supported one, and values of two sensors, two fields or
two clocks are not merged. A reference without a key names nothing two files could share, so such values are a
series inside one source file: their lowest and highest value are the range that file reports, with the reference
left open. Equal values at one time are both kept (repeated_times counts them): the engine removes no copy. A value
whose time is unavailable or ambiguous, or whose record has no time, is in a series without a timeline.

Control axes. control_axes of a control row names the axes a reading of the row needs (required_axes) and gives a
definition for those the plugin can define: unit, range (minimum, maximum), neutral band (both ends included),
direction, each with its ground or null, and a scope (the Evidence input and file, the profile and its revision, a
configuration key, and the source sequence numbers it holds for, the first included and the end excluded, to the
end of the file when the end is null). A definition applies to the row that carries it and to no other: nothing is
carried on to a row, a file or an input without it, and a row whose sequence number lies outside the scope of its
own definition does not take it (out_of_scope). The engine reads no neutral position from the values (not the
middle of a range, not the most frequent value) and no physical direction from a definition.

    sample        one control_input row. Each of its four axes is read first:
                      neutral       the value lies in the neutral band of the definition, inside its range
                      non_neutral   it lies in the range and outside the band
                      unknown       not_required (the envelope does not name the axis), no_value (the row holds
                                    none), no_definition (the row gives none for the axis), refused (the envelope
                                    does not hold, or the row is outside the scope), unconfirmed (the range or the
                                    band is null), out_of_range
                  The sample is read from the axes it requires: all four for a row without an envelope, else
                  required_axes. It is neutral when all of them are, non_neutral when all of them are read and one
                  is non_neutral, and unknown otherwise, with the reason of its first unknown axis; a row that
                  requires none is unknown (no_definition). So neutral + non_neutral + unknown is the number of
                  samples, for a part and for each of its axes
    part          the samples in a row of one control input stretch (events.py) that require the same axes and
                  stand under the same definition of each. A changed definition, profile or scope, or rows with
                  and without one, start a new part; the stretch and its event stay as they are
    axis          control_input_axis keeps the raw values as before and the readings of the rows that hold a value.
                  activity is non_neutral when a value lies outside its band, neutral when every value is read
                  neutral, and undetermined otherwise

A non_neutral sample says that the recorded value lies outside the band the plugin gave grounds for. It does not say
that a person moved a stick, who did, or which way the aircraft was told to go.

Events. Nothing here is a request, an execution or an action, and this step makes no event: a reported distance, a
non_neutral sample or a semantic key is an observation. What the observations of a session establish together under
a rule the spec defines is step 10 (assess.py).
"""

import json
from collections import Counter
from dataclasses import dataclass, field
from uuid import UUID

from . import contract
from .events import AXES, INPUT, STATE, UNDETERMINED, Event, line_key
from .records import UTC, Rec, order_key, source_key
from .sessions import Session

RULE_VERSION = "0.1.0"
CONTRACT, KEY = contract.VERSION, contract.KEY
COLUMNS = tuple(f"control_{axis}" for axis in AXES)         # the contract names an axis by its COMMON column
ENGINE, PRODUCER = "engine", "producer"
AVAILABLE = "available"                                     # time_ref.status of a value that has a time
NEUTRAL, NON_NEUTRAL = "neutral", "non_neutral"
NOT_REQUIRED, NO_VALUE, NO_DEFINITION, REFUSED, UNCONFIRMED, OUT_OF_RANGE = (
    "not_required", "no_value", "no_definition", "refused", "unconfirmed", "out_of_range")
REASON_LENGTH = 200                                         # a reason is kept no longer than this


def _canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _uuid(text: str) -> str | None:
    """An Evidence id as the contract writes it: the hex text the engine keeps, as a UUID."""
    try:
        return str(UUID(hex=text))
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class Measurement:
    """One measurement of a valid envelope. The JSON members are kept as canonical text: two values compare by them."""

    item: str
    quantity: str
    value: float
    unit: str
    value_kind: str
    reference: tuple[str, str | None, str]      # kind, key, status
    basis: str
    derivation: str | None
    fields: tuple[str, ...]                     # the field paths of its source_refs
    time_kind: str
    time_status: str


@dataclass(frozen=True, slots=True)
class AxisDefinition:
    """One definition of a control axis from a valid envelope. Two rows that give the same definition give one."""

    axis: str
    definition_id: str
    unit: str | None
    minimum: float | None
    maximum: float | None
    neutral: tuple[float, float] | None
    direction: str | None
    basis: str
    scope: str


def _measurement(item: dict) -> Measurement:
    reference, time_ref, derivation = item["reference"], item["time_ref"], item.get("derivation")
    return Measurement(
        item["measurement_id"], item["quantity"], float(item["value"]), item["unit"], item["value_kind"],
        (reference["kind"], reference["key"], reference["status"]), _canonical(item["basis"]),
        None if derivation is None else _canonical(derivation),
        tuple(sorted({ref["field_path"] for ref in item["source_refs"]})), time_ref["kind"], time_ref["status"])


def _definition(axis: str, entry: dict, rec: Rec) -> AxisDefinition | None:
    """The definition a control row gives for one axis, or None when the row lies outside its scope."""
    scope = entry["scope"]
    if (rec.order is None or rec.order < scope["from_sequence"]
            or (scope["until_sequence"] is not None and rec.order >= scope["until_sequence"])):
        return None
    band = entry["neutral_band"]
    return AxisDefinition(
        axis, entry["definition_id"], entry["unit"],
        None if entry["minimum"] is None else float(entry["minimum"]),
        None if entry["maximum"] is None else float(entry["maximum"]),
        None if band is None else (float(band[0]), float(band[1])), entry["direction"],
        _canonical(entry["basis"]), _canonical(scope))


def reading(value: float | None, given: object) -> str:
    """How one axis value is read under what its row gives for the axis: neutral, non_neutral, or why it is unknown."""
    if given == NOT_REQUIRED:
        return NOT_REQUIRED
    if value is None:
        return NO_VALUE
    if not isinstance(given, AxisDefinition):
        return given                            # no_definition or refused
    if given.minimum is None or given.neutral is None:
        return UNCONFIRMED
    if not given.minimum <= value <= given.maximum:
        return OUT_OF_RANGE
    return NEUTRAL if given.neutral[0] <= value <= given.neutral[1] else NON_NEUTRAL


def sample_reading(readings: list[str]) -> str:
    """The reading of a sample from those of its axes: unknown, with the reason of the first unknown axis, unless
    every axis the sample requires is read."""
    required = [found for found in readings if found != NOT_REQUIRED]
    if not required:
        return NO_DEFINITION
    for found in required:
        if found not in (NEUTRAL, NON_NEUTRAL):
            return found
    return NON_NEUTRAL if NON_NEUTRAL in required else NEUTRAL


@dataclass(slots=True, eq=False)
class ControlPart:
    """The samples in a row of one control input stretch under one definition of each axis."""

    event: Event
    part_no: int
    rec: Rec
    until: Rec
    given: tuple                                    # per axis: the definition applied, NOT_REQUIRED, or None
    records: int = 0
    samples: Counter = field(default_factory=Counter)       # neutral, non_neutral and the reasons of unknown samples
    axes: dict = field(default_factory=lambda: {axis: Counter() for axis in AXES})
    labels: list = field(default_factory=list)      # (record, reading) of each sample, in order (step 10 reads them)
    part_id: int | None = None

    @property
    def definitions(self) -> tuple:
        return tuple(found if isinstance(found, AxisDefinition) else None for found in self.given)

    def counts(self, found: Counter | None = None) -> tuple[int, int, int, dict]:
        """neutral, non_neutral, unknown and the unknown ones by reason, of the samples or of one axis."""
        found = self.samples if found is None else found
        reasons = {name: count for name, count in sorted(found.items()) if name not in (NEUTRAL, NON_NEUTRAL)}
        return found[NEUTRAL], found[NON_NEUTRAL], sum(reasons.values()), reasons


@dataclass(slots=True, eq=False)
class Usage:
    """Where one thing was found: how many rows, and the first and the last of them in source order."""

    records: int = 0
    first: Rec | None = None
    last: Rec | None = None
    row_id: int | None = None

    def add(self, rec: Rec) -> None:
        self.records += 1
        key = (rec.file_ref, order_key(rec))
        if self.first is None or key < (self.first.file_ref, order_key(self.first)):
            self.first = rec
        if self.last is None or key > (self.last.file_ref, order_key(self.last)):
            self.last = rec


@dataclass(slots=True, eq=False)
class Series:
    """The values of one quantity that may stand in one row (see Measurements above), in order."""

    session: Session | None
    head: Measurement                               # what every value of the series shares
    timeline: str | None
    clock: str | None
    values: list = field(default_factory=list)      # (record, table, occurrence, measurement)
    series_id: int | None = None

    @property
    def repeated(self) -> int:
        """Values with the time of the value before."""
        if self.timeline is None:
            return 0
        return sum(1 for a, b in zip(self.values, self.values[1:]) if a[0].at == b[0].at)


def _refusal(problem: str, found: object) -> tuple[str, str | None]:
    """The code and the reason of an envelope read_envelope did not give: another version (the version given), or
    one that does not hold (what the validator says of it)."""
    if problem.startswith("unsupported"):
        version = found.get("schema_version") if isinstance(found, dict) else None
        return "unsupported_version", version if isinstance(version, str) else None
    return "invalid", problem.partition(": ")[2] or None


class Reader:
    """The envelopes of an analysis run: read row by row while the COMMON runs are read, used once the sessions and
    the events are made."""

    def __init__(self) -> None:
        self.values: list[tuple] = []                           # (record, table, occurrence, measurement)
        self.readings: dict[tuple[str, int], tuple] = {}        # control row -> what it gives for each axis
        self.definitions: dict[AxisDefinition, Usage] = {}
        self._notes: dict[tuple, Usage] = {}

    def note(self, rec: Rec, table: str, origin: str, part: str, subject: str | None, code: str,
             reason: str | None = None) -> None:
        reason = None if reason is None else reason[:REASON_LENGTH]
        self._notes.setdefault((source_key(rec), table, origin, part, subject, code, reason), Usage()).add(rec)

    def read(self, rows, by_source: dict[str, Rec], bases: set[str]) -> None:
        """Read the envelopes of the rows of one COMMON run. by_source holds the records of that run and bases the
        ids of its time bases."""
        for row in rows:
            rec = by_source[row.source_record_id]
            owner = {"common_run_id": rec.run_ref, "source_record_id": rec.source_record_id,
                     "source_file_ref": _uuid(rec.file_ref), "source_input_ref": _uuid(rec.input_ref)}
            envelope, problems = contract.v1.read_envelope(
                {KEY: row.found}, owner=owner,
                record_exists=lambda run, record, file: (run == owner["common_run_id"] and record in by_source
                                                         and _uuid(by_source[record].file_ref) == file),
                basis_exists=lambda run, basis: run == owner["common_run_id"] and basis in bases)
            if envelope is None:
                for problem in problems:
                    self.note(rec, row.table, ENGINE, "envelope", None, *_refusal(problem, row.found))
                if row.table == "control":
                    self.readings[(row.source_record_id, row.occurrence)] = (REFUSED,) * len(AXES)
                continue
            for item in envelope["measurements"]:
                self.values.append((rec, row.table, row.occurrence, _measurement(item)))
            for entry in envelope["diagnostics"]:
                part, subject = next(((part, entry[name]) for name, part in (
                    ("quantity", "measurement"), ("axis", "control_axis"), ("column", "state_semantic"))
                    if name in entry), ("envelope", None))
                self.note(rec, row.table, PRODUCER, part, subject, entry["code"], entry["message"])
            axes = envelope["control_axes"]
            if row.table != "control":
                if axes["required_axes"] or axes["definitions"]:       # axes belong to the row that holds them
                    self.note(rec, row.table, ENGINE, "control_axis", None, "misplaced")
                continue
            given = []
            for axis, column in zip(AXES, COLUMNS):
                if column not in axes["required_axes"]:
                    given.append(NOT_REQUIRED)
                elif column not in axes["definitions"]:
                    given.append(NO_DEFINITION)
                else:
                    found = _definition(axis, axes["definitions"][column], rec)
                    if found is None:
                        self.note(rec, row.table, ENGINE, "control_axis", column, "out_of_scope")
                    given.append(REFUSED if found is None else found)
            self.readings[(row.source_record_id, row.occurrence)] = tuple(given)

    def semantics(self, events: list[Event]) -> int:
        """Note the state events whose codebook entry names a meaning that was not taken; gives how many were."""
        taken = 0
        for event in events:
            if event.kind != STATE:
                continue
            taken += event.semantic_key is not None
            if event.semantic_refused is not None:
                table = "control" if event.state_item == "command_state" else "behavior"
                self.note(event.rec, table, ENGINE, "state_semantic", event.state_item, event.semantic_refused)
        return taken

    def control_parts(self, events: list[Event]) -> list[ControlPart]:
        """The parts of every control input stretch (see Control axes above); each event keeps its own."""
        none = (NO_DEFINITION,) * len(AXES)
        parts: list[ControlPart] = []
        for event in events:
            if event.kind != INPUT:
                continue
            event.parts = []
            current: ControlPart | None = None
            for rec, values, occurrence in event.samples:
                found = self.readings.get((rec.source_record_id, occurrence), none)
                # what parts two samples: the axes they require and the definition applied to each
                given = tuple(item if isinstance(item, AxisDefinition) or item == NOT_REQUIRED else None
                              for item in found)
                if current is None or current.given != given:
                    current = ControlPart(event, len(event.parts), rec, rec, given)
                    event.parts.append(current)
                current.until = rec
                current.records += 1
                labels = [reading(value, item) for value, item in zip(values, found)]
                for axis, label in zip(AXES, labels):
                    current.axes[axis][label] += 1
                current.samples[sample_reading(labels)] += 1
                current.labels.append((rec, sample_reading(labels)))
                for definition in current.definitions:
                    if definition is not None:
                        self.definitions.setdefault(definition, Usage()).add(rec)
            parts += event.parts
        return parts

    def series(self, sessions: list[Session]) -> list[Series]:
        """The measurement series of the run. A value belongs to the session of its record, or to none."""
        member = {id(rec): session for session in sessions for rec in session.members}
        found: dict[tuple, Series] = {}
        for value in self.values:
            rec, _, _, m = value
            timed = m.time_status == AVAILABLE and rec.line is not None
            line = line_key(rec) if timed else (None,)
            session = member.get(id(rec))
            # a reference without a key is no reference two files share: such values are a series inside one file
            file_ref = rec.file_ref if m.reference[1] is None else None
            key = (source_key(rec), id(session), m.quantity, m.unit, m.value_kind, m.reference, file_ref, m.fields,
                   m.basis, m.derivation, m.time_kind, m.time_status, line)
            if key not in found:
                found[key] = Series(session, m, line[0], line[1] if line[0] == UTC else None)
            found[key].values.append(value)
        for group in found.values():
            group.values.sort(key=lambda v: ((v[0].at,) if group.timeline is not None else ())
                              + (v[0].file_ref, order_key(v[0]), v[1], v[2], v[3].item))
        return list(found.values())

    def notes(self) -> list[tuple]:
        """(table, origin, part, subject, code, reason, usage) of everything noted, in a fixed order."""
        return [(*key[1:], usage) for key, usage in sorted(
            self._notes.items(), key=lambda item: (item[1].first.record_id, *map(str, item[0][1:])))]


def axis_readings(event: Event) -> dict[str, tuple[int, int, int, str]]:
    """neutral, non_neutral, unknown and activity of each axis of a control input stretch, over the rows that hold a
    value of the axis (the rows control_input_axis counts)."""
    found = {}
    for axis in event.axes or {}:
        neutral = sum(part.axes[axis][NEUTRAL] for part in event.parts)
        non_neutral = sum(part.axes[axis][NON_NEUTRAL] for part in event.parts)
        records = event.axes[axis]["records"]
        activity = NON_NEUTRAL if non_neutral else NEUTRAL if neutral == records else UNDETERMINED
        found[axis] = (neutral, non_neutral, records - neutral - non_neutral, activity)
    return found
