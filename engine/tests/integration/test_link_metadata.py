"""Parse registered symbolic-link metadata without opening a content file."""

from contextlib import closing
from dataclasses import replace
import importlib.util
import json
from pathlib import Path
import sqlite3
import stat
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from cerberus_engine.parsing.errors import ParserError
from cerberus_engine.parsing.handoff import run_prepared_input
from cerberus_engine.parsing.models import ParsedField, ReadRecord
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.parsing.service import ParserService
from cerberus_engine.persistence.evidence import EvidenceStore
from cerberus_engine.plugin_runtime import PluginRegistry
from cerberus_engine.plugin_runtime.contracts import DetectionBinding, ExtractionDefinition, PluginSpec


PROFILE = "synthetic.fixture.aircraft.symlink"


def link_record(value):
    locator = {"kind": "metadata", "key": "link_target"}
    return ReadRecord((ParsedField("symlink_target", value, locator=locator),), locator,
                      record_kind="symlink_target")


def registry(decoder):
    result = PluginRegistry()
    result.register(PluginSpec("synthetic.link", "1", PROFILE, "1", "1",
        "cerberus-parsed-record-draft-v1",
        (ExtractionDefinition("primary", "decoder-v1", "symlink_target", file_decoder=decoder),),
        (DetectionBinding("POT22", None, data_format="symlink"),)))
    return result


class LinkMetadataTests(unittest.TestCase):
    def setUp(self):
        from test_prepared_handoff import HandoffTests
        self.fixture = HandoffTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.db = self.fixture.db
        self.prepared = self.fixture.prepared
        self.target = self.prepared.targets[0]
        self.member = self.target.files[0]
        self.old_path = self.member.work_path
        locator = {"original_path": "/config/rid", "link_target": "/data/config/rid_4",
                   "work_relative_path": None}
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE parsing_target SET profile_key=?,data_format='symlink',format_version=NULL", (PROFILE,))
            db.execute("UPDATE target_file SET content_hash_snapshot=NULL")
            db.execute("UPDATE file_entry SET entry_type='symlink',access_state='NOT_FOLLOWED',"
                       "hash_status='NOT_APPLICABLE',sha256=NULL,size_bytes=NULL,logical_path='/config/rid',vfs_path_spec=?",
                       (json.dumps(locator),))
        self.target.profile_key = PROFILE
        self.target.data_format = "symlink"
        self.target.format_version = None
        self.member.work_path = None
        self.member.content_hash_snapshot = None
        self.member.access_state = "NOT_FOLLOWED"
        self.member.size_bytes = None
        self.member.original_path = "/config/rid"
        self.member.original_locator = {k: v for k, v in locator.items() if k != "work_relative_path"}
        self.store = EvidenceStore(self.db)

    def decoder(self, input):
        self.assertEqual(input.context.provenance["link_target"], "/data/config/rid_4")
        self.assertIsNone(input.size)
        return (link_record(input.context.provenance["link_target"]),)

    def test_prepared_link_calls_decoder_without_byte_source(self):
        plugins = registry(self.decoder)
        runner = ParserRunner(plugins)
        records = []
        with patch.object(runner, "_source", side_effect=AssertionError("No link byte source")):
            outcome, = run_prepared_input(self.prepared, plugins, records.append, runner=runner)
        self.assertEqual(outcome.result.status, "SUCCEEDED")
        self.assertEqual(outcome.records, 1)
        self.assertEqual(records[0].fields[0].value, "/data/config/rid_4")
        self.assertEqual(records[0].context["original_file_locator"]["link_target"], "/data/config/rid_4")
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT parse_status,parsed_record_count FROM parse_run").fetchone(),
                             ("SUCCEEDED", 1))
            self.assertEqual(db.execute("SELECT sha256,hash_status,access_state FROM file_entry").fetchone(),
                             (None, "NOT_APPLICABLE", "NOT_FOLLOWED"))
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_service_resolves_link_without_a_file_mapping(self):
        service = ParserService(self.db, registry(self.decoder))
        result = service.run(self.prepared.workspace_path, self.target.target_id)
        self.assertEqual(result.status, "SUCCEEDED")
        with self.assertRaises(ParserError):
            service.prepare_target(self.prepared.workspace_path, self.target.target_id,
                                   file_map={self.member.file_entry_id: "package.info"})

    def test_byte_reads_are_rejected(self):
        def read(input):
            input.read_range(0, 1)
            return ()
        plugins = registry(read)
        outcome, = run_prepared_input(self.prepared, plugins, lambda _: self.fail("No output expected"))
        self.assertEqual(outcome.result.status, "FAILED")
        self.assertEqual(outcome.result.diagnostics[-1].code, "INPUT_METADATA_ONLY")

    def test_link_target_change_during_parsing_cannot_commit_success(self):
        def consume(record):
            with closing(sqlite3.connect(self.db)) as db, db:
                row, = db.execute("SELECT vfs_path_spec FROM file_entry").fetchone()
                value = json.loads(row)
                value["link_target"] = "/changed"
                db.execute("UPDATE file_entry SET vfs_path_spec=?", (json.dumps(value),))
        outcome, = run_prepared_input(self.prepared, registry(self.decoder), consume)
        self.assertEqual(outcome.result.status, "FAILED")
        self.assertEqual(outcome.result.diagnostics[-1].code, "INPUT_TARGET_CHANGED")

    def test_link_metadata_requires_consistent_registered_states(self):
        target = self.store.load_target(self.target.target_id, {})
        file, = target.files
        for changes in ({"path": self.old_path}, {"sha256": "0" * 64}, {"content_hash_snapshot": "0" * 64},
                        {"access_state": "READY"}, {"hash_status": "COMPUTED"}, {"size_bytes": 0},
                        {"provenance": {}}, {"original_locator": {"link_target": "/other"}}):
            with self.subTest(changes=changes), self.assertRaises(ParserError) as caught:
                ParserRunner(registry(self.decoder)).run(replace(target, files=(replace(file, **changes),)))
            self.assertEqual(caught.exception.diagnostic.code, "INPUT_LINK_METADATA_INVALID")

    def test_file_reader_and_fabricated_byte_locators_are_rejected(self):
        plugins = registry(self.decoder)
        spec, = plugins.available()
        plain = PluginRegistry()
        plain.register(replace(spec, extractions=(ExtractionDefinition("primary", "text-v1", "symlink_target"),)))
        outcome, = run_prepared_input(self.prepared, plain, lambda _: None)
        self.assertEqual(outcome.error.code, "PLUGIN_METADATA_DECODER_REQUIRED")
        def invented(input):
            locator = {"kind": "binary", "byte_offset": 0, "byte_length": 0}
            return (ReadRecord((ParsedField("value", "fake", locator=locator),), locator),)
        outcome, = run_prepared_input(self.prepared, registry(invented), lambda _: None)
        self.assertEqual(outcome.result.status, "FAILED")
        self.assertEqual(outcome.result.diagnostics[-1].code, "PLUGIN_INVALID_OUTPUT")

    def test_prepared_link_cannot_supply_a_work_file(self):
        self.member.work_path = self.old_path
        outcome, = run_prepared_input(self.prepared, registry(self.decoder), lambda _: None)
        self.assertEqual(outcome.error.code, "INPUT_TARGET_INVALID")
        self.assertEqual(self.fixture.runs(), [])

    def test_ordinary_file_without_hash_is_still_rejected(self):
        target = self.store.load_target(self.target.target_id, {})
        file = replace(target.files[0], entry_type="file", path=self.old_path)
        ordinary = replace(target, data_format="text", files=(file,))
        with self.assertRaises(ParserError) as caught:
            ParserRunner(registry(self.decoder)).run(ordinary)
        self.assertEqual(caught.exception.diagnostic.code, "INPUT_HASH_REQUIRED")


