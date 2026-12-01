"""Compare SQL lookup and record receipts on the SAME sealed fixture.

Run from the repository root with engine/src on PYTHONPATH:
    python -m plugins.fimi_x8_se.tests.benchmark_loading --records 1000 --repeat 3

Only temporary evidence and databases are created. No user case is opened.
The SQL mode isolates the previous lookup path; other optimizations are shared.
"""

import argparse
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from statistics import median
import sys
from time import perf_counter
from unittest.mock import patch

from plugins.fimi_x8_se.loading import loader, storage
from plugins.fimi_x8_se.mapping.jsonl import map_prepared_inputs
from plugins.fimi_x8_se.normalization.runner import normalize_mapped_handoff


def fingerprint(path):
    digest = sha256()
    with closing(sqlite3.connect(path)) as db:
        tables = [row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        for table in tables:
            columns = [row[1] for row in db.execute(f'PRAGMA table_info("{table}")')
                       if table != "common_run" or row[1] not in ("started_at_utc", "finished_at_utc")]
            names = ",".join(f'"{name}"' for name in columns)
            rows = [json.dumps(row, ensure_ascii=False, default=lambda value: value.hex(),
                               separators=(",", ":")) for row in db.execute(f'SELECT {names} FROM "{table}"')]
            digest.update(json.dumps([table, columns, sorted(rows)], ensure_ascii=False).encode())
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    return digest.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--records", type=int, default=1000)
    parser.add_argument("--repeat", type=int, default=3)
    args = parser.parse_args()
    if args.records <= 0 or args.repeat <= 0:
        parser.error("records and repeat must be positive")
    root = Path(__file__).resolve().parents[3]
    sys.path.insert(0, str(root / "engine/tests/integration"))
    import test_fimi_source_parsing as fixtures

    fixture = fixtures.FimiSourceParsingTests()
    fixture.setUp()
    samples, fingerprints, query_counts = {"sql": [], "receipts": []}, set(), {}
    original_open, original_augment = loader.open_common_database, storage.augment_quality

    def sql_augment(*positional, **options):
        options.pop("record_times", None)
        return original_augment(*positional, **options)

    try:
        payload = b"".join(fixtures._box(0x0A, 431, i * 10, (
            (153, "d", 37.5), (161, "d", 127.25), (60, "B", 2))) for i in range(args.records))
        with fixture._prepared("aircraft.blackbox", "BLACKBOX/000001.BOX", payload) as (case, ready):
            output = case.case_dir.parent
            mapped = map_prepared_inputs(case, (ready,), output / "mapped", registry=fixture.registry)
            final = normalize_mapped_handoff(mapped.mapped_manifest, output / "final")
            for iteration in range(args.repeat):
                for mode in (("sql", "receipts") if iteration % 2 == 0 else ("receipts", "sql")):
                    counts = Counter()

                    def trace(statement):
                        if "SELECT DISTINCT time_basis_id FROM time_position" in statement:
                            counts["time_position_lookups"] += 1

                    def opened(*positional, **options):
                        db = original_open(*positional, **options)
                        db.set_trace_callback(trace)
                        return db

                    with patch.object(loader, "open_common_database", opened), patch.object(
                            storage, "augment_quality", sql_augment if mode == "sql" else original_augment):
                        start = perf_counter()
                        loaded = loader.ingest_fimi_results(case, final.normalized_manifest)
                        samples[mode].append(perf_counter() - start)
                    assert loaded.source_records == args.records and loaded.rejected_records == 0
                    fingerprints.add(fingerprint(loaded.database))
                    query_counts[mode] = counts["time_position_lookups"]
                    # This database belongs exclusively to the temporary fixture.
                    loaded.database.unlink()
    finally:
        fixture.doCleanups()
    if len(fingerprints) != 1:
        raise AssertionError("Stored results differ between lookup modes")
    medians = {mode: median(values) for mode, values in samples.items()}
    print(json.dumps({"records": args.records, "samples_seconds": samples, "median_seconds": medians,
                      "time_position_queries": query_counts, "identical_database_content": True,
                      "content_sha256": next(iter(fingerprints)),
                      "load_time_reduction_percent": 100 * (1 - medians["receipts"] / medians["sql"])}, indent=2))


if __name__ == "__main__":
    main()
