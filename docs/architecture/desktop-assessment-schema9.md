# Desktop assessment inspection

- The Desktop reader accepts Analysis schema versions 5–9 and validates the columns used by the selected version. Schema 9 requires `session_link.clock_relation` and `assessment_evidence.bearing`, `link_id`, `shift_s`, and `time_error_s`. Missing columns and newer versions are rejected; browsing does not migrate databases.
- Assessment lists and details retain the stored `observed`, `candidate`, `not_met`, and `insufficient` states. Unknown states are explicit. Counts represent evaluation rows, not distinct physical incidents. `not_met` does not establish that no accident occurred.
- Evidence retains its stored order and `supports`, `opposes`, or `context` bearing. Schema 8 NULL values remain unclassified. Evidence navigation resolves the referenced record's own original and source session.
- Evidence times are displayed on the source clock. A separate assessment-clock range applies the stored `shift_s` exactly once and displays `time_error_s`. The reader does not infer a shift from `offset_s`.
- Session details distinguish the measured `clock_relation` from legacy timeline placement (`offset_s` and `time_relation`). They expose direction, measurement method, error, valid spans, failed measurement reasons, and deferred combination reasons. Related-session navigation also works for relative clocks without UTC.
- Stored parameters, missing requirements, limits, and rule versions remain inspectable. The impact 5g threshold is an unvalidated candidate criterion, not confirmation of a physical incident.

## Verification

`tests/desktop/make_assessment201_fixtures.py` creates isolated synthetic fixtures from migration SQL supplied with `--migrations`, under a new `--output` directory. The schema 9 verification used the engine migration from commit `62b04de9d9ac2cd986ef0856f9d8fb443a89471b` (engine PR #199). No repository migrations or existing evidence databases were changed.

Run the Desktop smoke executable with `--verify-assessments201 <fixture-directory>`. It checks versions 5–9, legacy NULLs, all four states, evaluation counts, positive and negative stored shifts, measured/unmeasured/pending links, unlinked assessments, original resolution, required-column failures, and future-version rejection. Native WPF checks render the list and detail, exercise related-session navigation, and save screenshots under the fixture directory. Input database hashes must remain unchanged.

These synthetic fixtures verify display and navigation semantics, not impact-rule accuracy on acquired flight data. Existing schema 8 results are also checked with `--verify-result-schema <external-analysis.json>`.
