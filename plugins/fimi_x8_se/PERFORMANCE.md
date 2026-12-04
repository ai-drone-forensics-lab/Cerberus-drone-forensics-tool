# FIMI bulk processing performance

All runtime changes and verification utilities in this change are local to this
plugin. The Common schema, engine, desktop application, and configured runtime
checkout are unchanged.

## What changes

- Receipt verification reads its internally reconstructed anchor proof without
  publishing/deep-copying every anchor pair for every playback record. Copying
  the whole proof for every record produced quadratic allocation work. Artifact
  publication still uses independent copies/compact references as before.
- Flight correspondence skips the exact-coordinate copy check for navigation
  without jumps. For discontinuous navigation, per-coordinate ordered timestamp
  searches replace repeated scans. Time arrays and navigation checks are reused
  across candidate app recordings. Matching thresholds, inclusive boundaries,
  ambiguity rejection and published proof contents stay unchanged.
- File-backed two-pass normalization replays the sealed mapped input instead of
  writing another full temporary JSONL. Both passes are hashed and must agree
  before atomic publication; file identity/size/mtime checks remain. Generic
  one-shot iterators retain the spool. This eliminates one mapped-file-size
  temporary write (about 9.1 GB for the inspected acquisition), not the sealed
  mapped copy required by the handoff contract.
- During a new source record's savepoint, remember the time bases of successfully
  inserted `time_position` rows. Measurement envelopes resolve the same-record
  time basis from those receipts instead of querying `time_position` repeatedly.
  This removes dependence on a table lookup for each measurement, including when
  an older database lacks the supporting composite index.
- Cache a basis's clock role only for the current source record. Discard all time
  receipts after the record, including after rollback. Replay/enrichment retains
  its existing path. The SQL lookup remains available to standalone callers.
- Reuse up to 256 INSERT statement shapes and 256 format metadata hashes. These
  caches contain no measured values or database connections. Output basis
  dictionaries remain independently mutable.
- Compare nested JSON source fields without repeatedly serializing both objects.
  Boolean/integer distinctions, integer/float distinctions and signed zero remain
  significant, as in canonical JSON comparison.

No hash checks, manifest checks, observation envelope validation, foreign keys,
savepoints, or transaction durability settings are removed or weakened.

The plugin's `flow.json` now includes `timings.parsing_mapping_seconds`,
`timings.normalization_seconds`, and `timings.common_loading_seconds` for a fresh
successful execution. These are monotonic wall-clock measurements of the plugin
stages; evidence registration/detection and downstream analysis are outside this
plugin. A failure before a stage completes cannot report that stage's duration.

## Reproduce

Use the repository's Python 3.14 environment and dependencies. From the repository
root, put `engine/src` and the repository root on `PYTHONPATH`, then run:

```text
python -m unittest discover -s plugins/fimi_x8_se/tests -p "test_*.py"
python -m plugins.fimi_x8_se.tests.benchmark_loading --records 1000 --repeat 3
python -m plugins.fimi_x8_se.tests.benchmark_bulk_paths --repeat 3 --baseline-ref 5718759
python -m plugins.fimi_x8_se.tests.benchmark_receipts --results-root PATH_TO_SEALED_FINAL --repeat 2
```

## Large-path results

The bulk-path benchmark alternates before/after modes on the same synthetic
input. The correspondence baseline is loaded read-only from the trusted local
git ref `5718759` (the first version of this PR). Receipt verification forces the
previous proof-publication behavior for its baseline; normalization forces the
iterator spool. Other changes are shared, so these are **stage measurements**,
not a whole-pipeline speedup. Complete proof/receipt/output fingerprints agree.

Windows, three samples per mode, medians:

| Stage / workload | Before | After | Speedup |
| --- | ---: | ---: | ---: |
| Correspondence, 5,000 stationary navigation fixes | 1.946 s | 0.0703 s | 27.7x |
| Receipt verification, 200 anchor pairs / 2,000 playback rows | 15.869 s | 0.273 s | 58.1x |
| File normalization, same playback/relay rows | 1.221 s | 1.175 s | 1.04x |
| Normalization temporary spool writes | 4,224,797 bytes | 0 bytes | removed |

A read-only benchmark also checked the **entire** mapped and normalized artifact
hashes/counts of an existing 540,747-record acquisition, rebuilt source anchors,
and sampled 128 rows per playback parser run. Across two alternating samples:

- 2,304 playback rows sampled, 2,226 verified receipts per sample.
- Receipt verification median: **14.641 s -> 0.435 s (33.6x)**.
- Complete first proofs, UTC values and per-record targets produced identical
  fingerprints: `651b0d7a4fa78eff742250f648d07fb0c51ae0d726e85e6104f0a2257e825ab9`.
- No original evidence, result artifacts, Common DB or application settings were
  modified. The benchmark reads artifacts only; it is not a full reload.

The full acquisition's parse-to-Common wall time has **not** been remeasured.
These results establish removal of the identified quadratic work and redundant
spool write, not that all future inputs or the entire application are optimized.

## Smaller SQL-lookup change

The benchmark constructs temporary BOX evidence using the existing integration
fixture, maps and normalizes it once, and alternates SQL lookup and receipt modes
on that same sealed handoff. Each load starts with a fresh temporary database.
It verifies identical database contents (excluding run wall-clock timestamps),
SQLite integrity and foreign keys. It does not open user evidence or active cases.
Other optimizations are enabled in both modes: this isolates the time lookup
change rather than claiming an end-to-end speedup for the whole PR.

On Windows, 1,000 BOX records, three samples per mode:

| Metric | SQL lookup | Record receipts |
| --- | ---: | ---: |
| Same-record `time_position` queries | 2,000 | 0 |
| Median Common load seconds | 6.631 | 6.540 |
| Stored content | identical | identical |

The measured load-time reduction was about 1.4% with the composite index already
present. These small synthetic results do **not** establish a speedup for a
540,747-record acquisition or resolve all of its loading costs. JSON parsing,
projection, validation, and row/index writes still account for substantial work.

The existing FIMI unit test
`test_direct_box_codes_and_ordered_groups_share_the_normalized_record` fails on
unmodified base `78aeb54` as well: it expects coordinates that current projection
withholds. This change intentionally preserves that behavior.
