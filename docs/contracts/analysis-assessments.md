# Assessments: what the observations of a session establish together

Issue #179, analysis schema 8, step 10
(`engine/src/cerberus_engine/analysis/assess.py`). The steps before keep each
observation by itself. An assessment puts those of one session together under one
rule and says what they establish, or why the rule could not be applied.

This document defines the rules. It is the text proposed for spec 11.10, which
until now said that no compound event is made because COMMON held no value whose
meaning the spec fixes for every aircraft. The contract `common.observations.v1`
now fixes such meanings (the `semantic_key` of a state, the readings of control
input under a definition, measurements with a reference). A rule may read those
and nothing else.

## Result

| `status` | Meaning |
| --- | --- |
| `observed` | A flow of observations that the records establish. It is a statement about what was recorded and reported, not about what happened physically |
| `candidate` | The conditions of a rule for an event are met: the event may have happened. It is not confirmed |
| `insufficient` | The rule could not be applied because something it requires is missing. `missing_requirements` names what; the evidence names the observations that are there |

A rule that is not met has no row. Nothing is said then, and no event is made to
fit. An assessment is no request, no execution and no action; the `action` table
and the events are made as before.

`assessment` has one row per evaluation: `rule_id`, `rule_version`, `parameters`,
`status`, the session, the first and the last record of what it is about with
their times (`timeline`, `clock`, `from_at`, `to_at`), `missing_requirements`,
`limits` (what the assessment does not say) and `detail`.
`assessment_evidence` has the observations it rests on, in order: `role`, `kind`
(`state_interval`, `control_input_part`, `warning_interval`,
`measurement_series`, `boundary`), the row of the earlier step (`event_id`,
`part_id`, `interval_id`, `series_id`), its first and last record and times, and
`detail` (what of it lies in the assessment). Every row leads to its COMMON
records through `trace`.

## What every rule keeps to

- **One rule for every aircraft.** A rule reads the common meaning of a state
  (`semantic_key`), the readings of control input, the measurement series, the
  boundaries of a session and the warning intervals. It reads no label of a
  codebook, no manufacturer code and no plugin file.
- **No parameter.** No rule of version 1 has a threshold: `parameters` is `{}`.
  A criterion the spec does not define is not made up, and none is fitted to a
  case. The rule that would need one is reported as `insufficient`.
- **Times that compare.** Evidence stands beside the anchor of an assessment only
  in the same session, from the same source, on the same timeline and clock.
  Nothing is combined because two times are close.
- **Linked sessions are not combined.** The error of the clock offset of a link
  is not measured, so no order between the records of the two sessions is
  established. Such an assessment has the limit `linked_session_not_combined`.
- **A transition is a zone, not an instant.** Between the last record of one
  state value and the first record of the next the state is not known. What was
  recorded there is counted apart:

| Zone | |
| --- | --- |
| `leaving` | After the last record of the anchor's value, before the first record of what followed |
| `away` | From the first to the last record of what was observed in between |
| `entering` | After that, before the first record of the value that came back |

- **A confirmed reset parts a flow.** The source restarted; nothing is followed
  across it.
- **What a report is.** A `semantic_key` is what the source reported, a
  `non_neutral` sample is a recorded value outside the neutral band the plugin
  gave grounds for, and a receipt time is not a sensor time (`time_kind` of a
  series). None of them is a fact about a target, a person or a cause.

## Rules

Each rule has `rule_version` 1.

### `mode.reentry` (observed)

A mode that was left and entered again.

| | |
| --- | --- |
| Reads | The state intervals of one stream of `flight_mode` or `flight_task` in one session, in time order |
| Met | An interval with a key `flight.mode.K`, then records of the stream with another key, then an interval with `flight.mode.K` again, with no confirmed reset in between |
| `insufficient` | A value in between has no `semantic_key`: it is not known that the mode was left. `missing_requirements` names the value |
| Evidence | `left`, `between`, `entered`: the state intervals. `control_input`: each part of control input on a clock that compares, with its samples by zone and reading. `measurement`: each series, with the values of the `away` zone. `warning`: the warning intervals that meet the span. `during`: what other state streams with a common meaning reported |
| `detail` | The key, the column, the `away` span, and how long the `leaving` and the `entering` zone are |
| Does not say | Why the mode changed, that a target was lost or found again, or that a person took over |

