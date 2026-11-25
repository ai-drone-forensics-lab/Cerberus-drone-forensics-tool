# Potensic Atom2 plugin

## Environment

The plugin runs in the engine environment of spec 2.3.1: CPython 3.14.x (x64, GIL build) managed by uv 0.13.x.
`engine/.python-version` fixes the patch version, `engine/pyproject.toml` lists the dependencies and
`engine/uv.lock` fixes their versions. The plugin needs `dfvfs` (disk images, nested containers) and `PyYAML`
from that list; everything else it uses is the standard library.

```
uv python install            # in engine/: installs the version named in .python-version
uv sync --project engine     # creates engine/.venv from uv.lock
```

The commands below are run with `engine/.venv/Scripts/python` (or `uv run --project engine python`).

## Detection

`detection/` reads one Evidence DB, selects parsing targets and writes `parsing_target`, `target_file` and
`file_relation`. It does not create `parse_run` rows.

- `rules.py`: detection conditions POT01-POT18 from the Notion detection table, plus the targets that only exist in
  "Atom2 > 1. 원본 파싱 규칙" (key-value / single string files, link and raw byte files).
- `checks.py`: format/artifact checks (형식·아티팩트 확인) and S3 signatures. Standard library only for now; replace
  with the shared readers when they land.
- `file_access.py`: opens files through dfVFS from `file_entry.vfs_path_spec`. Opened file systems are held for the
  whole run so nested containers are not re-opened per file.
- `detector.py`: candidate search, companions, BLOCKED handling and DB writes.
- `profile_ids.py` (package root): profile id and revision of each parsing profile key. Detection writes them to
  `parsing_target` without loading the parsers.

Candidates are the union of S1 (known path / parent directory), S2 (known file name anywhere) and, for rules whose
detection table row defines it, S3 (structure signature on the first 64 KiB of every other file). The stages that
selected a target are kept in `decision_basis`. POT17 has no S3 expansion because the table forbids attributing a
generic media format alone. Containers with no listed members (UBI images) are reported as search incomplete.
S3 is defined for the aircraft rules so far (POT01, POT02, POT15, POT16, POT18).

`profile_key` and `profile_version` hold the profile id and revision of the target (spec 5.5). Columns the spec
leaves undefined (`data_format`, `format_version`, `manufacturer`, `device_model`, `confidence`) are written as
NULL. `relation_type` strings and the `target_fingerprint` formula follow the test set
until the team fixes them.

Run on one Evidence DB:

```
python -m potensic_atom2.detection <evidence.db> [--write]
```

(run from `plugins/`)

## Parsing (stage 1)

`parsing/` turns one READY parsing target into `ParsedRecord` objects: the `record_ref` and `parsed_snapshot` parts
of the JSONL contract (Notion "JSONL 필드", `cerberus.mapped.v4`). Records are yielded one at a time and are
read-only (each access returns a copy). Stage 2 (mapping) writes the JSONL line around them.

- `profiles.py`: one profile per rule of "Atom2 > 1. 원본 파싱 규칙" sections 2-4 (12 aircraft, 5 Android, 6 iOS).
  The id and revision of each profile key are in `profile_ids.py` at the package root.
  Detection rules carry the profile key and write it to `parsing_target.profile_key`; `targets_from_db` reads it
  from there. For a target written before that rule (NULL) it re-runs detection and joins by
  `target_fingerprint`. BLOCKED targets (CAMLinux `.bin` waiting for external decryption) have no profile and are
  not parsed. APK is not a handled input, so members of an APK are not detected.
- `aircraft.py`: XML leaves and YAML keys (52 + 78), the `pwr_offset` member, hostapd lines, single values,
  `last_index`, link target, raw byte, RemoteID process line, SRT cues, `media_info` rows and DCIM directory entries.
- `framelog.py`: Android FlightReplay (lv=2) and iOS FlightLogFiles (lv=0) type / length / payload frames. Frame
  types or lengths outside the profile are kept as `unsupported` records with their payload.
- `android.py`: APP_LOG entries (10 basic message groups / 104 paths and 7 extended classes / 21 paths of Kotlin
  object output, FlightRevState lines, warnings, CameraKey requests, header labels), map.db rows, the MMKV account
  key and the dumpsys Package block.
