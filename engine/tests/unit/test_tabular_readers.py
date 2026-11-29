"""Tabular reader contracts, immutable snapshots, and resource lifetimes."""

from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from cerberus_engine.parsing.errors import ParserError, fail
from cerberus_engine.parsing.readers.csv_reader import CsvReader
from cerberus_engine.parsing.readers.source import ReaderSource
from cerberus_engine.parsing.readers.sqlite_reader import SqliteReader


class CsvReaderTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "sample.csv"

    def read(self, data, options=None):
        self.path.write_bytes(data)
        return list(CsvReader().read_source(ReaderSource(self.path), options or {}))

    def test_quoted_multiline_duplicate_headers_and_empty_strings(self):
        rows = self.read(b'name,name,value\r\n"first\r\nsecond",001,\r\n')
        self.assertEqual(len(rows), 1)
        fields = rows[0].fields
        self.assertEqual([item.value for item in fields], ["first\r\nsecond", "001", ""])
        self.assertEqual([item.occurrence for item in fields], [0, 1, 0])
        self.assertEqual((rows[0].locator["line_start"], rows[0].locator["line_end"]), (2, 3))
        self.assertEqual(fields[1].data_type, "string")
        self.assertNotIn("byte_offset", fields[0].locator)

    def test_short_rows_absent_and_extra_values_preserved(self):
        rows = self.read(b'a,b\nx\ny,z,extra\n')
        self.assertEqual(rows[0].fields[1].value_state, "absent")
        self.assertNotIn("value", rows[0].fields[1].to_dict())
        self.assertEqual(rows[1].fields[2].value, "extra")
        self.assertTrue(rows[1].fields[2].context["extra_column"])

    def test_delimiter_encoding_header_and_skipped_records(self):
        data = "comment\r\n001;한글\r\n".encode("cp949")
        rows = self.read(data, {"header": False, "skip_rows": 1, "delimiter": ";",
                                "encoding": "cp949", "fieldnames": ("id", "text")})
        self.assertEqual([field.value for field in rows[0].fields], ["001", "한글"])
        self.assertEqual(rows[0].locator["line_start"], 2)

    def test_empty_document_and_header_only_are_normal_zero_records(self):
        self.assertEqual(self.read(b""), [])
        self.assertEqual(self.read(b"a,b\n"), [])

    def test_empty_header_names_are_not_lost(self):
        rows = self.read(b',a\nfirst,second\n')
        self.assertEqual(rows[0].fields[0].context["original_header"], "")
        self.assertEqual(rows[0].fields[0].value, "first")

    def test_malformed_csv_and_bad_encoding_are_diagnostics(self):
        with self.assertRaises(ParserError) as caught:
            self.read(b'a\n"unterminated\n')
        self.assertEqual(caught.exception.diagnostic.code, "PARSE_INVALID_RECORD")
        with self.assertRaises(ParserError) as caught:
            self.read(b'a\n\xff\n')
        self.assertEqual(caught.exception.diagnostic.code, "PARSE_DECODE_FAILED")

    def test_middle_close_and_cancel_release_input(self):
        self.path.write_bytes(b'a\n1\n2\n')
        iterator = CsvReader().read_source(ReaderSource(self.path), {})
        self.assertEqual(next(iterator).fields[0].value, "1")
        iterator.close()
        self.path.unlink()
        self.path.write_bytes(b'a\n1\n2\n')
        cancelled = False
        def check():
            if cancelled:
                raise fail("PARSE_CANCELLED", "Cancelled.")
        iterator = CsvReader().read_source(ReaderSource(self.path, check_cancel=check), {})
        next(iterator)
        cancelled = True
        with self.assertRaises(ParserError) as caught:
            next(iterator)
        self.assertEqual(caught.exception.diagnostic.code, "PARSE_CANCELLED")
        self.path.unlink()


class SqliteReaderTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "sample.db"
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TABLE records(id INTEGER PRIMARY KEY, declared_integer INTEGER, raw BLOB, optional TEXT)")
            db.execute("INSERT INTO records VALUES(?,?,?,?)", (1, "not-an-integer", b"\x00\xff", None))
            db.execute("INSERT INTO records VALUES(?,?,?,?)", (2, 2**63-1, b"", ""))
            db.commit()

    def read(self, options=None, source=None):
        return list(SqliteReader().read_source(source or ReaderSource(self.path), options or {"table": "records"}))

    def test_table_rows_preserve_identity_declared_and_storage_types(self):
        rows = self.read()
        self.assertEqual(len(rows), 2)
        row = rows[0]
        self.assertEqual(row.locator["row_identity"], {"rowid": 1})
        self.assertEqual(row.locator["identity_kind"], "rowid")
        fields = {item.field_path: item for item in row.fields}
        self.assertEqual(fields["declared_integer"].value, "not-an-integer")
        self.assertEqual(fields["declared_integer"].context["declared_type"], "INTEGER")
        self.assertEqual(fields["declared_integer"].context["storage_class"], "text")
        self.assertEqual(fields["raw"].value, b"\x00\xff")
        self.assertEqual(fields["optional"].value_state, "null")
        self.assertEqual(rows[1].fields[1].value, 2**63-1)
        self.assertEqual(rows[1].fields[3].value, "")
        self.assertNotIn("byte_offset", fields["raw"].locator)

    def test_query_parameters_duplicate_projection_names_and_explicit_identity(self):
        rows = self.read({"table": "records", "query": "SELECT id, raw AS item, optional AS item FROM records WHERE id=:id",
                          "params": {"id": 1}, "identity_columns": ("id",)})
        self.assertEqual(rows[0].locator["row_identity"], {"id": 1})
        self.assertEqual([item.occurrence for item in rows[0].fields], [0, 0, 1])
        self.assertIsNone(rows[0].fields[1].context["declared_type"])

    def test_without_rowid_uses_actual_composite_primary_key(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TABLE keyed(a TEXT,b INTEGER,value TEXT,PRIMARY KEY(a,b)) WITHOUT ROWID")
            db.execute("INSERT INTO keyed VALUES('key',7,'raw')")
            db.commit()
        rows = self.read({"table": "keyed", "columns": ("value",)})
        self.assertEqual(rows[0].locator["row_identity"], {"a": "key", "b": 7})
        self.assertEqual(rows[0].locator["identity_kind"], "primary_key")
        self.assertEqual(tuple(field.field_path for field in rows[0].fields), ("value",))

    def test_empty_query_is_normal_zero_records(self):
        self.assertEqual(self.read({"query": "SELECT id FROM records WHERE 0"}), [])

    def test_writes_attach_pragma_functions_and_multiple_statements_are_blocked(self):
        original = self.path.read_bytes()
        for query in ("DELETE FROM records", "DROP TABLE records", "PRAGMA user_version=8",
                      "ATTACH DATABASE ':memory:' AS other", "SELECT load_extension('missing')",
                      "SELECT id FROM records; DELETE FROM records"):
            with self.subTest(query=query), self.assertRaises(ParserError):
                self.read({"query": query})
        self.assertEqual(self.path.read_bytes(), original)

    def test_invalid_sqlite_and_ambiguous_query_identity_are_diagnostics(self):
        with self.assertRaises(ParserError):
            self.read({"query": "SELECT id AS repeated,id AS repeated FROM records", "identity_columns": ("repeated",)})
        self.path.write_bytes(b"not a sqlite database")
        with self.assertRaises(ParserError) as caught:
            self.read()
        self.assertEqual(caught.exception.diagnostic.code, "SQLITE_READ_FAILED")

    def test_unreadable_text_is_retained_as_field_failure(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE records SET optional=CAST(x'ff' AS TEXT) WHERE id=1")
            db.commit()
        rows = self.read()
        field = rows[0].fields[3]
        self.assertEqual(field.value_state, "unreadable")
        self.assertEqual(field.context["raw_value_hex"], "ff")
        self.assertEqual(rows[0].fields[0].value, 1)

    def test_wal_snapshot_includes_committed_rows_without_changing_originals(self):
        writer = sqlite3.connect(self.path)
        self.addCleanup(writer.close)
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("INSERT INTO records VALUES(3,33,x'aa','wal-only')")
        writer.commit()
        wal, shm = Path(str(self.path) + "-wal"), Path(str(self.path) + "-shm")
        paths = (self.path, wal, shm)
        before = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}
        source = ReaderSource(self.path, companions={"wal": wal, "shm": shm},
                              companion_refs={"wal": "wal-file-id", "shm": "shm-file-id"})
        rows = self.read(source=source)
        self.assertEqual([row.fields[0].value for row in rows], [1, 2, 3])
        self.assertTrue(rows[0].locator["companions"]["wal"]["included_in_snapshot"])
        self.assertEqual(rows[0].locator["companions"]["wal"]["file_ref"], "wal-file-id")
        self.assertEqual(rows[0].locator["companions"]["wal"]["page_use"], "not_independently_measured")
        after = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}
        self.assertEqual(before, after)

    def test_registered_unavailable_wal_fails_instead_of_reading_an_incomplete_snapshot(self):
        source = ReaderSource(self.path, companion_states={"wal": "registered-but-unavailable"})
        with self.assertRaises(ParserError) as caught:
            self.read(source=source)
        self.assertEqual(caught.exception.diagnostic.code, "INPUT_NOT_FOUND")

    def test_unregistered_wal_allows_a_main_database_snapshot(self):
        source = ReaderSource(self.path, companion_states={"wal": "not-registered"})
        rows = self.read(source=source)
        self.assertEqual(rows[0].locator["companions"]["wal"]["availability"], "not-registered")
        self.assertFalse(rows[0].locator["companions"]["wal"]["provided"])

    def test_unavailable_shm_does_not_block_a_main_database_snapshot(self):
        source = ReaderSource(self.path, companion_states={"shm": "registered-but-unavailable"})
        rows = self.read(source=source)
        self.assertEqual(rows[0].locator["companions"]["shm"]["availability"], "registered-but-unavailable")
        self.assertFalse(rows[0].locator["companions"]["shm"]["provided"])

    def test_generator_close_removes_scratch_and_releases_connection(self):
        created = []
        real_temporary = tempfile.TemporaryDirectory
        def track(*args, **kwargs):
            temporary = real_temporary(*args, **kwargs)
            created.append(Path(temporary.name))
            return temporary
        with patch("cerberus_engine.parsing.readers.sqlite_reader.TemporaryDirectory", track):
            iterator = SqliteReader().read_source(ReaderSource(self.path), {"table": "records"})
            next(iterator)
            self.assertTrue(created[0].is_dir())
            iterator.close()
            self.assertFalse(created[0].exists())

    def test_cancellation_closes_sqlite_resources(self):
        cancelled = False
        def check():
            if cancelled:
                raise fail("PARSE_CANCELLED", "Cancelled.")
        iterator = SqliteReader().read_source(ReaderSource(self.path, check_cancel=check), {"table": "records"})
        next(iterator)
        cancelled = True
        with self.assertRaises(ParserError) as caught:
            next(iterator)
        self.assertEqual(caught.exception.diagnostic.code, "PARSE_CANCELLED")
        self.path.unlink()

    def test_query_progress_handler_can_cancel_before_the_first_row(self):
        checks = 0
        def check():
            nonlocal checks
            checks += 1
            if checks >= 20:
                raise fail("PARSE_CANCELLED", "Cancelled.")
        source = ReaderSource(self.path, check_cancel=check)
        query = ("WITH RECURSIVE sequence(x) AS (VALUES(1) UNION ALL "
                 "SELECT x+1 FROM sequence WHERE x<1000000) SELECT sum(x) AS total FROM sequence")
        with self.assertRaises(ParserError) as caught:
            self.read({"query": query}, source=source)
        self.assertEqual(caught.exception.diagnostic.code, "PARSE_CANCELLED")

    def test_empty_projection_names_preserve_the_original_name(self):
        rows = self.read({"query": 'SELECT id AS "" FROM records'})
        self.assertEqual(rows[0].fields[0].context["original_column_name"], "")
        self.assertEqual(rows[0].fields[0].value, 1)


if __name__ == "__main__":
    unittest.main()
