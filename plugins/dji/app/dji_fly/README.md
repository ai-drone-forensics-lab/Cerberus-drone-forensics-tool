# DJI Fly app artifacts

Mavic Air 2 terminal UTC association (normalization profile 9): only OSD records
accepted by the existing bounded OSD/CUSTOM cycle assessment receive
`time_position.sample_time_utc_s`. This is the closing CUSTOM app-update UTC,
not a verified sensor sampling instant. The original `flight_elapsed_s`, source
record references, cycle interval, offset validation and unverified sensor
offset remain in the row and its `quality_json.clock_link`. Ambiguous cycles
and rejected files receive no inferred UTC; no extrapolation is performed.
Validated monotone FlightRecords use an input/file-scoped `session_key` so
UTC and relative observations remain in one source-local flight-log group.
This does not link different files, devices, or aircraft DAT clocks. NEO,
NEO 2, RC timing and aircraft normalization behavior remain unchanged.

Mavic Air 2 mobile decrypted-v1 bundles are also accepted. Select each existing
binary with `--prepared-file` (repeat for several files), alongside its existing
`.index.json` and `format-manifest.json` in the same directory:

```powershell
python -m plugins.dji.app.dji_fly --platform android --case-dir "C:\case" --prepared-file "C:\bundle\FlightRecord_example.txt"
```

This path requires no key TXT. It validates bundle hashes and record framing,
registers the inputs as `prepared_binary` and `prepared_index`, then uses Recover
product type 67 and the 70-byte OSD layout for Mavic Air 2. Original ciphertext
is not claimed to have been independently verified by this prepared-only path.
Source record offsets and payload digests remain those declared by the verified
index; offsets into the acquired decrypted binary are kept separately.

The app path is organized by responsibility, not by aircraft model. Each
FlightRecord is an independent target: identify the product from verified
record evidence before applying a model-specific interpretation. A user's
selected aircraft is a filter, not evidence that every record in the app came
from that aircraft.

```text
dji_fly/
  conversion/         original iOS v14 FlightRecord + local keys -> FRDPAY02
  android/             Android prepared-record entry point
  ios/                 iOS prepared-record entry point
  flightrecord/
    prepared_v2.py     FRDPAY02 source and payload integrity reader
    binary_v14.py      validated NEO / NEO 2 raw-byte field layouts
    stages_v14.py      raw-field mapping and one-time normalization
    reader.py          older prepared-bundle reader
    identity.py        per-FlightRecord product identity and conflict checks
    layouts/v14.py     field layouts currently validated for DJI NEO only
    mapping.py         source-value-preserving mapping, NEO-validated
    normalization.py   explicit unit and semantic normalization, NEO-validated
  evidence/            selected-file Evidence DB registration and parse runs
  output/              independent JSONL and COMMON DB v5 loading
```

`DjiNeoPlugin.iter_records()` runs the current prepared NEO path. Its Android
and iOS entry points validate the platform, then call the common reader with
the NEO-validated v14 decoder. The product identity check rejects missing or
conflicting evidence and non-NEO records before NEO mapping.

The app runner accepts one extraction folder and one local key/initial-IV TXT:

```powershell
python -m plugins.dji.app.dji_fly `
  --extraction "C:\path\to\extracted-app" `
  --keys "C:\path\to\key-iv-notes.txt" `
  --case-dir "C:\path\to\case" `
  --platform ios
```

It discovers each exact original filename listed in the key TXT, converts and
verifies its v14 records, uses Recover product type for target selection,
registers original and prepared files and their relation in the Evidence DB,
then records a parse run and publishes parsed snapshots, mapped observations,
and normalization in JSONL. It loads the existing COMMON DB v5 in one
transaction per target. The iOS `DJIPlaybackDatabase.sqlite` MediaMap is read
from a main/WAL/SHM working copy and receives its own target and run. The key
TXT is never registered or copied into the case. Reruns reuse registered
targets but create new parse runs and COMMON DB results.

This raw-binary profile is validated for DJI NEO v14 OSD 84-byte and DJI NEO 2
v14 OSD 85-byte records. It retains other decoded record types as source
records without inventing fields. The Notion DJI Fly rules for external Air 2
JSON/JSONL are a different input profile; they are not silently applied to
these raw binary records. The Android FlightRecord directory is accepted by
the same runner when complete file/group key material is supplied. Other
Android app artifacts and Air 2 raw binary layouts need separate validation.

The `plugins.dji.neo` package still exports its FlightRecord API from the
moved app modules. Aircraft DAT pipelines continue under each model's
`aircraft/` directory.

