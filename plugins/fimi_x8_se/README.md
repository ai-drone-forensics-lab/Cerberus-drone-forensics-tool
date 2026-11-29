# FIMI X8 SE 2022 V2

The common parser passes this plugin a ready `ParsingTarget`. Each decoder returns typed fields, source locations, and diagnostics for one original record at a time.

- Aircraft sources include BOX frames and DCIM file metadata.
- Android and iOS sources include supported playback and SDK logs, settings, and app preferences. Android also includes the installation cache and thumbnail metadata.

Install the plugin dependency to read protected flight logs.

```sh
python -m pip install -r plugins/fimi_x8_se/requirements.txt
```

Run the source-parsing tests from the repository root with the engine installed.

```sh
python -m unittest discover -s engine/tests/integration -p test_fimi_source_parsing.py
```

## Common field mapping

Call `map_prepared_inputs` with the open case, prepared inputs, a new output directory, and the plugin registry used by the common parser.

```python
from plugins.fimi_x8_se.mapping import map_prepared_inputs

mapped = map_prepared_inputs(case, prepared_inputs, output_dir, registry=registry)
```

Each mapped JSONL line contains one source record, its typed parse snapshot, and its mapped observations. The manifest records the selected parse runs, record ranges, and SHA-256. Records from unconfirmed attempts stay in the separate partial artifact.

For an independently verified mobile acquisition, pass `app_evidence_scopes={input_source_id: scope_id}` using the registered input UUID. The scope allows later stages to check whether playback and relay logs belong to the same app acquisition.

## Normalization

Pass the mapped manifest and a new output directory to the normalizer.

```python
from plugins.fimi_x8_se.normalization import normalize_mapped_handoff

final = normalize_mapped_handoff(mapped.mapped_manifest, final_dir)
```

The normalizer verifies the mapped artifact and selected parse runs before adding the `normalization` object to each eligible record. The final directory carries the sealed inputs and final JSONL so the loader can verify the handoff. An SDK sibling linked by a verified mobile session match carries the evidence in `normalization.session_link`.

## Common loading

Load the final manifest into the open case with the [Common loader](COMMON_LOADING.md). To run all three stages from prepared targets in one call, use `plugins.fimi_x8_se.engine_flow.process_prepared_inputs`.

## Analysis interpretation

See [the interpretation contract](ANALYSIS_CONTRACT.md) before interpreting requests, raw state codes, unknown height references or segmented track lengths.

## BOX navigation and receipt-clock extent (#130)

Common loader `fimi.common.v7` applies these source-specific projection rules;
existing v1 Common publications must be reprocessed, not adopted as v2 results.
Parsing, mapping v3 and normalization v13 artifacts remain sealed and readable.
The loader recomputes file evidence from the mapped artifact and checks its hash
and record count before using any projected clock extension.

- BOX 0x0A/431B coordinates with an explicitly reported `numsv=0` are withheld
  from current-position columns, even without a mobile match. They stay in the
  parse snapshot and coordinate quality context with source references and
  `FIMI_GNSS_NO_SATELLITES`. Reported home points remain a separate observation;
  no undocumented meaning is assigned to `ctrl_type`, `nav_flags` or `nav_level`.
  Missing satellite counts are not treated as zero. The original position-datum
  link is retained as stream evidence, not as certification of a valid fix.
  Thus a real navigation failure still breaks the track; it is not disguised
  as a time-only record that could bridge neighbouring fixes.
- BOX 0x32/519B is a distinct attitude/control-frame message, not a missing
  0x0A GNSS fix. Its time_position rows use `box_attitude`; source observation
  roles and frame names remain in quality context. Height and its origin are
  preserved. Coordinates are not copied from another record. Its scoped bases
  still describe the original parsed observation role, before Common projection.
- A verified aircraft/app correspondence can extend its constant UTC-minus-boot
  offset to the observed extent of the **same BOX file**, only when the sealed
  source has recognized, checksummed, consecutively ordered counter records, no
  backward counter/reset/wrap and one unchanged source hash. Leading raw bytes
  and terminal truncated frames are excluded; only the first through last
  complete counter frame can receive an extended UTC. Internal unverified bytes
  or a later complete frame after a truncated span refuse extension. BOX does
  not use the mobile parser's file_complete field. Equal ticks in
  distinct adjacent frames are allowed. No UTC is borrowed from another file or
  inferred from a filename. Without this receipt the old heartbeat-only extent
  remains in force; outside it UTC is absent.
- `value_basis.definition.clock_extent` names the heartbeat span, applied span,
  endpoint evidence and each extrapolation distance. The 0.2 s receipt residual
  is **not** a bound on sensor latency or extrapolated clock drift. Both remain
  explicitly unconfirmed; `clock_drift_bound_s` is null. This extension is a
  source-counter continuation model, not an independently measured UTC truth.

The engine's stream ranking, position checks, track breaks and takeoff/landing
point selection are unchanged. These rules do not implement engine issue #129.

Reviewed Android/BOX mode, tracking, warning and height semantics are documented in
[ANDROID_BOX_SEMANTICS.md](ANDROID_BOX_SEMANTICS.md). Reference interpretations do not establish requests or physical events.

Common-key delivery and retained audit context: [COMMON_REFERENCE_CONTRACT.md](COMMON_REFERENCE_CONTRACT.md).

Limited same-record warning predicate assessment (not app display): [WARNING_REFERENCE_CONDITIONS.md](WARNING_REFERENCE_CONDITIONS.md).
