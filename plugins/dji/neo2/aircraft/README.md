# DJI Neo 2 aircraft profile

## Unsupported DAT summary

The NEO2 pipeline validates DAT framing and CRC before filtering. Valid
`dat.frame` records with `parse_status=unsupported` and no parsing errors are
counted before mapping and excluded from mapped/final JSONL and COMMON DB.
Schema mismatches and damaged/truncated frames retain their individual error
records. Supported self-description and clock records remain in the handoff.
The low-level parser iterator still exposes all records for inspection.

For a JSONL path `<output>/<run>.jsonl`, the summary is written atomically to
`<output>/<run>/<sha256(parse_run_id)>/dji_neo2_parser_summary.json`.
Separate parse executions retain separate summaries even when a JSONL path
is reused. Its schema version is
`cerberus.dji_parser_summary.v1`. Each file carries its Evidence file reference,
logical path and SHA-256; `unsupported_types` groups counts by namespace and
type ID. `total_bytes` includes the frame header and CRC. Payloads and individual
frame offsets are not copied; the original DAT remains the reanalysis source.
`status` describes the parsing/mapping pass (`completed`, `interrupted`, or
`failed`), independently of later normalization and database loading. A caught
interruption writes counts observed so far; forced process termination cannot
guarantee a final summary. Distinct JSONL paths are still needed to preserve
each execution's full JSONL output.

This package follows the NEO aircraft layout: `parsing/`, `mapping/`,
`normalization/`, an Evidence selector/target, `cerberus.mapped.v4` JSONL,
and the COMMON DB v5 loader. It uses its own model profile and never applies
the NEO DAT payload sizes to Neo 2.

## Entry points

`DjiPlugin().run_aircraft_pipeline(target, model="neo2", ...)` processes one
Evidence-selected flight. `run_aircraft_evidence_input(..., model="neo2")`
registers flight sessions from the inventory, then runs them. The registrar
groups all `blackbox/flight####/flyctrl/FLY-####-##.DAT` segments and matching
session logs. It attaches the global `blackbox/info/export_list.json` and
`MISC/NEO2_edcf.db` when present. `ProductSN`, camera, target-manager,
focus-track, motion-control, and VP logs are optional companions. Acquisition-wide EDCF, SRT,
and DCIM media files are attached once to the first selected target; the selector does not guess a flight
from their wallclocks or filenames. Export, EDCF, SRT, and media records retain
an `aircraft-global` scope even when their files are attached to a flight
target. A collected media path receives a `related_record_ids` link only when
its full DCIM suffix uniquely matches an EDCF `gis_info_table` path.

Every selected file needs an Evidence ID, file ID, original logical path, and
SHA-256 snapshot. The parser rechecks the hash before reading. If
`export_list.json` supplies product identifiers, `type=WA020` and
`drone_type=158` must agree with this profile.

## Source rules

- Log v3 self-description must prove type/name/layout/length. Selected payload
  lengths are OSD 12/85 B, GNSS0 2104/76 B, controller 1000/68 B, Core
  1125/128 B, and Extend 49000/412 B. CRC16 and ticket XOR are checked.
- Type 32768 recognizes the observed `[L-API]get basic_cmd:cmd ... index ...`
  and impact diagnostic forms. Other text stays unsupported with its source
  location; it is not treated as a command by default.
- Camera records support Neo 2 `[EntDCF]` and confirmed video filenames.
  EDCF rows retain `gis_info_table.ID`, UUID, DCF index, original path, and
  raw type/encoding codes. JSON and SQLite rows carry JSON pointer or row key
  locators. SRT cues keep cue elapsed time and display wallclock separately.
- Unknown code meanings, GNSS height datum, OSD `gps_nums`, device wallclock
  UTC, and SRT UTC remain unnormalized. DAT boot ticks use 3,840,000 ticks/s.
  GNSS UTC anchors are scoped to continuous same-file ticket segments.

## Verification

`python -m unittest plugins.dji.tests.unit.test_dji_neo2_aircraft -q`
exercises the 85-byte schema, source selection, JSON/SQLite/SRT parsing,
model guard, JSONL handoff, and COMMON DB load. The real `DJINEO2_1120`
sample was also checked against its DAT self-description and companion logs.

Normalization v4 distinguishes SOT_INDEX log stages: a line containing the
explicit result is a response, a progress/mark line is command_state, and the
plain command line is a request. The success text is retained verbatim; numeric
marks are not converted to booleans. No request ID or mobile sender is inferred
from a target index or an opaque bracketed code. Reparse existing outputs to
apply these roles.

