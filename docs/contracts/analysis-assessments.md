# Assessments: what the observations of a session establish together

Issues #179, #181, #196 and #203, analysis schema 9, step 10
(`engine/src/cerberus_engine/analysis/assess.py`). The steps before keep each
observation by itself. An assessment puts those of one session together under one
rule and says what they establish, or why the rule could not be applied. Under
`impact` the observations of a linked session stand beside them, where the
measured relation of the two clocks allows it.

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
| `not_met` | The rule was applied, nothing it requires is missing, and its conditions are not met: an observation stands against it (`detail.opposes`) or one it requires is not there (`detail.unmet`). Only `impact` gives it |
| `insufficient` | The rule could not be applied because something it requires is missing. `missing_requirements` names what; the evidence names the observations that are there |

`not_met` and `insufficient` are two results: data that is there and speaks
against, and data that is not there. A rule that has nothing to be applied to has
no row. Nothing is said then, and no event is made to fit. An assessment is no
request, no execution and no action; the `action` table and the events are made
as before.

`assessment` has one row per evaluation: `rule_id`, `rule_version`, `parameters`,
`status`, the session, the first and the last record of what it is about with
their times (`timeline`, `clock`, `from_at`, `to_at`), `missing_requirements`,
`limits` (what the assessment does not say) and `detail`.
`assessment_evidence` has the observations it rests on, in order: `role`, `kind`
(`state_interval`, `control_input_part`, `warning_interval`,
`measurement_series`, `boundary`), the row of the earlier step (`event_id`,
`part_id`, `interval_id`, `series_id`), its first and last record and times, and
`detail` (what of it lies in the assessment). Under a rule that weighs evidence
`bearing` says what the observation does for the rule: `supports`, `opposes`, or
`context` (it is named and decides nothing). An observation of the other session
of a linked pair has `link_id`; its `from_at` and `to_at` are on its own clock,
`shift_s` moves them onto the clock of the assessment and `time_error_s` is the
error of that. Every row leads to its COMMON records through `trace`.

## What every rule keeps to

- **One rule for every aircraft.** A rule reads the common meaning of a state
  (`semantic_key`), the readings of control input, the measurement series, the
  boundaries of a session and the warning intervals. It reads no label of a
  codebook, no manufacturer code and no plugin file.
- **Parameters are in the row.** No rule of version 1 has a threshold:
  `parameters` is `{}`. `impact` has engine constants, the same for every
  aircraft, and each of its rows carries them in `parameters`. None is fitted to
  a case. What no criterion is set for is named (`detail.no_criterion`) and
  decides nothing.
- **Times that compare.** Evidence stands beside the anchor of an assessment only
  in the same session, from the same source, on the same timeline and clock.
  Nothing is combined because two times are close.
- **A linked session, only through the measured clock relation.** A link alone
  establishes no order between the records of two sessions. Step 3 measures the
  relation of the two clocks of a linked pair with its error (below). An
  observation of the other session stands beside the anchor only where what is
  said holds for every shift within that error; where it holds for one shift and
  not for another it is not combined and `detail.cross_source` keeps the reason.
  Only `impact` combines. The other rules read one session and carry the limit
  `linked_session_not_combined` when their session has a linked pair.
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

## The clock relation of a linked pair

`session_link.clock_relation` (step 3, `links.py`), for every linked pair:
aircraft time = device time + `aircraft_minus_device_s`, within `error_s`,
between the clocks named under `aircraft` and `device` (on UTC the clock COMMON
names, else the relative clock stretch) and over the times named there
(`from_at`, `to_at`). `records` are the aircraft and device record of each pair
it rests on. `offset_s` is kept and read by the steps before as it was.

| `method` | Measured from | `error_s` |
| --- | --- | --- |
| `track` | The GNSS tracks of the two sessions. Shifts from -30 s to +30 s are scored by the mean distance of the device fixes from the aircraft track at the shifted time (steps of 0.5 s, 0.05 s around the best) | Every scored shift whose mean distance is within 2 times the best fits as well as the best. The true shift lies between the scored shifts next below and next above them; `error_s` is the larger distance from the shift to those two. `fit` holds the numbers |
| `boundaries` | The boundaries both sessions observed, when the tracks give nothing and `offset_s` came from them | Each boundary lies between the last record of the state before and the first record of the new state, on each side. `error_s` is how far the common part of those intervals reaches from the shift, or the farthest of them when they have no common part (`consistent` false) |

