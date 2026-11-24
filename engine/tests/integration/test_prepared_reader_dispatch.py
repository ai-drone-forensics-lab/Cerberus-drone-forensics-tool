"""Exercise shared readers through the documented prepared-input boundary."""

from contextlib import closing, contextmanager
from dataclasses import dataclass, FrozenInstanceError
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
from typing import Any
import unittest
from uuid import UUID, uuid4

from cerberus_engine.parsing.handoff import run_prepared_input
from cerberus_engine.plugin_runtime import PluginRegistry
from cerberus_engine.plugin_runtime.contracts import ExtractionDefinition, PluginSpec


MIGRATION = Path(__file__).resolve().parents[3] / "database/evidence/migrations/0001_init.sql"
NOW = "2026-11-24T00:00:00Z"


@dataclass(frozen=True)
class PreparedFile:
    file_entry_id: UUID
    file_role: str
    original_path: str
    access_state: str
    is_required: bool
    work_path: Path | None
    content_hash_snapshot: str | None
    original_locator: dict[str, Any]
    size_bytes: int | None
    format_check: dict[str, Any] | None


@dataclass(frozen=True)
class PreparedTarget:
    target_id: UUID
    case_id: UUID
    input_source_id: UUID
    profile_key: str
    profile_version: str
    data_format: str
    format_version: str | None
    files: tuple[PreparedFile, ...]
    source_platform: str | None
    acquisition_source: str | None
    acquired_at: str | None
    manufacturer: str | None
    device_model: str | None
    source_kind: str
    original_uri: str
    decision_source: str
    decision_basis: str
    source_metadata: dict[str, Any]
    decision_detail: dict[str, Any]


@dataclass(frozen=True)
class PreparedInput:
    case_id: UUID
    input_source_id: UUID
    database_path: Path
    workspace_path: Path
    targets: tuple[PreparedTarget, ...]


class PreparedReaderDispatchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.database = self.root / "evidence.sqlite3"
        self.case_id, self.input_id = uuid4(), uuid4()
        self.registry = PluginRegistry()
        self.source_metadata = {"input_role": "aircraft", "input_format": "fs"}
        with self.connection() as db:
            db.executescript(MIGRATION.read_text(encoding="utf-8"))
            db.execute(
                """INSERT INTO investigation_case
                   (case_id,case_name,case_number,case_status,workspace_uri,opened_at)
                   VALUES (?,'Prepared reader fixture',?,'OPEN',?,?)""",
                (self.case_id.bytes, self.case_id.hex, self.root.as_uri(), NOW),
            )
            db.execute(
                """INSERT INTO input_source
                   (input_source_id,case_id,source_kind,original_uri,source_platform,
                    acquisition_source,source_metadata)
                   VALUES (?,?,'FS_FOLDER',?,'aircraft','synthetic integration test',?)""",
                (self.input_id.bytes, self.case_id.bytes, self.workspace.as_uri(),
                 json.dumps(self.source_metadata)),
            )

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.database)
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def rows(self, statement, parameters=()):
        with self.connection() as db:
            return db.execute(statement, parameters).fetchall()

    def register(self, name, payload, reader_id, options):
        path = self.workspace / name
        path.write_bytes(payload)
        digest = hashlib.sha256(payload).hexdigest()
        file_id, target_id = uuid4(), uuid4()
        profile = "synthetic.prepared.aircraft." + name.replace(".", "_").replace("-", "_")
        self.registry.register(PluginSpec(
            plugin_id=profile,
            plugin_version="1",
            profile_key=profile,
            profile_version="1",
            parser_ruleset_version="generic-reader-test-v1",
            output_contract_version="cerberus-parsed-record-draft-v1",
            extractions=(ExtractionDefinition("primary", reader_id, "generic_sample", options),),
        ))
        locator = {
            "sequence": len(self.registry.available()), "parent_sequence": None,
            "original_path": "evidence/" + name, "archive_member_index": None,
            "modified_at": NOW, "link_target": None,
            "metadata": {"modified_at_source": "local_filesystem"}, "error": None,
        }
        with self.connection() as db:
            db.execute(
                """INSERT INTO file_entry
                   (file_entry_id,input_source_id,entry_type,logical_path,vfs_path_spec,
                    size_bytes,sha256,hash_status,access_state,discovered_at)
                   VALUES (?,?,'file',?,?,?,?,'COMPUTED','READY',?)""",
                (file_id.bytes, self.input_id.bytes, locator["original_path"],
                 json.dumps({**locator, "work_relative_path": name}), len(payload), digest, NOW),
            )
            db.execute(
                """INSERT INTO parsing_target
                   (target_id,case_id,manufacturer,device_model,data_format,profile_key,
                    profile_version,decision_source,decision_basis,target_fingerprint,
                    target_status,created_at)
                   VALUES (?,?,'SYNTHETIC','reader-fixture',?,?,'1','TEST',
                           'synthetic fixture',?,'READY',?)""",
                (target_id.bytes, self.case_id.bytes, reader_id.removesuffix("-v1"),
                 profile, target_id.hex, NOW),
            )
            db.execute(
                """INSERT INTO target_file
                   (target_file_id,target_id,file_entry_id,file_role,is_required,content_hash_snapshot)
                   VALUES (?,?,?,'primary',1,?)""",
                (uuid4().bytes, target_id.bytes, file_id.bytes, digest),
            )
        return PreparedTarget(
            target_id, self.case_id, self.input_id, profile, "1",
            reader_id.removesuffix("-v1"), None,
            (PreparedFile(file_id, "primary", locator["original_path"], "READY", True,
                          path, digest, locator, len(payload), None),),
            "aircraft", "synthetic integration test", None, "SYNTHETIC", "reader-fixture",
            "FS_FOLDER", self.workspace.as_uri(), "TEST", "synthetic fixture",
            self.source_metadata.copy(), {},
        )

    def prepared(self, *targets):
        return PreparedInput(self.case_id, self.input_id, self.database, self.workspace, targets)

    def sqlite_bytes(self):
        path = self.root / "original.sqlite3"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE samples (number INTEGER PRIMARY KEY,payload BLOB)")
            db.executemany("INSERT INTO samples VALUES (?,?)", ((1, b"\x00raw"), (2, None)))
        return path.read_bytes()

    def test_supplied_targets_dispatch_csv_json_sqlite_and_preserve_raw_records(self):
        csv = self.register("samples.csv", b'number;label\n001;"alpha\nbeta"\n0;gamma\n',
                            "csv-v1", {"delimiter": ";"})
        structured = self.register(
            "samples.json", b'{"items":[{"number":7,"enabled":true},{"number":0,"enabled":false,"label":null}]}',
            "json-v1", {"path": "/items", "iterate": True,
                        "fields": ("/number", "/enabled", "/label")},
        )
        sqlite = self.register("samples.sqlite3", self.sqlite_bytes(), "sqlite-v1", {
            "query": "SELECT number,payload FROM samples ORDER BY number DESC",
            "identity_columns": ("number",),
        })
        unused = self.register("not-selected.json", b'{"number":99}', "json-v1", {})
        records = []
        outcomes = run_prepared_input(self.prepared(csv, structured, sqlite), self.registry, records.append)
        self.assertEqual([outcome.result.status for outcome in outcomes], ["SUCCEEDED"] * 3)
        self.assertEqual(len(records), 6)
        self.assertEqual(self.rows("SELECT target_id,parse_status,parsed_record_count FROM parse_run ORDER BY target_id"),
                         sorted((target.target_id.bytes, "SUCCEEDED", 2) for target in (csv, structured, sqlite)))
        self.assertEqual(self.rows("SELECT COUNT(*) FROM parse_run WHERE target_id=?", (unused.target_id.bytes,)), [(0,)])

        by_target = {target.target_id: [r for r in records if r.target_id == target.target_id]
                     for target in (csv, structured, sqlite)}
        first_csv, second_csv = by_target[csv.target_id]
        self.assertEqual([field.value for field in first_csv.fields], ["001", "alpha\nbeta"])
        self.assertEqual(first_csv.fields[0].data_type, "string")
        self.assertEqual((first_csv.locator["line_start"], first_csv.locator["line_end"]), (2, 3))
        self.assertEqual(second_csv.locator["line_start"], 4)
        self.assertEqual(first_csv.fields[1].locator["column_index"], 1)

        second_json = by_target[structured.target_id][1]
        fields = {field.field_path: field for field in second_json.fields}
        self.assertEqual((fields["/items/1/number"].value, fields["/items/1/number"].data_type), (0, "integer"))
        self.assertIs(fields["/items/1/enabled"].value, False)
        self.assertEqual(fields["/items/1/enabled"].data_type, "bool")
        self.assertEqual(fields["/items/1/label"].value_state, "null")
        self.assertEqual(by_target[structured.target_id][0].fields[-1].value_state, "absent")
        self.assertEqual(second_json.locator["path"], "/items/1")
        self.assertEqual(second_json.parent_locator["path"], "/items")

        first_sql, second_sql = by_target[sqlite.target_id]
        self.assertEqual(first_sql.locator["row_identity"], {"number": 2})
        self.assertEqual(first_sql.fields[1].value_state, "null")
        self.assertEqual((second_sql.fields[1].value, second_sql.fields[1].data_type), (b"\x00raw", "blob"))
        for target in (csv, structured, sqlite):
            source = target.files[0]
            self.assertEqual(hashlib.sha256(source.work_path.read_bytes()).hexdigest(), source.content_hash_snapshot)
            for record in by_target[target.target_id]:
                self.assertEqual(record.input_source_id, self.input_id)
                self.assertEqual(record.file_ref, source.file_entry_id)
                self.assertEqual(dict(record.context["original_file_locator"]), source.original_locator)
                self.assertNotIn("work_relative_path", record.context["original_file_locator"])
                with self.assertRaises(TypeError):
                    record.context["original_file_locator"]["metadata"]["changed"] = True
                with self.assertRaises(FrozenInstanceError):
                    record.target_id = uuid4()
                with self.assertRaises(FrozenInstanceError):
                    record.fields[0].value = "changed"
        self.assertEqual(self.rows("PRAGMA integrity_check"), [("ok",)])
        self.assertEqual(self.rows("PRAGMA foreign_key_check"), [])

    def test_empty_query_creates_successful_zero_record_attempt(self):
        target = self.register("empty.sqlite3", self.sqlite_bytes(), "sqlite-v1", {
            "query": "SELECT number FROM samples WHERE number<0", "identity_columns": ("number",),
        })
        records = []
        outcome, = run_prepared_input(self.prepared(target), self.registry, records.append)
        self.assertEqual(outcome.result.status, "SUCCEEDED")
        self.assertEqual(outcome.result.produced_record_count, 0)
        self.assertEqual(records, [])
        self.assertEqual(self.rows("SELECT parse_status,parsed_record_count FROM parse_run"), [("SUCCEEDED", 0)])

    def test_none_or_empty_prepared_input_does_not_start_other_ready_targets(self):
        self.register("ready.csv", b"number\n1\n", "csv-v1", {})
        self.assertEqual(run_prepared_input(None, self.registry, None), ())
        self.assertEqual(run_prepared_input(self.prepared(), self.registry, lambda _: None), ())
        self.assertEqual(self.rows("SELECT COUNT(*) FROM parse_run"), [(0,)])
