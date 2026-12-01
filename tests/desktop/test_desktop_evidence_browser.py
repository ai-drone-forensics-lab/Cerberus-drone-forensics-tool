"""Retention tests use only already materialized files and a synthetic inventory."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
from uuid import uuid4
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"eng"))
from desktop_evidence_browser import retain


class BrowserRetention(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.work=self.root/"work";self.work.mkdir()
        self.case=SimpleNamespace(case_dir=self.root,workspace_path=self.work)

    def source(self,key,content=b"prepared bytes",relative="archive.zip.contents/folder/member.txt"):
        identifier=uuid4();file_id=uuid4();directory=self.work/str(identifier);directory.mkdir()
        member=directory/relative
        if ".." not in Path(relative).parts: member.parent.mkdir(parents=True,exist_ok=True);member.write_bytes(content)
        database=self.root/(str(identifier)+".sqlite3")
        with closing(sqlite3.connect(database)) as db,db:
            db.execute("CREATE TABLE file_entry(file_entry_id BLOB,input_source_id BLOB,parent_file_id BLOB,logical_path TEXT,entry_type TEXT,size_bytes INTEGER,vfs_path_spec TEXT,access_state TEXT)")
            db.execute("INSERT INTO file_entry VALUES(?,?,NULL,?,?,?,?,?)",(file_id.bytes,identifier.bytes,"folder/member.txt","file",len(content),json.dumps({"work_relative_path":relative,"sequence":1}),"READY"))
        return SimpleNamespace(input_source_id=identifier,input_role="aircraft",desktop_key=key,database_path=database),member

    def test_retained_bytes_survive_engine_workspace_cleanup(self):
        source,member=self.source("aircraft")
        original=hashlib.sha256(member.read_bytes()).digest();index=retain(self.case,[source])
        shutil.rmtree(self.work)
        with closing(sqlite3.connect(index)) as db:
            key,display,cached=db.execute("SELECT root_key,display_path,relative_file FROM entry").fetchone()
        self.assertEqual(key,"aircraft");self.assertEqual(display,"aircraft/folder/member.txt")
        self.assertEqual(hashlib.sha256((index.parent/cached).read_bytes()).digest(),original)
        self.assertFalse((index.parent/"index.pending.sqlite3").exists())

    def test_non_ntfs_fallback_moves_without_copying_or_unpacking(self):
        source,member=self.source("aircraft-sd")
        with patch("desktop_evidence_browser.os.link",side_effect=OSError("not supported")):
            index=retain(self.case,[source])
        self.assertFalse(member.exists())
        with closing(sqlite3.connect(index)) as db: cached=db.execute("SELECT relative_file FROM entry").fetchone()[0]
        self.assertEqual((index.parent/cached).read_bytes(),b"prepared bytes")

    def test_same_member_name_in_two_sources_keeps_identity(self):
        aircraft,_=self.source("aircraft",b"aircraft");sd,_=self.source("aircraft-sd",b"sd")
        index=retain(self.case,[aircraft,sd])
        with closing(sqlite3.connect(index)) as db: rows=db.execute("SELECT input_id,root_key,relative_file FROM entry").fetchall()
        self.assertEqual(len({r[0] for r in rows}),2)
        self.assertEqual({key:(index.parent/cache).read_bytes() for _,key,cache in rows},{"aircraft":b"aircraft","aircraft-sd":b"sd"})

    def test_traversal_never_retains_an_unregistered_outside_file(self):
        source,_=self.source("aircraft",relative="../../outside.txt")
        outside=self.root/"outside.txt";outside.write_bytes(b"outside")
        index=retain(self.case,[source])
        with closing(sqlite3.connect(index)) as db: self.assertIsNone(db.execute("SELECT relative_file FROM entry").fetchone()[0])
        self.assertEqual(outside.read_bytes(),b"outside")

    def test_legacy_dji_app_inventory_keeps_existing_physical_binding(self):
        source,member=self.source("android")
        with closing(sqlite3.connect(source.database_path)) as db,db:
            db.execute("UPDATE file_entry SET vfs_path_spec=?",(json.dumps({"source_relative_path":"member.txt"}),))
        index=retain(self.case,[source])
        with closing(sqlite3.connect(index)) as db:self.assertEqual(db.execute("SELECT count(*) FROM entry").fetchone()[0],0)
        self.assertEqual(member.read_bytes(),b"prepared bytes")


if __name__=="__main__":unittest.main()
