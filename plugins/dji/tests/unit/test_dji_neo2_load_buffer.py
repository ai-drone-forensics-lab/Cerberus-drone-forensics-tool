"""Batching must preserve SQLite IDs, conflict detection and transaction recovery."""
from contextlib import closing
import sqlite3
import unittest

from plugins.dji.neo2.aircraft._load_buffer import LoadBuffer


class Neo2LoadBufferTests(unittest.TestCase):
    def test_batches_preserve_auto_ids_and_sparse_row_order(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute('CREATE TABLE result (id INTEGER PRIMARY KEY, k TEXT UNIQUE, a TEXT, b TEXT)')
            traced=[]
            db.set_trace_callback(traced.append)
            writer=LoadBuffer(db,max_rows=3)
            rows=[{'k':'one','a':'A'}, {'k':'two','b':'B'},
                  {'k':'three','a':'C'}, {'k':'four','a':'D'}]
            for row in rows:
                writer.add('result',row,('k',),'conflict')
            writer.flush()
            self.assertEqual(db.execute('SELECT * FROM result ORDER BY id').fetchall(),
                             [(1,'one','A',None),(2,'two',None,'B'),(3,'three','C',None),(4,'four','D',None)])
            self.assertEqual(sum(sql.startswith('PRAGMA table_info(result)') for sql in traced),1)
            # Identical rows remain idempotent after flush, including NULLs
            # which were absent from the original sparse INSERT.
            writer.add('result',{'k':'one','a':'A','b':None},('k',),'conflict')
            writer.flush()
            self.assertEqual(db.execute('SELECT count(*) FROM result').fetchone()[0],4)

    def test_conflicts_are_rejected_before_and_after_flush(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute('CREATE TABLE result (k TEXT PRIMARY KEY, value TEXT)')
            writer=LoadBuffer(db)
            writer.add('result',{'k':'one','value':'original'},('k',),'conflict')
            writer.add('result',{'k':'one','value':'original'},('k',),'conflict')
            with self.assertRaisesRegex(ValueError,'conflict'):
                writer.add('result',{'k':'one','value':'changed'},('k',),'conflict')
            writer.flush()
            with self.assertRaisesRegex(ValueError,'conflict'):
                writer.add('result',{'k':'one','value':'changed'},('k',),'conflict')
            with self.assertRaisesRegex(ValueError,'unsupported COMMON DB columns'):
                writer.add('result',{'k':'two','missing':'x'},('k',),'conflict')
            self.assertEqual(db.execute('SELECT * FROM result').fetchall(),[('one','original')])

    def test_basis_conflicts_survive_cache_eviction_and_new_load(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute('CREATE TABLE value_basis (basis_id TEXT PRIMARY KEY, definition_json TEXT)')
            writer=LoadBuffer(db,cache_entries=1)
            for key in ('one','two'):
                writer.add('value_basis',{'basis_id':key,'definition_json':'original'},('basis_id',),'basis conflict')
            with self.assertRaisesRegex(ValueError,'basis conflict'):
                writer.add('value_basis',{'basis_id':'two','definition_json':'changed'},('basis_id',),'basis conflict')
            with self.assertRaisesRegex(ValueError,'basis conflict'):
                writer.add('value_basis',{'basis_id':'one','definition_json':'changed'},('basis_id',),'basis conflict')
            writer.flush()
            db.commit()
            # A new invocation must revalidate against the committed DB.
            other=LoadBuffer(db)
            with self.assertRaisesRegex(ValueError,'basis conflict'):
                other.add('value_basis',{'basis_id':'one','definition_json':'changed'},('basis_id',),'basis conflict')

    def test_late_batch_constraint_failure_can_rollback_all_flushed_rows(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute('CREATE TABLE result (k TEXT PRIMARY KEY, value INTEGER CHECK(value>=0))')
            db.execute("INSERT INTO result VALUES ('existing',1)")
            db.commit()
            db.execute('BEGIN IMMEDIATE')
            writer=LoadBuffer(db,max_rows=1)
            writer.add('result',{'k':'first','value':2},('k',),'conflict')
            writer.add('result',{'k':'invalid','value':-1},('k',),'conflict')
            self.assertEqual(db.execute('SELECT count(*) FROM result').fetchone()[0],2)
            with self.assertRaises(sqlite3.IntegrityError):
                writer.flush()
            db.rollback()
            self.assertEqual(db.execute('SELECT * FROM result').fetchall(),[('existing',1)])

    def test_payload_bound_flushes_large_rows_without_truncation(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute('CREATE TABLE result (k TEXT PRIMARY KEY, value TEXT)')
            writer=LoadBuffer(db,max_bytes=1024)
            value='payload'*1000
            writer.add('result',{'k':'large','value':value},('k',),'conflict')
            self.assertEqual(db.execute('SELECT value FROM result').fetchone()[0],value)
            writer.flush()

    def test_basis_is_flushed_before_immediate_semantic_guard(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript('''CREATE TABLE value_basis (basis_id TEXT PRIMARY KEY);
                CREATE TABLE result (id INTEGER PRIMARY KEY, k TEXT UNIQUE, basis TEXT);
                CREATE TRIGGER check_basis BEFORE INSERT ON result
                WHEN NOT EXISTS(SELECT 1 FROM value_basis WHERE basis_id=NEW.basis)
                BEGIN SELECT RAISE(ABORT,'basis must already exist'); END;
                INSERT INTO value_basis VALUES ('existing');''')
            writer=LoadBuffer(db)
            # Result rows can be the first table of a buffer after a preceding
            # buffer was flushed partway through a source record.
            writer.add('result',{'k':'first','basis':'existing'},('k',),'conflict')
            writer.add('value_basis',{'basis_id':'new'},('basis_id',),'conflict')
            writer.add('result',{'k':'second','basis':'new'},('k',),'conflict')
            writer.flush()
            self.assertEqual(db.execute('SELECT * FROM result ORDER BY id').fetchall(),
                             [(1,'first','existing'),(2,'second','new')])


if __name__=='__main__':
    unittest.main()