The mean is used and not the median: in a flight that hovers most of the time
the median hardly moves with the shift, and the stretches where the aircraft
moves are what tells the time. No threshold in metres decides the result, so a
slow flight has a relation with the error its tracks leave.

`status` `not_measured` names the `reason`: `no_track_pairs` (fewer than 10
fixes on the track of the other), `not_settled` (the shifts that fit reach the
end of what could be scored), `boundary_step_unknown`, `several_clocks`.

The relation is that of the records it was measured on. The fixes an app writes
are the aircraft's own, received later, so a delay between an aircraft record
and its reception is part of the shift; a record the device makes by itself has
no such delay, and that is not measured. It is used no further than 5 s outside
the times it was measured over.

`session_flow.time_error_s` of an item placed by a link is this error where the
relation is measured, its shift is the offset of the link, and the item lies on
the device clock it holds for; else it is NULL.

## Rules

Each rule has `rule_version` 1, except `impact`, which has 3.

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

Not met: a session with a `landing` boundary. A session that has no `on_ground`
end at all (one made from a session key, say) is read by the next rule.

### `record_end.flight_phase` (observed)

How the records of a session end, by the flight phase its source last reported.
Issue #181: a recording that ends with its key has no `on_ground` record, so the
rule above says nothing of it.

| | |
| --- | --- |
| Applies to | A session with neither a `landing` boundary nor `last_observed` on `on_ground`. Its end is the last record of the session (`key_end`, say), which is the end of a record or of a key and no landing |
| Reads | The state intervals of each stream of `flight_state` or `flight_substate` in the session that has a `flight.phase.*` key and whose times compare with the last record |
| `end_reading` `in_flight_phase` | The last interval is `takeoff` or `airborne`, last recorded no more than `STATE_GAP_S` (5 s, the bound a state is taken to be held for) before the end |
| `end_reading` `landing_reported` | The last interval is `landing`, `landed` or `ground`; or it is `preflight` and the phase before it was one of those |
| `end_reading` `before_flight` | The last interval is `preflight` and no flight or landing phase lies before it |
| Evidence | `last_record`; `last_phase` with how long before the end it was last recorded; `phase_before` with the length of the transition zone after it; `last_state` of the other state streams; `last_control_input`; `measurement` |
| Does not say | That the flight ended there, or how. It is what the source reported |

It is `insufficient` when neither a landing nor a flight phase at the end is
shown:

| `missing_requirements` | When |
| --- | --- |
| `landing_phase` | A flight phase, then `preflight`, and no landing phase in between. The one `preflight` record is not taken for a landing, and the flight phase is not drawn on to the end. The assessment reaches from the last record of the flight phase to the end; what the aircraft did in between is not known |
| `phase_record_at_end` | A flight phase last recorded more than `STATE_GAP_S` before the end |
| `agreement` | Two streams read the end two ways |
| `semantic_key` | The codes at the end have no phase key |
| `comparable_clock` | The session has phase records, none on the clock of its last record |
| `flight_phase_record` | The session has no record of a phase |

The last two are what tells a session without the records from one whose records
could not be read. A confirmed reset is not looked across. No boundary of a
session is made of a phase, and no `on_ground` value is filled in.

### `impact` (candidate, not_met or insufficient)

Rule 4, issues #196 and #203. A peak of measured acceleration in the air, with
another observation beside it and none against it, is a candidate for an impact.

**What is held against a threshold.** The norm of acceleration a sensor measured
(`acceleration_norm`). A series counts when its reference is a `sensor` with
status `supported` and its basis is not `unconfirmed`; a value in `m/s2` is
divided by standard gravity.

| `parameters` | Value | |
| --- | --- | --- |
| `acceleration_min_g` | 5.0 | A norm of this or more is a peak |
| `standard_gravity_m_s2` | 9.80665 | One g, for a series in `m/s2` |
| `window_s` | 5.0 | How far apart two observations of one occurrence may lie, and how long an episode may be. The bound a state is taken to be held for (`STATE_GAP_S`) |
| `state_hold_s` | 5.0 | How long before the peak a state may have been last recorded |

