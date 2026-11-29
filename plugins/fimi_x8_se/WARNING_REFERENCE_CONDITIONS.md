# Limited reference warning-condition assessment

Loader fimi.common.v7 adds `context.fimi_warning_condition_assessment` and a copy
under `warning_bits.evidence.plugin_details.condition_assessment`. Active codes,
all candidate definitions, masks, text, unknown bits and generic basis are unchanged.

## Evidence and supported operation

Reference APK SHA-256
3e8e8af37ca8934a20fa697e58c28eecb3ad226ef45282570eeeca8dd1d36093:

- h6/u2.p (AutoFcHeart) treats phase2/3/4 as in-flight.
- h1/c.f0 filters definitions by IsInFlight and then compares CtrlMode or
  FlightPhase. c0/d0 exclude every listed value for negative comparisons.
- This implementation supports a single positive equality or an all-negative
  list, for the current reference definitions. Other shapes stay unconfirmed.
- Alarms.json contains `ConditionBits`; ActionBean and h1/c.f0 refer to
  `ConstraintBits`. No verified alias/custom-deserializer equivalence was
  recovered. Those conditions and future predicate keys are not assumed.

## Strict scope

Only validated behavior values of the exact same source record are eligible.
Conflicting/missing values are unresolved. No as-of join, interpolation or state
lookup across records, files, sources or clocks is performed. The common Android
FcErrCode message does not contain its heartbeat state, so its state-dependent
conditions remain unconfirmed. BOX navigation often contains all fields in one
frame; its phase is still a BOX phase, not the app's simultaneous phase.

Each reference definition has config_index, code and criterion results:

- `matched_reference_predicates`: all supported predicates match these raw
  source values. This is not a displayed-warning or physical-flight verdict.
- `not_matched`: at least one supported necessary predicate is false.
- `unconfirmed`: a required field or predicate shape/alias is unresolved.

The assessment includes source_record_id, observed_fields, source_refs and
explicit limits. It applies to one observation only, never an entire warning
interval. If Analysis carries the first observation's evidence on an interval,
that does not extend this assessment to subsequent records. App suppression,
inhibition timing, display priority, speech and UI history are not replayed.

All definitions stay in `warning_bits.active[].definitions`; none is removed by
this assessment. This allows later review without losing original alternatives.
Unknown tracking and height assessments remain separate and cannot become
common state meanings. Engine product code is unchanged.

## Validation and remaining evidence

Tests cover flight/ground, phase-specific definitions, all-negative CtrlMode,
unknown phase, missing Android state and the ConditionBits/ConstraintBits mismatch.
The native BOX pipeline test confirms storage through Common/Analysis and trace.

BOX target enum, mobile altitude origin and BOX emergency8/9 applicability remain
unconfirmed. This predicate assessment does not resolve them. See
[REMAINING_PLUGIN_EVIDENCE.md](REMAINING_PLUGIN_EVIDENCE.md).

`reference_predicate_evaluation=same_record_partial` explicitly marks the new
assessment. The retained `condition_evaluation=not_performed` describes complete
manufacturer/app applicability resolution, which this limited step does not
perform. It must not be read as a displayed-warning result.