- `ios.py`: iOS_APP_LOG header labels, camera / flight wire frames (length and XOR checked, 0xCC JSON),
  file_list and GalleryData entries, warning and state lines, Preferences / container plists, identiferModel.data
  and Cache.db read together with its WAL.
- `common.py`, `fat.py`: shared readers (frames, SQLite snapshot, log entries, Kotlin objects) and FAT32 directory
  entries. TSK (and dfVFS) converts FAT times with the analysis machine's time zone, so `mtime` is taken from the raw
  date/time words.
- `record.py`: field objects (`present` / `explicit_null` / `missing` / `error`), lossless value encodings and
  parsing problems with the spec 10.2 codes.

Values keep the rule's types; nothing is converted to UTC, degrees or metres here. Values structured readers return
(XML, YAML, JSON, SQLite, plist, binary frames, wire frames) go to `fields`; values cut out of text lines go to
`captures`.

Failures stay with the record they belong to: a value with bytes that are not UTF-8, an object that is not closed,
a cut frame, a bad wire checksum or an unknown frame type marks that record (`error`, `partial` or `unsupported`)
and the other records are unchanged. The whole input stops (`ParseFailed`, spec 10.1 error object) only when records
cannot be found (unreadable XML / YAML / SQLite, unsupported `lv`) or a record passes the limits in `common.py`
(1 Mi characters per log entry, objects nested 64 deep). A field missing from the source keeps the type the rule
gives it. For SQLite targets `record_ref.snapshot.read_roles` lists the members the read used (main, WAL).

`record_id` is a SHA-256 over the file entry id, the file hash (the target fingerprint for SQLite) and the record
locator, so identical copies in two acquisitions keep different ids. `profile_id`, `profile_revision` and the
`record_kind` names are defined by the plugin in the form of spec 5.5; `PARSER_VERSION` is plugin-defined.

```
python -m potensic_atom2.parsing <evidence_detected.db> [--out records.jsonl]
```

## Mapping (stage 2)

`pipeline.parse_and_map` parses every READY target, maps each record in memory and writes one mapped JSONL
(`cerberus.mapped.v4`, `normalization` = null) with a manifest. The Evidence DB is only read; `parse_run` rows are
left to the executor, which finds per-target status, record count, record_seq range and error object in the manifest.

- `mapping/rules.py`: one rule per row of Notion "Atom2 > 2. 공통 항목 매핑 규칙" (13 aircraft, 41 Android, 28 iOS
  rows; the CAMLinux rows wait for the external plaintext). The table has no ids, so `mapping_rule_id` is
  `atom2.<profile>.<kind>.<common field>` and `mapping_condition_id` is `atom2.<profile>.<kind>` (spec 8.5).
- `mapping/mapper.py`: a 넣음 row gives one observation per record, per array element (bbox, file_list) or per
  repeated field. Raw value, type and encoding are those of the parsed field; rows with several fields give one
  `component_object` whose names are the ones written in the table. 보류 rows, unmet row conditions, missing or
  null source fields and fields that could not be read give no observation and one issue each (unread fields point
  to the parsing error through `cause_issue_ids`). The issue codes are listed in spec 10.4.
- Record status: `mapped`, `partial` (some observation plus an unread or incomplete source), `unmapped`,
  `upstream_error` (record not parsed, or every mapped source unread) and `error` (the mapper raised; the line keeps
  the parsed record).
- `mapping/jsonl.py`: UTF-8 without BOM, one object per line, LF. Lines go to `<name>.partial`, the file is
  re-read and compared, then renamed; the manifest (`cerberus.mapped_manifest.v1`, spec 8.6) follows the same way.
- Android `app_id` comes from the `Package [...]` block of `meta/dumpsys_package.txt` (acquisition metadata).
- `model` is `Atom2` for aircraft inputs and the app flight logs, null for app data that does not identify the
  aircraft (`parsing/profiles.py`). `analysis_observations` is always empty: no analysis key is registered for Atom2.

```
python -m potensic_atom2.pipeline <evidence_detected.db> --out <dir> [--run-id ID]
```

## Normalization (stage 3)

`normalization.normalize_file` reads a published mapped JSONL through its manifest and writes
`<normalization run id>.normalized.jsonl` with a manifest. Every line keeps its parsed and mapped parts and gets a
`normalization` object (Notion "JSONL 필드" 7-1). The rules are those of Notion "정규화 규칙 정리(플러그인 3번)".