Why 5 g: an aircraft that holds its height reads 1 g, and one that holds it in a
turn banked by an angle reads 1 / cos(angle), 2 g at 60 degrees. 5 g in flight
would take a thrust of five times the weight. A body that stops from 1 m/s
within 20 ms reads about 5 g. The value is set from that and not from the values
of a case. It is not validated on flight data, and every row says so
(`threshold_not_validated_on_flight_data`).

**No criterion.** `detail.no_criterion` names what decides nothing: a change of
attitude (`no_attitude_in_the_contract`: the contract carries no attitude, and
the COMMON columns have no frame the spec fixes), a change of height
(`no_validated_threshold`) and two sensors that differ (`sensor_disagreement`:
`no_validated_criterion`). The height series around the anchor, and for the
peaks of one sensor what each other verified sensor read around them
(`other_sensor_around_peak`), are evidence with `bearing` `context`.

**A run and its episodes.** A run is the peaks of a session on one clock, each
less than `window_s` after the one before. A sensor that keeps reading the
threshold makes one run of a whole flight, so a run is not an occurrence and
nothing is said of it as a whole. Issue #203: a run of 154 s was weighed as one
episode, by the state before its first peak and the ground after its last.

An episode is the peaks of a run in one reported state, no more than `window_s`
before the last of them. A run is cut where what the streams that tell flight
from ground report changes, and each part into stretches of `window_s` counted
back from its last peak. What stands for and against is weighed at each episode
(`detail.anchor` `acceleration_episode`, `detail.episode`; `detail.run` names
its run), so nothing further apart than the window is put together.

| Condition | Read from | |
| --- | --- | --- |
| In the air before the peak | What each stream of `on_ground`, `flight_state`, `flight_substate`, `flight_mode` and `flight_task` last reported at or before the peaks of the episode, no longer than `state_hold_s` before and with no confirmed reset in between. A stream of a linked session is read at the first and at the last peak, where one interval holds the peak for every shift within the error | `on_ground` 0, `flight.phase.takeoff` or `airborne` supports. `on_ground` 1, `flight.phase.landing`, `landed`, `ground` or `preflight`, or `flight.mode.auto_land` opposes |
| Something beside the peak | `second_sensor`: a second sensor has a peak in the episode. `ground_contact_after_peak`: `on_ground` was 0 before the peak and is 1 within `window_s` after the last peak, and it is told from a landing (below). `records_end_after_peak`: the records of the session end within `window_s` after the last peak with no landing shown. `linked_records_end_after_peak`: those of a linked session do, and after the last peak of the run as well, for every shift within the error | One of them |

**The ground after a peak.** Every flight that lands ends on the ground, so
`on_ground` changing to 1 stands beside a peak only where it is told from that.
`detail.not_counted` names a contact that is not counted, with every reason:

| `reasons` | |
| --- | --- |
| `landing_reported` | A stream reported a landing under way (`flight.phase.landing` or `flight.mode.auto_land`) at the peak or from the peak to the contact. Where it began after the peak the interval is evidence (`landing_before_ground_contact`) |
| `peaks_sustained` | The run has gone on for longer than `window_s`. Peaks that go on until the aircraft is down end with the flight; they mark no moment before it |
| `no_flight_phase_reported` | No stream reported a flight phase before the peak, so nothing would have reported a landing |

| `status` | When |
| --- | --- |
| `candidate` | A peak, in the air before it, something beside it, nothing against it |
| `not_met` | Something against it, or nothing beside it |
| `insufficient` | `flight_state_before_peak`: no stream tells flight from ground before the peak. `clock_relation`: what would stand beside the peak is in a linked session that the clock relation does not place, or whose order with the peak it leaves open. `flight_phase_before_ground_contact`: all that follows the peak is a ground contact with the one reason `no_flight_phase_reported` |

**Rows.** An episode that is a candidate has a row, from its first to its last
peak: no more than `window_s`. Episodes of one part of a run that follow each
other and read the same of the same sensors without being a candidate are
written as one row; `detail.episode.episodes` says how many. A sensor that reads
the threshold through a flight gives a few `not_met` rows and no occurrence, not
a row for every five seconds.

**The end of the records.** Where the records of a session end with no landing
shown (the sessions `record_end.without_landing` is observed for, and those where
`record_end.flight_phase` shows a flight phase and no landing) and no episode of
the session lies within `window_s` before the end, the end has a row
(`detail.anchor` `record_end`), from the record of the boundary to the last
record of the session on its clock.