Not met: the same mode in a row with a silence in between; a mode after a reset;
a mode in another session; two streams that report a mode on two clocks.

### `control.input_while_mode_left` (observed)

Control input recorded while a mode was away.

| | |
| --- | --- |
| Reads | The control input samples in the `away` zone of an observed `mode.reentry` |
| Met | At least one sample reads `non_neutral` |
| `insufficient` | No sample reads `non_neutral` and at least one is unknown. `missing_requirements` names the reasons (`no_definition`, `unconfirmed`, `refused`, ...) with their counts |
| No row | Every sample reads `neutral`, or there is none on a clock that compares |
| `detail` | The samples of each zone by reading. Samples of the `leaving` and `entering` zones are counted and decide nothing: the mode is not known there |
| Does not say | That a person steered, who did, or which way the aircraft was told to go. An unknown sample is not a neutral one and not a missing input |

### `tracking.target_lost` (candidate)

The tracker reported its target absent after it reported it present.

| | |
| --- | --- |
| Reads | The state intervals of one stream of `tracking_state` or `target_detection_state` in one session |
| Met | An interval `tracking.target_present`, and the next interval of the stream is `tracking.target_absent`, with no confirmed reset in between. The loss lies between the last present record and the first absent one (`window_s`) |
| `insufficient` | No value of the stream has a target key. `missing_requirements` names the values, which stay raw codes |
| Evidence | `present`, `absent`, and `present_again` when the next interval reports a target present |
| Does not say | That the target physically left: it is what the tracker reported. A target reported present again is not shown to be the same one, because the contract carries no identity of a target |

Not met: `tracking.enabled` and `tracking.disabled` alone; a present interval and
an absent one with another value or a reset between them.

### `record_end.without_landing` (observed)

The records of a session end while the aircraft was last observed in the air.

| | |
| --- | --- |
| Reads | The boundaries of the session (step 3) and its last state intervals |
| Met | The session has the boundary `last_observed` on `on_ground`, and no state stream on a clock that compares ends with `flight.phase.landing`, `flight.phase.landed` or `flight.phase.ground` |
| Evidence | `last_record`; `last_state`: the last interval of each state stream and how long before the end it was last recorded; `measurement`: each series with its last and its highest value and how long before the end; `last_control_input` |
| Does not say | That the flight ended there. A record ends when the recorder stops, the storage fills or the file is cut |

Not met: a session with a `landing` boundary; a session made from a session key
alone, which has no `on_ground` record.

### `impact` (candidate, never met)

No rule for an impact is defined. A change of acceleration, attitude or height
is abrupt only against a criterion, the spec defines none, and one fitted to a
case would not hold for another aircraft or another sensor.

| | |
| --- | --- |
| `insufficient` | For every session with `record_end.without_landing`. `missing_requirements`: a `criterion` for acceleration, attitude or height |
| Evidence | `last_record` and the measurement series that are there |
| Does not say | Anything about an impact. One record with a high value, or a record that ends, is none |

## What is not read yet

| Missing | Effect |
| --- | --- |
| Attitude (`roll_deg`, `pitch_deg`, `yaw_deg`) | Not read. The columns have a frame and a wrap-around that a rule would have to define first |
| A criterion for an abrupt change | `impact` stays `insufficient` |
| An identity of a target | `tracking.target_lost` cannot say that one target was found again |
| A measured error of a clock offset | The observations of a linked session are not put beside those of the other |

## Versions

`analysis_run.rule_versions` names `assessment` (step 10) and `rule:<rule_id>`
for each rule, and each row has its `rule_version`. A result made under another
version of a rule is not taken for one made under this one. An analysis DB of
schema 7 is migrated in place; its earlier runs have no assessment.
