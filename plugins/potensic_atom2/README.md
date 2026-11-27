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

## Parsing (stage 1)

`parsing/` turns one READY parsing target into `ParsedRecord` objects: the `record_ref` and `parsed_snapshot` parts
of the JSONL contract (Notion "JSONL 필드", `cerberus.mapped.v4`). Records are yielded one at a time and are
read-only (each access returns a copy). Stage 2 (mapping) writes the JSONL line around them.

- `profiles.py`: one profile per rule of "Atom2 > 1. 원본 파싱 규칙" sections 2-4 (12 aircraft, 6 Android, 7 iOS).
  The id and revision of each profile key are in `profile_ids.py` at the package root.
  Detection is done by the engine. It writes the targets with the profile id in `parsing_target.profile_key` and
  the revision in `profile_version` (spec 5.5), and `targets_from_db` finds the profile by that id. A target
  without a profile of this plugin (NULL, or BLOCKED) is not parsed. The engine's detection recognises the encoded
  CAMLinux camera logs (POT07, POT14) and hands the `.bin` files over as READY targets; `camlinux.py` reads them.
- `file_access.py`: reads the files of a target. `DfvfsReader` opens `file_entry.vfs_path_spec` through dfVFS and
  holds the opened file systems for the whole run, so nested containers are not opened again for every file.
  `EngineReader` reads an Evidence DB written by the engine: content from the working copy at
  `work_relative_path` (a missing copy stops the target), a link from `link_target`, and for a file read from a
  disk image the path inside the volume from `metadata.internal_path`.
- `../plugin.py`: entry for the common parser runtime of the engine. `get_plugins()` returns one profile per
  parsing profile: the detection rule it is bound to (POT01 to POT23, with `data_format`, `format_variant` or
  `format_version` where one rule holds several profiles) and a file decoder that runs the profile parser on the
  bytes the runtime hands over and returns its records as runtime records. A file decoder gets the content of
  one file. The WAL of a SQLite target therefore has an extraction of its own, listed first: its decoder keeps the
  bytes and returns no records, and the decoder of the main file reads main + WAL. The DCIM entry of an MP4 is
  the directory entry on the FAT volume; the decoder builds the record from the entry the engine hands over with
  the file (`provenance.fat_directory_entry`: `directory`, `partition_byte_offset`, `entry_hex`, `lfn_entries`)
  and stops the target with `UNSUPPORTED_FORMAT` when it is missing or is the entry of another file. A symbolic
  link has no content: its target comes as `provenance.link_target`, and the record and its field are located as
  metadata of the entry (`kind` `metadata`, `key` `link_target`). The time in the name of an Android log file
  is a field located the same way (`key` `file_name`, with its character range in the name).
  Every record carries the parser's own record as text in its context (`atom2_record`), which
  `pipeline.EngineRecords` (stage 2) maps without parsing the file again.
- `aircraft.py`: XML leaves and YAML keys (52 + 78), the `pwr_offset` member, hostapd lines, single values,
  `last_index`, link target, raw byte, RemoteID process line, SRT cues, `media_info` rows and DCIM directory entries.
- `framelog.py`: Android FlightReplay (lv=2) and iOS FlightLogFiles (lv=0) type / length / payload frames. Frame
  types or lengths outside the profile are kept as `unsupported` records with their payload.
- `android.py`: APP_LOG entries (10 basic message groups / 104 paths, 7 extended classes / 21 paths and the 2
  clock classes `RemoterSyncBean` and `CameraDateTime` / 16 paths of Kotlin object output, FlightRevState lines,
  warnings, CameraKey requests, the flight control and video recording commands the app sends (`FlightKey:飞行控制`,
  `CameraKey:录像`), header labels), map.db rows, the MMKV account key and the dumpsys Package block. A
  `CamRevRecord` entry also gets `record_result`, the word that follows the object (`SUCCESS`). A
  `CamRevHeartbeatNotify` entry gives the mode its first line names (`cur模式`) and, when one of its lines names
  the camera state (`相机状态:RECORDING`), that state (`camera_state`).
  Every entry record carries `log_clock`, the calendar time its entry starts with. The labels in the lines
  above the first entry have no time of their own: each of their records carries `file_name_clock`, the 14
  digits in the name of the log file (`APP_LOG_yyyyMMddHHmmss.log`, located as a part of the file name, not as
  bytes of the content), and `first_entry_clock`, the calendar time the first entry of the file starts with.
- `ios.py`: iOS_APP_LOG header labels, camera / flight wire frames (length and XOR checked, 0xCC JSON),
  file_list and GalleryData entries, warning and state lines, the `timestamp` of `jsonExtra` requests,
  Preferences / container plists, identiferModel.data and Cache.db read together with its WAL. Every entry
  record, `add header` labels included, carries `log_clock`, the calendar time its entry starts with.
