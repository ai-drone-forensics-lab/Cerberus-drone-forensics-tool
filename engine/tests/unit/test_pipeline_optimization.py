"""Preserve complete validation and provenance while reusing verified computation."""
from contextlib import closing
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

import test_normalized_bundle as fixtures
from cerberus_engine.normalization import bundle as bundles
from cerberus_engine.normalization.routing import CommonRecordRouter
from cerberus_engine.persistence.common import CommonStore
from plugins.hover_x1_pro.normalization import rules_for


class PipelineOptimizationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.NormalizedBundleTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.directory = self.fixture.directory
        self.mapped = self.fixture.mapped_bundle(count=3, observation=True)

    def normalize(self, folder="normalized"):
        return bundles.normalize_bundle(self.mapped["manifest_path"], self.directory / folder,
            rules_for, version="optimization-test", run_id=self.fixture.normalization_run)

    def store(self, name="common.sqlite3"):
        store = CommonStore(self.directory / name)
        store.initialize(Path(__file__).resolve().parents[3] / "database/common/migrations")
        return store

    def test_each_record_is_routed_once_per_stage_and_handoff_is_immutable(self):
        calls = []
        original = CommonRecordRouter.route

        def route(owner, row, **options):
            calls.append(row["record_ref"]["record_id"])
            return original(owner, row, **options)

        with patch.object(CommonRecordRouter, "route", route):
            result = self.normalize()
            self.assertEqual(len(calls), 3)
            inputs = list(bundles.iter_common_inputs(self.mapped["manifest_path"], result["manifest_path"], rules_for))
            self.assertEqual(len(calls), 6)
        with self.assertRaises(TypeError):
            inputs[0].record.common_records[0]["values"]["app_id"] = "changed"
        self.assertEqual(inputs[0].source["parse_run_id"], self.fixture.attempt.hex)

    def test_receipts_produce_identical_bytes_and_manifest_to_independent_recomputation(self):
        optimized = self.normalize()
        summary = bundles._summary

        def recompute(*args, **kwargs):
            kwargs.pop("generated", None)
            return summary(*args, **kwargs)

        with patch.object(bundles, "_summary", recompute):
            reference = self.normalize("reference")
        self.assertEqual(optimized["normalized_path"].read_bytes(), reference["normalized_path"].read_bytes())
        self.assertEqual(optimized["manifest_path"].read_bytes(), reference["manifest_path"].read_bytes())

    def test_generated_bytes_cannot_be_modified_before_publication(self):
        summary = bundles._summary

        def tamper(path, **options):
            path.write_bytes(path.read_bytes().replace(b'"status":"completed"', b'"status":"failed"', 1))
            return summary(path, **options)

        with patch.object(bundles, "_summary", tamper):
            with self.assertRaisesRegex(ValueError, "receipt"):
                self.normalize()
        self.assertFalse(list((self.directory / "normalized").glob("*.manifest.json")))

    def test_private_projection_corruption_is_detected(self):
        with bundles._VerifiedSpool(self.directory) as spool:
            spool.append({"value": "original"})
            spool.stream.flush()
            spool.stream.seek(0)
            spool.stream.write(b'{"value":"modified"}\n')
            with self.assertRaisesRegex(ValueError, "temporary results"):
                list(spool.replay())

    def test_verified_projection_cannot_gain_new_entries_during_consumption(self):
        with bundles._VerifiedSpool(self.directory) as spool:
            spool.append({"value": "original"})
            iterator = spool.replay()
            next(iterator)
            with self.assertRaisesRegex(ValueError, "sealed"):
                spool.append({"value": "unverified"})
            self.assertEqual(list(iterator), [])

    def test_source_and_mapped_changes_during_replay_are_not_hidden_by_cached_projection(self):
        normalized = self.normalize()
        for key in ("mapped_path", "source_index_path"):
            with self.subTest(file=key):
                path = self.mapped[key]
                before = path.read_bytes()
                iterator = bundles.iter_common_inputs(self.mapped["manifest_path"], normalized["manifest_path"], rules_for)
                try:
                    next(iterator)
                    path.write_bytes(before + b"\n")
                    with self.assertRaises(ValueError):
                        list(iterator)
                finally:
                    iterator.close()
                    path.write_bytes(before)

    def test_external_change_during_replay_rolls_back_all_tables(self):
        normalized = self.normalize()
        store = self.store()
        original = bundles.iter_common_inputs

        def tamper(*args, **kwargs):
            iterator = original(*args, **kwargs)
            try:
                yield next(iterator)
                path = normalized["normalized_path"]
                path.write_bytes(path.read_bytes().replace(b'"status":"completed"', b'"status":"failed"', 1))
                yield from iterator
            finally:
                iterator.close()

        with patch("cerberus_engine.persistence.common.iter_common_inputs", tamper):
            with self.assertRaisesRegex(ValueError, "changed while being consumed"):
                store.load_bundle(self.mapped["manifest_path"], normalized["manifest_path"], rules_for)
        with closing(sqlite3.connect(store.path)) as db:
            for table in ("source_record", "app_info", "common_run"):
                self.assertEqual(db.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)

    def test_source_batch_flush_and_late_failure_are_atomic(self):
        self.fixture.directory = self.directory / "raw"
        self.mapped = self.fixture.mapped_bundle(count=1030)
        normalized = self.normalize()
        store = self.store()
        original = bundles.iter_common_inputs

        def interrupt(*args, **kwargs):
            iterator = original(*args, **kwargs)
            try:
                for index, row in enumerate(iterator):
                    if index == 700:
                        raise ValueError("late batch failure")
                    yield row
            finally:
                iterator.close()

        with patch("cerberus_engine.persistence.common.iter_common_inputs", interrupt):
            with self.assertRaisesRegex(ValueError, "late batch failure"):
                store.load_bundle(self.mapped["manifest_path"], normalized["manifest_path"], rules_for)
        with closing(sqlite3.connect(store.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM source_record").fetchone()[0], 0)
        loaded = store.load_bundle(self.mapped["manifest_path"], normalized["manifest_path"], rules_for)
        self.assertEqual(loaded["row_counts"], {"source_record": 1030})
        with closing(sqlite3.connect(store.path)) as db:
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])


if __name__ == "__main__":
    unittest.main()
