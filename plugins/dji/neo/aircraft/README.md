# DJI NEO aircraft parsing, mapping, and normalization

```text
aircraft/
├─ contracts.py          ParsedRecord and mapping-boundary data
├─ records.py            selected session and source record metadata
├─ parsing/              DAT frames, companion logs, session reader
├─ mapping/              common-field rules and mapper
└─ normalization/        OSD units and guarded DAT UTC alignment
```

The runtime/Evidence DB selects one flight session and supplies references to
every acquired `FLY-*.DAT` segment in that session. The parser does not scan
Evidence DB or infer the model from filenames. Each reference's `logical_name`
is the original member path (for example,
`blackbox/flight0152/flyctrl/FLY-0152-01.DAT`); `path` is the materialized,
read-only local file. Required snapshot SHA-256 values are verified before
any records are yielded.

```python
from plugins.dji.models import EvidenceFileRef
from plugins.dji.neo.aircraft import AircraftSessionTarget
from plugins.dji.plugin import DjiPlugin

target = AircraftSessionTarget(
    session_id="flight0152",
    dat_files=(
        EvidenceFileRef(
            evidence_id="evidence-id",
            file_id="dat-file-id",
            path="/materialized/FLY-0152-01.DAT",
            expected_sha256="...",
            logical_name="blackbox/flight0152/flyctrl/FLY-0152-01.DAT",
        ),
    ),
    # cam_log, system_log, focus_track_log, target_manager_log are optional.
)

for record in DjiPlugin().iter_aircraft_records(target, model="neo"):
    consume(record.record_ref, record.parsed_snapshot)

for mapped in DjiPlugin().iter_mapped_aircraft_records(target, model="neo"):
    consume(mapped.to_dict())

for normalized in DjiPlugin().iter_normalized_aircraft_records(target, model="neo"):
    consume(normalized.to_dict())
```

The parsing entry point returns one immutable NEO `ParsedRecord` per source
record. Its `record_ref` contains the file hash, member path, original byte
offset, source sequence, and raw DAT ticket. Its `parsed_snapshot` contains
source fields, captures, auxiliary context, status, and parse issues. The
mapped entry point passes each snapshot directly to the NEO aircraft mapper.
Its JSON-ready result retains `record_ref` and `parsed_snapshot`, adds raw
`observations`, and sets `normalization` to `null`. The runtime owns JSONL
publication; normalization and Common DB loading are later stages. Equal SNs
or other values from different records are not merged. Missing optional logs
do not prevent DAT parsing.

OSD type 12 also returns raw `relative_height` and `vgx`/`vgy`/`vgz`. The
mapper keeps these as raw altitude and speed observations, with the relative
height identified by its source role; it does not convert units or combine
them with GNSS height. GNSS0 type 2104 returns raw `utc_date_0`, `utc_time_0`,
and `timestamp_0` in `parsed_snapshot.context_inputs`, with their source byte
locations. These values are available for later per-segment DAT ticket to UTC
alignment. Parsing and mapping do not assign UTC timestamps to other frames.