- `camlinux.py`: the CAMLinux camera log, Android `files/FlightLog/{date}/*-CAMLinux.bin` and iOS
  `Documents/FCFPVLogsFiles/{date}-Atom-Drone/*-CAMLinux.bin`. The file is the Linux log of the aircraft camera
  with every byte XOR 0x55 (all 25 files of the test set decode to `[hh:mm:ss:mmm]:function(line):text` lines).
  The reader reverses the XOR byte by byte, so every byte offset in a record is an offset in the `.bin` file, and
  writes the decoding into `record_ref.decoder`; a copy decoded outside is read as it is (`decoder` null). One
  record per match of the eight message structures of the Notion page (`uav_mode`, `app_request`, `mode_change`,
  `sync_state`, `shot_state`, `ned`, `stop_signal`, `ekf_ready`), each with `time_prefix`, the time of day the
  line starts with. Two record kinds more tell how the camera clock runs: `clock_set`, a line in which the app
  set the clock (`set system time: YYYY-MM-DD hh:mm:ss`), and `clock_run`, the first line of the file (with
  `file_name_clock`, the 14 digits the file name starts with) and every line whose clock lies more than 2 s
  before the line above it (with `previous_time_prefix`). In the test set: Android 3 files, 928 records; iOS 22
  files, 2,143 records.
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
Companion roles are matched without case: the engine writes `wal`, Evidence DBs built earlier have `WAL`.

`record_id` is a SHA-256 over the file entry id, the file hash (the target fingerprint for SQLite) and the record
locator, so identical copies in two acquisitions keep different ids. `profile_id`, `profile_revision` and the
`record_kind` names are defined by the plugin in the form of spec 5.5; `PARSER_VERSION` is plugin-defined.

`record_ref.session_id` is set where one file is one session of the source: an Android FlightReplay file and an
iOS FlightLogFiles file hold one flight each (one type0 header per file), and a PTSC subtitle file belongs to one
video. The records of such a file carry the path of the file inside the input (`<container>!<member>`) as their
session id. Records of other files have none: an app log holds several flights and nothing in its entries names
them. The loader stores the value as `session_key` (stage 4).

```
python -m potensic_atom2.parsing <evidence_detected.db> [--out records.jsonl]
```

## Mapping (stage 2)

`pipeline.parse_and_map` parses every READY target, maps each record in memory and writes one mapped JSONL
(`cerberus.mapped.v4`, `normalization` = null) with a manifest. The Evidence DB is only read; `parse_run` rows are
left to the executor, which finds per-target status, record count, record_seq range and error object in the manifest.

`pipeline.EngineRecords` writes the same two files from the records of the engine's common parser (`plugin.py`):
`consume(record)` for each record, `close()` at the end. A target the common parser has read is not parsed
again; a READY target it has no successful run for is listed as failed with the error code of that run.

- `mapping/rules.py`: one rule per row of Notion "Atom2 > 2. 공통 항목 매핑 규칙" (13 aircraft, 78 Android, 52 iOS
  rows, 13 of each phone on the CAMLinux camera log). The table has no ids, so `mapping_rule_id` is
  `atom2.<profile>.<kind>.<common field>` and `mapping_condition_id` is `atom2.<profile>.<kind>` (spec 8.5).
- `mapping/mapper.py`: a 넣음 row gives one observation per record, per array element (bbox, file_list) or per
  repeated field. Raw value, type and encoding are those of the parsed field; rows with several fields give one
  `component_object` whose names are the ones written in the table. A component marked `(있을 때만)` in the table
  is one the source writes only at times: without it the object leaves that name out. 보류 rows, unmet row conditions, missing or
  null source fields and fields that could not be read give no observation and one issue each (unread fields point
  to the parsing error through `cause_issue_ids`). The issue codes are listed in spec 10.4.
- Record status: `mapped`, `partial` (some observation plus an unread or incomplete source), `unmapped`,
  `upstream_error` (record not parsed, or every mapped source unread) and `error` (the mapper raised; the line keeps
  the parsed record).
- `mapping/jsonl.py`: UTF-8 without BOM, one object per line, LF. Lines go to `<name>.partial`, the file is
  re-read and compared, then renamed; the manifest (`cerberus.mapped_manifest.v1`, spec 8.6) follows the same way.
