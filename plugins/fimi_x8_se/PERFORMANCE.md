# FIMI loading performance

All runtime changes and verification utilities in this change are local to this
plugin. The Common schema, engine, desktop application, and configured runtime
checkout are unchanged.

## What changes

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

## Reproduce

Use the repository's Python 3.14 environment and dependencies. From the repository
root, put `engine/src` and the repository root on `PYTHONPATH`, then run:

```text
python -m unittest discover -s plugins/fimi_x8_se/tests -p "test_*.py"
python -m plugins.fimi_x8_se.tests.benchmark_loading --records 1000 --repeat 3
```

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
