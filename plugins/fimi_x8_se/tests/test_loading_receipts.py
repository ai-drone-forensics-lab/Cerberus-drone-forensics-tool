"""Verify record-local optimization through the sealed Common loading path."""

from contextlib import closing, contextmanager
import sqlite3
from threading import Event
import unittest
from unittest.mock import patch

from engine.tests.integration import test_fimi_source_parsing as fixtures
from plugins.fimi_x8_se.loading import CommonIngestionCancelled, ingest_fimi_results
from plugins.fimi_x8_se.loading import storage
from plugins.fimi_x8_se.mapping.jsonl import map_prepared_inputs
from plugins.fimi_x8_se.normalization.runner import normalize_mapped_handoff
from plugins.fimi_x8_se.tests.benchmark_loading import fingerprint


class LoadingReceiptsTests(unittest.TestCase):
    def test_processing_flow_reports_stage_durations(self):
        from plugins.fimi_x8_se.pipeline import process_prepared_inputs
        import json
        fixture = fixtures.FimiSourceParsingTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        payload = fixtures._box(0x0A, 431, 10, ((60, "B", 2),))
        with fixture._prepared("aircraft.blackbox", "BLACKBOX/000001.BOX", payload) as (case, ready):
            output = case.case_dir.parent / "flow"
            result = process_prepared_inputs(case, (ready,), output, registry=fixture.registry)
            self.assertEqual(set(result.timings), {"parsing_mapping_seconds", "normalization_seconds",
                                                  "common_loading_seconds"})
            self.assertTrue(all(value > 0 for value in result.timings.values()))
            self.assertEqual(json.loads((output / "flow.json").read_text(encoding="utf-8"))["timings"], result.timings)

    @contextmanager
    def published(self, count=3):
        fixture = fixtures.FimiSourceParsingTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        payload = b"".join(fixtures._box(0x0A, 431, i * 10, (
            (153, "d", 37.5), (161, "d", 127.25), (60, "B", 2))) for i in range(count))
        with fixture._prepared("aircraft.blackbox", "BLACKBOX/000001.BOX", payload) as (case, ready):
            output = case.case_dir.parent
            mapped = map_prepared_inputs(case, (ready,), output / "mapped", registry=fixture.registry)
            final = normalize_mapped_handoff(mapped.mapped_manifest, output / "final")
            yield case, final

    def test_database_content_matches_sql_lookup_and_replay(self):
        original = storage.augment_quality

        def sql_lookup(*args, **options):
            options.pop("record_times", None)
            return original(*args, **options)

        with self.published() as (case, final):
            with patch.object(storage, "augment_quality", sql_lookup):
                baseline = ingest_fimi_results(case, final.normalized_manifest)
            expected = fingerprint(baseline.database)
            baseline.database.unlink()
            optimized = ingest_fimi_results(case, final.normalized_manifest)
            self.assertEqual(fingerprint(optimized.database), expected)
            replayed = ingest_fimi_results(case, final.normalized_manifest)
            self.assertEqual(replayed.source_records, 3)
            self.assertEqual(fingerprint(replayed.database), expected)

    def test_rejected_record_does_not_publish_time_receipts_or_basis_cache(self):
        original = storage._store_result

        def reject_after_insert(db, columns, run, row, *args, **options):
            original(db, columns, run, row, *args, **options)
            if row["record_seq"] == 1 and args[2]["table"] == "time_position":
                self.assertTrue(options["record_times"].utc or options["record_times"].relative)
                raise sqlite3.IntegrityError("injected failure after successful insert")

        with self.published() as (case, final):
            with patch.object(storage, "_store_result", reject_after_insert):
                loaded = ingest_fimi_results(case, final.normalized_manifest)
            self.assertEqual((loaded.source_records, loaded.rejected_records), (2, 1))
            with closing(sqlite3.connect(loaded.database)) as db:
                self.assertEqual(db.execute("SELECT source_sequence FROM source_record ORDER BY source_sequence").fetchall(),
                                 [(0,), (2,)])
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_cancellation_after_insertion_rolls_back_entire_load(self):
        original = storage._store_result
        cancel = Event()

        def cancel_after_insert(*args, **options):
            original(*args, **options)
            cancel.set()

        with self.published() as (case, final):
            with patch.object(storage, "_store_result", cancel_after_insert):
                with self.assertRaises(CommonIngestionCancelled):
                    ingest_fimi_results(case, final.normalized_manifest, cancel=cancel)
            with closing(sqlite3.connect(case.case_dir / "common.sqlite3")) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM source_record").fetchone(), (0,))
                self.assertEqual(db.execute("SELECT count(*) FROM common_run").fetchone(), (0,))


if __name__ == "__main__":
    unittest.main()
