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
  without a profile of this plugin (NULL, or BLOCKED) is not parsed. The engine's detection of the CAMLinux camera
  logs (POT07, POT14) still waits for an externally decrypted text and holds the `.bin` files as BLOCKED; they
  reach the plugin once the detection recognises the encoded file (`camlinux.py`).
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
  warnings, CameraKey requests, header labels), map.db rows, the MMKV account key and the dumpsys Package block.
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

## Test set and harness

The test set is kept outside the repo (real acquisitions). Point the harness at it with `--testset` or
`ATOM2_TESTSET`; the default is `.local/testdata/atom2`.

```
engine/.venv/Scripts/python -I plugins/potensic_atom2/tests/parsing_harness.py --testset <path> [--fixture ios-001] [--report .local/parsing_harness.md]
```

The test set DBs hold the parsing targets but were built before spec 5.5, so `profile_key` is NULL there.
`tests/engine_targets.py` gives every harness a copy in which `profile_key` and `profile_version` are filled the way
the engine's detection leaves them: the profile of a target by the path of its primary file. The CAMLinux targets,
BLOCKED in the test set DBs, are marked READY with their profile there, as a detection that recognises the
encoded file leaves them. Exit code of a harness:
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