- Android `app_id` comes from the `Package [...]` block of `meta/dumpsys_package.txt` (acquisition metadata).
- No row is on hold. The rows that were, and what the data showed for each:
  - RemoteID argument → `aircraft_sn`: the argument in the probe result (`1910F141510ETNHC4LRL`) equals `dsn` in
    all 11 flight file headers of both phones and `flightsn` in `map.db`.
  - `FlightRevRecord.singleFlightEndTime` → `raw_boot_elapsed`: an aircraft counter in ms from power-on (see the
    normalization section).
  - `unlock_text` → `motor_state`: `解锁` is shown in exactly the 3,105 state entries that show `飞行中`, `起飞中` or
    `飞行中着陆中-降落中` and in no other. The text is stored as it is.
  - `ai_text` → `tracking_state`: `AI 执行中` is shown in four runs that start and end with the `AI_START` /
    `AI_PROGRESS` and `IDLE` changes of `CameraAiControl`, and 789 of its 791 entries have a vision target entry
    with a box within 2 s (21 of the 8,535 other entries).
  - `CamExecuteType_UI` → `flight_task` is replaced by the answer of the camera: `flight_task` takes
    `shortVideoParam.executeType` of a `CamRevExecuteAIParam` entry whose `isSuccess` is true. The UI chose type 9
    twice and 6 once; type 9 was never requested. The 5 requests (types 0, 0, 6, 0, 6) each have an answer with the
    same type within 0.2 s, and the two answers of type 6 open the two `AI_PROGRESS` runs.
  - iOS `fly_mode_item` → `flight_mode`: the value `Fly_GPS_Mode` names one of the three modes the Android state
    entries show (`gps模式` 3,945, `光流模式` 5,360, `姿态模式` 21; each entry shows exactly one).
  - iOS `flight_msg_0x020A` with `subMsgID` 4 → `flight_action`: each of the 4 takeoffs of the iOS log is preceded
    3.4 to 3.8 s earlier by one whose fifth body byte (offset 4) is 1, and one landing 23 s earlier by one where it is 3.
  - `发送链路` → `control_source` is not mapped. Its only value is `RC` (5 entries): the phone reaches the aircraft
    through the remote controller (USB AOA link), so the value names the link of the command, not who issued it.
- Commands the app sends to the aircraft, `<Key>:<function>,<value> 发送链路:<link>`. Only two functions are read;
  the others are settings and file requests.
  - `FlightKey:飞行控制,<control>` → `request_command` (`飞行控制`) and `request_parameters` (`TAKEOFF`, `LAND`,
    `CANCEL_TIP_RETURN`). Each of the 11 commands is followed 0.033 to 0.092 s later by a `FlightRevFlyCtrl` report
    of the same control (11 of 11), which stays mapped to `flight_action`.
  - `CameraKey:录像,<1 or 0>` → `request_command` (`录像`) and `request_parameters` (1 start, 0 stop), and the
    camera's `CamRevRecord(isStart=...) SUCCESS` → `request_result` (grouped `isStart`, `result`). Each of the 10
    commands has an answer with the same start or stop 0.156 to 0.895 s later (10 of 10); 3 of the 13 answers have
    no command before them in the log.
  - The camera's heartbeat `CamRevHeartbeatNotify` names the mode on its first line (`cur模式:录像` on all 3,435
    heartbeats) and its state on a line of its own only while it records (`相机状态:RECORDING`, 676 heartbeats)
    → `command_state`, grouped: `{"cur模式":"录像","相机状态":"RECORDING"}` while it records, `{"cur模式":"录像"}`
    otherwise (the state is an optional component: a heartbeat without the line leaves the key out). The heartbeats
    come about once a second. The recording runs start 0.17 to 0.69 s after a start command (the first starts 2 s
    after an answer without a command); after a stop command the next heartbeat, 1.6 to 2.6 s later, has no state
    line. A stop and a start 1 s apart leave no heartbeat between them. The `相机状态=IDLE` of `CamRevAllParams` comes
    only when the app connects to the camera, so it is not mapped.
- `aircraft_model` (`aircraft.model`) comes from `makermodel` of the iOS `identiferModel.data` media record
  (`Potensic ATOM 2`) and of the Android `map.db` `localfileitem` rows (null in the test set). The source names
  the model nowhere else: the SD media DB has no such column and the MP4 files name only `Potensic VIDEO`. The
  flight file headers carry a type code (`dt` 179), which is not mapped.
- CAMLinux camera log, the same 13 rows on both phones (each with `raw_sample_time` ← `time_prefix`). The Quick
  Shot lines were compared with the GNSS track and the app logs of the same flights:
  - `uav_mode.mode` → `flight_substate` (`manual_flying`, `landing`, `go_home`).
  - `shot_state` `pos(x, y, z)` → `raw_position_x/y/z`: the aircraft in metres north, east and down of a local
    origin. On the 3 files with Quick Shot data (1,543 lines) x minus the GNSS north offset and y minus the east
    offset stay constant within 0.3 to 1.2 m (sd), z plus the height above the takeoff point is -0.06 m (sd 0.05
    to 0.11). The origin lies within 3 m of each takeoff point; all flights took off from about the same place,
    so the data do not tell the takeoff point from the home or power-on point.
  - `shot_state` `trk` → `target_detection_state`: 1 on the 1,466 lines whose box has a size, 0 on the 77 lines
    whose box is 0 x 0; it turns 0 right after `Tracking lost!` / `Lost tracking` and 1 after `is on track`.
  - `sync_state.mode` → `tracking_state`: the Quick Shot mode the flight controller confirms, 9 (tracking the
    selected target; the app shows `AI_START`) or 6 (the shot of `executeType` 6 running; `AI_PROGRESS`).
  - `mode_change` `before`, `after` → `command_state` (grouped): `Change mode 9 to: 6`, 0.07 to 0.83 s from the
    app's request of type 6 (3 of 3).
  - `app_request.sender` → `control_source`: every `Receive APP mode:M, parameters:P0, P1` (5 of 5) has a request
    of the app with the same mode and parameters 0.08 to 0.96 s away (Android `executeType`/`param1`/`param2`,
    iOS `cam_msg_0x68`), so `APP` names the issuer of the request.
  - `ned`, `stop_signal` and `ekf_ready` are parsed and not mapped (no row).
