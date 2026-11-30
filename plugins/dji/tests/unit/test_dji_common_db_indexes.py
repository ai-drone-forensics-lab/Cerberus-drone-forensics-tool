"""Bulk loading must locate deferred basis references without scanning a run."""
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path

from plugins.dji.common_db_schema import migrate_common_db


class CommonDbIndexTests(unittest.TestCase):
    def test_basis_foreign_keys_have_full_lookup_indexes_without_changing_ddl(self):
        with closing(sqlite3.connect(":memory:")) as db:
            migrations = Path(__file__).resolve().parents[4] / "database/common/migrations"
            for path in sorted(migrations.glob("000[1-5]_*.sql")):
                db.executescript(path.read_text(encoding="utf-8"))
            def definitions():
                return db.execute("SELECT type,name,sql FROM sqlite_schema WHERE type!='index' ORDER BY type,name").fetchall()
            original = definitions()
            migrate_common_db(db)
            indexes = db.execute("SELECT name,sql FROM sqlite_schema WHERE type='index' ORDER BY name").fetchall()
            migrate_common_db(db)
            self.assertEqual(definitions(), original)
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 5)
            self.assertEqual(indexes, db.execute("SELECT name,sql FROM sqlite_schema WHERE type='index' ORDER BY name").fetchall())
            tables = [r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")]
            checked = 0
            for table in tables:
                groups = {}
                for fk in db.execute(f"PRAGMA foreign_key_list({table})"):
                    if fk[2] == "value_basis":
                        groups.setdefault(fk[0], []).append((fk[1], fk[3]))
                for group in groups.values():
                    columns = [column for _, column in sorted(group)]
                    condition = " AND ".join(f"{column}=?" for column in columns)
                    plan = db.execute(f"EXPLAIN QUERY PLAN SELECT rowid FROM {table} WHERE {condition}",
                                      tuple("missing" for _ in columns)).fetchall()
                    details = " ".join(row[3] for row in plan)
                    self.assertIn("SEARCH", details)
                    for column in columns:
                        self.assertIn(f"{column}=?", details)
                    checked += 1
            self.assertEqual(checked, 9)


if __name__ == "__main__":
    unittest.main()
