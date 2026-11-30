"""Mavic sortie manifest selection and automatic Evidence registration."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from plugins.dji.evidence import (read_ready_target, register_aircraft_targets,
                                  run_aircraft_evidence_input)
from plugins.dji.tests.unit.test_dji_evidence_registration import _add, _inventory
from plugins.dji.tests.unit.test_dji_mavic_aircraft import _frame


def _mavic_input(root: Path):
    evidence, workspace, input_id = _inventory(root)
    with closing(sqlite3.connect(evidence)) as db:
        db.execute("UPDATE input_source SET source_metadata=? WHERE input_source_id=?",
                   (json.dumps({"input_role": "aircraft", "aircraft_model": "DJI Mavic Air 2"}),
                    input_id.bytes))
        db.commit()
    return evidence, workspace, input_id


def _dat() -> bytes:
    header = b"DJI_LOG_V3 BUILD "
    return header + bytes(256 - len(header)) + _frame(9999, b"unknown")


class MavicRegistrationTests(unittest.TestCase):
    def test_manifest_links_only_its_sortie_and_registration_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            evidence, workspace, input_id = _mavic_input(root)
            first = _add(evidence, workspace, input_id,
                         "blackbox/flyctrl/FLY056.DAT", _dat())
            second = _add(evidence, workspace, input_id,
                          "blackbox/flyctrl/FLY057.DAT", _dat())
            manifest = {"log": [{"sortie_path": {
                "flyctrl": ["/blackbox/flyctrl/FLY056.DAT"],
                "navigation": ["/blackbox/navigation/55/"],
                "perception": ["/blackbox/dji_perception/55/"],
            }}], "common": {"production_sn": "MAVIC-01"}}
            _add(evidence, workspace, input_id, "blackbox/info/info005.json",
                 json.dumps(manifest).encode())
            _add(evidence, workspace, input_id,
                 "blackbox/navigation/55/navi_config.vc", b"declaration\n")
            _add(evidence, workspace, input_id,
                 "blackbox/navigation/55/target_manager.log", b"event\n")
            _add(evidence, workspace, input_id,
                 "blackbox/dji_perception/55/vio_pose.log", b"")
            _add(evidence, workspace, input_id,
                 "blackbox/navigation/56/target_manager.log", b"other sortie\n")
            _add(evidence, workspace, input_id,
                 "blackbox/system/system.log.1", b"global\n")

            ids = register_aircraft_targets(evidence, input_id, model="mavic_air2",
                                            workspace_root=workspace)
            self.assertEqual(len(ids), 2)
            targets = [read_ready_target(evidence, target_id) for target_id in ids]
            selected = next(target for target in targets
                            if first in {member.file_entry_id for member in target.files})
            self.assertEqual({member.role for member in selected.files},
                             {"representative", "info", "navi_config", "target_manager",
                              "vio_pose"})
            other = next(target for target in targets
                         if second in {member.file_entry_id for member in target.files})
            self.assertEqual([member.role for member in other.files], ["representative"])
            self.assertEqual(register_aircraft_targets(
                evidence, input_id, model="mavic_air2", workspace_root=workspace), ids)
            with closing(sqlite3.connect(evidence)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM parsing_target").fetchone()[0], 2)
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_automatic_registration_reaches_common_db(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            evidence, workspace, input_id = _mavic_input(root)
            _add(evidence, workspace, input_id, "blackbox/flyctrl/FLY056.DAT", _dat())
            results = run_aircraft_evidence_input(
                evidence, input_id, model="mavic_air2", workspace_root=workspace,
                jsonl_dir=root / "jsonl", common_db_path=root / "common.db")
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0].record_count, 0)
            summaries = list((root / "jsonl").rglob("dji_mavic_air2_parser_summary.json"))
            self.assertEqual(len(summaries), 1)
            summary = json.loads(summaries[0].read_text(encoding="utf-8"))
            self.assertEqual(summary["status"], "completed")
            self.assertEqual(summary["files"][0]["unsupported_types"], [{
                "type_namespace": "dji.dat", "type_id": "9999",
                "frame_count": 1, "total_bytes": len(_frame(9999, b"unknown"))}])
            with closing(sqlite3.connect(root / "common.db")) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM source_record").fetchone()[0], 0)
                # No output records means no COMMON run; the parse summary
                # remains the completion evidence for this unsupported-only input.
                self.assertEqual(db.execute("SELECT count(*) FROM common_run").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