- `normalization/rules.py`: table and column of each common field (4-3 of the page) and one entry per ATOM2 row of
  the page. A target is `convert` (final value computed here), `unavailable` (the row keeps the column empty until
  a basis or unit is confirmed), `direct` (loaded from the mapped observation as it is) or `missing` (a column with
  a unit and no row for its source field; no ATOM2 field is in this state now).
- `normalization/rows.py`: result rows of one record. Columns loaded as mapped and columns written here share the
  table, the occurrence and the row; an array element forms its own row. Latitude and longitude are kept or
  dropped together because COMMON stores them together.
- `normalization/normalizer.py`: checks each observation against the parsed record, then writes result rows only
  for columns that are converted or held. Observations loaded as mapped stay in `observations` and are not copied
  into `normalization.records`.
- `normalization/runner.py`: one pass over the file. A line that is not one JSON object, an unknown version, a
  `record_seq` that does not follow the manifest or a file that differs from its manifest stops the run and
  nothing is published.

Values written now:

| source | column | rule |
|---|---|---|
| SRT `cue_start` | `time_position.log_elapsed_s` | `HH:MM:SS,mmm` to seconds, relative to the start of the video |
| SRT `gps_lat`, `gps_lng` | `latitude_deg`, `longitude_deg` | decimal text to number, WGS84 |
| SRT `H` | `height_m` | number of the `m` text, `height_ref` = `takeoff_relative` |
| iOS `latitude_raw`, `longitude_raw` | `latitude_deg`, `longitude_deg` | raw / 10^7, WGS84 |
| iOS `relative_height_raw` | `height_m` | raw / 10, `height_ref` = `takeoff_relative` |
| SRT `DS`, `HS` | `horizontal_speed_m_s`, `vertical_speed_m_s` | number of the `m/s` text; `DS` must be 0 or more, `HS` is up positive |

Columns kept empty with status `unavailable` and a reason: sample UTC of SRT cues and of the app flight log ticks
(no verified UTC anchor), Android `FlightRevGps.altitude` (MSL, takeoff height not recorded), the four media
times (epoch form, time zone or recording role not confirmed), and attitude, speed and flight duration of the
Android and iOS records (unit and scale not confirmed). Android `FlightRevGps.lat/lng` are decimal degrees already
and are left to the direct load after a range check.

A record whose latitude and longitude are both 0 recorded no position (SRT cues and Android `FlightRevGps`
entries): the two columns are null with status `not_recorded`, and for Android they are taken out of the direct
load. The ATOM2 rows are in sections 2-2 to 2-9 and 6-7 of the Notion page; 6-6 lists the figures they rest on.

Line status: `completed` when nothing is open, `partial` when a column is `unavailable` or an observation was left
out, `failed` when the record itself is refused (no result rows). The normalization `rule_id`
(`<mapping_rule_id>.<column>`), `result_id` (`<record_id>.<table>.<occurrence>`), `observation_role` (the record
kind), basis keys and `reference_key` are listed in spec 8.7, the output file names and
`cerberus.normalized_manifest.v1` in spec 8.8, the `NORMALIZATION_*` reason codes in spec 10.5.

```
python -m potensic_atom2.normalization <dir>/<run>.mapped.manifest.json --out <dir> [--run-id ID]
```

## COMMON load (stage 4)

`loading.load_file` reads a published final JSONL through its manifest and the mapped manifest next to it and
stores it in the COMMON DB (`database/common/migrations`, `user_version` 4). The paths are those of Notion
"JSONL과 COMMON DB 대응표"; the storage rules are 3-1, 3-5, 3-6, 4-1 and 4-2 of "정규화 규칙 정리(플러그인 3번)".

- One `common_run` per parsing target (spec 8.6). `source_parse_run_id` is the parsing attempt the caller names
  for the target; the executor records `parse_run` rows, the loader only reads their ids. A target that was
  skipped has no run, a target that did not finish gets a `FAILED` run without rows.
- A record is stored from two paths that share the rows of `normalization.row_plan`: columns that need no
  conversion come from the mapped observations, the others from `normalization.records` as they are written
  (no value is converted again). Both land in the same row under the same occurrence. A record without a stored
  column gets no `source_record`.