- `model` is `Atom2` for aircraft inputs, the app flight logs and the camera logs, null for app data that does not
  identify the aircraft (`parsing/profiles.py`). `analysis_observations` is always empty: no analysis key is registered for Atom2.

```
python -m potensic_atom2.pipeline <evidence_detected.db> --out <dir> [--run-id ID]
```

## Normalization (stage 3)

`normalization.normalize_file` reads a published mapped JSONL through its manifest and writes
`<normalization run id>.normalized.jsonl` with a manifest. Every line keeps its parsed and mapped parts and gets a
`normalization` object (Notion "JSONL 필드" 7-1). The conversions are those of Notion "Atom2 > 3. 정규화 규칙"
section 1; the columns, states and bases follow Notion "정규화 규칙 정리(플러그인 3번)".

- `normalization/rules.py`: table and column of each common field (4-3 of the page) and one entry per ATOM2 source
  field. A target is `convert` (final value computed here), `direct` (loaded from the mapped observation as it
  is, after a range check) or `missing` (a column with a unit and no row for its source field; no ATOM2 field is
  in this state now).
- `normalization/facts.py`: what the records of one input say about each other, collected in a first pass over
  the mapped JSONL: the start of each video (row of the media DB), the FAT time of its MP4, the last cue of each
  subtitle file, for each flight file the phone time of its header, its first tick and whether the ticks only
  increase, for each app log file the UTC offsets its entries give, for an Android log file the time in its
  name next to the time of its first entry, and for each camera log file its clock settings and clock runs in
  file order.
- `normalization/rows.py`: result rows of one record. Columns loaded as mapped and columns written here share the
  table, the occurrence and the row; an array element forms its own row. Latitude and longitude are kept or
  dropped together because COMMON stores them together. A row has one time basis: next to the UTC time of a cue
  its elapsed seconds rest on the same basis.
- `normalization/normalizer.py`: checks each observation against the parsed record, then writes result rows only
  for columns that are converted. Observations loaded as mapped stay in `observations` and are not copied into
  `normalization.records`.
- `normalization/runner.py`: two passes over the file (facts, then lines). A line that is not one JSON object, an
  unknown version, a `record_seq` that does not follow the manifest or a file that differs from its manifest
  stops the run and nothing is published.

Values written:

| source | column | rule |
|---|---|---|
| SRT `cue_start` | `time_position.log_elapsed_s` | `HH:MM:SS,mmm` to seconds since the start of the video |
| SRT `cue_start` | `sample_time_utc_s` | `media_info.time` of the same MP4 / 1000 - 32,400 + elapsed seconds |
| Android, iOS type1 tick | `sample_time_utc_s` | header `t` of the same file / 1000 + (tick - first tick of the file) / 10^6 |
| Android, iOS app log `log_clock` | `sample_time_utc_s` | calendar time the entry starts with - UTC offset an entry of the same log file gives for the phone clock |
| Android app log header labels `file_name_clock` | `sample_time_utc_s` | calendar time in the name of the log file - the UTC offset of the same log file, when the first entry of the file starts within 5 s of it |
| Android, iOS flight file header `t` | `sample_time_utc_s` | raw / 1000, the phone time in UTC |
| SD `media_info.time` | `media.media_start_utc_s` | raw / 1000 - 32,400 |
| MP4 FAT time, Android `capturetime`, iOS `timeinfo` | `media.media_end_utc_s` | calendar time of UTC+09:00 to UTC |
| SRT `gps_lat`, `gps_lng` | `latitude_deg`, `longitude_deg` | decimal text to number, WGS84 |
| iOS `latitude_raw`, `longitude_raw` | `latitude_deg`, `longitude_deg` | raw / 10^7, WGS84 |
| SRT `H` | `height_m` | number of the `m` text, `height_ref` = `takeoff_relative` |
| iOS `relative_height_raw` | `height_m` | raw / 10, `height_ref` = `takeoff_relative` |
| Android `FlightRevGps.verticalDistance` | `height_m` | the app's decoded metres above the takeoff point, `height_ref` = `takeoff_relative` |
| SRT `DS`, `HS` | `horizontal_speed_m_s`, `vertical_speed_m_s` | number of the `m/s` text; `DS` is 0 or more, `HS` is up positive |
| iOS `horizontal_speed_raw`, `vertical_speed_raw` | `horizontal_speed_m_s`, `vertical_speed_m_s` | raw / 10; vertical is up positive |
| Android `FlightRevRecord.yaw` | `behavior.yaw_deg` | raw / 100, -180 to 180 |
| Android `FlightRevRecord.singleFlightEndTime` | `time_position.boot_elapsed_s` | raw / 1000, seconds from power-on, a row of its own; 0 (no flight since power-on) is `not_recorded` |
| Android `FlightRevState` `display_lines` | `behavior.on_ground` | 0 when the entry shows `飞行中`, `起飞中` or `飞行中着陆中-降落中` (flying, taking off, landing), else 1 |
| iOS `飞机飞行状态变化` `raw_state_bool` | `behavior.on_ground` | 0 for true, 1 for false |
| CAMLinux `time_prefix` | `sample_time_utc_s` | time of day of the line on the date of the clock setting it follows (or of the file name, see below) - 32,400 |
| CAMLinux `pos(x, y, z)` | `position_x_m`, `position_y_m`, `position_z_m` | x north and y east as they are, z (down) negated; frame `NEU`, `local_origin_key` = the origin of the position basis of the file |

