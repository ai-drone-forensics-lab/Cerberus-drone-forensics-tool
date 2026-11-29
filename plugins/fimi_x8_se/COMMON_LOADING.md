# FIMI Common loading

Load a published FIMI normalization handoff into the case's Common v5 database. Open the case used to register the prepared inputs and pass the path to the normalized manifest.

```powershell
$env:PYTHONPATH = 'engine/src;.'
python -m plugins.fimi_x8_se.loading --case-dir '<case folder>' --normalized-manifest '<results>/<run>.normalized.manifest.json'
```

`plugins.fimi_x8_se.loading.ingest_fimi_results(case, normalized_manifest, cancel=None)` is the equivalent Python entry point. `--results-dir` also accepts the normalization results directory. The engine flow can call the same loader with the preceding phase's returned manifest path.

The loader checks the mapped and normalized manifests, final JSONL hash, and registered Evidence file and parser-attempt references. It writes confirmed outputs in one Common transaction and publishes a separate `<run>.common_load.json` report. An invalid handoff or cancellation rolls back the load. Individual Common constraint rejections are recorded in the report, and repeated ingestion reuses the completed Common runs.

The Common rows preserve source locations, value bases, reported-home observation roles, and scoped clock evidence for downstream analysis. Verified SDK companion metadata contributes the confirmed session link while preserving the native session identifier in its evidence.

## Projection version and existing cases

Loader `fimi.common.v7` records its version in each run's handoff metadata and in
its processing request. Completed v1/v2/v3/v4/v5/v6 jobs cannot be adopted as v7 completion:
v7 adds Android/BOX reference meanings and conditional warning candidates to quality context. Use the processing
pipeline's replacement flow or a fresh case/evidence snapshot. Directly loading
v7 alongside old runs leaves both publications visible to analysis.
The BOX v2 navigation and clock rules are unchanged.
See [BOX navigation](README.md#box-navigation-and-receipt-clock-extent-130) and
[verified code meanings](VERIFIED_SEMANTICS.md).

Android/BOX interpretation limits: [reviewed semantics](ANDROID_BOX_SEMANTICS.md).

The #136 common reference contract is emitted by v6; see [COMMON_REFERENCE_CONTRACT.md](COMMON_REFERENCE_CONTRACT.md).

Common-key delivery and retained audit context: [COMMON_REFERENCE_CONTRACT.md](COMMON_REFERENCE_CONTRACT.md).

Limited same-record warning predicate assessment (not app display): [WARNING_REFERENCE_CONDITIONS.md](WARNING_REFERENCE_CONDITIONS.md).
