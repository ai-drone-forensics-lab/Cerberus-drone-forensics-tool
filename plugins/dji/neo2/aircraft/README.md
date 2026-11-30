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
focus-track, and VP logs are optional companions. Acquisition-wide EDCF, SRT,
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