The normalized entry point makes a first streaming pass to collect GNSS UTC
anchors, then a second pass to emit records in source order. A DAT UTC time is
published only inside a same-file continuous anchor interval whose local
millisecond counter and ticket rate agree and whose GNSS satellite count is
positive; otherwise the time is unavailable
with `DAT_CLOCK_UNANCHORED`. The output records the nearest anchor ID and the
estimated clock uncertainty. UTC jumps and steps between the local counter
and DAT ticket split the interval; each side must pass the same fit checks.
For focus_track and target_manager, the same
prepass also compares repeated DAT OSD mode transitions with parsed tracking
state and target-manager MOT/STOP events. A companion clock is accepted only
when at least two distinct event pairs span 60 seconds, agree within the
calibration tolerance, and fall inside a GNSS-anchored DAT interval. Matched
tracking starts may extend the supported range earlier; records outside that
range keep their source elapsed seconds and an unavailable UTC reason. The
result is an **estimated** UTC, not a claim that the compared software events
were simultaneous. Output retains the original log prefix in
`parsed_snapshot.auxiliary`, adds `source_elapsed_s` and `sample_time_utc_s`,
and reports a combined estimated uncertainty, GNSS anchor ID, alignment
offset, verified range, and alignment event record IDs. The uncertainty
includes a conservative heuristic floor;
it is not a proven maximum error. Camera and system logcat clocks remain
unlinked. OSD latitude/longitude are converted from radians to WGS84 degrees,
`relative_height` and `vgx`/`vgy`/`vgz` from tenths to meters and meters per
second. OSD pitch, roll, and yaw are converted from tenths of a degree to
degrees. `osd_relative_height_m` keeps the scaled source height. During a
confirmed flight, `height_m` uses the OSD value directly when a nearby takeoff
sample confirms the source height is already near zero. Its record ID is
retained as origin evidence; the sample is not subtracted from later values.
Outside a confirmed flight, `height_m` is not applicable. In a confirmed
flight without a verified height zero, it is unavailable with
`TAKEOFF_ORIGIN_UNVERIFIED`. FMU `in_air_time` becomes `flight_elapsed_s` only
inside confirmed flight intervals. A zero
coordinate pair is not displayed as a location. GNSS `height_0` remains an
independent raw altitude observation because its vertical datum is not
established by the DAT self-description. Original values and locators remain
in the same JSONL object.

DAT records locate the whole frame in `record_ref.locator`. A decoded field
uses `locator_space=xor_decoded_payload`: `payload_byte_offset` is relative to
the XOR-decoded payload, `frame_byte_offset` identifies its original frame,
and `source_byte_offset` points to the corresponding bytes in the DAT file.
Text captures use `locator_space=source_text_block` plus the original file byte
offset; box components also retain `parent_path` and `array_index`. Present
zero/false/empty values remain present, explicit null retains `value: null`,
and missing or read-error fields have no serialized value. Parse issues carry
their code, stage, severity, rule ID, record ID, and original source locator.

The NEO aircraft mapper reads only the frozen `ParsedRecord`. Each observation
keeps its source field (raw value, type, presence, and locator), source role,
stable rule ID, and `quality=preserved`. A `partial` record still maps fields
read successfully. Missing and read-error fields remain in `parsed_snapshot`
and get an `unmapped_fields` reason with their source locator; explicit null is
kept as a null observation when a rule applies. Message metadata such as
`boxes.count` and `sot.raw_code` stays in the snapshot with a
`SOURCE_METADATA` reason. No unit, time, or coordinate conversion happens in
this stage.

The DAT reader validates `DJI_LOG_V3`, frame length, CRC16, and payload XOR.
A self-description prepass uses type-65533 declarations from the session so
telemetry that appears before its schema can still be decoded. Only the four
NEO datasets in the parsing specification are interpreted. Other valid frame
types are returned as `unsupported`. Exactly 256 zero bytes between two
CRC-valid frames are kept as a neutral `dat.padding` source record with their
original offset. Two consecutive DAT files can carry fragments of one frame.
If their joined bytes match the declared length and CRC, each file retains a
neutral `dat.segment_fragment` record with its own source span and a shared
continuation key. This applies only to unsupported frame types. Selected
telemetry, schema frames, unpaired fragments, and CRC-invalid fragments retain
their original error records.

An intact `unsupported` frame is counted in the parser summary rather than
written individually to final JSONL/Common. Errors retain individual locations.
Earlier outputs could retain these frames as `unmapped` with
an empty, `completed` normalization result and a COMMON source record.
A selected type whose in-file schema
does not match keeps its parse issue and an empty `partial` result. A damaged
span keeps its parse error, becomes `upstream_error` and `failed`, and can make
the COMMON DB run `PARTIAL` or `FAILED` depending on whether usable final rows
exist.
Informational `NO_FINAL_RULE` and `HEIGHT_DATUM_UNVERIFIED` issues preserve
source observations without lowering record status by themselves.

The companion readers extract the specified camera, system, focus-tracking,
and target-manager messages. Box items stay with their parent message. Partial
boxes retain available components and a count/field issue. Raw times, units,
numeric codes, and source text are not converted or reconciled here.