Loaded as mapped after a range check (`direct`): Android `FlightRevGps.lat/lng` (decimal degrees), `angleOfRoll`,
`angleOfPitch`, `directToNorth`, `horizontalSpeed` and `verticalSpeed` (the app's decoded degrees and m/s),
`FlightRevRecord.singleFlightDuration` (seconds, with a relative time basis), and the iOS `roll_raw`, `pitch_raw`
and `heading_raw` (whole degrees).

A value that needs another record stays empty with `NORMALIZATION_TIME_ANCHOR_UNAVAILABLE` when that record is
not usable: the media DB has no row for the video of a subtitle file, or two rows with different times; the FAT
time of the MP4 lies more than 5 s (`ANCHOR_TOLERANCE_S`) from video start + last cue; a flight file has no
header, more than one, or ticks that step back; an app log file has no entry that gives the UTC offset of the
phone clock, none that agrees with its own entry time within 5 s, or entries that give different offsets; the
first entry of an Android log file starts more than 5 s from the time in the name of the file. The issue is `info` when the record is simply not part of the
input and `warning` when it is there and was turned down. The anchor (field, value, check) and the record it came
from (`evidence_refs`) are written into the definition of the time basis; `anchor_record_ref` stays null because
the start of a video lies in another parsing target than its subtitle file.

An app log entry starts with the calendar time of the phone. Its UTC offset is taken from the same log file:
on Android the `RemoterSyncBean` and `CameraDateTime` entries, in which the app sends its calendar time and
`timeZone` (hours) to the remote and the camera, on iOS the `jsonExtra` requests, which carry a Unix `timestamp`
(the difference to the entry time, to the nearest quarter of an hour). `CameraDateTime.timeZone1` is only taken
as 0. The entry time is mapped on the entries that give a state, an input, a command, an event, the iOS
`phoneType` label or a file listing (`file_list`, `GalleryData`); the time of a listing is the time of its
entry, the end times of the listed files stay in `media`. The
entry time joins the `time_position` row of the record, except for `FlightRevRecord`, whose row already holds
`flight_elapsed_s` on another time basis: there it forms a row of its own. The header of a flight file gets
its phone time `t` (epoch ms, UTC) as `sample_time_utc_s`.

The lines above the first entry of an Android log (phone model, system version, app version) carry no time.
The app names a log file after the calendar time at which it opens it, so the two mapped labels (`手机型号`,
`App版本号`) get the time in the file name minus the UTC offset of the same log file. The time is used only
when the first entry of the file starts within 5 s of it; it has a resolution of one second and its own time
basis (`file_name_clock`), whose definition holds the first entry time and the difference.

`on_ground` is 1 on the ground and 0 in the air. An Android `FlightRevState` entry lists the states that hold
as text lines, so the value is read from the lines the entry shows (`AIRBORNE_LINES` in `rules.py`); the lines
themselves stay in `flight_state` and the parsed record as they are. On iOS the app logs a flag when the flight
state changes, so the value holds from one such entry to the next. The column is optional: it is written only
where the source shows the state, which here are the two app logs. The flight log files and the subtitle files
leave it empty; what their records carry is `record_ref.session_id` (stage 1).

A camera log line starts with the time of day of the camera clock. The camera starts at a clock of its own
(12:08:2x on the test set) and the app sets it to the calendar time of the phone in whole seconds
(`set system time`). A line gets the date of the last setting before it in the same file; lines before the first
setting get the date of the file name when the first line of the file starts within 5 s of the time in the name
(the clock was set by an earlier file of the same power cycle). A step back of the clock by more than 2 s (the
camera started again) ends that date until the next setting, unless it is the step back of the setting just
before it (within 5 s of the time set). A line lies within 12 h of the time its date was given at, across
midnight too. The zone is the one of the camera clock (UTC+09:00, `KST_OFFSET_S`). Each setting and each dated
file start is a time basis of its own (`camera_log_clock` with `set_line<N>`, `carried_set` or `file_start` in its
key). Lines without a date stay empty with `NORMALIZATION_TIME_ANCHOR_UNAVAILABLE` (`info`).

The time bases name their clock in `uncertainty.clock` (integrated spec 4.3): every app log entry basis reads the
phone clock (`entry_clock`, `{"id": "phone"}`), and a camera log basis after a setting follows it
(`{"follows": "phone", "offset_min_s": -1.0, "offset_max_s": 0.0}`): the camera reads the phone time cut to the
second it was set to, so it is up to 1 s behind the phone and never ahead. A dated file start carries the setting
on (`carried_set`, the same bound) when the camera log before it in the same folder, by the time in the names,
ends on a setting or on such a file start: the camera clock can only show the phone time after the app has set
it. `definition.anchor.carried_setting` names the file and the line of that setting. Any other dated file start
(`file_start`) has no bound.

Each bounded run is checked against the lines in which the camera logs a request of the app
(`Receive APP mode:<m>, parameters:<a>, <b>`, record `app_request`). The iOS app log holds the request
(`cam_msg_0x68_tx`, same mode and parameters, the only one within 5 s) and the answer of the camera
(`cam_msg_0x68_rx` of the same mode after it). The camera received the request after the app sent it and before
the app read the answer, so camera - phone lies between receipt - answer and receipt - request.
`definition.anchor.receipt_check` lists the pairs; a run with a pair outside -1 .. 0 s (`outside` > 0) keeps its
date but gets no bound, and a later file does not carry it on. On the iOS input the four pairs of 2026-10-14
give -0.99 .. -0.84, -1.15 .. -0.96, -0.26 .. -0.10 and -0.27 .. -0.08 s, all within the bound.

Within one run the difference moves: by 0.7 to 1.0 s between 13:58 and 14:07 in the carried file, with no
setting. So a pair is not taken as the offset of its run, but it holds for the camera clock close to it. In a run
that keeps its bound, a line within 1 s of a paired receipt by the camera clock (`RECEIPT_NEAR_S`) gets a basis of
its own (`<run part>_receipt<line>` in the key) whose bound is the pair's, cut to -1 .. 0 s:
`{"follows": "phone", "offset_min_s": receipt - answer, "offset_max_s": receipt - request}`, with the pair in
`definition.anchor.near_receipt`. The change of mode the camera logs 12 ms after receiving the request of
13:51:21.498 thus lies 12 to 162 ms after the request on the phone clock, where the run bound alone could not
place it after it.

The Android height comes from `verticalDistance`, the height above the takeoff point (the iOS `relative_height_raw`
is the same field of the frame, raw). `FlightRevGps.altitude`, the height above mean sea level in mm, is not
mapped: it would need the height of the takeoff point above mean sea level, and against `verticalDistance` it
wanders by 0.9 to 73 m within one flight file.

What the rules rest on, measured on the test set (SD image, Android and iOS extraction of the same flights):

| rule | measurement |
|---|---|
| `media_info.time` is the start of the recording, the FAT time of the MP4 its end | start + length of the SRT against the FAT time: -1.8 to +0.8 s on 15 of 15 videos (FAT keeps 2 s steps) |
| `capturetime` and `timeinfo` are the FAT time of the MP4 | equal on 3 of 3 Android rows and 7 of 7 iOS entries |
| the camera clock runs on UTC+09:00 | SRT positions against the phone flight files of the same flights: camera time - 32,400 s agrees with the header-anchored frame time within 0.9 s on 10 video and flight pairs (position residual 0.3 to 1.0 m rms) |
| header `t` is the phone time at the first frame | header `t` - first tick is the same within 0.06 s over the files of one connection: 28,800.28 to 28,800.33 s on 4 iOS files, 28,802.16 to 28,802.21 s on 6 of 7 Android files (28,801.30 s on the first); ticks never step back |
| speeds are raw / 10 in m/s, angles and heading whole degrees | the Android app log holds the same frames decoded by the app: decoded / raw = 0.1 on 2,012 horizontal and 977 vertical speeds, 1 on every pitch, roll and heading (3,071 matched frames); speed from positions is 0.098 m/s per raw unit, the change of height 0.096 m/s per raw unit, up positive |
| pitch is nose up positive, roll right side down positive | acceleration along the heading: +0.57 m/s2 at pitch <= -8, -0.72 at >= 8; to the right: -0.77 at roll <= -8, +0.57 at >= 8 |
| heading is clockwise from north | heading - course over ground above 2 m/s peaks between -5 and +5 degrees (232 of 478 samples within 25 degrees); true and magnetic north are not told apart by this |
| `FlightRevRecord.yaw` is 0.01 degree | yaw / 100 against `directToNorth` of the entry before it: median +0.34 degrees, within 3 degrees on 1,817 of 2,331 |
| `singleFlightDuration` is seconds since the flight start | equals the whole seconds of `singleFlightEndTime - singleFlightStartTime` (ms) on 2,333 of 2,333 entries and grows by 1 between in-flight entries |
| an app log entry starts with the local time of the phone, and the log tells its UTC offset | Android: 2,080 `RemoterSyncBean` and `CameraDateTime` records in 5 of 5 files report their own calendar time (0.00 to 1.00 s before the entry time, whole seconds) with `timeZone` 9 and `timeZone1` 0; iOS: 104 `jsonExtra` records in 5 of 5 files carry a Unix `timestamp` 32,400 s + 0.03 to 1.04 s before the entry time; 13-digit Unix values in Android entries (`fileName`, `flightNo`) lie 9.00 h before the entry time as well |
| the time in the name of an Android log file is the phone time at which the file was opened | the first entry of the file starts 0.07 to 0.58 s after the time in the name on 5 of 5 files |
| the app sets the camera clock to the phone time | 21 `set system time` lines in 25 files; the time set minus the clock of its line is -0.87 to +1.53 s, except right after the camera starts (clock 12:08:22, 2 lines); a camera line and the app's line of the same request (`Receive APP mode`, `Change mode` and the app's AI request, 8 pairs) lie 0.07 to 0.96 s apart |
| the camera clock steps back only when the camera starts again | in 39,773 lines the clock goes back 13 times: 12 by less than 1 s (thread order, settings) and once by 13,218 s (15:48:40 to 12:08:22, a restart) |
| an Android state entry shows `飞行中`, `起飞中` or `飞行中着陆中-降落中` while the aircraft is off the ground | of 9,326 `FlightRevState` entries 3,105 show one of them (2,923, 100 and 82); the `FlightRevGps` entry nearest in time (within 2 s) gives a height above the takeoff point with a median of 1.8 m for these and of exactly 0.0 m for each of the 6,221 others |
| the iOS flag of `飞机飞行状态变化` is true while the aircraft flies | 8 entries (4 true, 4 false): the frames of the flight log files after a change to true have median heights of 3.1 to 8.6 m, after a change to false 0.0 to 0.1 m |
| `singleFlightEndTime` is the aircraft counter in ms from power-on | the counter at each takeoff command gives one origin per power cycle: 15:34:27.128 to 15:34:27.153 for the 5 takeoffs of one cycle; it runs on across the change from the iOS to the Android phone (the iOS flight seen in the Android log starts at 1,206.4 s and ends at 1,644.1 s of the counter, 2 s and 1 s from the iOS takeoff and landing); after each of the 3 origins the first aircraft data reach the app 19.5, 24.4 and 20.3 s later; while flying the value is the counter now (61 ms off) |
| `verticalDistance` is the height above the takeoff point | SRT `H` minus the phone value at the same instant: median 0.00 m, 95 % within 0.42 m on the 10 pairs |

