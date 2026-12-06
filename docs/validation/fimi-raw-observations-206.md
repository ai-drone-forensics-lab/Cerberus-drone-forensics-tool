# FIMI BOX raw observation context (#206)

Revision 1 BOX NAV/ATTITUDE records now carry `fimi_box_raw_observation` in Common row quality and the plugin scenario report. Each object preserves profile, parser, input/file scope and original field locators.

- NAV keeps raw `task_mode`, `ai_vision_on`, `trk_status` together. `raw_mode11_ai1` compares two same-record codes; missing/ambiguous values remain null. Target loss and same-target reacquisition remain null.
- ATTITUDE keeps four source-native stick values and exact `raw_zero`/`raw_nonzero` comparisons. Missing, ambiguous, unlocated or non-finite fields remain `unknown`. Zero comparison is not hardware neutral calibration, physical direction or command attribution.
- The report includes separate `raw_control_samples` and file-scoped per-axis counts. It does not join NAV and RC streams or create new engine assessments.

The shared observation schema, engine rules, axis neutral bands/directions, tracking semantic keys, mobile RC definitions, coordinates and clocks are unchanged. Loader `fimi.common.v18.box-raw-observations` changes processing identity; derived report `fimi.scenario-observations.v4` identifies the added fields. Existing reports are not edited in place.

## Evidence and limits

Read-only verification of the supplied 35 BOX files and 12 playback files compared 10,409 near-time RC pairs. The BOX52/53/61/63 Follow samples that could be joined had all four raw values zero. Some Android records disagreed with mobile raw512 even after selecting stable windows; this does not justify a universal neutral band. Constant and weakly correlated axes are not calibration evidence. BOX55 also had weaker GPS correspondence and is not strong axis-validation evidence.

The original iOS SDK (SHA-256 `6e37eeda400ee565f9c5adaf41970b97b225dc30fbb14e7e9c6b9ea09caa458d`) has FollowCVErrorCode values 0–12/255, excluding BOX code20. Its CV group 0x0F is absent from the inspected playback files. Code20 remains present while `ai_vision_on=0`. These facts do not establish the BOX tracking enum. Synchronized tracking video or a verified internal definition, and controlled single-axis RC logs, are still required for physical interpretations.

Focused tests cover negative scope, duplicate/missing fields, failed parses, finite numeric comparisons, source references and report boundaries. The parser→Common→Analysis integration test checks that metadata survives while BOX controls and tracking remain unconfirmed.
