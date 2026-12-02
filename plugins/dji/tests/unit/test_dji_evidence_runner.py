"""Registered Evidence aircraft targets run through v4 JSONL to COMMON DB."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import struct
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from uuid import UUID, uuid4

from plugins.dji.evidence import run_registered_aircraft_target
from plugins.dji.tests.unit.test_dji_mavic_aircraft import _frame
from plugins.dji.tests.unit.test_dji_neo_aircraft import _osd_dat


_MIGRATION = (Path(__file__).resolve().parents[4]
              / "database/evidence/migrations/0001_init.sql")
_STAMP = "2026-11-26T00:00:00Z"


def _registered(db: sqlite3.Connection, workspace: Path, name: str,
                content: bytes, input_id: UUID, target_id: UUID,
                role: str) -> UUID:
    path = workspace / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()
    file_id = uuid4()
    db.execute(
        """INSERT INTO file_entry
           (file_entry_id,input_source_id,entry_type,logical_path,vfs_path_spec,
            size_bytes,sha256,hash_status,access_state,discovered_at)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (file_id.bytes, input_id.bytes, "file", f"blackbox/{name}",
         json.dumps({"work_relative_path": name}), len(content), digest,
         "COMPUTED", "READY", _STAMP),
    )
    db.execute(
        """INSERT INTO target_file
           (target_file_id,target_id,file_entry_id,file_role,is_required,
            content_hash_snapshot) VALUES (?,?,?,?,?,?)""",
        (uuid4().bytes, target_id.bytes, file_id.bytes, role, 1, digest),
    )
    return file_id