The acquisition manifests (`inventory.json`, `acquisition.jsonl`, and
`summary.json`) are collection/target-selection inputs for the common reader
and Evidence DB adapter. They are not decoded flight telemetry. The current
local sample is an extracted `blackbox/flight*` tree. Its logical path is
written as `record_ref.source.source_file`. The current extracted-folder
target has no container, so `container_path`, `container_sha256`,
`member_path`, and `member_sha256` remain `null` in v4 JSONL.

## Final JSONL and COMMON DB handoff

`DjiPlugin.run_aircraft_pipeline(target, model="neo", jsonl_path=...,
common_db_path=..., run_id=..., case_id=..., evidence=...)` runs parsing,
mapping, normalization, and COMMON DB loading. Mapping first writes
`cerberus.mapped.v4` to `jsonl_path` with `normalization: null`.
Normalization atomically replaces that same file with the same v4 structure;
only `normalization` changes to the final `bases`, `records`,
`analysis_results`, and `issues`. Raw observations and locators are retained. Only the
final JSONL remains. A normalization exception leaves the mapping file intact;
a failed database load rolls back its rows and leaves the final JSONL intact.

`evidence` maps each source `evidence_id` to `EvidenceBinding(input_id,
parse_run_id, file_ids)`. These are actual Evidence DB UUIDs; `file_ids` maps
each source `file_id` to its Evidence DB file UUID. `case_id` is the case UUID.
The loader applies the repository's COMMON DB migrations through version 5
and creates lookup indexes for its bulk source-record imports,
creates one `common_run` per Evidence input, copies final
`normalization.records` into the existing result tables, and copies valid
`analysis_results` into `analysis_input`. Null or failed analysis results stay
in JSONL. It does not create
tables for raw observations; those remain in the final JSONL. Unverified time
and altitude interpretations remain raw with explicit normalization issues.
Validation outputs from the earlier `dji.normalization.v1` implementation
must be regenerated before loading with this contract.


### Processing-job connection (#106)

Pass the active `CaseSession` as `case_session=case` to
`run_aircraft_evidence_input` or `run_registered_aircraft_target` for NEO.
Use `common_db_path=case.case_dir / "common.sqlite3"`.
`parser_settings` is a JSON configuration identity supplied by the caller;
it does not introduce new DAT decoding options.

The adapter identifies a job from case/input/target, file hashes and roles,
profile, parser/mapping/normalization versions and caller settings. JSONL output
paths are excluded. COMPLETE jobs are read without a write transaction and
return `AircraftRunResult.reused=True` with the committed parse ID and original
artifact path. Reuse does not republish JSONL at a newly requested output path.

Changed jobs replace only the same target scope inside the Common loader's
transaction. Common rows and `source_manifest_json.processing_job` commit
together. Partial runs are not reusable. The engine records attempts separately
and reconciles committed job state on case reopening. NEO parse audit events
include the active case owner for interrupted-run recovery.

Calls without `case_session` retain the previous direct execution behavior.
This connection does not by itself certify every forced-termination scenario
from #106; full real-input crash validation remains a separate check.


### Canonical ground state (normalization v3)

Only type 20560 `tz_fs_input_record_data.drone_on_ground` populates
`behavior.on_ground`: 1 is ground, 0 is air; other codes remain unavailable.
Type 20559 `tz_dronectrl_info_record_data.on_ground` is kept in parsed/mapped
observations with its source and clock evidence, but is diagnostic only
(`DIAGNOSTIC_STATE_ONLY`, information severity). It does not fall back into the
canonical state when FS input is missing. Existing FMU flight_state/motor_state
and FMU-based takeoff height-origin checks are unchanged. NEO's GNSS clock
fitting remains in use; Mavic's 15000-tick clock and marker rules are not used.

### Identity and analysis semantics (parser 1.2.0, mapping v3, normalization v5)

The optional acquired `blackbox/info/export_list.json` (or matching
`blackbox/system/info/export_list.json`) is selected only within the same
blackbox root. Conflicting ready copies are rejected. Its product metadata is
aircraft-global, not an event in a particular flight. `WA521` and integer
`drone_type=182` must both be present to publish `aircraft.model=DJI NEO`.
Other declared model identifiers reject the NEO profile. Missing metadata never
causes a guessed model. Field provenance points to the original JSON document.

