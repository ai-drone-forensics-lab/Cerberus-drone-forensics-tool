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
