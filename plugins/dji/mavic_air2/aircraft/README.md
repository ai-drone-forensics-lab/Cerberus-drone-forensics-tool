# Mavic Air 2 aircraft profile

## Automatic terminal UTC association

The standard aircraft Evidence batch, DJI Fly native batch and prepared-bundle
batch now call `normalization/auto_terminal_utc.py` after their commits. Either
input order is supported. When both sources exist in the same COMMON DB, the
plugin discovers current-case anchors from matching case/serial identities and
unique decoded coordinates, crosschecks heights, and verifies each terminal
UTC against its actual same-file CUSTOM update cycle. No previous report IDs,
filenames, acquisition dates or nearest-timestamp pairing are used.

Accepted anchors must span at least 60 seconds with early/middle/late support,
stable rate and offset, and unique monotone correspondence. A small isolated
order anomaly may quarantine both adjacent anchors; excess anomalies, ambiguous
aircraft matches and overlapping terminal proposals are refused. Exclusions and
all accepted source references are preserved in the time basis. The estimate
retains a 0.5-second association-uncertainty floor; sensor sampling offset and
external UTC accuracy remain unverified.

Raw COMMON runs and processing-job outputs are preserved. Each changed aircraft
attempt receives a separate immutable derived run, selected as the latest
projection by the existing engine. Only supported DAT intervals receive UTC;
elapsed values, off-interval records and companion clocks remain unchanged.
Repeated calls reuse the same derived runs. Superseded or no-longer-verified
automatic projections are cancelled so that stale UTC is not silently reused.
The case-scoped sidecar `<common filename>.mavic_utc.json` records created/reused
runs and refusal reasons. No UI or engine product-code change is needed for
this plugin-side automatic processing. Existing cases require reprocessing.

## Explicit reviewed export

An explicit post-normalization command can publish a separate combined COMMON
DB from reviewed DAT/terminal clock anchors:

```powershell
python -m plugins.dji.mavic_air2.aircraft.normalization.terminal_utc `
  --aircraft-common "C:\case\common.sqlite3" `
  --terminal-common "C:\verified-terminal\common.db" `
  --review-dir "C:\reviewed-anchors" `
  --output "C:\results\connected_common.db"
```

The review directory contains `report.json` with `review_summary` and the
referenced anchor files. Every referenced record is checked again against both
DBs for matching positions, height crosschecks, serial identity, case identity,
one DAT clock stretch, and the validated terminal OSD/CUSTOM cycle. At least
20 unique anchors over 60 seconds and early/middle/late coverage are required;
unstable offsets, drift, order changes and overlapping plans are rejected.
Explicit reviewed order-anomaly exclusions are retained in the output basis.

Only records on that DAT clock inside the supported interval receive estimated
app-clock UTC. Their original elapsed values, original time bases and source
references remain available. The association uncertainty has a 0.5-second floor;
external UTC accuracy and sensor sampling offset remain unverified. A scoped
session key keeps the interval together without identifying separate flights
or companion clocks. The stage preserves other canonical artifact runs, replaces
old FlightRecord projections with the supplied verified terminal projections,
and records its own version/config provenance. It never overwrites either input
DB, accepts an existing output path, or automatically runs during raw parsing.
No engine, Contracts API or canonical DDL changes are required.

This profile accepts an Evidence-selected, decrypted **FLY DAT** session. The caller supplies the DAT and any verified companions as `MavicAircraftTarget`; paths are not inferred from folder names. Every file requires an Evidence ID, file ID, logical path, and SHA-256 snapshot. `DFLY` is a separate format and is not an input to this FLY profile.

## Processing order

