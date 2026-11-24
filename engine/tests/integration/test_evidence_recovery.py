import hashlib
import io
import json
import sqlite3
import subprocess
import sys
import tarfile
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent

from engine.src.cerberus_engine.cases.session import CaseSession
from engine.src.cerberus_engine.evidence.intake import EvidenceInput, open_inputs, restore_input


REPO_ROOT = Path(__file__).resolve().parents[3]
MODEL = "Hover X1 Pro"
PAYLOAD = b"valid member payload"


class EvidenceRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.case_dir = self.root / "case"

    def corrupt_tar(self):
        source = self.root / "flight.tar"
        with tarfile.open(source, "w", format=tarfile.USTAR_FORMAT) as archive:
            for name in ("first.dat", "second.dat"):
                member = tarfile.TarInfo(name)
                member.size = len(PAYLOAD)
                archive.addfile(member, io.BytesIO(PAYLOAD))
        with source.open("r+b") as stream:
        # Corrupt the second header after the first member's padded data block.
            stream.seek(2 * tarfile.BLOCKSIZE)
            stream.write(b"x" * tarfile.BLOCKSIZE)
        return source

    def member_record(self, database):
        with closing(sqlite3.connect(database)) as db:
            return db.execute(
                """SELECT file_entry_id, sha256, vfs_path_spec
                   FROM file_entry WHERE logical_path = 'first.dat'"""
            ).fetchone()

    def test_corrupt_later_tar_header_keeps_valid_member_without_sealing_inventory(self):
        source = self.corrupt_tar()
        with CaseSession(self.case_dir, aircraft_model=MODEL) as case:
            (result,) = open_inputs(case, aircraft=EvidenceInput(source)).evidence

            self.assertEqual(result.status, "PARTIAL")
            self.assertIsNone(result.inventory_manifest_hash)
            self.assertEqual(result.entry_count, 2)
            self.assertEqual(result.issue_count, 1)
            with closing(sqlite3.connect(result.database_path)) as db:
                (manifest_hash,) = db.execute("SELECT inventory_manifest_hash FROM investigation_case").fetchone()
                self.assertIsNone(manifest_hash)
                (detail,) = db.execute(
                    "SELECT event_detail FROM audit_event WHERE event_type = 'input_open_issue'"
                ).fetchone()
                self.assertIn("TAR header", json.loads(detail)["detail"])

            _, sha256, locator = self.member_record(result.database_path)
            self.assertEqual(sha256, hashlib.sha256(PAYLOAD).hexdigest())
            work_file = result.workspace_path / json.loads(locator)["work_relative_path"]
            self.assertEqual(work_file.read_bytes(), PAYLOAD)

    def test_restoring_partial_tar_keeps_member_identity_and_bytes(self):
        source = self.corrupt_tar()
        with CaseSession(self.case_dir, aircraft_model=MODEL) as case:
            (original,) = open_inputs(case, aircraft=EvidenceInput(source)).evidence
            original_member = self.member_record(original.database_path)
        self.assertFalse(original.workspace_path.exists())

        with CaseSession(self.case_dir) as case:
            restored = restore_input(case, original.input_source_id)

            self.assertEqual(restored.status, "PARTIAL")
            self.assertIsNone(restored.inventory_manifest_hash)
            self.assertEqual(restored.input_source_id, original.input_source_id)
            self.assertEqual(restored.database_path, original.database_path)
            self.assertNotEqual(restored.workspace_path, original.workspace_path)
            file_id, sha256, locator = self.member_record(restored.database_path)
            self.assertEqual((file_id, sha256), original_member[:2])
            work_file = restored.workspace_path / json.loads(locator)["work_relative_path"]
            self.assertEqual(work_file.read_bytes(), PAYLOAD)

    def test_reopening_after_abrupt_exit_recovers_workspace_and_records_cleanup(self):
        source = self.root / "flight.dat"
        source.write_bytes(PAYLOAD)
        child_code = dedent("""\
            import json
            import os
            import sys
            from pathlib import Path

            from engine.src.cerberus_engine.cases.session import CaseSession
            from engine.src.cerberus_engine.evidence.intake import EvidenceInput, open_inputs

            with CaseSession(Path(sys.argv[1]), aircraft_model=sys.argv[3]) as case:
                (result,) = open_inputs(case, aircraft=EvidenceInput(Path(sys.argv[2]))).evidence
                print(json.dumps([str(case.workspace_path), str(result.database_path)]), flush=True)
                os._exit(17)
            """)
        child = subprocess.run(
            [sys.executable, "-B", "-c", child_code, str(self.case_dir), str(source), MODEL],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(child.returncode, 17, child.stderr)
        abandoned_workspace, database = map(Path, json.loads(child.stdout))
        self.assertTrue(abandoned_workspace.is_dir())
        with closing(sqlite3.connect(database)) as db:
            self.assertEqual(
                db.execute("SELECT workspace_uri, closed_at FROM investigation_case").fetchone(),
                (self.case_dir.as_uri(), None),
            )
            self.assertIsNone(db.execute(
                "SELECT 1 FROM audit_event WHERE event_type = 'workspace_closed'"
            ).fetchone())

        with CaseSession(self.case_dir) as case:
            case.activate()
            self.assertEqual(case.cleanup_issues, ())
        self.assertFalse(abandoned_workspace.exists())
        self.assertEqual(source.read_bytes(), PAYLOAD)
        with closing(sqlite3.connect(database)) as db:
            self.assertEqual(
                db.execute("SELECT workspace_uri, closed_at FROM investigation_case").fetchone(),
                (self.case_dir.as_uri(), None),
            )
            events = db.execute(
                "SELECT event_detail FROM audit_event WHERE event_type = 'workspace_closed'"
            ).fetchall()
            self.assertEqual(len(events), 1)
            detail = json.loads(events[0][0])
            self.assertEqual(detail["status"], "DELETED")
            self.assertEqual(detail["session_workspace_uri"], abandoned_workspace.as_uri())

    def test_restoring_legacy_workspace_fields_keeps_evidence_identity(self):
        source = self.root / "flight.dat"
        source.write_bytes(PAYLOAD)
        with CaseSession(self.case_dir, aircraft_model=MODEL) as case:
            (registered,) = open_inputs(case, aircraft=EvidenceInput(source)).evidence

        case_config = self.case_dir / "case.json"
        settings = json.loads(case_config.read_text(encoding="utf-8"))
        settings.pop("opened_at", None)
        case_config.write_text(json.dumps(settings), encoding="utf-8")
        with closing(sqlite3.connect(registered.database_path)) as db, db:
            (opened_at,) = db.execute("SELECT opened_at FROM investigation_case").fetchone()
            original_source = db.execute(
                "SELECT input_source_id, original_uri, source_sha256 FROM input_source"
            ).fetchone()
            original_entry = db.execute("SELECT file_entry_id, sha256 FROM file_entry").fetchone()
            db.execute(
                "UPDATE investigation_case SET workspace_uri = ?, closed_at = opened_at",
                (registered.workspace_path.as_uri(),),
            )

        with CaseSession(self.case_dir) as case:
            restored = restore_input(case, registered.input_source_id)
            self.assertEqual(restored.input_source_id, registered.input_source_id)
            self.assertEqual(restored.inventory_manifest_hash, registered.inventory_manifest_hash)
            with closing(sqlite3.connect(restored.database_path)) as db:
                self.assertEqual(
                    db.execute(
                        "SELECT workspace_uri, opened_at, closed_at FROM investigation_case"
                    ).fetchone(),
                    (self.case_dir.as_uri(), opened_at, None),
                )
                self.assertEqual(
                    db.execute("SELECT input_source_id, original_uri, source_sha256 FROM input_source").fetchone(),
                    original_source,
                )
                file_id, sha256, locator = db.execute(
                    "SELECT file_entry_id, sha256, vfs_path_spec FROM file_entry"
                ).fetchone()
                self.assertEqual((file_id, sha256), original_entry)
            work_file = restored.workspace_path / json.loads(locator)["work_relative_path"]
            self.assertEqual(work_file.read_bytes(), PAYLOAD)

    def test_registering_new_case_inside_source_does_not_write_to_source(self):
        source_dir = self.root / "source"
        source_dir.mkdir()
        source_file = source_dir / "flight.dat"
        source_file.write_bytes(PAYLOAD)
        nested_case = source_dir / "case"

        with CaseSession(nested_case, aircraft_model=MODEL) as case:
            with self.assertRaises(ValueError):
                open_inputs(case, aircraft=EvidenceInput(source_dir))

        self.assertFalse(nested_case.exists())
        self.assertEqual(list(source_dir.iterdir()), [source_file])
        self.assertEqual(source_file.read_bytes(), PAYLOAD)


if __name__ == "__main__":
    unittest.main()
