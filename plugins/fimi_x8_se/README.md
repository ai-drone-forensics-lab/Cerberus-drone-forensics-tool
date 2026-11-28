# FIMI X8 SE 2022 V2

The common parser passes this plugin a ready `ParsingTarget`. Each decoder returns typed fields, source locations, and diagnostics for one original record at a time.

- Aircraft sources include BOX frames and DCIM file metadata.
- Android and iOS sources include supported playback and SDK logs, settings, and app preferences. Android also includes the installation cache and thumbnail metadata.

## Reviewed playback messages and phase flags

Mobile parser ruleset v4 decodes five additional fixed wire layouts while retaining
their complete original `raw_body`: `04:17` (AckGetLowPowerOpt), `0C:05` (battery),
`11:01` (normal no-fly restriction geometry), `11:03` (NFZ state) and `0B:04`
(remote-controller state). Length mismatches and unsupported NFZ shapes remain
unsupported raw records. Restriction coordinates are not aircraft navigation fixes.
Battery encodings without reviewed units remain typed source values.

The semantic review used a decompiled Android reference APK (versionCode 44).
Its hash has not been matched to the APK actually installed on the acquired device.
The phase-bit meanings and unreviewed encodings therefore remain unconfirmed.
The side investigation covered selected playback and BOX navigation records; its
results do not substitute for a complete mixed-input regression of the integrated code.

Mapping v3 publishes the four observed low-power options of `04:17` as a configuration
`response`, without inventing the missing request, a success verdict, user identity
or a flight execution. Mapping v1/v2 artifacts retain their original rule tables.
Parser and mapping versions participate in processing-job identity.

The BOX field historically named `takeoff_phase_bits` remains in the parsed snapshot
as an unconfirmed bit field, with its source offset and checksum. Mapping v3 withholds
it from `control.flight_action`: motor startup/flight-cycle/stop associations in the
observed bytes do not establish a command or an independently verified action code.
Raw flags `0`, `16`, `64`, `80`, and `144` must not be counted as repeated executions.
The original `flight_phase`, `in_air` and motor fields remain available as state evidence.
Missing request records are not manufactured from those state changes.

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
from plugins.fimi_x8_se.mapping_handoff import map_prepared_inputs

mapped = map_prepared_inputs(case, prepared_inputs, output_dir, registry=registry)
```

Each mapped JSONL line contains one source record, its typed parse snapshot, and its mapped observations. The manifest records the selected parse runs, record ranges, and SHA-256. Records from unconfirmed attempts stay in the separate partial artifact.

Confirmed original BOX records carry `record_ref.structure.box_file_group_key` as
`<registered input UUID>/<registered file UUID>`. Aircraft-only and mixed-platform calls
use the same rule. This is a source log grouping key, not a declaration that a file is
one physical flight. Native session IDs and original file references are preserved.

For an independently verified mobile acquisition, pass `app_evidence_scopes={input_source_id: scope_id}` using the registered input UUID. The scope allows later stages to check whether playback and relay logs belong to the same app acquisition.

When one registered Android input contains more than one `com.fimi.app.x8h` package
root (for example, a TAR representation and an extracted representation), the mapper
qualifies that acquisition scope separately for each root. The qualification is derived
from the registered input UUID and package root. `app_evidence_scope_basis` records
the original acquisition scope, input UUID, package root and rule. Every file and record
keeps its identity, hash and order: copies are neither dropped nor selected arbitrarily.
Playback and relay must still match within each qualified scope. Multiple candidates
inside one root remain ambiguous; a counterpart in another root cannot supply UTC.

## Normalization

Pass the mapped manifest and a new output directory to the normalizer.

```python
from plugins.fimi_x8_se.normalization_handoff import normalize_mapped_handoff

