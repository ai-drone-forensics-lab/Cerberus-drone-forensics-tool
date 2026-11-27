"""Map real prepared Evidence rows through the HOVER parser and bundle writer."""

from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import plistlib
import sqlite3
import tempfile
from types import SimpleNamespace as DTO
import unittest
from uuid import uuid4

from cerberus_engine.mapping.runtime import map_prepared_input
from cerberus_engine.mapping.validation import validate_jsonl
from cerberus_engine.plugin_runtime import PluginRegistry
from plugins.hover_x1_pro.mapping import MAPPING_VERSION, PARSER_BUNDLE_VERSION, map_record
from plugins.hover_x1_pro.plugin import get_plugins


ROOT = Path(__file__).resolve().parents[3]
MIGRATION = ROOT / "database/evidence/migrations/0001_init.sql"
NOW = "2026-11-25T00:00:00Z"


class HoverMappingPipelineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.database = self.root / "evidence.sqlite3"
        self.case, self.input = uuid4(), uuid4()
        self.registry = PluginRegistry()
        for profile in get_plugins():
            self.registry.register(profile)
        with self.connection() as db:
            db.executescript(MIGRATION.read_text(encoding="utf-8"))
            db.execute("""INSERT INTO investigation_case
                (case_id,case_name,case_number,case_status,workspace_uri,opened_at)
                VALUES (?,'HOVER mapping fixture',?,'OPEN',?,?)""",
                       (self.case.bytes, self.case.hex, self.root.as_uri(), NOW))
            db.execute("""INSERT INTO input_source
                (input_source_id,case_id,source_kind,original_uri,source_platform,source_metadata)
                VALUES (?,?,'FS_FOLDER',?,'ios',?)""",
                       (self.input.bytes, self.case.bytes, self.workspace.as_uri(),
                        json.dumps({"input_role": "ios", "input_format": "fs"})))

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.database)
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def register(self, profile, payload, *, status="READY", original_path=None):
        file, target = uuid4(), uuid4()
        work_path = self.workspace / (file.hex + ".bin")
        work_path.write_bytes(payload)
        digest = hashlib.sha256(payload).hexdigest()
        logical = "Library/" + file.hex + "." + ("log" if profile == "app_log" else "plist")
        locator = {"original_path": original_path or logical, "metadata": {"fixture": "synthetic"}}
        profile_id = "hover.x1_pro.ios." + profile
        data_format = "text" if profile == "app_log" else "plist"
        with self.connection() as db:
            db.execute("""INSERT INTO file_entry
                (file_entry_id,input_source_id,entry_type,logical_path,vfs_path_spec,size_bytes,
                 sha256,hash_status,access_state,discovered_at)
                VALUES (?,?,'file',?,?,?,?,'COMPUTED','READY',?)""",
                       (file.bytes, self.input.bytes, logical, json.dumps(locator), len(payload), digest, NOW))
            db.execute("""INSERT INTO parsing_target
                (target_id,case_id,manufacturer,device_model,data_format,profile_key,profile_version,
                 decision_source,decision_basis,target_fingerprint,target_status,created_at)
                VALUES (?,?,'Hover','Hover X1 Pro',?,?,'1','TEST','synthetic fixture',?,?,?)""",
                       (target.bytes, self.case.bytes, data_format, profile_id, target.hex, status, NOW))
            db.execute("""INSERT INTO target_file
                (target_file_id,target_id,file_entry_id,file_role,is_required,content_hash_snapshot)
                VALUES (?,?,?,'primary',1,?)""", (uuid4().bytes, target.bytes, file.bytes, digest))
        member = DTO(file_entry_id=file, file_role="primary", is_required=True, work_path=work_path,
                     content_hash_snapshot=digest, original_path=locator["original_path"],
                     original_locator=locator, size_bytes=len(payload), access_state="READY", format_check=None)
        return DTO(target_id=target, case_id=self.case, input_source_id=self.input, profile_key=profile_id,
                   profile_version="1", data_format=data_format, format_version=None, files=(member,))

    def run_mapping(self, *targets):
        prepared = DTO(case_id=self.case, input_source_id=self.input, database_path=self.database,
                       workspace_path=self.workspace, targets=targets)
        return map_prepared_input(prepared, self.registry, self.root / "mapped", map_record,
                                  mapping_version=MAPPING_VERSION, parser_version=PARSER_BUNDLE_VERSION,
                                  manufacturer="Hover", platform="ios")

    def parse_runs(self):
        with self.connection() as db:
            return db.execute("SELECT hex(parse_run_id),parse_status,parsed_record_count FROM parse_run").fetchall()

    @staticmethod
    def rows(result):
        return [json.loads(line) for line in result["mapped_path"].read_text(encoding="utf-8").splitlines()]

    def test_actual_evidence_to_hover_mapping_keeps_parent_and_source_scope(self):
        body = ("12:00:00.123 INFO ble <H130PBFlightRealtimeLog 0xa>: {timestamp:0 boot_timestamp:0 "
                "realtime_info{timestamp:0 position_e{type:POSITION_TYPE_GPS x:37.1 y:127.2 z:0} motors_rpm:0}}\n")
        target = self.register("app_log", body.encode(), original_path="image:/private/raw/logs/flight.log")
        result = self.run_mapping(target)
        outcome, = result["outcomes"]
        self.assertEqual(outcome.result.status, "SUCCEEDED", outcome.result.diagnostics)
        self.assertTrue(outcome.result.persistence_confirmed)
        self.assertEqual(result["manifest"]["status"], "completed")
        rows = self.rows(result)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1]["record_ref"]["parent_record_id"], rows[0]["record_ref"]["record_id"])
        self.assertTrue(all(row["normalization"] is None for row in rows))
        observed = {item["common_field"]: item for item in rows[1]["observations"]}
        self.assertEqual(observed["raw_latitude"]["raw_value"], 37.1)
        self.assertEqual(observed["raw_longitude"]["raw_value"], 127.2)
        self.assertEqual(observed["motor_rpm"]["raw_value"], 0)
        self.assertEqual(observed["raw_latitude"]["mapping_condition_id"], "x1_pro.ios.app_log.H130PBFlightRealtimeLog")
        self.assertEqual(rows[0]["parser_version"], PARSER_BUNDLE_VERSION)
        self.assertEqual(validate_jsonl(result["mapped_path"])["record_count"], 2)
        index = [json.loads(line) for line in result["source_index_path"].read_text().splitlines()]
        self.assertEqual({entry["target_id"] for entry in index}, {target.target_id.hex})
        self.assertEqual({entry["parse_run_id"] for entry in index}, {outcome.result.parse_run_id.hex})
        for row in rows:
            self.assertEqual(row["record_ref"]["source"]["source_file"], outcome.target.members[0].source_file)
            context = next(item["value"] for item in row["parsed_snapshot"]["context_inputs"] if item.get("name") == "parser_context")
            self.assertEqual(context["original_file_locator"]["original_path"], target.files[0].original_path)
        self.assertEqual(self.parse_runs(), [(outcome.result.parse_run_id.hex.upper(), "SUCCEEDED", 2)])

    def test_failed_source_retains_locator_diagnostic_and_successful_independent_mapping(self):
        raw = b'{"email":'
        target = self.register("preferences", plistlib.dumps({"UserInfoModel": raw,
                                                              "loginAccount": "kept@example.invalid"}))
        independent = self.register("container_metadata", plistlib.dumps({"MCMMetadataIdentifier": "com.zerozerorobotics.hover"}))
        result = self.run_mapping(target, independent)
        outcome, successful = result["outcomes"]
        self.assertEqual(outcome.result.status, "FAILED")
        self.assertEqual(successful.result.status, "SUCCEEDED")
        self.assertEqual(result["manifest"]["status"], "incomplete")
        rows = self.rows(result)
        self.assertEqual(len(rows), outcome.result.produced_record_count + successful.result.produced_record_count)
        failed_count = outcome.result.produced_record_count
        target_manifest = result["manifest"]["targets"][0]
        self.assertEqual((target_manifest["status"], target_manifest["records"]), ("failed", failed_count))
        self.assertEqual((target_manifest["record_seq_first"], target_manifest["record_seq_last"]), (0, failed_count - 1))
        fields = [field for row in rows for field in row["parsed_snapshot"]["fields"]]
        self.assertNotIn("UserInfoModel", {field["field_path"] for field in fields})
        self.assertNotIn("binary_base64", json.dumps(rows))
        self.assertNotIn("embedded_source_value", json.dumps(rows))
        unreadable = next(field for field in fields if field["field_path"] == "UserInfoModel.email")
        self.assertEqual(unreadable["field_status"], "error")
        self.assertNotIn("value", unreadable)
        self.assertTrue(unreadable["error_refs"])
        self.assertEqual(next(field["value"] for field in fields if field["field_path"] == "loginAccount"), "kept@example.invalid")
        self.assertTrue(any(item["common_field"] == "app_id" and item["raw_value"] == "com.zerozerorobotics.hover"
                            for row in rows for item in row["observations"]))
        self.assertCountEqual([row[1:] for row in self.parse_runs()], [("FAILED", failed_count), ("SUCCEEDED", 1)])

    def test_blocked_registered_target_has_no_attempt_and_incomplete_zero_row_bundle(self):
        target = self.register("preferences", plistlib.dumps({"loginAccount": "not-read"}), status="BLOCKED")
        result = self.run_mapping(target)
        self.assertEqual(self.parse_runs(), [])
        self.assertEqual(self.rows(result), [])
        manifest = result["manifest"]
        self.assertEqual(manifest["status"], "incomplete")
        item, = manifest["targets"]
        self.assertEqual((item["status"], item["reason"], item["records"]), ("skipped", "TARGET_BLOCKED", 0))
        self.assertIsNone(item["parse_run_id"])
        self.assertIsNone(item["record_seq_first"])

    def test_changed_work_bytes_fail_before_attempt_without_claiming_completed(self):
        target = self.register("preferences", plistlib.dumps({"loginAccount": "original"}))
        data = target.files[0].work_path.read_bytes()
        target.files[0].work_path.write_bytes(data.replace(b"original", b"modified"))
        result = self.run_mapping(target)
        self.assertEqual(self.parse_runs(), [])
        self.assertEqual(self.rows(result), [])
        manifest = result["manifest"]
        self.assertEqual(manifest["status"], "incomplete")
        item, = manifest["targets"]
        self.assertEqual(item["status"], "failed")
        self.assertEqual(item["error"]["code"], "INPUT_HASH_MISMATCH")
        self.assertIsNone(item["parse_run_id"])

    def test_missing_registered_platform_uses_verified_profile_and_records_resolution(self):
        target = self.register("container_metadata", plistlib.dumps({"MCMMetadataIdentifier": "com.zerozerorobotics.hover"}))
        with self.connection() as db:
            db.execute("UPDATE input_source SET source_platform=NULL")
        result = self.run_mapping(target)
        row, = self.rows(result)
        self.assertEqual(row["platform"], "ios")
        self.assertEqual(result["manifest"]["status"], "completed")
        index = json.loads(result["source_index_path"].read_text())
        self.assertIsNone(index["registered_source_platform"])
        self.assertEqual(index["execution"]["profile_id"], "hover.x1_pro.ios.container_metadata")
        context = row["parsed_snapshot"]["context_inputs"]
        self.assertIn("platform", json.dumps(context))

    def test_original_vfs_surrogateescape_is_json_escaped_without_losing_source_name(self):
        original = "image:/raw-\udcff.plist"
        target = self.register("container_metadata", plistlib.dumps({"MCMMetadataIdentifier": "com.zerozerorobotics.hover"}),
                               original_path=original)
        result = self.run_mapping(target)
        data = result["mapped_path"].read_bytes()
        data.decode("utf-8", errors="strict")
        row, = self.rows(result)
        context = next(item["value"] for item in row["parsed_snapshot"]["context_inputs"] if item.get("name") == "parser_context")
        self.assertEqual(context["original_file_locator"]["original_path"], original)
        self.assertEqual(result["manifest"]["status"], "completed")


if __name__ == "__main__":
    unittest.main()