def detection_available():
    try:
        return importlib.util.find_spec("cerberus_engine.detection.service") is not None
    except ModuleNotFoundError:
        return False


def newc(links):
    data = bytearray()
    entries = [(name, stat.S_IFLNK | 0o777, target.encode()) for name, target in links.items()]
    entries.append(("TRAILER!!!", 0, b""))
    for inode, (name, mode, payload) in enumerate(entries, 1):
        name_bytes = name.encode() + b"\0"
        fields = (inode, mode, 0, 0, 1, 0, len(payload), 0, 0, 0, 0, len(name_bytes), 0)
        data.extend(("070701" + "".join(f"{value:08x}" for value in fields)).encode())
        data.extend(name_bytes)
        data.extend(bytes(-len(data) % 4))
        data.extend(payload)
        data.extend(bytes(-len(data) % 4))
    return bytes(data)


@unittest.skipUnless(detection_available(), "Symlink detection is supplied by PR #17")
class LinkDetectionTests(unittest.TestCase):
    def test_one_and_two_acquisitions_only_parse_selected_links(self):
        from cerberus_engine.cases.session import CaseSession
        from cerberus_engine.evidence.intake import EvidenceInput, open_inputs
        from cerberus_engine.detection.catalog import catalog_rules
        from cerberus_engine.parsing.pipeline import detect_and_parse_inputs
        rules = tuple(rule for rule in catalog_rules() if rule.key == "POT22")
        self.assertEqual(len(rules), 1)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for copies in (1, 2):
                source = root / f"source-{copies}.zip"
                with ZipFile(source, "w") as archive:
                    for index in range(copies):
                        archive.writestr(f"ATOM2_ACQ_{index}/data_files.cpio", newc({
                            "config/rid": f"/missing/rid_{index}", "config/other": "/missing/other"}))
                calls = []
                def decode(input):
                    calls.append(input.context.provenance["link_target"])
                    return (link_record(input.context.provenance["link_target"]),)
                with CaseSession(root / f"case-{copies}", aircraft_model="Potensic Atom2") as case:
                    item, = open_inputs(case, aircraft=EvidenceInput(source)).evidence
                    blocked, = detect_and_parse_inputs(case, (item.input_source_id,), PluginRegistry(),
                                                       lambda _: self.fail("No unregistered profile may run"), rules=rules)
                    self.assertEqual(blocked.prepared_target_ids, ())
                    with closing(sqlite3.connect(item.database_path)) as db:
                        self.assertEqual(db.execute("SELECT count(*) FROM parsing_target").fetchone(), (0,))
                    parsed = []
                    outcome, = detect_and_parse_inputs(case, (item.input_source_id,), registry(decode),
                                                       parsed.append, rules=rules)
                    self.assertEqual(len(outcome.prepared_target_ids), copies)
                    self.assertEqual(len(parsed), copies)
                    self.assertTrue(all(o.result.status == "SUCCEEDED" for o in outcome.targets))
                    self.assertEqual(set(calls), {f"/missing/rid_{i}" for i in range(copies)})
                    with closing(sqlite3.connect(item.database_path)) as db:
                        self.assertEqual(db.execute("SELECT count(*) FROM file_entry WHERE entry_type='symlink'").fetchone(),
                                         (2 * copies,))
                        self.assertEqual(db.execute("SELECT count(*) FROM target_file WHERE content_hash_snapshot IS NULL").fetchone(),
                                         (copies,))
                        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
                        self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])


if __name__ == "__main__":
    unittest.main()