`conversion/` also remains callable as a standalone preparation CLI. Its
`FRDPAY02` output is read by `flightrecord/prepared_v2.py` in this pipeline;
the older `reader.py` still consumes the prior prepared-bundle format.

Android acquisitions may be a folder containing TAR/ZIP archives, a TAR, or
a ZIP containing app-data TARs. FlightRecords and analytics SQLite main/WAL/SHM
files are materialized into `case-dir/android_extracted`. Acquired archive
hashes and member paths are registered in Evidence through `extracted_from`
relations and retained in `archive_sources.json`. An external-only acquisition
cannot provide internal analytics. Supply `--platform android`.

In the app runner, missing feature-group keys preserve the original ciphertext
as FRDPAY02 status 3. These records receive `missing_key` diagnostics and no
mapped values. COMMON runs with such records are `PARTIAL`; Evidence parse
runs can succeed because preservation and parsing completed as designed.
The standalone converter remains strict by default. Every app retry applies
the supplied keys again. Changed derived content is saved under
`prepared/versions/<output-sha256>/`; earlier results remain unchanged. Invalid
current keys are not hidden by a cached successful conversion. AES-CBC padding
and source binding are not cryptographic authentication of the initial IV.
Unknown record types use status 4 with unchanged source payload and
`unsupported_type` diagnostics, distinct from missing keys.

For combined analysis, verified NEO and NEO 2 FlightRecords use the existing
model-scoped aircraft group IDs in `common_run.plugin_id`:
`dji.neo.aircraft` and `dji.neo2.aircraft`. The PR analysis engine only compares
aircraft/device sessions within the same plugin group. Record `platform`
continues to say `ios` or `android`; Evidence parse runs and the Common source
manifest's `producer` retain `dji_fly.app` and the original profile identity.
This grouping is selected from the verified per-FlightRecord product identity,
not the case's selected aircraft. Unrecognized models and model-free media
targets keep their app group rather than being assigned to an aircraft.

A shared group permits comparison; it does not prove the same flight. Serial,
time/clock and position grounds must still support the engine's session link.
Existing Common outputs retain their old group IDs and need reloading for this
behavior. The loader does not rewrite their timestamps or past analysis runs.

Supported-model OSD app-command and flight-action bytes are telemetry
codes. They remain in parsed snapshots and observations, and COMMON preserves
them together in `control.command_state` with role `osd_code_state`. They do
not create a request or execution for every OSD sample, including action code
zero. These code states do not establish who sent a request or whether a
particular request caused an execution. This also applies to NEO and NEO2.
Inactive warning flags remain in observations, not warning events. A persistent
active warning emits only its first observation/activation until cleared or its
code changes. Missing OSD parsing resets the known warning boundary. Reserved
voltage-warning codes are retained without assigning an unverified meaning.

The bounded-cycle rule associates an OSD with the following CUSTOM clock sample
only when exactly one decoded OSD occurs between two valid CUSTOM updates,
the cycle spans at most 0.5 seconds, and at least ten cycles in that source file
have UTC-minus-flyTime spread at most 0.5 seconds. Clock reversal or elapsed-time
reset refuses the file relation; missing/duplicate samples are not extrapolated.
Normalization v8 additionally evaluates NEO/NEO2 source files whose complete OSD
span is at most two seconds. With fewer than ten eligible cycles, these need at
least five unambiguous cycles covering at least 0.5 seconds and offset spread at
most 0.15 seconds. This is a bounded association policy, not a claim that the
sensor sampling clock is exact. Only those eligible CUSTOM records gain elapsed
anchors; ambiguous cycles and uncovered OSD records receive no fabricated UTC.
The assessment records the selected policy, source span and anchor span.
Existing Common/analysis databases must be regenerated to use these anchors.
The UTC is an update-cycle association, not an independently established sensor
sampling instant. JSONL `normalization.clock_link` and COMMON `quality_json`
retain source indices, offsets, record IDs, cycle span and validation statistics.
Normalization v5 keeps all OSD rows on their original relative clock. At the
associated CUSTOM record it adds an `osd_cycle_elapsed` relative row beside the
original UTC row, using the same file-local elapsed basis as OSD. These anchor
records relate the clocks without giving only a subset of OSD positions a UTC
time (which splits track selection in the current engine). Each file is verified
independently. The same checks now cover validated NEO (84-byte OSD) and NEO2
(85-byte OSD) files as well as Mavic Air 2 (70-byte OSD). Model/layout mismatch,
clock reversal, insufficient cycles and excessive offset spread are explicit
refusal reasons. Passing Android samples do not relax the checks for iOS files.
Unassociated OSD samples receive a file-level `OSD_CLOCK_UNASSOCIATED` diagnostic.
Rejected files retain their original relative clock. The four supplied iOS
NEO2 files fail respectively for insufficient unambiguous cycles, elapsed-time
reset, and unstable offsets in the last two files. No nearest-CUSTOM timestamp
is assigned to those OSD samples.