DJI Fly v14 mapping v6 also selects a consistent component-2 20-character serial
for NEO, preserving the Recover serial as a candidate. A conflicting full serial
or Recover prefix publishes no identity; prefixes alone never merge files.

SOT request, progress (`command_state`), and completion (`response`) have separate
control event roles, retaining the same original records and field references.
DAT type 32768 `[L-API]get basic_cmd:cmd N index M` is a received-command state
observation with opaque numeric values, not proof of mobile origin or execution
success. Its timestamp uses the same guarded GNSS clock as other selected DATs.

Verified heights sharing one takeoff origin share their height basis. A different
origin or session remains separate. Every sample retains its own source refs;
the basis anchor retains the verifying origin record. Time/position bases remain
record-local so their evidence and uncertainty are not silently merged.

`test_dji_neo_crash_recovery` exercises real child-process exits before parsing,
before the replacement transaction commits, and after commit before attempt
publication. It restores the same registered input/target; opening a new input
registration is not treated as a retry of that identity. Remaining ownership
and cleanup scenarios still require separate coverage.

### Loading performance and timing

The NEO Evidence batch runner validates an existing Common database once before
the batch and performs a final full foreign-key check after successful loading.
Each target still owns its original transaction: `foreign_keys=ON`, deferred
references and commit-time FK enforcement remain enabled. A failed target rolls
back; previously committed targets survive. Direct loader calls retain their
in-transaction full check. Batch scope is local to the call and resolved DB path.

Each load uses a 64 MiB SQLite page-cache target and a transaction-local bounded
basis cache (4096 entries). A repeated basis must have the identical definition;
conflicts still fail. No schema, journal mode or durability setting is changed.
Table column definitions are cached once per table per loader invocation, after
migration. Allowed-column validation remains enabled for every result; no cache
is reused across databases or transactions. INSERT batching was evaluated on a
real session but was slower in that comparison, so inserts remain sequential.

The public NEO pipeline collects normalization evidence while writing mapping
JSONL. It reuses only the same-process context bound to the exact mapped SHA-256,
run, output path and Evidence binding. Only GNSS anchors and the existing compact
collectors are retained. Independent JSONL normalization still reconstructs the
context through its usual prepass; final JSONL uses the same contract and atomic
replacement. Original fields and source references are not dropped.

Diagnostics are separate from the handoff: `*.pipeline-timing.json` records
mapping/normalization/loading wall time, `*.load-timing.json` records JSON decode,
contract validation, SQL calls, integrity checks and commit time, and the batch
runner writes `common-load-batch-timing.json`. Bound SQL parameters are not logged.
Direct loader callers may supply `timing_path` to keep diagnostics away from a
read-only handoff directory. Common `finished_at_utc` is captured at completion,
rather than copied from the start timestamp.

### NEO flight-mode evidence review (2026-12-02)

`flight_mode` has exactly one source rule: DAT type 12, the in-file declared
`osd_general_data.mode1` uint8 at XOR-decoded payload offset 30 (source frame
offset + 40). The payload is 84 bytes. The reviewed DAT build header is
`BUILD Nov  1 2024 10:51:38`; this is a log build identifier, not an assertion
about every NEO firmware. Type 1000 `mr_controller.ctrl_mode` (payload offset
20), Motion's `ctrl_mode`, and Target Manager's `mission_type` are different
namespaces and do not populate this Common column.

The read-only audit of 13 primary DAT files in flight0147 through flight0154
found 51,683 CRC-valid OSD frames. flight0153 has none. Counts include all
observations, without collapsing repeated mode values:

| Raw mode byte | Count | Published enum / confidence |
| --- | ---: | --- |
| 6 | 8,914 | GPSAtti / acquired-app definition, NEO paired samples |
| 11 | 79 | AutoTakeoff / acquired-app definition, NEO paired samples |
| 12 | 562 | AutoLanding / acquired-app definition, NEO paired samples |
| 26 | 5,272 | ActiveTrack / acquired-app definition, NEO paired samples |
| 41 | 148 | MotorsJustStarted / acquired-app definition, NEO paired samples |
| 134 | 36,708 | GPSAtti (6 after acquired low7 decode); raw 134 and high bit retained |

