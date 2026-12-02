"""NEO session selection, transactional registration, and registered execution."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from uuid import UUID, uuid4

from plugins.dji.evidence import (read_ready_target, register_aircraft_targets,
                                  run_aircraft_evidence_input)
from plugins.dji.tests.unit.test_dji_neo_aircraft import _osd_dat


_MIGRATION = (Path(__file__).resolve().parents[4]
              / "database/evidence/migrations/0001_init.sql")
_STAMP = "2026-11-26T00:00:00Z"


def _inventory(root: Path, *, source_name: str = "DJINEO"):
    workspace = root / "work"
    workspace.mkdir()
    evidence = root / "evidence.sqlite3"
    case_id, input_id = uuid4(), uuid4()
    with closing(sqlite3.connect(evidence)) as db:
        db.executescript(_MIGRATION.read_text(encoding="utf-8"))
        db.execute(
            """INSERT INTO investigation_case
               (case_id,case_name,case_number,case_status,workspace_uri,opened_at)
               VALUES (?,?,?,?,?,?)""",
            (case_id.bytes, "NEO", str(case_id), "OPEN", root.as_uri(), _STAMP))
        db.execute(
            """INSERT INTO input_source
               (input_source_id,case_id,source_kind,original_uri,source_metadata)
               VALUES (?,?,?,?,?)""",
            (input_id.bytes, case_id.bytes, "FS_FOLDER", root.as_uri(),
             json.dumps({"input_role": "aircraft", "aircraft_model": "DJI NEO",
                         "display_name": source_name})))
        db.commit()
    return evidence, workspace, input_id


def _add(evidence: Path, workspace: Path, input_id: UUID, name: str,
         content: bytes) -> UUID:
    path = workspace.joinpath(*name.split("/"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    file_id = uuid4()
    with closing(sqlite3.connect(evidence)) as db:
        db.execute(
            """INSERT INTO file_entry
               (file_entry_id,input_source_id,entry_type,logical_path,vfs_path_spec,
                size_bytes,sha256,hash_status,access_state,discovered_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (file_id.bytes, input_id.bytes, "file", name,
             json.dumps({"work_relative_path": name}), len(content),
             hashlib.sha256(content).hexdigest(), "COMPUTED", "READY", _STAMP))
        db.commit()
    return file_id


