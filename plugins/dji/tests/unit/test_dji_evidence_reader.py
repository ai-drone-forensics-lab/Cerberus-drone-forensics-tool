"""Evidence DB target selection is shared by aircraft models and read-only."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from uuid import UUID, uuid4

from plugins.dji.evidence import read_ready_target, read_ready_targets


_MIGRATION = (Path(__file__).resolve().parents[4]
              / "database/evidence/migrations/0001_init.sql")
_DIGEST = "a" * 64
_STAMP = "2026-11-26T00:00:00Z"


def _case(db: sqlite3.Connection, root: Path) -> UUID:
    case = uuid4()
    db.execute(
        "INSERT INTO investigation_case "
        "(case_id,case_name,case_number,case_status,workspace_uri,opened_at) "
        "VALUES (?,?,?,?,?,?)",
        (case.bytes, "DJI", str(case), "OPEN", root.as_uri(), _STAMP))
    return case


def _input(db: sqlite3.Connection, case: UUID, platform: str = "aircraft") -> UUID:
    source = uuid4()
    db.execute(
        "INSERT INTO input_source "
        "(input_source_id,case_id,source_kind,original_uri,source_platform) "
        "VALUES (?,?,?,?,?)",
        (source.bytes, case.bytes, "FS_FOLDER", "file:///acquired", platform))
    return source


def _file(db: sqlite3.Connection, source: UUID, name: str) -> UUID:
    file_id = uuid4()
    db.execute(
        "INSERT INTO file_entry "
        "(file_entry_id,input_source_id,entry_type,logical_path,vfs_path_spec,"
        "size_bytes,sha256,hash_status,access_state,discovered_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (file_id.bytes, source.bytes, "file", name,
         json.dumps({"work_relative_path": name}), 12, _DIGEST,
         "COMPUTED", "READY", _STAMP))
    return file_id


def _target(db: sqlite3.Connection, case: UUID, model: str,
            file_id: UUID, *, status: str = "READY",
            role: str = "representative") -> UUID:
    target = uuid4()
    db.execute(
        "INSERT INTO parsing_target "
        "(target_id,case_id,manufacturer,device_model,data_format,profile_key,"
        "target_fingerprint,target_status,created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (target.bytes, case.bytes, "DJI", model, "DJI Log v3",
         f"dji.{model}.aircraft", str(target), status, _STAMP))
    db.execute(
        "INSERT INTO target_file "
        "(target_file_id,target_id,file_entry_id,file_role,is_required,content_hash_snapshot) "
        "VALUES (?,?,?,?,?,?)",
        (uuid4().bytes, target.bytes, file_id.bytes, role, 1, _DIGEST))
    return target


class EvidenceTargetReaderTests(unittest.TestCase):
    def test_mixed_models_keep_their_own_target_and_file_ids(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "evidence.db"
            with closing(sqlite3.connect(path)) as db:
                db.executescript(_MIGRATION.read_text(encoding="utf-8"))
                case = _case(db, root)
                source = _input(db, case)
                neo_file = _file(db, source, "flight0152/FLY-0152-01.DAT")
                mavic_file = _file(db, source, "blackbox/FLY056.DAT")
                neo = _target(db, case, "neo", neo_file)
                mavic = _target(db, case, "mavic_air2", mavic_file)
                _target(db, case, "excluded", _file(db, source, "skip.DAT"),
                        status="BLOCKED")
                db.commit()
            selected = read_ready_targets(path, case_id=case)
            self.assertEqual({item.target_id for item in selected}, {neo, mavic})
            self.assertEqual({item.device_model for item in selected}, {"neo", "mavic_air2"})
            one = read_ready_target(path, mavic, case_id=case)
            self.assertEqual(one.files[0].file_entry_id, mavic_file)
            self.assertEqual(one.files[0].input_source_id, source)
            self.assertEqual(one.files[0].role, "representative")
            self.assertEqual(one.files[0].sha256, _DIGEST)
            self.assertEqual(one.files[0].vfs_path_spec["work_relative_path"],
                             "blackbox/FLY056.DAT")
            self.assertEqual(one.workspace_uri, root.as_uri())
            with self.assertRaises(LookupError):
                read_ready_target(path, mavic, case_id=uuid4())

    def test_rejects_file_from_another_case(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "evidence.db"
            with closing(sqlite3.connect(path)) as db:
                db.executescript(_MIGRATION.read_text(encoding="utf-8"))
                case = _case(db, root)
                other = _case(db, root)
                foreign_file = _file(db, _input(db, other), "foreign.DAT")
                target = _target(db, case, "neo", foreign_file)
                db.commit()
            with self.assertRaisesRegex(ValueError, "another case"):
                read_ready_target(path, target)

    def test_rejects_changed_snapshot_hash(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "evidence.db"
            with closing(sqlite3.connect(path)) as db:
                db.executescript(_MIGRATION.read_text(encoding="utf-8"))
                case = _case(db, root)
                file_id = _file(db, _input(db, case), "FLY056.DAT")
                target = _target(db, case, "mavic_air2", file_id)
                db.execute("UPDATE file_entry SET sha256=? WHERE file_entry_id=?",
                           ("b" * 64, file_id.bytes))
                db.commit()
            with self.assertRaisesRegex(ValueError, "snapshot differs"):
                read_ready_target(path, target)


if __name__ == "__main__":
    unittest.main()
