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
