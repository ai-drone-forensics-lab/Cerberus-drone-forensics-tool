# DJI aircraft Evidence DB registration and execution

For a newly opened NEO, Neo 2, or Mavic Air 2 aircraft input, call `run_aircraft_evidence_input`
while its Evidence work copy is active. This discovers each flight session,
registers its `parsing_target` and `target_file` rows, and then passes the
registered targets to the existing aircraft runner. The generic Evidence
intake does not contain DJI-specific path rules.

```python
from pathlib import Path
from cerberus_engine.cases.session import CaseSession
from cerberus_engine.evidence.intake import EvidenceInput, open_inputs
from plugins.dji.evidence import run_aircraft_evidence_input

with CaseSession(Path("case"), aircraft_model="DJI NEO") as case:
    opened = open_inputs(
        case, aircraft=EvidenceInput(Path("collected-neo"), input_format="fs")
    ).evidence[0]
    results = run_aircraft_evidence_input(
        opened.database_path, opened.input_source_id, model="neo",
        workspace_root=opened.workspace_path,
        jsonl_dir=case.case_dir / "dji-jsonl",
        common_db_path=case.case_dir / "common.db",
    )
```

The NEO selector groups `flight####` directories, or uses the Evidence input's
`flight####` root name. It selects every `flyctrl/FLY-####-##.DAT` segment in
each session and the matching `cam.log`, `system.log`, `focus_track.log`, and
`target_manager.log` companions. It checks the inventory SHA-256 snapshots,
work-copy paths and sizes, and the DJI Log v3 DAT header before registration.
Missing or unreadable optional logs do not block DAT processing; excluded
unreadable logs are recorded in the target decision basis. Missing DATs,
ambiguous duplicate roles, and invalid DAT headers stop registration.
For Mavic Air 2, the selector groups `blackbox/flyctrl/FLY###.DAT` files by
FLY number. A matching, hash-verified `blackbox/info/info###.json` sortie
manifest supplies the exact navigation and perception directories for optional
`navi_config`, `navi_viewer`, `navi_tracking`, `target_manager`, and `vio_pose`
files. A DAT without a matching manifest is registered on its own. Global
system and camera logs are not assigned to a sortie automatically. Unreadable
optional companions are recorded in the decision basis and omitted.
Registration commits each target with its files in one transaction and
repeating it on the same inventory returns the same target IDs. Each execution
still creates a new parse run.

For Neo 2, the selector groups `blackbox/flight####/flyctrl/FLY-####-##.DAT`
segments and verified session camera, system, perception, VP, and unrd files.
It also attaches verified `blackbox/info/export_list.json` and
`MISC/NEO2_edcf.db` to each session. SRT files require an explicit target
assignment because their filenames and wallclocks do not prove a flight.

`run_registered_aircraft_target(evidence_db_path, target_id, jsonl_path=...,
common_db_path=...)` executes one registered `READY` aircraft target. The
Evidence DB may contain NEO, Neo 2, and Mavic Air 2 targets; `device_model` and
`profile_key` select the model, and conflicting values are rejected.

The reader checks that each target member belongs to the target case and that
the registered file hash matches its target snapshot. The runner resolves
`vfs_path_spec.work_relative_path` inside the work-copy directory recorded by
the Evidence audit trail. The case's `workspace_uri` identifies the case
directory, so it is never used as the file root. An explicit `workspace_root`
may be supplied when the caller controls a restored work copy. Paths escaping
the work copy, missing files, size changes, and non-ready files stop the run.
The aircraft parser verifies the full SHA-256 before yielding records.

Each `target_file.file_role` must name the file's role explicitly. Supported
representative roles for all three models are `representative`, `dat`, `fly_dat`,
and `aircraft_dat`. NEO companions accept `camera`/`cam_log`,
`system`/`system_log`, `focus_track`/`focus_track_log`, and
`target_manager`/`target_manager_log`. Mavic companions accept `info`,
`vio_pose`, `navi_config`, `navi_viewer`, `navi_tracking`, `target_manager`,
`kernel`, `system`, and `camera`, with the aliases in its `evidence_target.py`.
An unknown role fails before a parse run is created; no file is guessed by
name. A target must have at least one DAT and all of its members must belong
to one Evidence `input_source`.

Neo 2 accepts the NEO companion role names plus `fl_motion_log`, `vp_log`, `unrd_info`,
`export_list_json`, `edcf_db`, and explicitly selected `srt` or `media` files.

After preflight, the runner creates a `parse_run` and audit event in the
Evidence DB. It passes the real case, input, file, and parse-run UUIDs into
the model-specific aircraft pipeline. The pipeline leaves one final v4 JSONL
and loads COMMON DB. The Evidence run is marked `SUCCEEDED` with its record
count or `FAILED`/`INTERRUPTED` if execution raises an error. The reader does
not create `parsing_target` rows; the registrar above is the upstream step.

```python
from pathlib import Path
from uuid import UUID
from plugins.dji.evidence import run_registered_aircraft_target

result = run_registered_aircraft_target(
    Path("evidence.db"), UUID("00000000-0000-0000-0000-000000000001"),
    jsonl_path=Path("mavic-final.jsonl"),
    common_db_path=Path("common.db"),
)
```