Small JSONL loads keep existing source lookup indexes. Only bulk loads rebuild
those indexes, so appending a short companion log does not rebuild indexes for
the complete case. Foreign key validation remains enabled.

The NEO2 loader caches table columns and SQL templates within one load, and
batches consecutive rows with the same columns using `executemany`. Pending
rows are checked for conflicts before insertion, as are existing database rows.
Basis rows are flushed before dependent rows to satisfy immediate semantic
triggers. Each table retains its insertion order and generated integer IDs.
Buffers retain at most 512 rows or an estimated 4 MiB of payload; a single
oversized row is flushed immediately. The basis cache is limited to 1,024
entries / 8 MiB and the SQL template cache to 256 entries. All state is local
to the transaction and discarded after the load. Rollback and foreign-key
validation remain enabled; no database migration or engine change is required.

A paired measurement on 2026-12-01 used the same 12,000-record DAT prefix and
the bulk-load path. Loading took 32.31 seconds before and 28.01 seconds after
the change (13.3% less time); Python-to-SQLite calls fell from 93,415 to 46,644.
These counts include batch calls, rather than counting every underlying SQL
statement. Schema and all stored values, including generated IDs, matched;
only `common_run.started_at_utc` and `finished_at_utc` were excluded because
the two loads ran at different times. This sample does not establish a speedup
for the complete acquisition. JSONL read/normalization passes are unchanged.
The comparison can be repeated with `measure_neo2_stages.py --no-profile
--baseline-loader <saved-original-common_db.py>` under the validation scripts.

## Parser 1.2.0 / normalization v5

- Only type 20560 supplies canonical ground state. Type 20559 remains diagnostic.
- Takeoff height origins stop at source-file changes, ticket resets, and invalid
  state transitions. GNSS UTC anchors additionally require a positive satellite
  count; clock ranges are not extrapolated.
- UTC observations and individual relative counters use separate time-position
  rows. Verified companion alignments retain the anchor DAT file's clock identity.
  Missing anchor provenance never promotes a counter into that clock.
- Time-only VP lines are counted in `dji_neo2_parser_summary.json` rather than
  producing individual JSONL rows. Every DAT frame still receives a CRC check;
  unselected payloads avoid unnecessary XOR decoding.
- Evidence runs use the existing engine job API for reuse and transactional
  replacement. Retry checks include rollback before commit and recovery after
  a report failure following commit. No engine implementation change is required.
- DJI Fly analytics distinguish app reporting time from unverified firmware
  time. A large firmware/app date disagreement excludes a temporal candidate;
  app timestamps do not prove physical execution time or aircraft identity.

Regression checks:
`python -m unittest plugins.dji.tests.unit.test_dji_neo2_improvements plugins.dji.tests.unit.test_dji_neo2_processing -q`.
Install plugin dependencies from `plugins/dji/requirements.txt` first.
The full real-input validation driver is
`plugins/dji/tests/validation/run_neo2_improved_actual.py`; it writes an isolated
validation case and leaves original evidence unchanged. Completion and maturity
claims require its `report.json` to contain `passed: true`.

## Normalization v7: UI evidence handoff

Height rows now carry `height_ref=takeoff_relative` and share a height basis
within the same proven takeoff origin, input, file and session. Sample-specific
provenance remains in value quality; the shared basis contains origin evidence.
Different takeoffs and files retain different basis identifiers.

GNSS UTC normalization carries the fitted segment's first anchor as a stable
clock identity, independently of the nearest interpolation anchor. Companion
UTC values share that identity only through the existing verified alignment.
Segment boundaries, original elapsed counters, and uncertainty are preserved.
Unverified clocks never acquire the verified UTC identity. Version v7 also
invalidates the existing processing-job cache key for normalization v6.

Desktop label changes were reverted to honor the plugin-only scope. Raw
flight-mode descriptions, selected-flight link reasons and separate phase
labels require work by the UI owner. The plugin does not force unproven
flight associations or execution verdicts.

Regression: `python -m unittest plugins.dji.tests.unit.test_dji_neo2_ui_evidence`.
See `docs/DJI_NEO2_UI_4issues_fix_20261201.md` for actual-record replay scope
and results; this replay does not establish completion of a full three-source
intake rerun.

