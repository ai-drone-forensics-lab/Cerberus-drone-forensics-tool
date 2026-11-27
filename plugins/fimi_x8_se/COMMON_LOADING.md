# FIMI Common loading

Load a published FIMI normalization handoff into the case's Common v5 database. Open the case used to register the prepared inputs and pass the path to the normalized manifest.

```powershell
$env:PYTHONPATH = 'engine/src'
python -m cerberus_engine.persistence.fimi_common_ingestion --case-dir '<case folder>' --normalized-manifest '<results>/<run>.normalized.manifest.json'
```

`ingest_fimi_results(case, normalized_manifest, cancel=None)` is the equivalent Python entry point. `--results-dir` also accepts the normalization results directory. The engine flow can call the same loader with the preceding phase's returned manifest path.

The loader checks the mapped and normalized manifests, final JSONL hash, and registered Evidence file and parser-attempt references. It writes confirmed outputs in one Common transaction and publishes a separate `<run>.common_load.json` report. An invalid handoff or cancellation rolls back the load. Individual Common constraint rejections are recorded in the report, and repeated ingestion reuses the completed Common runs.

The Common rows preserve source locations, value bases, reported-home observation roles, and scoped clock evidence for downstream analysis. Verified SDK companion metadata contributes the confirmed session link while preserving the native session identifier in its evidence.


## Restarting a case

Call `process_prepared_inputs` with the same group of prepared targets on restart.
The group is the completion unit: mobile playback, relay and SDK companions can affect
one another during normalization and must stay together.

The job key includes sorted target fingerprints and member hashes, parser and reader
settings, component versions, app evidence scopes, physical evidence, and session and
anchor tolerances. Attempt IDs and output or workspace paths do not affect the key.

A completed job returns its original published result with `reused=True` and
`common.new_source_records == 0`, before parsing starts. An interrupted or unstarted job
creates new Evidence attempts. Existing results are kept; retries use a new child
directory. A successful parse alone does not count as a completed load.

The workflow applies `database/common/migrations/extensions/fimi_processing_jobs_v1.sql`
to Common v5. It adds `fimi_processing_job`, `fimi_processing_job_run`,
`fimi_processing_history` and the `fimi_processing_attempt_status` view. Common stays at
schema version 5, with no changes to manufacturer value columns.

The loader checks completion again under `BEGIN IMMEDIATE` and commits the rows and
COMPLETE or PARTIAL receipt in the same transaction. Retrying a PARTIAL job replaces its
rows in the same input/profile/file scope. If loading fails, the replacement rolls back
with it. Changed settings produce a new key and mark the previous active job SUPERSEDED.
Evidence attempts, published files and replaced Common run metadata remain as history.

Existing cases can reuse older results when target snapshots, parser and normalization
settings, scopes, versions, target coverage and row counts prove a match. Otherwise the
workflow reparses the bundle and replaces its old Common rows. Replaying the same handoff
still works; a handoff that has been superseded cannot restore old rows.

CaseSession records its session UUID and process creation token with each owned attempt.
On reopening the case, it marks RUNNING attempts INTERRUPTED only when their registered
owner has exited. Live sessions, independent parser runs and older attempts without owner
metadata are left for operator inspection. RUNNING alone is not proof that a process died.

Mapping and normalization staging directories carry case ownership markers and use the
workspace recovery registry, including directories outside the extraction workspace.
Recovery removes owned staging and keeps published results and operator files. It does
not guess ownership of older, unmarked temporary directories. SQLite rolls back unfinished
transactions before recovery reads the attempts.

A load writes its RUNNING event before starting the data transaction. It commits the
terminal event with the rows and job receipt. Recovery records INTERRUPTED for a dead
owner's start event only if no terminal event matches its execution ID. A kill before
commit leaves a retryable load; a kill after commit leaves a completed job. If the load
report was not written after commit, the saved receipt can rebuild it without adding rows.

`fimi_processing_history` keeps start and terminal events. Use
`fimi_processing_attempt_status` for the current state, or match events by `execution_id`.
A historical RUNNING event does not mean the load is still running. If another load has
already committed the job, the caller returns the result Common actually uses and keeps
its unused attempt as history. Missing profiles or skipped targets prevent completion.

The verification script registers and detects real inputs, then kills its own worker:

```powershell
python eng/verify_fimi_restart.py --root '<new verification directory>' --data '<directory containing aircraft.zip/android.zip/ios.zip>' --point parse
python eng/verify_fimi_restart.py --root '<another new directory>' --data '<same small set>' --point before-commit
python eng/verify_fimi_restart.py --root '<another new directory>' --data '<same small set>' --point after-commit
python eng/verify_fimi_restart.py --root '<new full verification directory>' --data 'C:/Users/user/Desktop/CERBERUS_DATA' --point parse --full
```

The small corpus has 11 targets and 4,312 records. The full corpus expects aircraft
449,177, Android 50,100 and iOS 41,470 records, totaling 540,747. Each test restarts the
same case and input IDs, then runs once more to check that no rows are added.
