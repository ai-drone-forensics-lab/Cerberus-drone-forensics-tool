# FIMI X8 SE 2022 V2

## Metadata coverage follow-up (#202)

Protected iOS AR1002 is selected by FIM18 v2. Verified native Android
SecurePreferences accounts and original iOS backup metadata have separate
profiles. Mapping v5 and Common loader v16 preserve these additions without
changing Analysis or Common schemas. Settings snapshots are available in
`source_record.record_locator.fimi_settings` and scenario report v3's
`settings_snapshots`, with original field references and unconfirmed units.
Embedded-key HMAC verification is file-local integrity, not account ownership.
Tracking/BOX RC meanings that lack independent evidence remain unconfirmed.
See [implementation, actual-data validation and remaining limits](../../docs/validation/fimi-metadata-coverage-202.md).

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
from plugins.fimi_x8_se.mapping.jsonl import map_prepared_inputs

mapped = map_prepared_inputs(case, prepared_inputs, output_dir, registry=registry)
```

Each mapped JSONL line contains one source record, its typed parse snapshot, and its mapped observations. The manifest records the selected parse runs, record ranges, and SHA-256. Records from unconfirmed attempts stay in the separate partial artifact.

Default processing derives clock-matching scopes from the registered original mobile inputs. It checks the inventory status, selected file hashes, known Android package or iOS AppDomain root, and recorded container links. Different roots and nested acquisitions get different matching boundaries, even when their filenames share a recording label. The scope basis stays in each mapped record for tracing.

```python
from plugins.fimi_x8_se.pipeline import process_prepared_inputs

result = process_prepared_inputs(case, prepared_inputs, output_dir, registry=registry)
```

No clock scope argument is needed for supported registered app roots. UTC still requires a unique ordered playback/relay body match within the configured residual tolerance. A recording label groups candidates; it is never used as the UTC timestamp. The resulting UTC describes the app record or reception clock, not an authenticated sensor clock or proof of device identity.

Partial inventories, external processing, unknown app roots, and inconsistent registration or container hashes do not supply automatic scopes. Their timestamps remain unconfirmed by default. Passing `app_evidence_scopes={}` opts out of automatic scope derivation. Explicit scopes and scopes already registered in source metadata retain their existing validation rules; verified callers may still pass `{input_source_id: scope_id}` with UUID keys.

Rejected automatic scopes report `FIMI_APP_SCOPE_UNVERIFIED` with a reason and the affected file when available. IDs under `fimi.registered-mobile.v1:` are generated output evidence and cannot be supplied as caller labels.

Mapping v4 records this behavior. Existing v1-v3 artifacts remain readable, but a new processing request does not adopt an older unscoped publication as its completed result.

The selected parser profile is not an observed aircraft model. The supported mappings do not promote that selection to `aircraft.model`. They also keep takeoff phase bits, capability flags, RC inputs, and settings responses separate from verified request or execution commands. Missing model or action evidence stays missing after UTC is resolved.

## Normalization

Pass the mapped manifest and a new output directory to the normalizer.

```python
from plugins.fimi_x8_se.normalization.runner import normalize_mapped_handoff

final = normalize_mapped_handoff(mapped.mapped_manifest, final_dir)
```

The normalizer verifies the mapped artifact and selected parse runs before adding the `normalization` object to each eligible record. The final directory carries the sealed inputs and final JSONL so the loader can verify the handoff. An SDK sibling linked by a verified mobile session match carries the evidence in `normalization.session_link`.

## Common loading

Load the final manifest into the open case with the [Common loader](COMMON_LOADING.md). To run all three stages from prepared targets in one call, use `plugins.fimi_x8_se.engine_flow.process_prepared_inputs`.

The pipeline also writes `scenario-observations.json` for mobile playback and BOX.
It contains source references, trajectory samples, reported height and home
distance, mode and phase intervals, and raw RC statistics. The result is
available at `flow.scenario_observations`. See [evidence and limits](IOS_SCENARIO_SEMANTICS.md)
for clock, coordinate, interval and interpretation rules. This derived report
does not infer requests, physical collisions or a target's identity.
BOX tracking codes remain raw, and navigation, attitude and IMU streams stay
separate. BOX UTC requires the Common loader's admitted file/hash/range proof.
Confirmed playback receipt UTC is also stored for mode and RC observations.
Common clock IDs are stable across uncertainty bases of one admitted recording;
different recordings and unconfirmed clocks remain separate.

### Common observations and engine consumption

The loader publishes [common.observations.v1](../../docs/contracts/common-observations-v1.md)
for reported home distance and height, separate IMU acceleration norms, raw
control-axis definitions and verified mode/phase meanings. PR #176 consumes this
contract into Analysis schema 7, on top of #170. Common remains at schema 5.
The plugin's scenario report and the engine's computed coordinate path are
separate outputs. No verified FIMI cumulative-distance field is published as
`travelled_distance`; `distance_from_home` must not be compared with path length
as if it were cumulative distance.

FIMI requires all four control axes. Revision-1 mobile playback with a verified
mode-1 configuration publishes the documented raw-count range 0–1023 and exact
neutral comparison `[512,512]` to the common consumer. This matches the scenario
report's raw-count rule, with no hardware deadband, physical direction or actor
inference. Out-of-range samples remain unknown. BOX sticks and unverified mobile
configurations still retain unknown samples with `unconfirmed` calibration.
Tracking codes retain their raw values and producer diagnostics. They establish
neither physical target loss nor a crash.

The consumer integration tests in `test_fimi_observation_consumer.py` run when
the #176 engine is present; earlier engines skip them explicitly. They exercise
BOX and protected Android/iOS playback through the producer and the actual
analysis consumer. The engine's deployed tree also needs `contracts/common/`.

See the [schema-7 consumer verification](../../docs/validation/fimi-observation-consumer.md)
for test commands, selected-original counts and remaining limits.