- `loading/rules.py`: storage form of a value loaded as mapped (text as it is, an integer identifier or code as its
  exact decimal string, a number in a numeric column, any JSON value serialised once in a `_json` column), its
  quality status (`valid` for columns with a unit and for counts, `preserved` for identifiers, codes and
  compositions) and `control.event_role` by the columns of the row.
- In a scalar text column a boolean is stored as `1` or `0` and a grouped value (several source fields mapped to
  one column) as one JSON object keyed by its source field names, serialised like a `_json` column (integrated
  spec 9.5). Four mapping rows take these forms: `request_result` of Android `CamRevExecuteAIParam` (boolean) and
  iOS `cam_msg_0x68_rx` (grouped), `command_state` of Android `CameraAiControl` (grouped), `flight_state` of iOS
  `飞机飞行状态变化` (boolean). COMMON migration 0004 checks the form in `behavior.flight_state`,
  `control.request_result` and `control.command_state`. A list or a fraction has no form in a text column; such a
  value is not stored and is listed in the load log (`LOAD_VALUE_NOT_STORABLE`).
- Ids: `common_run_id`, `source_record_id`, `basis_id`, `aircraft_id` and `device_id` are UUIDv5 names. The run id
  is derived from the normalization run, the hash of the final JSONL, the target and the parse run, so loading
  the same file again reuses the runs and writes nothing; a file normalized again gets new runs. The JSONL ids
  stay in `record_locator.handoff`, `definition_json.handoff.basis_ref` and `source_manifest_json`.
- The whole file is one transaction. A version, hash, `record_seq` or schema mismatch stops the load with the
  spec 10.1 error object and leaves the DB as it was. A record whose normalization contradicts the row
  composition, or whose rows the DB rejects, is rolled back alone and counted in the load log.
- `run_status`: `SUCCEEDED` when every column both paths gave was stored, `PARTIAL` when some record or value
  was not stored or normalization recorded a failure (a column the rule keeps empty is not one), `FAILED` when
  nothing was stored because of that or the target did not finish.
- Load log: `<normalization run id>.common_load.json` next to the manifest (`cerberus.common_load.v1`), with the
  run of every target, its row counts and the first entries of each code.

`analysis_input` is not written: no analysis key is registered for Atom2, and a line that carries analysis
results is refused. Links to aircraft and device rows stay NULL, as normalization leaves them.

```
python -m potensic_atom2.loading <dir>/<run>.normalized.manifest.json --common <common.db> (--evidence <evidence.db> | --parse-runs <json>)
```

`--evidence` takes the latest `parse_run` of each target from the Evidence DB; `--parse-runs` names a JSON object
`{target_id: parse_run_id}`. The exit code is 1 when the load stopped or a run ended `FAILED`, otherwise 0; what a
`PARTIAL` run left out is in the load log.

## Test set and harness

The test set is kept outside the repo (real acquisitions). Point the harness at it with `--testset` or
`ATOM2_TESTSET`; the default is `.local/testdata/atom2`.

```
engine/.venv/Scripts/python -I plugins/potensic_atom2/tests/detection_harness.py --testset <path> [--fixture ios-001] [--only POT12] [--report .local/detection_harness.md]
```

For every fixture the harness copies `evidence_registered.db`, runs detection twice and checks:

- `[DB]`: foreign keys hold and only `parsing_target`, `target_file`, `file_relation` changed
- `[rerun]`: a second run adds nothing
- one row per detection ID: targets, status, members (role, required, hash snapshot), fingerprint and relations
  against `evidence_detected.db`, and the target set against path lists copied from the Notion Atom2 rules
- `[rejected]`: candidates rejected by the format checks match the test set
- `[search-incomplete]`: containers reported as not enumerated match the test set (UBI images)
- `[S3 rename] <ID>`: one real target per ID gets a meaningless path in a temporary copy; it must come back through
  S3 alone with the same ID and status
- `[decoy] <ID>`: an acquisition text file renamed to an S1/S2 path must be rejected by the format check
- `[spec]`: `profile_key` / `profile_version` are set (NULL only for BLOCKED targets) and read back by
  `targets_from_db`; the other undefined columns stay NULL, roles are primary/sidecar/WAL, no `parse_run` or
  `audit_event`

Detection IDs without a rule are reported as TODO. Exit code: 0 all pass, 1 any FAIL, 2 only TODO left.
`tests/test_detection.py` runs the same harness under unittest.

