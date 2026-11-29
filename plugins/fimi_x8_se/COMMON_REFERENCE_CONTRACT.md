# Common code-reference contract (#136)

Loader `fimi.common.v7` emits the common keys consumed by engine PR #136:

- `quality_json.<state column>.context.code_meaning`: codebook, scope, code,
  label, basis, optional enum/evidence.
- `quality_json.warning_events_json.context.warning_bits`: codebook, scope,
  basis, raw, active[{code, definitions}], evidence.

The existing fimi_interpretation/fimi_warning_interpretation entries remain as
plugin audit context. They are not a second event source; the engine reads the
common keys only. Original values/types, source_refs, source locations, raw
masks and basis links are unchanged. No existing Common DB is edited in place.

## Explicit meaning and warning bases

State meanings retain the reviewed basis:

| State source | basis |
| --- | --- |
| Reviewed iOS SDK | reference_sdk_verified |
| Reviewed Android app | reference_app_supported |
| BOX reference with cross-source support | cross_source_supported |

Warning definitions need an explicit mapping, not a copy of their plugin status
`reference_app_definitions` (which #136 does not accept as a basis):

| Warning scope | basis |
| --- | --- |
| android_FCS_bitmask_profile_revision_1 | reference_app_supported |
| box_FCS_bitmask_profile_revision_1 | cross_source_supported |

Other scopes/statuses do not emit common references. This is reference support,
not confirmation that a warning was displayed, an action executed, or a physical
cause independently observed. Same-record reference predicate assessment is supplementary evidence only;
app display replay remains unperformed. See WARNING_REFERENCE_CONDITIONS.md.

## Preserving evidence and uncertainty

- version→codebook; state status→basis; raw_masks→raw; active_bits code/definitions→active.
- Every definition (including all conditions and config index) is retained.
  Undefined active bits have an empty definitions list; zero masks give active=[].
- Common evidence.plugin_details retains native enum labels/UI wording, the
  original warning reference status, per-bit status and displayed/condition limits.
  Legacy plugin audit context also remains intact. No input object is mutated.
- fimi_tracking_assessment and fimi_height_assessment remain separate. Unconfirmed
  candidates and unknown height origins never become code_meaning/warning_bits.
- Reference labels do not become generic event.meaning=confirmed merely by being
  accepted. The engine's reference carries an interpretation, not a new command.

## Versioning and integration test

v7 invalidates prior completion identities; normal processing replacement must
create a new Common publication. v2/v3/v4/v5/v6 completions are not adopted as v7.
Do not directly load old and new publications side by side into active analysis.

`test_fimi_common_reference_pipeline` parses six generated native BOX frames,
maps, normalizes and loads a fresh Common, then runs Analysis and traces a
warning interval through Common to Evidence. It checks state reference labels,
two active-code intervals (one undefined), cleared endings, no candidate
promotion, no actions, DB integrity/FK and duplicate-free repeat loading.

This test requires #136 (Analysis schema4) and is explicitly skipped on the
standalone #135 parent engine. It must pass in a local #135+#136 integration.
The test is not a full113 raw pipeline rerun or a real-flight correctness proof.

Limited same-record warning predicate assessment (not app display): [WARNING_REFERENCE_CONDITIONS.md](WARNING_REFERENCE_CONDITIONS.md).
