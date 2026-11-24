import hashlib
import io
import json
import sqlite3
import tarfile
import unittest
import warnings
import zipfile
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from filelock import Timeout

from engine.src.cerberus_engine.cases.session import CaseSession
from engine.src.cerberus_engine.evidence.intake import EvidenceInput, open_inputs, preflight_inputs, restore_input


class OpenInputTest(unittest.TestCase):
    def setUp(self):
        temp_dir = TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.root = Path(temp_dir.name)

    def open_case(self, name):
        return self.enterContext(CaseSession(self.root / name, aircraft_model="Hover X1 Pro"))

    def read_inventory(self, result):
        with closing(sqlite3.connect(result.database_path)) as db:
            db.row_factory = sqlite3.Row
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
            tables = db.execute("SELECT name FROM sqlite_schema WHERE type = 'table'").fetchall()
            self.assertEqual({row[0] for row in tables}, {
                "investigation_case", "input_source", "file_entry", "file_relation",
                "parsing_target", "target_file", "parse_run", "audit_event",
            })
            sources = db.execute("SELECT * FROM input_source").fetchall()
            self.assertEqual(len(sources), 1)
            source = sources[0]
            self.assertNotIn("source_md5", source.keys())
            case = db.execute("SELECT * FROM investigation_case").fetchone()
            entries = db.execute("SELECT * FROM file_entry").fetchall()
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(db.execute("SELECT count(*) FROM parse_run").fetchone()[0], 0)
        self.assertEqual(case["evidence_revision"], len(entries))
        if result.status == "SUCCEEDED":
            self.assertRegex(case["inventory_manifest_hash"], r"^[0-9a-fA-F]{64}$")
        self.assertEqual(source["case_id"], case["case_id"])
        self.assertEqual(result.input_source_id.bytes, source["input_source_id"])
        self.assertTrue(
            all(entry["input_source_id"] == source["input_source_id"] for entry in entries)
        )
        return source, entries

    def assert_materialized(self, result, entry, content):
        locator = json.loads(entry["vfs_path_spec"])
        work_file = result.workspace_path / locator["work_relative_path"]
        self.assertTrue(work_file.resolve().is_relative_to(result.workspace_path.resolve()))
        self.assertEqual(work_file.read_bytes(), content)
        self.assertEqual(entry["size_bytes"], len(content))
        self.assertEqual(entry["sha256"], hashlib.sha256(content).hexdigest())
        return work_file

    def test_folder_keeps_directories_and_regular_files(self):
        source_dir = self.root / "source"
        (source_dir / "nested").mkdir(parents=True)
        (source_dir / "empty").mkdir()
        source_file = source_dir / "nested" / "flight.dat"
        payload = b"folder evidence\x00"
        source_file.write_bytes(payload)

        case = self.open_case("folder-case")
        (result,) = open_inputs(case, android=EvidenceInput(source_dir)).evidence

        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual(
            result.database_path,
            self.root / "folder-case" / "evidence" / f"{result.input_source_id}.sqlite3",
        )
        source, inventory = self.read_inventory(result)
        entries = {entry["logical_path"]: entry for entry in inventory}
        self.assertEqual(source["source_kind"], "FS_FOLDER")
        self.assertEqual(json.loads(source["source_metadata"])["user_selected_platform"], "android")
        self.assertIsNone(source["source_platform"])
        self.assertIsNone(source["acquisition_source"])
        self.assertIsNone(source["source_sha256"])
        self.assertEqual(
            entries["nested/flight.dat"]["parent_file_id"], entries["nested"]["file_entry_id"]
        )
        self.assertEqual(entries["empty"]["entry_type"], "directory")
        locator = json.loads(entries["nested/flight.dat"]["vfs_path_spec"])
        self.assertEqual(locator["metadata"]["modified_at_source"], "local_filesystem")
        work_file = self.assert_materialized(result, entries["nested/flight.dat"], payload)
        self.assertFalse(work_file.samefile(source_file))
        self.assertEqual(source_file.read_bytes(), payload)

    def test_single_file_preserves_source_and_file_digests(self):
        source_file = self.root / "FlightRecord.dat"
        payload = b"externally prepared evidence\x00"
        source_file.write_bytes(payload)

        case = self.open_case("file-case")
        (result,) = open_inputs(case, aircraft=EvidenceInput(source_file)).evidence

        self.assertEqual(result.status, "SUCCEEDED")
        source, entries = self.read_inventory(result)
        self.assertEqual(source["source_sha256"], hashlib.sha256(payload).hexdigest())
        entry = next(entry for entry in entries if entry["logical_path"] == source_file.name)
        work_file = self.assert_materialized(result, entry, payload)
        self.assertFalse(work_file.samefile(source_file))

    def test_nested_zip_and_tar_gz_preserve_archive_members(self):
        log_payload = b"nested evidence\x00"
        compressed = io.BytesIO()
        with tarfile.open(fileobj=compressed, mode="w:gz") as tar:
            member = tarfile.TarInfo("logs/track.dat")
            member.size = len(log_payload)
            tar.addfile(member, io.BytesIO(log_payload))
        tar_payload = compressed.getvalue()
        source_file = self.root / "capture.zip"
        with zipfile.ZipFile(source_file, "w") as archive:
            archive.writestr("session/inner.tar.gz", tar_payload)
        source_payload = source_file.read_bytes()

        case = self.open_case("archive-case")
        (result,) = open_inputs(case, aircraft=EvidenceInput(source_file)).evidence

        self.assertEqual(result.status, "SUCCEEDED")
        source, entries = self.read_inventory(result)
        self.assertEqual(source["source_sha256"], hashlib.sha256(source_payload).hexdigest())
        by_hash = {entry["sha256"]: entry for entry in entries if entry["sha256"]}
        outer_entry = by_hash[source["source_sha256"]]
        inner_entry = by_hash[hashlib.sha256(tar_payload).hexdigest()]
        log_entry = by_hash[hashlib.sha256(log_payload).hexdigest()]
        outer_file = self.assert_materialized(result, outer_entry, source_payload)
        inner_file = self.assert_materialized(result, inner_entry, tar_payload)
        log_file = self.assert_materialized(result, log_entry, log_payload)
        self.assertEqual(inner_file, outer_file.with_name("capture.zip.contents") / "session/inner.tar.gz")
        self.assertEqual(log_file, inner_file.with_name("inner.tar.gz.contents") / "logs/track.dat")

        by_id = {entry["file_entry_id"]: entry for entry in entries}
        for member_entry, archive_entry in ((inner_entry, outer_entry), (log_entry, inner_entry)):
            with self.subTest(member=member_entry["logical_path"]):
                parent_id = member_entry["parent_file_id"]
                parents = set()
                while parent_id is not None and parent_id not in parents:
                    parents.add(parent_id)
                    parent_id = by_id[parent_id]["parent_file_id"]
                self.assertIn(archive_entry["file_entry_id"], parents)
                locator = json.loads(member_entry["vfs_path_spec"])
                self.assertIsInstance(locator["archive_member_index"], int)
        self.assertEqual(source_file.read_bytes(), source_payload)

    def test_zip_duplicate_members_and_unsafe_paths_are_preserved_separately(self):
        source_file = self.root / "duplicate.zip"
        first = b"first version"
        second = b"second version"
        with zipfile.ZipFile(source_file, "w") as archive:
            archive.writestr("record.dat", first)
            with warnings.catch_warnings():
                warnings.filterwarnings("ignore", message="Duplicate name:.*", category=UserWarning)
                archive.writestr("record.dat", second)
            archive.writestr("../escape.dat", b"unsafe destination")

        case = self.open_case("duplicate-case")
        (result,) = open_inputs(case, aircraft=EvidenceInput(source_file)).evidence

        self.assertEqual(result.status, "PARTIAL")
        _, entries = self.read_inventory(result)
        duplicates = [entry for entry in entries if entry["logical_path"].endswith("record.dat")]
        self.assertEqual(len(duplicates), 2)
        by_digest = {entry["sha256"]: entry for entry in duplicates}
        first_file = self.assert_materialized(
            result, by_digest[hashlib.sha256(first).hexdigest()], first
        )
        second_file = self.assert_materialized(
            result, by_digest[hashlib.sha256(second).hexdigest()], second
        )
        self.assertFalse(first_file.samefile(second_file))
        self.assertEqual(
            len({json.loads(entry["vfs_path_spec"])["archive_member_index"] for entry in duplicates}), 2
        )
        unsafe_entry = next(entry for entry in entries if "../escape.dat" in entry["logical_path"])
        self.assertFalse(json.loads(unsafe_entry["vfs_path_spec"]).get("work_relative_path"))
        self.assertEqual(list(self.root.rglob("escape.dat")), [])
        with closing(sqlite3.connect(result.database_path)) as db:
            file_id, reason, payload = db.execute(
                """SELECT file_entry_id, reason_code, event_detail FROM audit_event
                   WHERE event_type = 'file_work_path_disambiguated'""",
            ).fetchone()
            (issue,) = db.execute(
                """SELECT event_detail FROM audit_event
                   WHERE event_type = 'input_open_issue' AND file_entry_id = ?""",
                (unsafe_entry["file_entry_id"],),
            ).fetchone()
        self.assertEqual(file_id, by_digest[hashlib.sha256(second).hexdigest()]["file_entry_id"])
        self.assertEqual(reason, "WORK_PATH_COLLISION")
        self.assertEqual(json.loads(payload), {
            "original_path": "record.dat",
            "archive_member_index": 1,
            "conflicting_work_relative_path": first_file.relative_to(result.workspace_path).as_posix(),
            "work_relative_path": second_file.relative_to(result.workspace_path).as_posix(),
        })
        error = json.loads(issue)["error"]
        self.assertEqual(set(error), {"code", "message", "module", "occurred_at", "details"})
        self.assertEqual(error["code"], "INPUT_READ_FAILED")
        self.assertEqual(error["details"]["input_source_id"], str(result.input_source_id))
        self.assertEqual(error["details"]["original_path"], "../escape.dat")

    def test_rejects_case_workspace_inside_source_directory(self):
        source_dir = self.root / "source"
        source_dir.mkdir()
        case_dir = source_dir / "case"

        with self.assertRaises(ValueError):
            with CaseSession(case_dir, aircraft_model="Hover X1 Pro") as case:
                open_inputs(case, aircraft=EvidenceInput(source_dir))

        self.assertEqual(list(case_dir.rglob("*.sqlite3")), [])

    def test_external_workspace_cleanup_preserves_case_and_source(self):
        case_dir = self.root / "case"
        work_root = self.root / "custom-work-root"
        work_root.mkdir()
        sibling = work_root / "keep.txt"
        sibling.write_text("other work", encoding="utf-8")
        source_file = self.root / "flight.dat"
        payload = b"flight evidence"
        source_file.write_bytes(payload)

        with CaseSession(
            case_dir, aircraft_model="Hover X1 Pro", case_name="Flight case", workspace_root=work_root
        ) as case:
            case.activate()
            with self.assertRaises(Timeout), CaseSession(case_dir) as conflicting:
                conflicting.activate()
            (result,) = open_inputs(case, aircraft=EvidenceInput(source_file)).evidence
            self.assertEqual(result.status, "SUCCEEDED")
            workspace = case.workspace_path
            case_id = case.case_id
            self.assertNotEqual(workspace, work_root)
            self.assertTrue(workspace.is_relative_to(work_root))
            self.assertEqual(result.workspace_path, workspace / str(result.input_source_id))
            _, entries = self.read_inventory(result)
            self.assert_materialized(result, entries[0], payload)

        self.assertFalse(workspace.exists())
        self.assertEqual(sibling.read_text(encoding="utf-8"), "other work")
        self.assertEqual(source_file.read_bytes(), payload)
        self.assertTrue(result.database_path.is_file())
        with closing(sqlite3.connect(result.database_path)) as db:
            saved_case = db.execute(
                "SELECT case_id, case_name, workspace_uri, opened_at, closed_at FROM investigation_case"
            ).fetchone()
            self.assertEqual(saved_case[:3], (case_id.bytes, "Flight case", case_dir.as_uri()))
            self.assertIsNone(saved_case[4])
            (detail,) = db.execute(
                "SELECT event_detail FROM audit_event WHERE event_type = 'workspace_closed'"
            ).fetchone()
            event = json.loads(detail)
            self.assertEqual(event["session_workspace_uri"], workspace.as_uri())
            self.assertEqual(event["status"], "DELETED")

        with CaseSession(case_dir) as reopened:
            self.assertEqual(reopened.case_id, case_id)
            self.assertTrue(result.database_path.is_file())
            restored = restore_input(reopened, result.input_source_id)
            self.assertEqual(restored.status, "SUCCEEDED")
            self.assertEqual(restored.input_source_id, result.input_source_id)
            self.assertEqual(restored.database_path, result.database_path)
            self.assertNotEqual(restored.workspace_path, result.workspace_path)
            self.assertTrue(restored.workspace_path.is_relative_to(case_dir))
            _, restored_entries = self.read_inventory(restored)
            self.assertEqual(restored_entries[0]["file_entry_id"], entries[0]["file_entry_id"])
            self.assert_materialized(restored, restored_entries[0], payload)
            repeated = restore_input(reopened, result.input_source_id)
            self.assertEqual(repeated, restored)
            with closing(sqlite3.connect(result.database_path)) as db:
                self.assertEqual(
                    db.execute("SELECT COUNT(*) FROM audit_event WHERE event_type = 'workspace_restored'").fetchone(),
                    (1,),
                )

            second_source = self.root / "second.dat"
            second_source.write_bytes(b"registered on reopen")
            (second,) = open_inputs(reopened, android=EvidenceInput(second_source)).evidence

        for db_path in (result.database_path, second.database_path):
            with closing(sqlite3.connect(db_path)) as db:
                self.assertEqual(
                    db.execute(
                        "SELECT case_id, case_name, workspace_uri, opened_at, closed_at FROM investigation_case"
                    ).fetchone(),
                    saved_case,
                )

    def test_dji_batch_keeps_platform_and_external_flight_record_provenance(self):
        paths = {}
        payloads = {}
        for platform in ("aircraft", "android", "ios"):
            path = self.root / f"{platform}.zip"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("log.dat", platform.encode("ascii"))
            paths[platform] = path
            payloads[platform] = path.read_bytes()

        external_path = self.root / "FlightRecord.decrypted"
        external_payload = b"external decoded record"
        external_path.write_bytes(external_payload)
        case_dir = self.root / "dji-case"
        with CaseSession(case_dir, aircraft_model="DJI Neo") as case:
            batch = open_inputs(
                case,
                aircraft=EvidenceInput(paths["aircraft"]),
                android=EvidenceInput(paths["android"]),
                ios=EvidenceInput(paths["ios"]),
                dji_flight_record=EvidenceInput(
                    external_path,
                    source_platform="android",
                    external_processing="decrypted_binary",
                    original_input_role="android",
                    original_file_path="log.dat",
                    original_relation_basis="Operator matched the Android export to the decrypted file.",
                    acquisition_source="Examiner's decrypted copy",
                    acquired_at="2026-11-23T01:23:45Z",
                ),
            )
            self.assertEqual(batch.missing_inputs, ())
            results = batch.evidence
            self.assertEqual(len(results), 4)
            self.assertEqual(len({result.input_source_id for result in results}), 4)
            self.assertEqual(len({result.database_path for result in results}), 4)
            self.assertEqual(len({result.workspace_path for result in results}), 4)
            preflight = {source.role: source for source in batch.preflight.sources}
            self.assertTrue(preflight["android"].missing_acquisition_source)
            self.assertFalse(preflight["dji_flight_record"].missing_acquisition_source)
            sources = {}
            metadata = {}
            source_ids = {}
            for result in results:
                self.assertEqual(result.status, "SUCCEEDED")
                source, _ = self.read_inventory(result)
                self.assertEqual(source["case_id"], case.case_id.bytes)
                detail = json.loads(source["source_metadata"])
                self.assertEqual(detail["aircraft_model"], "DJI Neo")
                sources[detail["input_role"]] = source
                metadata[detail["input_role"]] = detail
                source_ids[detail["input_role"]] = result.input_source_id
            self.assertEqual(set(sources), {"aircraft", "android", "ios", "dji_flight_record"})
            for platform, path in paths.items():
                self.assertEqual(metadata[platform]["user_selected_platform"], platform)
                self.assertIsNone(sources[platform]["source_platform"])
                self.assertIsNone(sources[platform]["acquisition_source"])
                self.assertEqual(sources[platform]["original_uri"], path.as_uri())
                self.assertEqual(
                    sources[platform]["source_sha256"],
                    hashlib.sha256(payloads[platform]).hexdigest(),
                )
            external = sources["dji_flight_record"]
            self.assertEqual(metadata["dji_flight_record"]["user_selected_platform"], "android")
            self.assertIsNone(external["source_platform"])
            self.assertEqual(external["original_uri"], external_path.as_uri())
            self.assertEqual(external["source_sha256"], hashlib.sha256(external_payload).hexdigest())
            self.assertEqual(external["acquired_at"], "2026-11-23T01:23:45Z")
            self.assertEqual(external["acquisition_source"], "Examiner's decrypted copy")
            self.assertEqual(metadata["dji_flight_record"]["external_processing"], "decrypted_binary")
            self.assertEqual(
                metadata["dji_flight_record"]["original_evidence_id"], str(source_ids["android"])
            )
            android = next(result for result in results if result.input_role == "android")
            flight_record = next(result for result in results if result.input_role == "dji_flight_record")
            with closing(sqlite3.connect(android.database_path)) as db:
                original_file_id = db.execute("SELECT file_entry_id FROM file_entry WHERE logical_path = 'log.dat'").fetchone()[0]
            with closing(sqlite3.connect(flight_record.database_path)) as db:
                (derived_file_id,) = db.execute(
                    "SELECT file_entry_id FROM file_entry WHERE logical_path = ?", (external_path.name,),
                ).fetchone()
                [(linked_file_id, detail)] = db.execute(
                    "SELECT file_entry_id, event_detail FROM audit_event WHERE event_type = 'original_file_linked'"
                ).fetchall()
                self.assertEqual(linked_file_id, derived_file_id)
                self.assertEqual(json.loads(detail), {
                    "original_input_source_id": str(android.input_source_id),
                    "original_file_entry_id": str(UUID(bytes=original_file_id)),
                    "relation_type": "decrypted_binary",
                    "basis": "Operator matched the Android export to the decrypted file.",
                })

    def test_dji_batch_reports_absent_optional_flight_record(self):
        source_file = self.root / "capture.zip"
        with zipfile.ZipFile(source_file, "w") as archive:
            archive.writestr("log.dat", "flight evidence")

        with CaseSession(self.root / "dji-case", aircraft_model="DJI Neo") as case:
            batch = open_inputs(case, aircraft=EvidenceInput(source_file))

        self.assertEqual(batch.missing_inputs, ("dji_flight_record",))
        self.assertEqual(len(batch.evidence), 1)
        self.assertEqual(batch.evidence[0].status, "SUCCEEDED")

    def test_non_dji_case_rejects_external_dji_flight_record(self):
        source_file = self.root / "flight.dat"
        source_file.write_bytes(b"flight evidence")
        case = self.open_case("non-dji-case")

        with self.assertRaises(ValueError):
            open_inputs(
                case,
                dji_flight_record=EvidenceInput(source_file, external_processing="decrypted_binary"),
            )

    def test_rejects_invalid_acquisition_date_before_creating_case(self):
        source_file = self.root / "flight.dat"
        source_file.write_bytes(b"flight evidence")
        case_dir = self.root / "invalid-date-case"
        item = EvidenceInput(source_file, acquired_at="2026-11-31T01:23:45Z")

        for operation in (preflight_inputs, open_inputs):
            with self.subTest(operation=operation.__name__):
                with CaseSession(case_dir, aircraft_model="Hover X1 Pro") as case:
                    with self.assertRaises(ValueError):
                        operation(case, aircraft=item)
                self.assertFalse(case_dir.exists())


if __name__ == "__main__":
    unittest.main()