The offset of 32,400 s is the time zone the camera clock was set to on the test set (UTC+09:00). An aircraft
whose clock was set in another zone gives times shifted by the difference; `KST_OFFSET_S` in `rules.py` is the
one place it is defined. The frame times use the phone clock of the file header, not the aircraft tick as an
absolute time: the tick reads 28,800 s behind the phone clock and that gap differed by up to 2.2 s between the
two phones.

A record whose latitude and longitude are both 0 recorded no position (SRT cues and Android `FlightRevGps`
entries): the two columns are null with status `not_recorded`, and for Android they are taken out of the direct
load.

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
stores it in the COMMON DB (`database/common/migrations`, `user_version` 5). The paths are those of Notion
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
  spec 9.5). Ten mapping rows take these forms: `request_result` of Android `CamRevExecuteAIParam` (boolean),
  Android `CamRevRecord` (grouped), `command_state` of Android `CamRevHeartbeatNotify` (grouped) and iOS `cam_msg_0x68_rx` (grouped), `command_state` of Android `CameraAiControl` (grouped), `flight_state` of iOS
  `飞机飞行状态变化` (boolean), `flight_task` of Android `CamRevExecuteAIParam` (grouped), `flight_action` of the
  iOS `flight_msg_0x020A` frame (grouped) and `command_state` of the `mode_change` lines of both camera logs
  (grouped). COMMON migration 0004 checks the form in `behavior.flight_state`,
  `control.request_result` and `control.command_state`; `behavior.flight_task` and `control.flight_action` are not
  checked by the DB. A list or a fraction has no form in a text column; such a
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
results is refused. Links to aircraft and device rows stay NULL, as normalization leaves them. `session_key` of a
`time_position`, `behavior`, `control` or `media` row is `record_ref.session_id` of its record ("JSONL과 COMMON DB
대응표") and NULL where the record has none; the same value is kept in `source_record.record_locator`.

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
engine/.venv/Scripts/python -I plugins/potensic_atom2/tests/parsing_harness.py --testset <path> [--fixture ios-001] [--report .local/parsing_harness.md]
```

The test set DBs hold the parsing targets but were built before spec 5.5, so `profile_key` is NULL there.
`tests/engine_targets.py` gives every harness a copy in which `profile_key` and `profile_version` are filled the way
the engine's detection leaves them: the profile of a target by the path of its primary file. The CAMLinux targets
are BLOCKED in the test set DBs, which were built before the engine recognised the encoded file; the copy marks
them READY with their profile, as the engine's detection leaves them now. Exit code of a harness:
0 all pass, 1 any FAIL, 2 only TODO left.

`tests/parsing_harness.py` reads `evidence_detected.db`, parses every READY target twice
and checks:

- `[targets]`, `[parse]`, `[rerun]`: every target has a profile, nothing fails, a second run is identical
- `[contract] JSONL 필드`: record_ref / parsed_snapshot keys, field presence and status rules, value encodings,
  error_refs and issue objects, non-empty record locator (COMMON `source_record.record_locator`)
- `[ids and order]`, `[source]`, `[status]`: unique record_id, source_sequence 0..n-1 per file, source path and hash
  equal to `file_entry`
- `[session]`: the records of a flight log file or a subtitle file all carry that file as `session_id`, no two
  files share one, and no other record has a session id
- one row per profile: field names and types copied from the Notion rule, every value re-read from the original
  bytes at its locator (byte range, line, YAML column, SQLite row, link), the Notion examples (SRT lines 677-679 of
  PTSC_0014, media time of PTSC_0005, MP4 times 13:53:22 and 15:48:40), and the fields the Atom2 mapping table needs
- `[Notion 보조설정 190개]`: 190 setting records per acquisition (aircraft)
- Android / iOS rows (`tests/terminal_checks.py`, expected values in `tests/notion_terminal.py`): frame walk and
  every frame field re-read with `struct`, APP_LOG class counts, the 104 + 21 + 16 Notion paths with their types and `log_clock` at the start of each entry,
  `file_name_clock` and `first_entry_clock` of the header labels read again from the file name and the first entry,
  wire frame bytes and JSON, SQLite rows re-read with the WAL, plist values, the MMKV record walk (22,035 B,
  249 records) and the Notion facts (1,185 type3 frames, 215 adjacent tick duplicates, PTSC_0005 / PTSC_0014 times)
- `[android.camlinux]`, `[ios.camlinux]`: each `.bin` is decoded again (XOR 0x55) and split into lines with the
  patterns of the Notion page; kind, line, byte range and match index of every record, every value with its
  type, the clock records and the decoder must agree, and each value must be spelled by the decoded bytes at its
  range

- `[damaged] ...` (`tests/damaged_checks.py`): 14 cases where a real target's bytes are changed in memory (cut frame,
  `lv` 3, broken header JSON, unknown frame type, invalid UTF-8 in a log value and in a setting, unclosed object,
  nesting and size limits, wire checksum, masked data, SRT cue without body, unknown XML type, MMKV inner length).
  Each must either mark exactly one record with the expected status and code, leaving the rest as in the clean run,
  or stop the input with the expected code
- `[engine DB] ...` (same file): four checks that give a real target the shape of an Evidence DB written by
  the engine. Cache.db with its companion role in lower case reads the same records as with `WAL` (the main file
  alone differs), a missing working copy stops the input with `INPUT_READ_FAILED`, an MP4 named by identifier
  is found by `metadata.internal_path`, and without that path the input stops with `UNSUPPORTED_FORMAT`

`tests/test_parsing.py` runs all fixtures. `tests/test_plugin_entry.py` loads `plugin.py` through the runtime when the
engine's common parser is importable and is skipped otherwise; it also builds the DCIM record of an MP4 from a FAT
directory entry handed over in the decoder context, checks that a missing, unreadable or foreign entry stops the
target, reads the target of a symbolic link from the decoder context, reads the time in the name of an
Android log file as a field located in the file name, and reads a camera log from its encoded bytes and from a
plain copy. `tests/test_camera_log.py` checks the date of a camera log line: from the file name, after a clock
setting, after a restart, after the step back of a setting and across midnight.

`tests/mapping_harness.py` (same options) runs `parse_and_map` on every fixture and checks:

- `[run]`, `[file] JSONL과 manifest`: all READY targets parsed; UTF-8, LF, no duplicate keys or blank lines; hash,
  size, count and target record ranges equal the manifest; no `.partial` left
- `[contract] JSONL 필드`: the 17 top-level fields, observation and issue objects, id uniqueness, status rules
- `[stage 1 preserved]`: `record_ref` and `parsed_snapshot` of every line equal a fresh parse of the same target
- `[Notion 매핑표 N행]`: per record, the observations equal what the table re-typed in `tests/notion_mapping.py`
  gives; nothing outside the 넣음 rows is mapped; every 보류 row leaves an issue with its reason
- `[Notion 예시]`: the two example records of the Notion page (PTSC_0014.SRT lines 677-679, iOS 10.txt frame 2261)
- `[rerun]`: the same run id gives a byte-identical file
- `[engine records]`: the records as the common parser hands them over, fed to `EngineRecords`, give a file
  byte-identical to the direct run; a target that is not fed and has no successful run is listed as failed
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
  `tests/notion_normalization.py` give (one entry per mapped field, 143 in all), with the value recomputed in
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