`tests/parsing_harness.py` (same options, no `--only`) reads `evidence_detected.db`, parses every READY target twice
and checks:

- `[targets]`, `[parse]`, `[rerun]`: every target has a profile, nothing fails, a second run is identical
- `[contract] JSONL 필드`: record_ref / parsed_snapshot keys, field presence and status rules, value encodings,
  error_refs and issue objects, non-empty record locator (COMMON `source_record.record_locator`)
- `[ids and order]`, `[source]`, `[status]`: unique record_id, source_sequence 0..n-1 per file, source path and hash
  equal to `file_entry`
- one row per profile: field names and types copied from the Notion rule, every value re-read from the original
  bytes at its locator (byte range, line, YAML column, SQLite row, link), the Notion examples (SRT lines 677-679 of
  PTSC_0014, media time of PTSC_0005, MP4 times 13:53:22 and 15:48:40), and the fields the Atom2 mapping table needs
- `[Notion 보조설정 190개]`: 190 setting records per acquisition (aircraft)
- Android / iOS rows (`tests/terminal_checks.py`, expected values in `tests/notion_terminal.py`): frame walk and
  every frame field re-read with `struct`, APP_LOG class counts and the 104 + 21 Notion paths with their types,
  wire frame bytes and JSON, SQLite rows re-read with the WAL, plist values, the MMKV record walk (22,035 B,
  249 records) and the Notion facts (1,185 type3 frames, 215 adjacent tick duplicates, PTSC_0005 / PTSC_0014 times)

- `[damaged] ...` (`tests/damaged_checks.py`): 14 cases where a real target's bytes are changed in memory (cut frame,
  `lv` 3, broken header JSON, unknown frame type, invalid UTF-8 in a log value and in a setting, unclosed object,
  nesting and size limits, wire checksum, masked data, SRT cue without body, unknown XML type, MMKV inner length).
  Each must either mark exactly one record with the expected status and code, leaving the rest as in the clean run,
  or stop the input with the expected code

`tests/test_parsing.py` runs all fixtures.

`tests/mapping_harness.py` (same options) runs `parse_and_map` on every fixture and checks:

- `[run]`, `[file] JSONL과 manifest`: all READY targets parsed; UTF-8, LF, no duplicate keys or blank lines; hash,
  size, count and target record ranges equal the manifest; no `.partial` left
- `[contract] JSONL 필드`: the 17 top-level fields, observation and issue objects, id uniqueness, status rules
- `[stage 1 preserved]`: `record_ref` and `parsed_snapshot` of every line equal a fresh parse of the same target
- `[Notion 매핑표 N행]`: per record, the observations equal what the table re-typed in `tests/notion_mapping.py`
  gives; nothing outside the 넣음 rows is mapped; every 보류 row leaves an issue with its reason
- `[Notion 예시]`: the two example records of the Notion page (PTSC_0014.SRT lines 677-679, iOS 10.txt frame 2261)
- `[rerun]`: the same run id gives a byte-identical file
- `[damaged] ...`: unread source values, a cut frame, a failing wire checksum, an input that stops and a mapper
  that raises; only the affected line changes and it carries the expected status

`tests/test_mapping.py` runs all fixtures.

`tests/normalization_harness.py` (same options) runs `parse_and_map` and `normalize_file` on every fixture and checks:

- `[run]`, `[file] 최종 JSONL과 manifest`: same line count as the mapped file; UTF-8, LF, no duplicate keys; hash,
  size and the counts of the manifest recounted from the lines
- `[stages 1-2 preserved]`: every line without `normalization` is byte-identical to its mapped line
- `[contract] normalization`: object, basis, result row, quality, source_refs, links and issue fields of Notion
  "JSONL 필드" 7-1; every `unavailable` column has its issue; status rules
- `[Notion 정규화 규칙 N항목]`: for every observation, the columns the rows re-typed in
  `tests/notion_normalization.py` give (one entry per mapped field, 74 in all), with the value recomputed in
  exact fractions; observations of 그대로 저장 rows must not appear in `normalization.records`
- `[COMMON] 결과 행 저장`: bases and result rows are inserted into an empty COMMON DB built from
  `database/common/migrations` and must pass its types, CHECKs, triggers and foreign keys