def _target(db: sqlite3.Connection, case: UUID, model: str) -> UUID:
    target = uuid4()
    db.execute(
        """INSERT INTO parsing_target
           (target_id,case_id,manufacturer,device_model,data_format,profile_key,
            target_fingerprint,target_status,created_at)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (target.bytes, case.bytes, "DJI",
         "DJI NEO" if model == "neo" else "DJI Mavic Air 2",
         "DJI Log v3", f"dji.{model}.aircraft", str(target), "READY", _STAMP),
    )
    return target


def _evidence(root: Path, case_id: UUID | None = None) -> tuple[Path, Path, UUID, UUID, UUID, UUID]:
    workspace = root / "work"
    workspace.mkdir()
    db_path = root / "evidence.db"
    case, input_id, neo, mavic = case_id or uuid4(), uuid4(), uuid4(), uuid4()
    with closing(sqlite3.connect(db_path)) as db:
        db.executescript(_MIGRATION.read_text(encoding="utf-8"))
        db.execute(
            """INSERT INTO investigation_case
               (case_id,case_name,case_number,case_status,workspace_uri,opened_at)
               VALUES (?,?,?,?,?,?)""",
            (case.bytes, "DJI", str(case), "OPEN", root.as_uri(), _STAMP),
        )
        db.execute(
            """INSERT INTO input_source
               (input_source_id,case_id,source_kind,original_uri,source_platform)
               VALUES (?,?,?,?,?)""",
            (input_id.bytes, case.bytes, "FS_FOLDER", root.as_uri(), "aircraft"),
        )
        # The real inventory records the work-copy URI in its audit detail.
        db.execute(
            """INSERT INTO audit_event
               (audit_event_id,case_id,event_type,event_detail,occurred_at)
               VALUES (?,?,?,?,?)""",
            (uuid4().bytes, case.bytes, "input_open_finished",
             json.dumps({"status": "SUCCEEDED", "workspace_uri": workspace.as_uri()}),
             _STAMP),
        )
        neo = _target(db, case, "neo")
        mavic = _target(db, case, "mavic_air2")
        neo_file = _registered(db, workspace, "FLY-0152-01.DAT",
                               _osd_dat(), input_id, neo, "representative")
        header = b"DJI_LOG_V3 BUILD " + bytes(256 - len(b"DJI_LOG_V3 BUILD "))
        gps = struct.pack("<II", 20261126, 123456) + bytes(64)
        _registered(db, workspace, "FLY056.DAT", header + _frame(2096, gps),
                    input_id, mavic, "representative")
        _registered(db, workspace, "info.json",
                    b'{"common":{"production_sn":"MAVIC-EVIDENCE"}}',
                    input_id, mavic, "info")
        db.commit()
    return db_path, workspace, case, neo, mavic, neo_file


class EvidenceAircraftRunnerTests(unittest.TestCase):
    def test_mixed_targets_run_to_one_common_db_with_actual_evidence_ids(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            evidence, _, case, neo, mavic, _ = _evidence(root)
            common = root / "common.db"
            neo_result = run_registered_aircraft_target(
                evidence, neo, jsonl_path=root / "neo.jsonl", common_db_path=common)
            mavic_result = run_registered_aircraft_target(
                evidence, mavic, jsonl_path=root / "mavic.jsonl", common_db_path=common)
            self.assertGreater(neo_result.record_count, 0)
            self.assertEqual(mavic_result.record_count, 2)
            self.assertEqual(neo_result.model, "neo")
            self.assertEqual(mavic_result.model, "mavic_air2")
            with closing(sqlite3.connect(evidence)) as db:
                runs = db.execute(
                    "SELECT parse_run_id,parse_status,parsed_record_count FROM parse_run"
                ).fetchall()
                self.assertEqual({row[1] for row in runs}, {"SUCCEEDED"})
                self.assertEqual({UUID(bytes=row[0]) for row in runs},
                                 {neo_result.parse_run_id, mavic_result.parse_run_id})
                self.assertEqual(db.execute(
                    "SELECT parser_version FROM parse_run WHERE parse_run_id=?",
                    (mavic_result.parse_run_id.bytes,)).fetchone()[0],
            __import__('plugins.dji.mavic_air2.aircraft.records',fromlist=['PARSER_VERSION']).PARSER_VERSION)
                self.assertEqual(db.execute(
                    "SELECT count(*) FROM audit_event WHERE event_type='parse_finished'"
                ).fetchone()[0], 2)
            with closing(sqlite3.connect(common)) as db:
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(db.execute("SELECT count(*) FROM common_run").fetchone()[0], 2)
                self.assertEqual({row[0] for row in db.execute("SELECT plugin_id FROM common_run")},
                                 {"dji.neo.aircraft", "dji.mavic_air2.aircraft"})
                self.assertEqual({UUID(bytes=row[0]) for row in db.execute(
                    "SELECT DISTINCT case_ref FROM common_run")}, {case})

    def test_source_hash_change_marks_parse_run_failed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            evidence, workspace, _, _, mavic, _ = _evidence(root)
            path = workspace / "FLY056.DAT"
            content = bytearray(path.read_bytes())
            content[-1] ^= 1
            path.write_bytes(content)
            with self.assertRaisesRegex(Exception, "hash mismatch"):
                run_registered_aircraft_target(
                    evidence, mavic, jsonl_path=root / "out.jsonl",
                    common_db_path=root / "common.db")
            with closing(sqlite3.connect(evidence)) as db:
                self.assertEqual(db.execute(
                    "SELECT parse_status FROM parse_run").fetchone()[0], "FAILED")

    def test_work_relative_path_cannot_escape_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            evidence, _, _, neo, _, neo_file = _evidence(root)
            with closing(sqlite3.connect(evidence)) as db:
                db.execute("UPDATE file_entry SET vfs_path_spec=? WHERE file_entry_id=?",
                           (json.dumps({"work_relative_path": "../outside.DAT"}),
                            neo_file.bytes))
                db.commit()
            with self.assertRaisesRegex(ValueError, "escapes workspace"):
                run_registered_aircraft_target(
                    evidence, neo, jsonl_path=root / "out.jsonl",
                    common_db_path=root / "common.db")
            with closing(sqlite3.connect(evidence)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM parse_run").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