1. `parsing/` verifies each source hash, reads DJI Log v3 frames directly from DAT, checks CRC16 and XOR-decodes payloads. Selected records use declarations in that same DAT before decoding OSD, controller, RC, and position-valid fields. GPS type 2096 date/time, diagnostic text, `info.json`, `vio_pose.log`, NAV binary/config, and selected NAV/system/camera text are retained with physical source offsets. Invalid spans remain parse records with issues. VIO and NAV resynchronization gaps, including trailing bytes, are source records rather than silently skipped bytes.
2. `mapping/` turns each immutable parse record into common-field observations **in memory**. It preserves source values, byte positions, parse status, and issues. `jsonl.py` writes these observations as one `cerberus.mapped.v4` JSONL with `normalization: null`.
3. `normalization/` reads that JSONL, checks that mapped raw values still match their parse snapshots, and atomically replaces the same file with final v4 lines. Valid OSD radians become WGS84 degrees. A zero coordinate pair is left unavailable. VIO `px/py/pz` and its 100-microsecond clock are retained as source-local XYZ and relative seconds in `time_position`. VIO rows in the same uninterrupted source-local segment share position and time basis IDs and a `local_origin_key`; clock rollback or an extreme position discontinuity starts a new segment. The VIO row remains partial because its geodetic origin and axis orientation are unverified. Unverified GPS 2096 time scale, altitude basis, and physical units of speed/attitude remain raw observations with explicit issues.
4. `common_db.py` loads only normalized final rows into the repository's COMMON DB v5 migrations and the `common_run`, `source_record`, `value_basis`, and typed result tables. The normalized JSONL is the only handoff file left behind. Source references use the caller's Evidence UUID binding.

Use `DjiPlugin().run_aircraft_pipeline(target, model="mavic_air2", jsonl_path=..., common_db_path=..., run_id=..., case_id=..., evidence=...)`. The `evidence` binding has the same shape as the NEO aircraft path: one `EvidenceBinding(input_id, parse_run_id, file_ids)` keyed by the target Evidence ID, with `file_ids` mapping each target `EvidenceFileRef.file_id` to its Evidence UUID.

The FLY reader scans CRC-valid linear frames. Like NEO, it retains an exactly 256-byte all-zero separator as a neutral `dat.padding` source record when directly bounded by valid structure. The Mavic acquisition also contains 256-zero blocks followed by a seven-byte marker: the FLY file number as one byte, `00`, a four-byte counter, and a final `00`/`01`, before a CRC-valid frame. The complete 263-byte block is a neutral `dat.padding` source record with the zero and marker lengths recorded separately. Other recovery bytes remain errors, including frame candidates interrupted by a zero block (`DAT_ZERO_FILLED_CANDIDATE`). The reader does not infer lost frame bytes. The parser reads only companions supplied in its session target.

Read-only full-file scans of FLY056 and FLY057 retain 5,715,566 and 2,365,765 CRC-valid frames respectively, with complete physical byte coverage after the 256-byte DAT header. The numbered marker rule accepts 2,353 and 2,351 separator blocks respectively. A bounded Evidence-to-COMMON DB validation of each flight selects DAT, NAV, and VIO prefixes plus the complete linked text/config/manifest files; it is a pipeline check of those samples, not a full-file COMMON DB load.

The VIO source-local metre scale is supported by a synchronized FLY057 comparison: VIO X tracks GNSS north displacement (correlation 0.997, slope 0.986 m per source unit) and VIO Y tracks GNSS east displacement (correlation 0.990, slope 0.968 m per source unit). This establishes a usable local trajectory, not a geodetic origin, exact axis transform, or verified Z reference. `SOURCE_LOCAL` rows are therefore `preserved` and carry an unresolved-origin issue; no VIO latitude or longitude is generated.

The Evidence registrar can also select Mavic sessions automatically from FLY
DAT filenames. When an `infoNNN.json` sortie manifest explicitly links a DAT
to navigation and perception directories, it attaches supported companion
files from those directories. Global system and camera logs remain unassigned.
Intact unsupported DAT, VIO, and NAV frames without parsing errors are excluded
before mapping and counted in `dji_mavic_air2_parser_summary.json`, using
`cerberus.dji_parser_summary.v1`. Counts and full frame bytes are grouped by
Evidence file, namespace and type ID. The source files remain the reanalysis
input; damaged spans and schema errors retain individual JSONL records.
For `<output>/<session>.jsonl`, summaries reside under
`<output>/<session>/<sha256(parse_run_id)>/` to preserve separate executions.
The summary is saved before normalization/COMMON DB loading and on caught
parsing failures or interruptions. Its status describes the parsing/mapping
pass, independently of downstream processing; forced process termination
cannot guarantee a final summary.

Normalization v7 projects COMMON behavior.on_ground only from type 20560 (FS input).
Type 20559 remains in parsed/mapped observations and JSONL, with its own clock,
but is a diagnostic stream rather than a second canonical ground state. The
validated FLY056/057 streams update at different times; interleaving them creates
false landing/takeoff boundaries (including the 0.08-second FLY057 segment).
No fallback to 20559 is made when 20560 is missing; absence stays unknown.

