"""Compare insert receipts to SQLite, including NULL and rollback boundaries."""

import json
import sqlite3
import unittest
from itertools import product

from plugins.fimi_x8_se.loading.observations import _RecordTimes, _time


class RecordTimesTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE time_position(common_run_id, source_record_id,
                time_basis_id, sample_time_utc_s, boot_elapsed_s, flight_elapsed_s, log_elapsed_s);
            CREATE TABLE value_basis(common_run_id, basis_id, definition_json);
        """)
        self.db.executemany("INSERT INTO value_basis VALUES ('run', ?, ?)", [
            (basis, json.dumps({"clock_role": role}))
            for basis, role in (("a", "sensor_sample"), ("b", "app_record"), ("c", "other"))
        ])
        self.owner = {"common_run_id": "run", "source_record_id": "record"}

    def insert(self, receipts, **values):
        attrs = {**self.owner, **values}
        columns = ("common_run_id", "source_record_id", "time_basis_id", "sample_time_utc_s",
                   "boot_elapsed_s", "flight_elapsed_s", "log_elapsed_s")
        self.db.execute("INSERT INTO time_position VALUES (?, ?, ?, ?, ?, ?, ?)",
                        [attrs.get(key) for key in columns])
        receipts.observe(attrs)

    def test_receipts_match_sql_at_each_insertion_boundary(self):
        variants = [
            {"time_basis_id": "a", "sample_time_utc_s": 1.0},
            {"time_basis_id": None, "sample_time_utc_s": 1.0},
            {"time_basis_id": "b", "log_elapsed_s": 0},
            {"time_basis_id": "a", "boot_elapsed_s": 0},
            {"time_basis_id": "b", "boot_elapsed_s": 0, "log_elapsed_s": 0},
            {"time_basis_id": "c"},
            {"time_basis_id": None, "flight_elapsed_s": 2},
        ]
        for sequence in product(variants, repeat=2):
            with self.subTest(sequence=sequence):
                self.db.execute("DELETE FROM time_position")
                receipts = _RecordTimes("run", "record")
                for row in ({}, *sequence):
                    if row:
                        self.insert(receipts, **row)
                    for own_clock in ({}, {"time_basis_id": "a", "sample_time_utc_s": 4},
                                      {"time_basis_id": None, "sample_time_utc_s": 4}):
                        attrs = {**self.owner, **own_clock}
                        self.assertEqual(_time(self.db, attrs, receipts), _time(self.db, attrs))

    def test_no_time_position_queries_and_one_role_query_per_basis(self):
        receipts = _RecordTimes("run", "record")
        self.insert(receipts, time_basis_id="a", boot_elapsed_s=1)
        queries = []
        self.db.set_trace_callback(queries.append)
        for _ in range(10):
            self.assertEqual(_time(self.db, self.owner, receipts)["kind"], "sensor_sample")
        self.assertEqual(len(queries), 1)
        self.assertIn("FROM value_basis", queries[0])

    def test_fresh_receipts_after_rollback_and_cross_record_rejected(self):
        self.db.execute("SAVEPOINT record")
        rejected = _RecordTimes("run", "record")
        self.insert(rejected, time_basis_id="a", boot_elapsed_s=1)
        self.db.execute("ROLLBACK TO record")
        self.db.execute("RELEASE record")
        fresh = _RecordTimes("run", "record")
        self.assertEqual(_time(self.db, self.owner, fresh), _time(self.db, self.owner))
        with self.assertRaisesRegex(ValueError, "another source record"):
            _time(self.db, {**self.owner, "source_record_id": "other"}, fresh)


if __name__ == "__main__":
    unittest.main()