## Normalization v8: actual mode-code interpretation

OSD `mode1` is decoded as its low seven bits, matching all 2,176 compared
same-fix NEO2/iOS observations. Raw bytes and the uninterpreted high flag are
retained. Verified acquired-app enum meanings for observed modes 6, 11, 12,
15, 26 and 41 use the existing COMMON `context.code_meaning` contract, so
the engine can preserve their names in `event.reference` without UI edits.
Modes 82 and 86 remain numeric: association with SOT timing is not an enum
definition. Companion clock transition matching uses the same bitfield rule.

The iOS original backup manifest and extracted files contain four November 20
FlightRecords starting at 13:11--13:16; three flights already link to DAT.
There is no acquired iOS FlightRecord for the selected 13:31--13:33 flight.
No association threshold or iOS clock-validation guard was relaxed.
See `docs/DJI_NEO2_mode_ios_root_cause_20261201.md` for evidence and limits.

## Parser 1.3.0 / mapping v3 / normalization v9: companion transitions

The same-flight `dji_perception/1/fl_motion_devices.log` is now selected as
the optional `fl_motion_log` member and passed through the normal Evidence
target and public plugin paths. No engine, UI or schema change is needed.

| Source | Added observations | Existing COMMON columns |
|---|---|---|
| Focus Track | `StateMot`, `StateSpotlight`, pre/process/post phases and end markers | `behavior.tracking_state`, `control.command_state` |
| Target Manager | mission changes; ML state-machine transitions; status/return/error text, including `UNKNOWN(n)` | `behavior.flight_task`, `behavior.tracking_state`, `control.command_state` |
| Motion | reported `ctrl_mode changed: from -> to` | `control.command_state` |

The original captures, byte ranges and SHA-256 remain the source evidence.
`command_state` quality includes component, namespace and reported before/after
values. Focus, ML and mission state streams use distinct observation roles.
Control stages have `event_role=command_state`; they do not manufacture a
request, response, physical execution or a common flight-state verdict.
`ctrl_mode` never populates OSD `flight_mode`. The new observations do not
assign meanings to OSD codes 82/86. Per-frame SOT traces are not added.

Only the existing independently verified Target Manager/DAT alignment can
provide UTC to its added rows. Focus and Motion keep source-file relative
clocks when their own alignment has not been verified. No clock is borrowed
because filenames, directory or elapsed values happen to agree. Parser,
mapping and normalization versions distinguish the revised processing cache.

Validation (2026-12-01/02):

- 43 NEO2 regression tests, including five new transition tests, pass.
- Five processing-cache tests pass. Five existing intake/entry-point tests
  also pass against the actual UI-configured engine 0.10.0. The workspace's
  older core `CaseSession` lacks `execution_context`; testing against that
  different core fails before parsing. That unrelated engine was not modified.
- Actual flight0117 DAT selected frames were reread from both original DAT
  files, CRC checked, matched against in-file schemas and decoded afresh; the
  prior JSONL was used only as a frame-offset index. A 24,862-record replay
  with the new log stages reached COMMON and engine analysis successfully.
  It verifies 20 Spotlight state observations, nine ML SOT states, 17 Motion
  transitions and 23 UTC-anchored ML transition rows. This run preceded the
  six-record extension for `UNKNOWN(n)` shapes.
- A separate final-parser run reads all three original logs and loads all 355
  recognized records, including the additional five unknown-code status rows
  and one mission change. It preserves 20 Spotlight state observations, nine
  ML SOT states, two Spotlight mission changes and 17 Motion transitions.
  Without DAT input, all its timestamps correctly remain source-relative.
- Both analysis runs finish with integrity `ok`, zero foreign-key violations
  and no extra requests or execution events attributable to the added stages.
  Source hashes remain unchanged. These are selected-record/log validations,
  not a full aircraft/Android/iOS acquisition rerun.

Reports are under `.local/neo2-transition-validation/transition-31a5fdb7/`
(DAT alignment replay) and `transition-5f1f0b2b/` (final all-log shapes).
`report.json` in each contains `passed: true`.

Reproduce with `plugins/dji/tests/validation/verify_neo2_transition_logs.py`
and explicit `--aircraft-root`, `--frame-index`, `--output-root`, `--engine-root`
and, if needed, `--dependency-path`. Add `--companions-only` for the final
all-log shape test. Each run creates a separate validation directory.
The original evidence and existing case databases are not overwritten.
