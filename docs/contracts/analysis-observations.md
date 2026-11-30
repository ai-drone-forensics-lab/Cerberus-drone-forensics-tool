# Observed states, control input and the flow of a session

What the analysis engine reads from COMMON to describe states, control input and
the order of what a session recorded, what it writes to the analysis DB (schema 6),
and what COMMON does not hold. Issue #167. The rules are in the module texts of
`engine/src/cerberus_engine/analysis/events.py` and `flow.py`.

One rule applies to every aircraft. The engine reads COMMON columns only. It reads
no plugin file, no quality key a plugin names for itself and no manufacturer code.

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
`distinct_values`, `changes`, and `activity`, which is always `undetermined`.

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
| `placed_by`, `link_id`, `shift_s`, `time_error_s` | `own_clock` with 0 and 0, or `link_offset`: an item of the device session of a linked pair, at its time plus the clock offset of the link. The error of an offset is not measured, so `time_error_s` is NULL there |
| `clock` | The clock of the item's UTC time |
| `detail` | A segment: number, points, `break_before`, `path_m`, `straight_m`, and the heights of the track's origin in it. A boundary: `session` start or end |

The flow orders rows the other steps made. It adds no event, and an item that
follows another was recorded after it; no cause is read. The last record of a
session is the boundary with `detail.session` = `end`; a session without a
landing has no `landing` item before it. A boundary whose record has neither a
UTC time nor relative seconds lies on no timeline and is not an item;
`flight_session.boundary` keeps it, so such a session may have no end item.

An event without a session (step 4) is in no flow. A warning observation whose
`warning_bits` were read is not an item: the intervals of its active codes are.

## Computed and reported values

| Value | Where | Kind |
| --- | --- | --- |
| Path, distance from takeoff, distance from home | `flight_session.bounds.summary`, `session_flow.detail`, `action.movement` | Computed by the engine from the stored coordinates (haversine, radius 6,371,000 m), inside a track segment only |
| Highest horizontal speed | `bounds.summary.max_horizontal_speed` | Reported: `behavior.horizontal_speed_m_s` as stored |
| Height with a known reference | `norm_record.alt_m` with `height_ref` and `height_basis_ref`; `bounds.alt_m` | Stored value. A track uses the heights of one origin |
| Height with reference `unknown` or of another origin | `norm_record.alt_m`; counted in `bounds.heights_left_out` | Stored value, in no track height and no `detail.height` |

A reported distance (the home distance an aircraft or an app writes) has no COMMON
column, so the engine gives none and compares none with a computed one.

## What COMMON does not hold

| Missing | Effect | What would be needed |
| --- | --- | --- |
| Neutral position, unit and direction of the control axes | No deflection and no activity verdict | A common description of an axis: neutral value, range and sign |
| Reported distance (home distance, travelled distance) | Only computed distances | A common column or a common key with unit and reference point |
| A rule for a sudden change of attitude or height | `roll_deg`, `pitch_deg`, `yaw_deg` are not read; a segment gives its height range and nothing is judged | A threshold defined in the spec for every aircraft |
| Meaning of a tracking code beyond a codebook label | A lost or reacquired target is not made an event | A value whose meaning the spec fixes |
| Values that support a crash, an operator or a cause | No compound event (spec 11.10) | The same |
| Error of a clock offset of a linked pair | `time_error_s` NULL for items placed by a link | A measured bound of the offset |
| One name for one clock | Time bases without a relation are kept apart, also when they are one device's clock | `clock.id` on the time bases of one clock, `clock.follows` with bounds otherwise |
