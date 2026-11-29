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

Loader `fimi.common.v2` records its version in each run's handoff metadata and in
the processing request. Completed v1 jobs and legacy v1 publications cannot be
adopted as v2 completion. Use the processing pipeline's normal replacement flow
or a fresh case/evidence snapshot for review. Directly loading v2 beside old v1
runs without replacing them would leave both publications visible to analysis.
See [the BOX navigation rules](README.md#box-navigation-and-receipt-clock-extent-130).
