# Case processing jobs

The engine owns job identity, completion and recovery. Plugins supply settings,
result interpretation and any legacy handoff policy. See issue #106 for adoption
and cross-plugin review.

## Caller contract

1. Call `processing.plan(case, prepared, registry, settings)` with registered inputs.
   Include parser, mapping, normalization and loader versions and all relevant
   settings. Output paths, workspaces and attempt IDs do not identify new work.
2. Call `processing.lookup` before parsing. Return its committed result on a hit.
3. Use `case.execution_context()` for each call, including worker threads. Create
   staging with `case.temporary_directory(parent)` so ownership can be recovered.
4. Record the execution with `begin_attempt` before processing.
5. In the result writer's Common transaction, acquire `BEGIN IMMEDIATE`, call
   `prepare`, persist the result rows and call `record` before committing. Recheck
   completion under that transaction to avoid concurrent duplicate loads.
6. Mark a result COMPLETE only when all linked runs succeeded and the published
   `common_runs` and `source_records` counts match the committed rows. PARTIAL and
   FAILED attempts are not reusable. Rollback must retain the previous projection.
7. Treat report publication separately from database completion. An optional report
   failure must not cause a committed bundle to be parsed or loaded twice.

The optional migration under `database/common/migrations/extensions/` adds job,
run-link and history tables. It does not change Common value columns or version 5.
The job API applies this extension for callers that adopt it.

## Recovery

CaseSession records its owner session, PID and process creation token. Evidence
parse-start events carry that owner. Reopening a case recovers only work whose
registered owner has terminated. Live, independent and unknown owners are kept;
PID reuse alone is not enough. Owned staging is checked against its case marker.
Original evidence, published artifacts and unowned operator files are preserved.

CaseSession ownership affects every plugin that uses it, even before job reuse is
adopted. Plugin owners must compare normal output, completed replay, changed
settings, partial replacement, rollback and termination before/after commit.
They must also cover live/unknown owners, concurrent readers and staging cleanup.
FIMI checks do not establish correctness for Atom2, HOVER or other plugins.

Analysis rules and manufacturer-specific interpretation remain outside this API.
The group-key evidence trace issue is tracked separately in #104.
