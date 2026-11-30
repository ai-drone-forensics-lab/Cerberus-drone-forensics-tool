# Observation-based scenario reports

Issue #177. Requires the schema-7 consumer of PR #176. This exporter reads a
completed analysis; it does not run analysis, migrate a database or add incident
rules. Its JSON format is `cerberus.observation-report.v1`.

```powershell
$env:PYTHONPATH = "$PWD/engine/src;$PWD"
python -m cerberus_engine.analysis.report --analysis result/analysis.sqlite3 `
  --json result/observations.json --markdown result/observations.md --timezone Asia/Seoul
```

Choose new output paths. Existing files, including the input database, are never
overwritten. With more than one analysis run, select `--run <id>` explicitly;
running and failed runs are refused. Schema versions other than 7 are refused
without migrating the input. The exporter reads all tables in one read-only
SQLite transaction. JSON and Markdown are rendered before either output is
opened, so an invalid selection or timezone creates no output. Output files are
created exclusively; an I/O failure during publication can leave the already
created output and should be retried with new paths.

Python callers can use `build_report(path, run_id=..., include_values=False)` and
`render_markdown(report, timezone="Asia/Seoul")` from
`cerberus_engine.analysis.report`. The API returns data/text rather than writing
files. It needs only the standard library and an available IANA timezone database.

## Contents and boundaries

- The selected run's engine/rule versions, recorded Common hash and record coverage.
- Sessions with stored computed track summaries and excluded height/position data.
- State intervals, raw codes and validated labels, first/last/next observations,
  sample counts, gap/reset endings, semantic keys, reading and codebook evidence.
- Measurement series with quantities, units, reported/derived classification,
  reference and time status, separate clocks, extrema and their record pointers.
- RC parts and unknown reasons, raw per-axis extrema, scoped definitions and
  classifications. Unknown is never rewritten to neutral.
- Warning intervals and the stored overlaps between state, RC and warning
  observations. A time overlap does not establish a cause.
- Session flows with their original timeline, clock, link placement and uncertainty;
  different clocks are never globally sorted into an implied causal narrative.
- Existing actions, session links and masked/hash identities. No request, actor,
  physical tracking loss, target identity, collision or filming start is invented.
- Producer/engine diagnostics and source-record references, including nested
  computed extrema and link evidence. Records outside sessions and without a
  time remain explicit coverage counts; records with no exported observation
  are not fabricated into report rows.

JSON retains the stored evidence objects and Analysis IDs. `record_refs` resolves
the cited Analysis IDs to Common `source_record_id`, source type and original
sequence. Use `cerberus_engine.analysis.trace` with the matching Common/Evidence
databases for the field locators and original files. This export does not
revalidate the physical evidence or claim that a supplied Common file matches
the recorded hash; it reads only Analysis.

By default JSON holds measurement summaries. `--include-values` adds every
`measurement_value` with its Common table, occurrence and measurement ID, and
includes their source-record pointers. The readable Markdown appendix still
lists only summary evidence so the report is not expanded by every sample.
UTC display uses the chosen timezone without changing stored numbers. Relative
time remains labelled seconds and retains its clock. Missing values remain
unknown; none are changed to zero. Markdown escapes source labels and renders
observations in separate sections for each session and for unassigned rows.

## Verification

Eight report integration tests pass using the real analysis runner and repository
Common fixtures. They cover byte-for-byte input preservation, deterministic
exports, multiple-run isolation, unavailable time, relative clocks, unconfirmed
measurement references, unknown RC, absent actions, source-label escaping,
unsupported schemas, incomplete runs, missing input, invalid timezone and output
overwrite refusal. The full suite ran 1,132 tests: 1,124 passed, six skipped,
and the two pre-existing FIMI coordinate/FAT environment failures remained.

The selected real FIMI analysis from the #173/#176 integration exported seven
sessions, 203 stored state intervals, 29 measurement series containing 61,089
values, seven RC parts, 28 raw axis summaries, 40 warning intervals and 897 flow
items. A full-value export was checked against the analysis, and all cited
Analysis record IDs resolved. The Analysis file SHA-256 was unchanged by export.
Original evidence and generated reports remain local.

## Comparison with the supplied FIMI scenarios

The earlier 20 mobile metric checks and 103 reference state-interval checks remain
valid; exporting them does not change the processing or substitute document
timestamps for admitted clocks. The report makes the current observation result
readable even when no request/action exists.

The two BOX paths computed from all 822 and 646 original navigation samples using
the existing spherical haversine method are 148.16208711047767 m and
119.65989367460863 m. Analysis stores the matching rounded values 148.2 m and
119.7 m. Neither track has a gap break in the source summary. The supplied
document instead says 150.4 m and 121.2 m. No engine/plugin calculation divergence
was found here. The source CSV and calculation script behind the document were
not supplied with its pasted text, so the exact cause of that reference difference
is unresolved; no correction factor or alternate coordinates are applied.

In the Android 14:08 recording's first normal-mode interval, there are 137 raw RC
samples and 90 have at least one channel different from the display centre 512.
Ending at the last mode observation (72.408 s) or at the next mode observation
(72.603 s) gives the same counts. A 1--5 unit band also leaves 90, so neither a
simple interval-end convention nor tiny centre jitter explains the document's
89. These are diagnostic raw-value comparisons, not verified hardware-neutral
classifications. The engine continues to report unknown calibration.

The report is an observation reconstruction, not the document's complete physical
incident conclusion. Verified RC calibration, tracking-code semantics, an
independently grounded height datum and reviewed incident criteria remain needed
for those additional assertions. A separate Desktop change is needed to display
schema-7 results in readers limited to older schemas.