The acquired `DJI_Fly_build1306_on_disk.macho` contains the protobuf enum
`uavfrproto.standard.FlightMode`, independently read at byte range
`[282852428,282852895)`. Its SHA-256 and each verified entry's original byte
range are in `normalization/flight_mode.py`. Original-bound FRDPAY02 files,
verified against their encrypted source files, identify the paired mobile
records as Recover product type 182. Exactly 2,977 unique first-30-byte pose
matches agree on the five named codes (Android 1,800; iOS 1,177). They all
belong to flight0152; other mobile flights are not joined merely by date or
location. None of these pairs contains a high-bit DAT code. The initial
review therefore left 134 unresolved. Follow-up native-code inspection
independently found the acquired app loading byte 30 (`ldrb w23,[x20,#0x1e]`
at file offset 88113244) and masking it (`and w1,w23,#0x7f` at 88113280)
when publishing the literal SDK key `FlightMode` (file offset 288663690).
Those code bytes are outside the Mach-O encryption range. This direct native
evidence plus the independently matched NEO layout now supports 134 -> 6;
it is not a rule imported from NEO2. No meaning is assigned to the high bit.
Unknown codes after masking remain preserved with an explicit reason.

[DJI's Onboard SDK DisplayMode](https://github.com/dji-sdk/Onboard-SDK/blob/master/osdk-core/api/inc/dji_status.hpp)
corroborates codes 6, 11, 12 and 41. That older SDK lists 26 as reserved;
the acquired app enum, not that SDK, supplies `ActiveTrack=26`. The SDK's
CtlrMode is explicitly separate. The enum name GPSAtti does not establish a
GNSS fix, being airborne, a user request, or physical execution success.

Normalization v7 writes the low7 numeric Common value as text. Verified names and
their evidence use the existing `quality_json.flight_mode.context.code_meaning`
contract (`basis=reference_app_supported`), without inventing a semantic key.
Unknown values use `status=preserved` and `reason_code`; source observations,
XOR-decoded raw byte, ticket, original file hash and field byte span remain
available. The mode parser and mapper retain the full original byte; only
normalization splits it. Parser 1.3.0 and mapping v4 additionally handle
controller clock evidence and Motion diagnostics. Versions distinguish the
revised processing identity.

In flight0152, Target Manager `TK_SPOTLIGHT -> TK_TAILGATE` and Focus Track
`StateTracking process` occur near entry into 26. That supports context, not
a new enum definition or a successful requested action. The independent
existing clock collectors verify Focus and Target Manager offsets of about
-3.72 ms and -2.72 ms, respectively, with a 0.1 s alignment uncertainty floor
plus DAT-clock uncertainty. Their verified log ranges are 278.031–571.490 s
and 277.960–571.489 s. Motion has 23 observed diagnostic transitions. Its
independent controller-based alignment is described below; no clock is
borrowed from either tracking log.

Detailed read-only source inventories, mobile pairs, native descriptor bytes,
clock candidates and replay results are under `.local/neo-flight-mode-review/`.
These do not modify the acquired artifacts or existing case databases.
The separate `time_reverse` track breaks are not repaired by enum labels.

Initial validation: 66 NEO/shared regression tests passed. The public parser reread
all five original flight0152 DAT segments and both original companion logs;
29,129 selected OSD/GNSS/companion records passed mapping, normalization v6,
Common loading and the UI-configured engine 0.10.0. Common and Analysis checks
are `ok` with zero FK violations. All 14,960 named mode event references retain
their acquired-codebook evidence; 9,274 events of raw 134 have no reference and
remain `unknown`. Event counts are not source-frame counts.

A negative control removes only `code_meaning` from a separate Common copy.
Event signatures other than reference, and action counts/verdicts, are
identical. All 24,234 events attributable to OSD records are `state_change`;
the four request records come from actual Target Manager SOT_INDEX entries.
All four actions have undetermined execution verdicts. No name creates an
extra request or physical execution success. This is a focused replay,
not a full UI/three-input rerun or a legacy-v5 comparison. Excluding other
DAT types also excludes their identity/ground/height context. Its 219 observed
`time_reverse` breaks must not be compared directly to the earlier UI's 33
breaks/34 segments; they remain a separate time/order investigation.
Original file hashes and engine/DDL source hashes remain unchanged.

### Follow-up: pending links, acquired bit mask and clock continuity

Read-only diagnosis of `CERBERUS_20261201_172713_d4af7c6e` distinguishes
flight identity from clock confirmation. iOS 14:39:20 and 14:40:49 are
already linked to the corresponding aircraft flights by trajectory. The
13:59:10, 13:59:15, 14:02:35 and 20:26:28 records have no confirmed matching
trajectory in the acquired DAT range. The last is also only 0.5 seconds long
and lacks enough qualifying cycles. Do not loosen a trajectory threshold
or join flights because their date/place agrees. The current mobile Common
loader still publishes NEO OSD elapsed time, not the candidate CUSTOM-cycle
UTC. Thus a linked iOS flight may still have an unconfirmed absolute clock.
This follow-up does not change mobile processing or force those links.

All three pending SOT_INDEX actions already have matched responses. Their
missing link is execution (`time_only`), not a missing reply. A response
saying `Success to start ML SOT`, a later ActiveTrack mode, and temporal
proximity do not by themselves identify a physical execution caused by that
request. Execution verdicts remain undetermined; no success is fabricated.

The acquired native bit-mask evidence above now drives `mode_code`: the raw
byte stays in the parser/mapping snapshot and quality context, while Common
receives the low seven bits. The high bit has no assigned meaning. Companion
OSD transition detection uses the same independently validated mask so a
6/134 flag-only change is not a flight-mode change.

UTC uses one affine ticket/local-ms fit inside each already validated
continuous GNSS segment. Switching the nearest noisy/quantized anchor was
creating artificial source/time reversals. No source timestamps, record
order or positions are rewritten. Counter resets, gaps, insufficient anchor
coverage and contradictory UTC constraints still split or refuse a fit.
The uncertainty includes the full observed anchor residual, not just p95.

Motion is selected as an optional `motion_log` from the same session only.
The parser adds self-described DAT type 1000 (`mr_controller`, 64 bytes,
`ctrl_mode` at offset 20) as clock context, not OSD `flight_mode`. In the
acquired trace, the Motion RHS matches the last sampled controller value
before the nearby DAT transition; treating the arrow as DAT old -> new
fails. Arrow semantics remain unassigned. Only this repeated empirical
relation is tested for clock alignment: unique pairs, at least ten pairs,
four distinct controller values, at least sixty seconds, separate alternating
calibration/holdout sets, and bounded residuals. It is file/hash/session
bound and never borrows Focus/Target Manager clocks. A failed check leaves
UTC unavailable. Motion rows have `event_role=command_state`, no request or
execution field, and original spans/codes/text are preserved.

Final actual-source validation (`.local/neo-limit-resolution/replay-85f850e7`):

- The public parser reread all five original DAT segments, including 21,247
  controller frames. A focused 29,188-record replay includes all OSD/GNSS,
  36 controller initial/transition records and supported logs, including all
  23 Motion transitions. The full public pipeline retains controller context
  records; this validation selects transitions to bound replay size.
- Motion has 22 independent pairs (11 calibration, 11 holdout), offset
  +0.03487474 seconds to nominal DAT ticket time, and a 0.1 second alignment
  uncertainty floor plus DAT uncertainty. Only 222.972–853.370 elapsed seconds
  is accepted. 22/23 Motion rows receive UTC; the early startup row stays
  relative with an explicit reason.
- All 29,129 prior source snapshots and all 23,856 position records are
  unchanged. The same 23,817 track points remain. `time_reverse` changes
  from 219 to zero in this focused replay; one real `gap` remains (two
  track segments). This is not a rerun of the UI's full case or its earlier
  34-segment display.
- All 9,673 raw-134 rows retain 134 and high bit 128, while Common holds 6.
  Both databases have integrity `ok` and zero foreign-key violations. Current
  engine 0.10.0 emits all 23 Motion events as state changes. Request/response
  counts and action verdicts are unchanged from the prior focused replay;
  no physical execution success is introduced.
- Original hashes and engine/DDL source hashes are unchanged. Parser 1.3.0,
  mapping v4, normalization v7 and selection rule v2 distinguish revised
  processing; existing cases are not rewritten automatically.

Implementation groups: `parsing/dat.py`, `parsing/logs.py` and `records.py`
preserve the added source context; `mapping/rules.py` maps diagnostic text;
`normalization/flight_mode.py`, `clock.py`, `companion_clock.py` and
`normalizer.py` implement the verified rules; `contract_v4.py` carries values,
uncertainty and alignment evidence. `evidence_selection.py`,
`evidence_target.py`, `plugins/dji/plugin.py` and the NEO selection rule in
`plugins/dji/evidence/registrar.py` connect the optional input. No engine,
UI, database schema or other model's parsing rules are changed.
The final NEO/shared regression suite passes 76 tests, including raw-byte
preservation, real-reset separation, holdout rejection, optional-file routing
and a public pipeline run with an unanchored Motion log.


### Clock identity in the existing COMMON contract (normalization v8)

Time bases remain record-local so their raw references, nearest GNSS anchor,
and per-record uncertainty are preserved. They now publish
`uncertainty_json.clock` through the existing v4 JSONL basis `uncertainty`:

- DAT UTC readings share `clock.id` only within one fitted continuous segment.
  The ID includes the source file and the first anchor record, not the changing
  nearest anchor. File changes and fitted discontinuities retain separate IDs.
- Verified companion UTC readings have their own clock ID per source file and
  followed DAT segment. `clock.follows` names that DAT clock. Residual bounds
  include DAT uncertainty, alignment uncertainty and the existing early-range
  penalty for the whole verified range, so all readings of that clock publish
  a consistent conservative relation. Per-record uncertainty is still retained.
- Elapsed-to-DAT offsets have already been applied to UTC values: they are
  NOT applied again in `offset_min_s` / `offset_max_s`. The bounds are symmetric
  residual uncertainty estimates from the checked alignment, not a guarantee
  of a physical device's maximum clock error outside the observed range.
- Unanchored records, out-of-range logs and relative elapsed readings do not
  acquire a DAT UTC clock identity. No UTC values or source snapshots are
  changed by this metadata update. New normalization version v8 prevents
  processing jobs from reusing v7 completion.

This allows the current engine to compare proven clock domains using its
existing rules. It does not force action links, convert diagnostic states to
commands, or establish physical execution success. No UI, engine or schema
change is included. Existing Common/Analysis databases require reprocessing;
they are not modified automatically.

Regression validation for this change: 104 NEO unit tests pass, including
clock-ID stability, segment/file separation, verified/unverified log ranges,
consistent conservative relation bounds and prevention of offset reapplication.
The separate engine crash-recovery suite is not included in that count; the
available dependency/engine combination could not run it (unrelated setup/API
errors). No engine or dependency source was changed to bypass those errors.

Actual flight0152 snapshot replay: 29,188 existing parsed/mapped source
records were re-normalized, loaded into a fresh Common DB and analyzed with
the UI-configured engine 0.10.0. All source snapshots and Common row values
(including UTC) match v7; only clock metadata/version identities changed.
There are six DAT clock IDs and eight bounded companion clock IDs, with no
conflicting definitions. Both databases pass quick_check and foreign_key_check.
The engine accepts two state grounds for each of three SOT actions (one shared
clock and one bounded DAT relation). Those actions no longer have execute /
time_only as a missing link: one is linked, two remain pending because other
state candidates still lack an accepted direct clock relation. The fourth
request has no execution record. Aircraft-only acquisition still leaves all
request/execute verdicts undetermined due to device_not_acquired. Four requests
and four responses remain four each; no diagnostic state becomes an extra
request or execute event. A real track gap remains; no time_reverse is emitted.
This is a focused snapshot replay, not a fresh whole-case Evidence intake or a
mobile/UI rerun. Artifact: .local/neo-limit-resolution/clock-56489eaa/summary.json.
