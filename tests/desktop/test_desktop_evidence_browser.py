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
from desktop_evidence_browser import retain, relative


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

    def test_colon_names_and_archive_dot_keep_original_hierarchy(self):
        source,member=self.source("android",b"original text")
        container,dot,folder=uuid4(),uuid4(),uuid4()
        with closing(sqlite3.connect(source.database_path)) as db,db:
            original=db.execute("SELECT file_entry_id FROM file_entry").fetchone()[0]
            db.execute("UPDATE file_entry SET parent_file_id=?,logical_path=?",(folder.bytes,"opt/bluetooth/AA:BB:CC:DD:EE:FF/settings"))
            for identifier,parent,path,kind in [(container,None,"rootfs.cpio","file"),(dot,container.bytes,".","directory"),(folder,dot.bytes,"opt/bluetooth/AA:BB:CC:DD:EE:FF","directory")]:
                db.execute("INSERT INTO file_entry VALUES(?,?,?,?,?,NULL,'{}','READY')",(identifier.bytes,source.input_source_id.bytes,parent,path,kind))
        before=hashlib.sha256(source.database_path.read_bytes()).digest()
        index=retain(self.case,[source])
        with closing(sqlite3.connect(index)) as db:
            rows=db.execute("SELECT display_path,relative_file,status FROM entry").fetchall()
        paths={r[0] for r in rows}
        expected="android/rootfs.cpio/opt/bluetooth/AA:BB:CC:DD:EE:FF/settings"
        self.assertIn(expected,paths)
        self.assertIn("android/rootfs.cpio/opt/bluetooth/AA:BB:CC:DD:EE:FF",paths)
        self.assertEqual(len(rows),3)
        cached=next(cache for path,cache,state in rows if path==expected)
        self.assertEqual((index.parent/cached).read_bytes(),b"original text")
        self.assertFalse(any("판독 불가" in path for path in paths))
        self.assertEqual(hashlib.sha256(source.database_path.read_bytes()).digest(),before)

    def test_display_paths_do_not_relax_working_path_checks(self):
        for path in ["opt/bluetooth/AA:BB/settings","Documents/calibration_13:47:05.txt"]:
            self.assertEqual(str(relative(path,display=True)),path)
            with self.assertRaises(ValueError):relative(path)
        for path in ["../outside","/absolute"]:
            with self.assertRaises(ValueError):relative(path,display=True)
        self.assertEqual(str(relative(".",display=True)),".")


if __name__=="__main__":unittest.main()