Native conversion also retains observed type 26/32 wrappers after outer XOR
as opaque records. They have no validated field mapping and do not consume an
AES feature IV. Other unknown types retain the converter's existing strict or
explicit preservation policy. These wrappers were cross-checked against 2,202
provided decoded records in the two Mavic iOS FlightRecords.

NEO2 serial identity (binary parser v3 / mapping v4): type 40 is decoded as a
little-endian uint16 component, uint8 string length including NUL, and an exact
length ASCII string. Only NEO2 component 2 with a 20-character serial is promoted
to aircraft identity. Within each file it replaces the 16-character Recover
identity when all nonempty Recover serials agree with its prefix. Conflicting
full values or conflicting Recover values publish no serial identity. Raw fields
and candidate observations remain available; no identity is inferred by joining
prefixes across files. Other models/components retain their existing behavior.
Recover stays at offset 5 / length 16; its aircraft name starts at offset 21.
Existing COMMON outputs require reparsing to apply the new rule.

Analytics verification requires `pip install -r plugins/dji/app/dji_fly/requirements.txt`.
`publish_analytics` optionally accepts `model_filter` and a half-open UTC seconds
`utc_window` to select an explicit acquisition scope. Defaults retain all rows.
The selection and excluded count are recorded in COMMON manifest/diagnostics;
original SQLite rowids remain source locators. App success events remain app
observations, with no fabricated request IDs, response pairing or aircraft link.

`analytics.db` uses platform-specific `com_dji_analytics` / `com_uav_analytics`
tables and MessagePack (`msgpack` dependency). The pipeline reads verified
working copies of acquired main/WAL/SHM snapshots. All rows are retained in JSONL
and `dji_fly_analytics_observation`, including undecodable payloads. Explicit
takeoff/landing button events project to requests (button interaction, not
proof of transmission); explicitly named app-reported actions project to action
observations. Unknown result codes remain uninterpreted. `novalue` and similar
sentinels are excluded from usable IDs. App session IDs and report IDs never
become flight session or request-response link keys. Model/time-range matches
are stored only in `dji_fly_flight_candidate`, not canonical session links.
Each analytics Evidence attempt produces one `dji_fly.app` COMMON run, even
when it contains several models. Model information stays per record. This
prevents the engine's retry selection from discarding sibling model partitions
that share the same input and parse-attempt ID.

The result and CLI expose `processing_status`. NEO/NEO2 v14 type 62 is decoded
only at the validated 19-byte length: little-endian uint16 aileron/elevator/
throttle/rudder at payload offsets 7/9/11/13. The four channel values must be
within 364..1684; values remain raw channel counts. The seven-byte prefix,
buttons and trailing dial bytes stay uninterpreted. This is distinct from type
4's offsets 0/2/4/6. The type-62 layout was cross-checked against the
[upstream parser](https://github.com/olavbolav/dji-flightlog-parser/blob/4572ee24e7119ac28caa6a44bf11f46dbebd8357/src/dji_flightlog_parser/record/rc_display.py)
and all 1,647 acquired NEO/NEO2 Android/iOS samples. Other RC layouts remain
preserved with `unsupported_layout` diagnostics; invalid channel values remain
unmapped with `invalid_value`. A missing or different model never enables the
NEO type-62 decoder.

RC records strictly between the sole OSD and its closing CUSTOM in a passing
cycle gain an `rc_cycle_elapsed` relative time observation, with references to
both source records and the cycle's validation statistics. They receive no
invented sensor UTC. RC records outside those bounds remain untimed. Raw
control observations do not identify the operator or prove a transmitted
request. `run_dji_fly(..., include_app_artifacts=False)` permits FlightRecord-only
comparison; the default still includes available app artifacts.
`RECORD_COVERAGE` diagnostics report source, conversion, field parsing, mapping,
opaque and clock coverage separately. `SUCCEEDED` means processing completed,
not that every preserved payload has a field decoder.

Original FlightRecords are registered before conversion, including failed
conversion attempts. Batch processing continues after per-file failures by
default (`continue_on_error=False` requests fail-fast behavior). Consult
`batch_report.json`; CLI exit 2 means some inputs failed even if others produced
results. Malformed key-file structure, ambiguous inputs and acquisition failures
remain input errors. Historical Common/analysis runs are not rewritten.
