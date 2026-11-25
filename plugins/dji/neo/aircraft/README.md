# DJI NEO aircraft parsing and mapping

```text
aircraft/
├─ contracts.py          ParsedRecord and mapping-boundary data
├─ records.py            selected session and source record metadata
├─ parsing/              DAT frames, companion logs, session reader
├─ mapping/              common-field rules and mapper
└─ normalization/        reserved for the next stage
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

DAT records locate the whole frame in `record_ref.locator`. A decoded field
uses `locator_space=xor_decoded_payload`: `payload_byte_offset` is relative to
the XOR-decoded payload, `frame_byte_offset` identifies its original frame,
and `source_byte_offset` points to the corresponding bytes in the DAT file.
Text captures use `locator_space=source_text_block` plus the original file byte
offset; box components also retain `parent_path` and `array_index`. Present
zero/false/empty values remain present, explicit null retains `value: null`,
and missing or read-error fields have no serialized value. Parse issues carry
their code, stage, severity, rule ID, record ID, and original source locator.

The DAT reader validates `DJI_LOG_V3`, frame length, CRC16, and payload XOR.
A self-description prepass uses type-65533 declarations from the session so
telemetry that appears before its schema can still be decoded. Only the four
NEO datasets in the parsing specification are interpreted. Other valid frame
types are returned as `unsupported`; damaged frame candidates and resync
gaps are returned with source offsets and issues.

The companion readers extract the specified camera, system, focus-tracking,
and target-manager messages. Box items stay with their parent message. Partial
boxes retain available components and a count/field issue. Raw times, units,
numeric codes, and source text are not converted or reconciled here.

The acquisition manifests (`inventory.json`, `acquisition.jsonl`, and
`summary.json`) are collection/target-selection inputs for the common reader
and Evidence DB adapter. They are not decoded flight telemetry. The current
local sample is an extracted `blackbox/flight*` tree; the original
specification's ZIP member paths are represented by `logical_name` when the
runtime provides them. The current extracted-folder target has no container
path or container hash, so those provenance fields remain `null`.
