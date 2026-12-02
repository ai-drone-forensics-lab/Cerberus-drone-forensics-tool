# Observed states, control input and the flow of a session

What the analysis engine reads from COMMON to describe states, control input and
the order of what a session recorded, what it writes to the analysis DB (schema 6),
and what COMMON does not hold. Issue #167. The rules are in the module texts of
`engine/src/cerberus_engine/analysis/events.py` and `flow.py`.

One rule applies to every aircraft. The engine reads COMMON columns and the common
keys of the spec and of the contract `common.observations.v1`. It reads no plugin
file, no quality key a plugin names for itself and no manufacturer code.

## What is read from COMMON

| Evidence | COMMON source | How it is read |
| --- | --- | --- |
| State | `behavior.flight_mode`, `flight_state`, `flight_substate`, `flight_task`, `motor_state`, `on_ground`, `tracking_state`, `target_detection_state`; `control.command_state` | The stored text. A meaning is fixed only for `on_ground` 1 / 0 and for `motor_state` 1 / 0 in a run that writes it in that form alone |
| Meaning of a state code | `quality_json.<column>.context.code_meaning` (spec 9.6) | Kept as the reference of the value: a codebook's reading, not an observed fact |
| Control input | `control.event_role` = `control_input` (or `mixed`), `control_aileron`, `control_elevator`, `control_throttle`, `control_rudder` | The stored numbers, on the source's own scale |
| Warning | `behavior.warning_events_json`, `quality_json...context.warning_bits` | As before (issues #134, #140) |
| Time | The UTC time or the relative seconds of the record, `value_basis.time_basis`, `uncertainty_json.clock` (`id`, `follows`, `offset_min_s`, `offset_max_s`) | Two times compare on one clock only |
| Source | `common_run.source_input_ref`, `plugin_id`, `source_record.platform`, `source_file_ref`, `source_sequence` | One source is one Evidence input, platform and plugin |
| Session and link | `session_key`, `on_ground`, `motor_state`, positions, identifiers (steps 3 and 6) | As before |
| Position and height | `time_position` coordinates, `height_m`, `height_ref`, `height_basis_id` | As before. A height keeps its reference and basis in `norm_record` |

## What the analysis DB gives

### `state_interval`: one row per state event

The records in a row of one stream that hold the value of the event.

| Column | Meaning |
| --- | --- |
| `event_id` | The `state_change` event that opens the interval. `event.record_id` is the first record of the value |
| `until_record_id`, `to_at` | The last record that holds the value. It is the last observation, not the time the value ended |
| `next_event_id`, `next_at` | The event the next record of the stream opens. The change lies between `to_at` and `next_at` |
| `records` | Records of the stream that hold the value |
| `repeated_times` | Those with the time of the record before, as a source writes that copies one measurement |
| `widest_step_s` | The longest time between two of them in a row |
| `ended_by` | `changed`, `asked_again`, `gap`, `reset` or `stream_end` |
| `timeline`, `clock` | `utc` and the clock the stream is followed on, or the relative clock stretch |
| `from_at` | The time of the first record on that timeline |

Assumption and limit. Between two records the value is taken to be held. The
assumption reaches no further than `STATE_GAP_S` (5 s): a longer silence ends the
interval with `gap`, whatever value follows, and when the value ended is then not
known.

A stream is the records of one source with one observation role and one state
column on one timeline. Nothing is followed across two sources, two timelines, a
confirmed reset of a clock, or two UTC clocks that COMMON does not relate. Files
are not a boundary of their own: records of two files of one source on one clock
are followed by their times.

An interval is an observation. It is made with or without a request and is never
a request, an execution or an action. The `action` table is made as before.

### `control_input_axis`: one row per axis of a control input stretch

`records`, `repeated_times`, `min_value`, `max_value`, `first_value`, `last_value`,
`distinct_values`, `changes`, and `activity`. From the values alone `activity` is
`undetermined`. Where a plugin gives the definition of the axis under the common
observation contract, `neutral`, `non_neutral` and `unknown` count the rows read
against it, and `activity` is `non_neutral` when a value lies outside its band,
`neutral` when every value is read neutral, and `undetermined` otherwise.

A constant value is not a neutral stick. In the Atom2 COMMON one stretch of 4,827
rows holds the aileron between 12 and 16 and the elevator between -8 and -4, and
another holds every axis between -1000 and 1000.

### `session_flow`: the items of a session in time order

Events, warning intervals, track segments and boundaries of a session, numbered by
`seq` on each `timeline`. The items of a session on UTC and those on a relative
clock are two flows.

| Column | Meaning |
| --- | --- |
| `kind`, `item` | `event` (the event type), `warning_interval` (the code), `track_segment` (`segment`), `boundary` (takeoff, landing, motor_start, motor_stop, first_observed, last_observed, key_start, key_end) |
| `from_at`, `to_at` | The span on the timeline. An instant has both equal |
| `record_id`, `until_record_id` | The first and the last record of the item |
| `reading` | `confirmed`: COMMON fixes the reading. `reference`: a codebook a plugin names gives it. `unknown`: the value is kept as stored |
| `placed_by`, `link_id`, `shift_s`, `time_error_s` | `own_clock` with 0 and 0, or `link_offset`: an item of the device session of a linked pair, at its time plus the clock offset of the link. `time_error_s` is the error of the measured clock relation of the pair (`session_link.clock_relation`, [analysis-assessments.md](analysis-assessments.md)) where it holds for the item, else NULL |
| `clock` | The clock of the item's UTC time |
| `detail` | A segment: number, points, `break_before`, `path_m`, `straight_m`, and the heights of the track's origin in it. A boundary: `session` start or end. A state with a common meaning: `semantic_key`. A control input stretch a definition was applied to: its samples and readings |

The flow orders rows the other steps made. It adds no event, and an item that
follows another was recorded after it; no cause is read. The last record of a
session is the boundary with `detail.session` = `end`; a session without a
landing has no `landing` item before it. A boundary whose record has neither a
UTC time nor relative seconds lies on no timeline and is not an item;
`flight_session.boundary` keeps it, so such a session may have no end item.

An event without a session (step 4) is in no flow. A warning observation whose
`warning_bits` were read is not an item: the intervals of its active codes are.

## What is read under `common.observations.v1`

Issue #171, analysis schema 7. The contract itself is
[common-observations-v1.md](common-observations-v1.md): what a plugin writes, in
which form, and what it has to check. This section says what the engine does with
it. The rules are in the module text of
`engine/src/cerberus_engine/analysis/observations.py`.

| | |
| --- | --- |
| Where | The key `common_observations` beside the columns of `quality_json`, on `time_position`, `behavior` and `control` rows. A state meaning is in `quality_json.<column>.context.code_meaning` |
| Validator | `contracts/common/observations_v1.py`, the one the producers use. The engine loads it from the repository (`analysis/contract.py`) |
| Read as a whole | An envelope that does not hold is not used, in no part. `observation_diagnostic` says why |
| Without an envelope | The row is read as before. On the Atom2 and the FIMI COMMON DBs made before the contract, every table of schema 6 has the rows it had |

Beyond the validator the engine checks one thing: a control row takes the
definition of an axis only when its `source_sequence` lies in the definition's
`[from_sequence, until_sequence)`.

### Measurements: `measurement_series`, `measurement_value`

A value is kept as given. No unit is converted and no time is taken from the
envelope: a value whose `time_ref` is `available` stands at the time of its
record, as step 1 read it from the COMMON columns. `norm_record.alt_m` and the
computed distances of a track are not touched.

Values stand in one series only when they may be compared: one source, session,
quantity, unit, `value_kind`, reference (`kind`, `key`, `status`), source fields,
basis, derivation, kind and status of the time, timeline and clock. A reference
without a key names nothing two files share, so such values are a series inside
one source file. Two equal values at one time are both kept (`repeated_times`).

| Column | Meaning |
| --- | --- |
| `quantity`, `unit`, `value_kind` | As given: `reported` or `derived` |
| `reference_kind`, `reference_key`, `reference_status` | As given. `unconfirmed` values are never in the series of a `supported` reference |
| `source_fields` | The field paths of the `source_refs` |
| `basis`, `derivation` | As given |
| `time_kind`, `time_status` | As given. Only `available` values are on a timeline |
| `timeline`, `clock`, `from_at`, `to_at` | Where the series stands, as for a state interval. NULL for a series without a time |
| `session_id` | The session of the records, or NULL |
| `samples`, `repeated_times` | Values, and those with the time of the value before |
| `first_value`, `last_value`, `min_value`, `max_value` and the `_record_id` columns | The values and the records they were written in |

`measurement_value` has one row per value: the series, the record, the COMMON row
(`source_table`, `occurrence`), the `measurement_id` (`item`), the value and its
time. The `source_refs` stay in COMMON, in that row.

Reported and computed values are apart everywhere. A reported distance is in
`measurement_series`; the distance the engine computes from coordinates is in
`flight_session.bounds.summary`. The engine subtracts neither from the other: a
reported home distance whose home is unconfirmed is not a distance from the home
point of a track.

### Control axes: `control_axis_definition`, `control_input_part`, `control_input_part_axis`

Each `control_input` row is one sample. Each of its four axes is read against
what its own row gives for it:

| Reading | When |
| --- | --- |
| `neutral` | The value lies in the neutral band of the definition, inside its range. Both ends are included |
| `non_neutral` | It lies in the range and outside the band |
| unknown: `not_required` | The envelope does not name the axis in `required_axes` |
| unknown: `no_value` | The row holds no value of the axis |
| unknown: `no_definition` | The row gives no definition of the axis |
| unknown: `refused` | The envelope does not hold, or the row lies outside the scope |
| unknown: `unconfirmed` | The range or the neutral band is null |
| unknown: `out_of_range` | The value lies outside the range |

The sample is read from the axes it requires: all four for a row without an
envelope, else `required_axes`. It is `neutral` when all of them are,
`non_neutral` when all of them are read and at least one is `non_neutral`, and
`unknown` otherwise, with the reason of its first unknown axis. A row that
requires no axis is unknown. So neutral + non_neutral + unknown is the number of
samples, for a part and for each of its axes.

The samples of a stretch that require the same axes and stand under the same
definition of each are a part (`control_input_part`, with `unknown_reasons`). A
changed definition, profile or scope, or rows with and without one, start a new
part. `control_input_part_axis` has the same counts for each axis with the
definition applied, and `control_axis_definition` the definitions that were
applied to a sample. The stretch and its event are made as before.

A definition applies to the row that carries it. Nothing is carried on to a row,
a file or an input without one, and the engine takes no neutral position from the
values. A `non_neutral` sample says that the recorded value lies outside the band
the plugin gave grounds for. It does not say that a person moved a stick, who
did, or which way the aircraft was told to go.

### State semantics: `state_interval.semantic_key`

The key of a `code_meaning` entry is taken when the entry is the reference of the
event and the contract's `validate_semantic` accepts it. It says what the source
reported: it fills no `on_ground`, makes no boundary of a session and no event,
and `tracking.target_absent` is not a target that was physically lost.

### `observation_diagnostic`

One row per source, table, `origin`, `part`, `subject`, `code` and `reason`, with
the number of rows and the first and the last record.

| `origin` | `part` | `code` |
| --- | --- | --- |
| `engine` | `envelope` | `unsupported_version` (the version given is in `reason`), `invalid` (what the validator says is in `reason`) |
| `engine` | `control_axis` | `out_of_scope`, `misplaced` (axes on a row that is no control row) |
| `engine` | `state_semantic` | `unsupported_version`, `invalid` |
| `producer` | `measurement`, `control_axis`, `state_semantic`, `envelope` | The `code` and `message` of the plugin's `diagnostics`, by the `quantity`, `axis` or `column` they name |

### Not made

This step makes no event: a reported distance, a `non_neutral` sample or a
`semantic_key` is an observation. What the observations of a session establish
together under a rule, and what they cannot, is step 10:
[analysis-assessments.md](analysis-assessments.md) (issues #179 and #196, analysis schema 9).

## Computed and reported values

| Value | Where | Kind |
| --- | --- | --- |
| Path, distance from takeoff, distance from home | `flight_session.bounds.summary`, `session_flow.detail`, `action.movement` | Computed by the engine from the stored coordinates (haversine, radius 6,371,000 m), inside a track segment only |
| Highest horizontal speed | `bounds.summary.max_horizontal_speed` | Reported: `behavior.horizontal_speed_m_s` as stored |
| Height with a known reference | `norm_record.alt_m` with `height_ref` and `height_basis_ref`; `bounds.alt_m` | Stored value. A track uses the heights of one origin |
| Height with reference `unknown` or of another origin | `norm_record.alt_m`; counted in `bounds.heights_left_out` | Stored value, in no track height and no `detail.height` |

A reported distance (the home distance an aircraft or an app writes) has no COMMON
column. A plugin gives it under `common.observations.v1`; the engine keeps it in
`measurement_series` and compares none with a computed one.

## What COMMON does not hold

| Missing | Effect | What would be needed |
| --- | --- | --- |
| Neutral position, unit and direction of the control axes | No deflection and no activity verdict from the columns | Given by a plugin under `common.observations.v1` (`control_axes`) |
| Reported distance (home distance, travelled distance) | Only computed distances from the columns | Given by a plugin under `common.observations.v1` (`measurements`); kept apart from the computed ones |
| A rule for a sudden change of attitude or height | `roll_deg`, `pitch_deg`, `yaw_deg` are not read; a segment gives its height range and nothing is judged | A threshold defined in the spec for every aircraft |
| Meaning of a tracking code beyond a codebook label | A lost or reacquired target is not made an event | A `semantic_key` names what the tracker reported; an event needs a rule the spec defines (11.10) |
| Values that support a crash, an operator or a cause | No compound event (spec 11.10) | The same |
| Error of a clock offset of a linked pair | `time_error_s` NULL for items placed by a link | A measured bound of the offset |
| One name for one clock | Time bases without a relation are kept apart, also when they are one device's clock | `clock.id` on the time bases of one clock, `clock.follows` with bounds otherwise |