final = normalize_mapped_handoff(mapped.mapped_manifest, final_dir)
```

The normalizer verifies the mapped artifact and selected parse runs before adding the `normalization` object to each eligible record. The final directory carries the sealed inputs and final JSONL so the loader can verify the handoff. An SDK sibling linked by a verified mobile session match carries the evidence in `normalization.session_link`.

The lower-level normalizer keeps its conservative default: without an explicit
`anchor_tolerance_ms`, app UTC is withheld. A finite nonnegative scalar applies to both
platforms; a mapping such as `{"android": 32, "ios": 5}` supplies independent limits
in milliseconds. A missing or `None` platform limit disables that platform's UTC.
The effective scalar limit is retained in each confirmed clock's evidence, and the
complete settings participate in the normalization configuration hash.

## Common loading

Load the final manifest into the open case with the [Common loader](COMMON_LOADING.md). To run all three stages from prepared targets in one call, use `plugins.fimi_x8_se.engine_flow.process_prepared_inputs`.

The engine flow defaults to Android 32 ms and iOS 5 ms app-anchor limits, and a 32 ms
SDK session-match limit. These limits cover the independently checked X8 SE 2022 V2
recordings; operators can provide stricter limits for another acquisition. They do not
establish acquisition identity. A verified scope is still required, and all matching,
source-order, body, cache and residual checks still apply.

```python
from plugins.fimi_x8_se.engine_flow import process_prepared_inputs

flow = process_prepared_inputs(
    case, prepared_inputs, output_dir, registry=registry,
    app_evidence_scopes={android_input_uuid: verified_android_scope,
                         ios_input_uuid: verified_ios_scope},
)
```

Explicit `anchor_tolerance_ms=None` preserves the disabled-clock behavior. Explicit
zero requires exact clock agreement. The returned `clock_settings` and `diagnostics`,
also published in `<output_dir>/flow.json`, make missing scopes
(`FIMI_APP_SCOPE_REQUIRED`) and disabled clocks (`FIMI_APP_CLOCK_DISABLED`) visible.
Per-record normalization issues explain rejected or missing counterparts and residuals.

## Optional aircraft/device recording correspondence

Normalization 13 can establish a cross-source recording correspondence when both
aircraft and mobile sources are present. Aircraft-only and device-only batches remain
supported; a missing counterpart is not an error and grants no cross-source clock.
Verified app receipt UTC remains available to a device-only batch under the existing
scope and relay-anchor requirements. An aircraft-only BOX retains its native boot clock.

`flight_correspondence.py` compares only navigation-frame (`0x0A`) positions on the
FC boot clock. It requires at least ten stable `FcHeart` clock samples, a verified
app recording anchor, full coverage of the eligible mobile position sequence, a
median distance of at most one metre within a 0.2-second native-clock search, and
one unique BOX counterpart. A clock reset, incomplete overlap, missing anchor or
multiple counterparts produces no correspondence. Byte-identical mobile copies
with the same native session and app clock are retained as separate evidence files
while contributing to the same correspondence.

Control-frame (`0x32` and `0A:30`) angular coordinates are preserved in the mapped
snapshot and normalization quality context, but are not published as navigation
positions. A discontinuous navigation recording can establish recording identity
only with a diverse, long exact-coordinate sequence as additional evidence; its
coordinates are withheld from the usable path for both matched sources.

`normalization.flight_correspondence` publishes the full source-scoped proof once
per device representation, followed by references. Its key is separate from the
native session identifier. The Common adapter independently recomputes that proof
from the sealed mapped artifact before using it. A matched BOX may then receive an
app-receipt alignment UTC only inside the heartbeat-observed boot interval. This
clock is not a GPS measurement timestamp: receipt residuals are recorded, while
absolute sensor/transport latency remains unconfirmed. Existing Common analysis
performs the final link decision; the plugin does not write analysis link states.
No UTC is inferred from a file name or from another device's unverified time.
If the optional flow report cannot be published, the returned diagnostics include
`FIMI_FLOW_REPORT_WRITE_FAILED`; an already committed load is still returned to the
caller so a report write failure does not prompt reprocessing the originals.

The flow uses the [common processing job contract](COMMON_LOADING.md#processing-jobs-and-interrupted-execution)
to reuse completed registered bundles before parsing and to replace partial results
atomically. Its `reused` flag and `common.new_source_records` distinguish existing
committed results from newly loaded rows. If an incomplete output directory already
exists, the next attempt publishes below `attempts/<UUID>` and keeps the earlier
published artifacts. Ownership-tracked staging and parser attempts are recovered
when a case is reopened after its owning process terminates.
