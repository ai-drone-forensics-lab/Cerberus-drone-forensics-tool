"""Verify transactional batch loading and late integrity failures."""
from contextlib import closing
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch
import test_normalized_bundle as fixtures
from cerberus_engine.normalization import bundle as bundles
from cerberus_engine.persistence.common import CommonStore
from plugins.hover_x1_pro.normalization import rules_for


class CommonStoreOptimizationTests(unittest.TestCase):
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