- `[Notion 예시]`: PTSC_0014.SRT lines 677-679 and iOS 10.txt frame 2261
- `[rerun]`: the same run id gives a byte-identical file
- `[changed] ...`: 30 real lines with one line changed (text that is not a number, out of range, another unit,
  observation that differs from the parsed field, explicit null, missing partner of a coordinate, both or one
  coordinate zero, speed without its unit, record without locator, a failing normalizer, a target listed as
  failed); only that line changes and it carries the expected column states
- `[stopped] ...`: inputs that must stop the run (unknown version, cut or empty line, duplicate key, record_seq
  gap, file that differs from its manifest, missing file) give the error object and publish nothing

`tests/test_normalization.py` runs all fixtures.

`tests/loading_harness.py` (same options, `--keep-db <path>` copies the COMMON DB of the run) runs `parse_and_map`,
`normalize_file` and `load_file` on every fixture, all into one COMMON DB, and checks:

- `[run]`, `[DB] 제약과 다른 증거`: one run per attempted target; foreign keys and integrity hold; the rows of the
  evidence loaded before are unchanged. The harness writes the `parse_run` rows the executor would record into a
  copy of the Evidence DB
- `[common_run] 대응표와 Evidence 연결`: references, versions, status, config hash and the `inputs`, `files`,
  `handoff_inputs` and `normalization` paths of `source_manifest_json`; every run leads back to its `parse_run`,
  `file_entry` and `input_source` (spec 9.4)
- `[source_record] 대응표`, `[value_basis] 기준`: one row per record with a stored result and no other; the keys of
  `record_locator`; every basis of the lines once per run, with the JSONL `basis_ref` kept in its definition
- `[결과 행] 정규화 결과와 그대로 저장`: every column of every row. Columns of `normalization.records` equal the
  final JSONL (value, quality, links, auxiliary columns); columns loaded as mapped equal the observation in the
  storage form typed again in `tests/notion_loading.py`; rows and occurrences equal the row rule of 3-5 composed
  a second time in the harness; no row is left that no line accounts for
- `[표현 규칙] 참/거짓과 묶음 값 N행`: the booleans and grouped values that go to a text column come from exactly
  the rows listed in `notion_loading.py` and are stored as `1`/`0` or one JSON object; the DB refuses the words
  `true` and `false` and a broken object in the three checked columns
- `[형식 밖의 값]`: on Android `FlightRevState` lines, the words `true` and `False` and a broken object in
  `flight_state` are refused by the DB, so the record is not stored and is counted as `STORE_WRITE_FAILED`; a
  list or a fraction there leaves out the value alone (`LOAD_VALUE_NOT_STORABLE`); the other records stay as in
  the clean load
- `[Notion 예시]`: PTSC_0014.SRT lines 677-679 and iOS 10.txt frame 2261 as rows of the DB
- `[rerun]`, `[새 실행]`: loading the same file again, through the command line with the parse runs read from the
  Evidence DB (the latest attempt of each target), reuses every run and changes no row; a file normalized again
  gets new runs and leaves the first ones as they were
- `[상태] ...`: run states the fixtures do not produce. A target that was not parsed to its end keeps a `FAILED`
  run without rows (exit code 1); a parsed target without records has a `SUCCEEDED` run without rows and a
  skipped target has none; an input whose platform was not confirmed keeps `source_record.platform` NULL; a
  record whose parent is stored earlier in the run is linked by `parent_record_id`, and a record whose parent is
  not in the run is not stored (no Atom2 profile has parent records, so two lines are changed for this)
- `[changed] ...`: six real lines with one line changed after normalization (valid value of another type or
  without a value, unavailable without a reason, a value the DB constraint rejects, a result under another
  occurrence or missing, a basis missing or defined differently, a record normalization refused, an analysis
  result, a count below zero or given as text, an observation changed after normalization); only that record is
  left out or loses the column, the run is `PARTIAL` and the load log names the code
- `[stopped] ...`: inputs that must stop the load (unknown manifest version, other normalization rules, file that
  differs from its manifest, cut line, `record_seq` gap, missing mapped manifest or file, no `parse_run` for a
  target, COMMON DB of an older schema) give the error object and write no row and no load log
- `[공용 DB] 증거별 실행`: the runs of all fixtures share one DB and no id repeats

`tests/test_loading.py` runs all fixtures.