| `status` | When |
| --- | --- |
| `candidate` | An episode of a linked session lies within `window_s` before the end and the peaks of its run are over by the end, both for every shift within the error, and the session of the episode reports nothing against it. An episode on the ground or at a landing is not the one the end stands beside while another is in the air |
| `not_met` | Every such episode has something against it. Or a verified series, of the session or of a linked one, has values in the window before the end and none is a peak (`no_acceleration_peak_before_end`, `no_linked_acceleration_peak_before_end`). Or those of a linked one are peaks of a run that goes on after the end (`linked_peaks_go_on_after_end`): the end is not where its peaks stop |
| `insufficient` | `measurement`: no acceleration series on the clock of the end. `verified_measurement`: none whose reference and basis are confirmed. `sample_in_window`: no value in the window before the end; a gap in the samples is not read as a fall. `clock_relation`: a linked session has a verified series and is not placed |

**Rows and occurrences.** A pair that is combined gives a row in each session.
Both describe one occurrence, and each names the observation of the other
session through `assessment_evidence.link_id`. `detail.occurrence` of a candidate
names the episode it is of: `session_id`, `first_record_id` and `last_record_id`
(the records of its first and last peak). The two rows of a pair carry the same
value. Occurrences are counted by it and not by rows, and a candidate is not an
impact that happened (limit `a_row_is_not_an_occurrence`). Two candidates of one
run (`detail.run`) may still be one event that lasted longer than the window.

**Why a linked session is not combined** (`detail.cross_source`, `reason`):

| `reason` | |
| --- | --- |
| `clock_relation_not_measured` | The link has no measured relation (`clock_relation` gives why) |
| `clock_not_related` | The record lies on another clock than the relation holds for |
| `outside_measured_span` | The record lies more than `window_s` outside the times the relation was measured over |
| `time_error_exceeds_window` | The end lies inside the window for one shift within the error and outside for another |
| `order_not_established` | The end lies after the last peak for one shift within the error and before it for another. An end that may lie before the peak stands beside nothing |
| `time_error_spans_state_change` | The error reaches over a change of the state |
| `outside_window` | The end lies outside the window for every shift. Nothing is missing; it is not beside the peak |
| `end_before_last_peak` | The end lies before the last peak of the episode, or of the run it belongs to, for every shift: the peaks go on after it |
| `not_in_the_air` | Under a row of the end of the records: an episode before the end was reported on the ground or at a landing, and another is the one the end stands beside |
| `no_sample_in_window` | The linked series has no value in the window |

| | |
| --- | --- |
| Does not say | That an impact happened, what the aircraft hit, why, or that it was damaged. One record with a high value alone, a record that ends alone, a missing landing phase or one `preflight` record is none. Limits: `candidate_not_confirmed`, `threshold_not_validated_on_flight_data`, `no_criterion_for_attitude_or_height`, `no_statement_on_cause_or_damage`, `a_row_is_not_an_occurrence` |

## What is not read yet

| Missing | Effect |
| --- | --- |
| Attitude (`roll_deg`, `pitch_deg`, `yaw_deg`) | Not read. The contract has no attitude quantity, and the columns have a frame and a wrap-around that a rule would have to define first |
| A validated threshold for a change of height | The height series is context of `impact` and decides nothing |
| Validation of `acceleration_min_g` on flight data | `impact` stays a candidate with the limit `threshold_not_validated_on_flight_data` |
| Whether a sensor reads the threshold without an impact (vibration, noise) | No criterion tells such a sensor from another. Its episodes are `not_met` while nothing stands beside them, and the ground after its sustained peaks is not counted; a second sensor in the same episode, or records that end after it, still make a candidate |
| An identity of a target | `tracking.target_lost` cannot say that one target was found again |
| The delay of a record the device makes by itself | The clock relation is that of the fixes the device received |
| Linked sessions under the other rules | They read one session |

## Versions

`analysis_run.rule_versions` names `assessment` (step 10, 0.4.0 with issue #203; `impact` is rule 4)
and `rule:<rule_id>` for each rule, and each row has its `rule_version`. A result made under another
version of a rule is not taken for one made under this one. An analysis DB of
schema 7 or 8 is migrated in place; rows of earlier runs keep their status, and
their evidence has no `bearing`.