class NeoEvidenceRegistrationTests(unittest.TestCase):
    def test_registers_each_session_and_every_dat_segment_once(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            evidence, workspace, input_id = _inventory(root)
            dat = _osd_dat()
            first = _add(evidence, workspace, input_id,
                         "blackbox/flight0152/flyctrl/FLY-0152-01.DAT", dat)
            second = _add(evidence, workspace, input_id,
                          "blackbox/flight0152/flyctrl/FLY-0152-02.DAT", dat)
            _add(evidence, workspace, input_id,
                 "blackbox/flight0152/camera/log/cam.log", b"camera\n")
            _add(evidence, workspace, input_id,
                 "blackbox/flight0152/system/system.log", b"system\n")
            _add(evidence, workspace, input_id,
                 "blackbox/flight0152/dji_perception/1/focus_track.log", b"focus\n")
            _add(evidence, workspace, input_id,
                 "blackbox/flight0152/dji_perception/1/target_manager.log", b"target\n")
            _add(evidence, workspace, input_id,
                 "blackbox/flight0147/flyctrl/FLY-0147-02.DAT", dat)
            _add(evidence, workspace, input_id,
                 "unrelated/FLY-0999-01.DAT", dat)
            ids = register_aircraft_targets(evidence, input_id, model="neo",
                                            workspace_root=workspace)
            self.assertEqual(len(ids), 2)
            targets = [read_ready_target(evidence, target_id) for target_id in ids]
            selected = next(target for target in targets if len(target.files) == 6)
            self.assertEqual({member.file_entry_id for member in selected.files
                              if member.role in {"representative", "dat"}}, {first, second})
            self.assertEqual({member.role for member in selected.files},
                             {"representative", "dat", "cam_log", "system_log",
                              "focus_track_log", "target_manager_log"})
            self.assertEqual(register_aircraft_targets(
                evidence, input_id, model="neo", workspace_root=workspace), ids)
            with closing(sqlite3.connect(evidence)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM parsing_target").fetchone()[0], 2)
                self.assertEqual(db.execute("SELECT count(*) FROM target_file").fetchone()[0], 7)
                self.assertEqual(db.execute("SELECT count(*) FROM audit_event").fetchone()[0], 2)
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_session_root_and_registered_runner(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            evidence, workspace, input_id = _inventory(root, source_name="flight0147")
            dat_id = _add(evidence, workspace, input_id,
                          "flyctrl/FLY-0147-02.DAT", _osd_dat())
            _add(evidence, workspace, input_id, "system/system.log", b"system\n")
            results = run_aircraft_evidence_input(
                evidence, input_id, model="neo", workspace_root=workspace,
                jsonl_dir=root / "jsonl", common_db_path=root / "common.db")
            self.assertEqual(len(results), 1)
            self.assertGreater(results[0].record_count, 0)
            self.assertTrue(results[0].jsonl_path.is_file())
            target = read_ready_target(evidence, results[0].target_id)
            self.assertIn(dat_id, {item.file_entry_id for item in target.files})
            with closing(sqlite3.connect(evidence)) as db:
                self.assertEqual(db.execute("SELECT parse_status FROM parse_run").fetchone()[0],
                                 "SUCCEEDED")
            with closing(sqlite3.connect(root / "common.db")) as db:
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(db.execute("SELECT count(*) FROM source_record").fetchone()[0],
                                 results[0].record_count)

    def test_invalid_dat_header_rolls_back_registration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            evidence, workspace, input_id = _inventory(root, source_name="flight0153")
            _add(evidence, workspace, input_id, "flyctrl/FLY-0153-01.DAT", b"wrong header")
            with self.assertRaisesRegex(ValueError, "header is invalid"):
                register_aircraft_targets(evidence, input_id, model="neo",
                                          workspace_root=workspace)
            with closing(sqlite3.connect(evidence)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM parsing_target").fetchone()[0], 0)
                self.assertEqual(db.execute("SELECT count(*) FROM target_file").fetchone()[0], 0)

    def test_mismatched_flight_number_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            evidence, workspace, input_id = _inventory(root)
            _add(evidence, workspace, input_id,
                 "blackbox/flight0152/flyctrl/FLY-0153-01.DAT", _osd_dat())
            with self.assertRaisesRegex(ValueError, "disagrees with directory"):
                register_aircraft_targets(evidence, input_id, model="neo",
                                          workspace_root=workspace)

    def test_unreadable_optional_log_does_not_block_dat(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            evidence, workspace, input_id = _inventory(root, source_name="flight0153")
            _add(evidence, workspace, input_id, "flyctrl/FLY-0153-01.DAT", _osd_dat())
            log_id = _add(evidence, workspace, input_id, "system/system.log", b"system\n")
            with closing(sqlite3.connect(evidence)) as db:
                db.execute("UPDATE file_entry SET hash_status='FAILED',access_state='ERROR' "
                           "WHERE file_entry_id=?", (log_id.bytes,))
                db.commit()
            (target_id,) = register_aircraft_targets(
                evidence, input_id, model="neo", workspace_root=workspace)
            self.assertEqual([item.role for item in read_ready_target(evidence, target_id).files],
                             ["representative"])
            with closing(sqlite3.connect(evidence)) as db:
                basis = json.loads(db.execute("SELECT decision_basis FROM parsing_target").fetchone()[0])
                self.assertEqual(basis["excluded_companions"], ["system/system.log"])

    def test_no_dat_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            evidence, workspace, input_id = _inventory(root, source_name="flight0153")
            _add(evidence, workspace, input_id, "system/system.log", b"system\n")
            with self.assertRaisesRegex(LookupError, "no NEO DAT session"):
                register_aircraft_targets(evidence, input_id, model="neo",
                                          workspace_root=workspace)


if __name__ == "__main__":
    unittest.main()
