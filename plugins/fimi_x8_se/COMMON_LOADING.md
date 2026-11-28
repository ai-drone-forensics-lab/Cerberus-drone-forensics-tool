# FIMI Common loading

Load a published FIMI normalization handoff into the case's Common v5 database. Open the case used to register the prepared inputs and pass the path to the normalized manifest.

```powershell
$env:PYTHONPATH = 'engine/src'
python -m cerberus_engine.persistence.fimi_common_ingestion --case-dir '<case folder>' --normalized-manifest '<results>/<run>.normalized.manifest.json'
```

`ingest_fimi_results(case, normalized_manifest, cancel=None)` is the equivalent Python entry point. `--results-dir` also accepts the normalization results directory. The engine flow can call the same loader with the preceding phase's returned manifest path.

The loader checks the mapped and normalized manifests, final JSONL hash, and registered Evidence file and parser-attempt references. It writes confirmed outputs in one Common transaction and publishes a separate `<run>.common_load.json` report. An invalid handoff or cancellation rolls back the load. Individual Common constraint rejections are recorded in the report, and repeated ingestion reuses the completed Common runs.

The Common rows preserve source locations, value bases, reported-home observation roles, and scoped clock evidence for downstream analysis. Verified SDK companion metadata contributes the confirmed session link while preserving the native session identifier in its evidence.

Use the FIMI engine flow's documented clock settings when producing a new handoff.
The loader consumes the resulting confirmed app UTC and evidence; it does not choose a
tolerance, combine acquisition scopes, discard duplicate originals or recompute those app UTC values.
Android package-root-qualified scopes remain distinct in the timing evidence while
their registered input/file references are unchanged. The original BOX source grouping
key remains in source metadata for aircraft-only and mixed-platform handoffs. A verified
cross-source correspondence may supply the Common result grouping key described below.

For normalization 13 cross-source correspondence, the adapter re-reads and checks
the sealed mapped artifact, recomputes the native-boot/navigation match, checks both
registered source hashes, and rejects altered or out-of-scope claims. SDK siblings
must also pass their existing verified companion-file check. Full correspondence
proofs are retained under `common_run.source_manifest_json.fimi_flights`; derived
time bases point to that manifest entry. The shared Common session key does not
replace the original native session in the mapped artifact.
The normalization proof publishes the final UTC-minus-boot offset and its valid boot
interval. After revalidation, Common projection applies this published affine basis
to already-normalized boot seconds; it makes no new clock-fit or tolerance decision.
The resulting sample time is explicitly an app-receipt alignment, while the raw
BOX timestamp remains an unconfirmed absolute timestamp in the source normalization.

An absent aircraft or mobile counterpart produces no cross-source proof, shared
session key or derived BOX UTC. Loading either platform on its own remains supported.
App receipt alignment does not establish a GPS sensor timestamp or an absolute
latency bound. Discontinuous matched navigation is retained as source evidence,
withheld from usable latitude/longitude, and still eligible for recording-identity
analysis through its independently verified clock and correspondence proof.
Group-key-based analysis tracing is tracked separately in #104 and remains pending.
The FIMI changes do not include the local trace supplement.

Reingesting the same sealed handoff remains idempotent. The engine flow also reuses
completed processing jobs before parsing the original targets again (#81).

Mapping v3 preserves `04:17` low-power configuration replies as a structured
`control.request_result` with `event_role=response`. A reply alone supplies neither
a request, a success verdict nor a flight execution. Raw `takeoff_phase_bits` remain
in the source snapshot and are withheld from v3 `flight_action`. Historical v1/v2
rule tables remain available; verified app-position UTC handling is shared by v2/v3,
while the older normalization-4 projection is restricted to mapping v1.

## Processing jobs and interrupted execution

The [shared processing contract](../../docs/contracts/processing-jobs.md) is introduced by PR #108.

`engine/jobs/processing.py` owns job identity, completion, attempt history and atomic
replacement. `database/common/migrations/extensions/processing_jobs_v1.sql` adds
`processing_job`, `processing_job_run` and `processing_history` without changing Common
value columns or `user_version`. The job code imports no manufacturer plugin and does
not select behavior by manufacturer or plugin ID.

A job key includes the case, ordered registered target IDs and fingerprints, file
membership and hash snapshots, parser configuration and versions, and the settings
supplied by its caller. FIMI supplies mapping/normalization/loader versions, verified
app scopes, independent anchor limits, session tolerance and reviewed physical evidence.
Output directories, workspaces and attempt UUIDs do not identify a new job. A changed
setting or target fingerprint does. The scope of replacement is the selected registered
target set; published files and Evidence attempts remain available as history.

The flow first checks for a COMPLETE job, then the loader checks again inside its
`BEGIN IMMEDIATE` transaction. Common result rows and the completion record commit
together. A reused result has `flow.reused=True`, `common.reused=True` and
`common.new_source_records=0`; its paths describe the publication actually loaded,
not a discarded late attempt. A missing published JSONL is reported separately and
does not cause a committed result to be loaded twice. A missing optional load report
can be reconstructed from committed job metadata. Report publication errors are
diagnostics after commit, not a reason to reparse the original evidence.
The pre-parsing COMPLETE lookup is read-only and does not acquire a write-intent
transaction. It can run while analysis or integrity checking holds a read snapshot.
Legacy adoption still rechecks completion under its write transaction.

PARTIAL jobs are retried. Their old Common runs are replaced in the same transaction
as the new runs and completion; a rollback retains the old projection. Changing the
settings of the same target set supersedes its earlier projection. Loading a superseded
sealed publication is refused, so historical results cannot silently become active
again. Earlier FIMI handoffs without job metadata are interpreted by
`plugins/fimi_x8_se/processing_jobs.py`: exact, provable completed bundles can be
adopted; otherwise matching complete file groups are reprocessed and atomically
replaced. An old run spanning files outside the requested group is not deleted.

Each activated case registers its owner session, PID and process creation token.
`parse_started` audit events carry that ownership. On reopening, only attempts whose
registered owner is proven terminated are marked INTERRUPTED. Independent attempts,
live owners and unknown ownership are preserved. PID reuse alone cannot identify the
old process. Common processing attempts use the same ownership rule. Flow calls on
one CaseSession are serialized, including calls from worker threads.

Mapping and normalization staging is registered through `CaseSession.temporary_directory`.
Recovery verifies the case marker and registered path before deleting an abandoned
staging directory. Original evidence, published artifacts, operator files and unowned
directories are preserved. The low-level normalizer accepts optional `case=case` for
this ownership tracking; without a CaseSession its temporary directory has only normal
context-manager cleanup, not restart recovery. Legacy unregistered temporary folders
are not automatically claimed or deleted.

Run the restart regression tests with `python -m unittest discover -s
engine/tests/integration -p test_fimi_restart.py` and `test_processing_jobs.py`.
`eng/verify_fimi_restart.py` also exercises process termination during parsing,
before commit and after commit using registered original evidence; its `--data`
argument accepts the reviewed aircraft/android/ios ZIP fixture or the original
three-acquisition directory. It writes a new verification case under `--root`.
