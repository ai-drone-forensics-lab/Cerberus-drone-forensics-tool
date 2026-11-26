"""Exercise durable bundle loading, rollback, and retry boundaries."""

from pathlib import Path
from contextlib import closing
from threading import Event
import sqlite3
import json
import unittest
from unittest.mock import patch

import test_normalized_bundle as fixtures
from cerberus_engine.normalization.bundle import normalize_bundle, iter_common_inputs
from cerberus_engine.persistence.common import CommonStore
from cerberus_engine.parsing.errors import ParserError
from uuid import uuid4
from cerberus_engine.mapping.models import MappingResult, MappingSource, ObservationDraft
from cerberus_engine.mapping.records import RecordMapper
from cerberus_engine.normalization.models import NormalizationRule
from cerberus_engine.normalization.routing import CommonRecordRouter
from cerberus_engine.normalization.bundle import CommonInput
from cerberus_engine.parsing.models import ParsedRecord, ParsedField
from plugins.hover_x1_pro.normalization import rules_for


ROOT = Path(__file__).resolve().parents[3]


class CommonStoreTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.NormalizedBundleTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.bundle = self.fixture.mapped_bundle(count=2, observation=True)
        self.normalized = normalize_bundle(self.bundle["manifest_path"], self.fixture.output,
                                           rules_for, version="store-test", config={})
        self.store = CommonStore(self.fixture.directory / "common.sqlite3")
        self.store.initialize(ROOT / "database/common/migrations/0001_init.sql")

    def load(self, **options):
        return self.store.load_bundle(self.bundle["manifest_path"], self.normalized["manifest_path"], rules_for, **options)

    def count(self, table):
        with closing(sqlite3.connect(self.store.path)) as db:
            return db.execute("SELECT count(*) FROM " + table).fetchone()[0]

    def test_real_bundles_persist_direct_values_and_actual_parse_identity(self):
        result = self.load()
        self.assertEqual(result["row_counts"], {"source_record": 2, "app_info": 2})
        with closing(sqlite3.connect(self.store.path)) as db:
            self.assertEqual(db.execute("SELECT run_status,source_parse_run_id FROM common_run").fetchone(),
                             ("SUCCEEDED", self.fixture.attempt.bytes))
            self.assertEqual(db.execute("SELECT app_id FROM app_info").fetchall(), [("com.zerozerorobotics.hover",)] * 2)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_repeated_verified_bundle_reuses_runs_without_duplicate_rows(self):
        first = self.load()
        repeated = self.load()
        self.assertEqual(repeated["row_counts"], {})
        self.assertEqual(repeated["reused_common_run_ids"], first["common_run_ids"])
        self.assertEqual(self.count("common_run"), 1)
        self.assertEqual(self.count("source_record"), 2)

    def test_repeated_run_cannot_reuse_a_changed_manifest(self):
        self.load()
        path = Path(self.normalized["manifest_path"])
        path.write_bytes(path.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "different source manifests"):
            self.load()
        self.assertEqual(self.count("common_run"), 1)
        self.assertEqual(self.count("source_record"), 2)

    def test_repeated_run_still_consumes_the_late_integrity_check(self):
        self.load()
        def interrupted(*args, **kwargs):
            iterator = iter_common_inputs(*args, **kwargs)
            try:
                yield next(iterator)
                raise ValueError("A reused source changed during verification")
            finally:
                iterator.close()
        with patch("cerberus_engine.persistence.common.iter_common_inputs", interrupted):
            with self.assertRaisesRegex(ValueError, "reused source changed"):
                self.load()
        self.assertEqual(self.count("common_run"), 1)
        self.assertEqual(self.count("source_record"), 2)

    def test_boolean_response_uses_the_canonical_v4_text_form(self):
        fixture = self.fixture
        original = ParsedRecord(fixture.attempt, fixture.target, fixture.input, fixture.file, "sample",
            (ParsedField("result", False, data_type="bool", locator={"row": 0}),), {"row": 0},
            "fixture-v1", platform="ios", execution=fixture.execution)
        mapper = RecordMapper(lambda record: MappingResult((ObservationDraft("request_result", record.fields[0]),)),
                              run_id=fixture.mapping_run, parser_version="fixture", mapping_version="fixture")
        row = mapper.map(original, MappingSource("fixture.log", "a" * 64))
        source = {"source_input_ref": fixture.input.hex, "source_file_ref": fixture.file.hex,
            "run_id": row["run_id"], "record_id": row["record_ref"]["record_id"], "profile_id": row["profile_id"],
            "profile_revision": "1", "snapshot_id": row["record_ref"]["snapshot_id"], "observation_id": None, "path": None}
        provider = lambda *_: (NormalizationRule("control", "request_result", "scalar_result_text",
            parameters={"representation": "literal_scalar"}, context={"event_role": "response"}),)
        router = CommonRecordRouter(provider, run_id=uuid4(), version="fixture")
        router.register_evidence(row, source)
        router.seal_evidence()
        routed = router.route(row, source_ref=source)
        index = {"input_source_id": fixture.input.hex, "file_entry_id": fixture.file.hex,
            "parse_run_id": fixture.attempt.hex, "case_id": fixture.case.hex, "execution": fixture.execution.to_dict()}
        with patch("cerberus_engine.persistence.common.iter_common_inputs", return_value=iter([CommonInput(index, routed)])):
            self.load()
        with closing(sqlite3.connect(self.store.path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (4,))
            self.assertEqual(db.execute("SELECT request_result FROM control").fetchall(), [("0",)])
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE control SET request_result='false'")

    def test_converted_clock_and_basis_are_saved_with_actual_links(self):
        fixture = self.fixture
        record = ParsedRecord(fixture.attempt, fixture.target, fixture.input, fixture.file, "sample",
            (ParsedField("clock", 1250, data_type="int", locator={"row": 0}),), {"row": 0},
            "fixture-v1", platform="ios", execution=fixture.execution)
        mapper = RecordMapper(lambda value: MappingResult((ObservationDraft("raw_boot_elapsed", value.fields[0]),)),
                              run_id=fixture.mapping_run, parser_version="fixture", mapping_version="fixture")
        row = mapper.map(record, MappingSource("fixture.log", "a" * 64))
        source = {"source_input_ref": fixture.input.hex, "source_file_ref": fixture.file.hex,
            "run_id": row["run_id"], "record_id": row["record_ref"]["record_id"],
            "profile_id": row["profile_id"], "profile_revision": "1", "snapshot_id": None,
            "observation_id": None, "path": None}
        provider = lambda *_: (NormalizationRule("time_position", "boot_elapsed_s", "elapsed",
                               parameters={"source_unit": "ms", "origin": "boot"}),)
        router = CommonRecordRouter(provider, run_id=uuid4(), version="fixture")
        router.register_evidence(row, source)
        router.seal_evidence()
        routed = router.route(row, source_ref=source)
        index = {"input_source_id": fixture.input.hex, "file_entry_id": fixture.file.hex,
                 "parse_run_id": fixture.attempt.hex, "case_id": fixture.case.hex,
                 "execution": fixture.execution.to_dict()}
        with patch("cerberus_engine.persistence.common.iter_common_inputs", return_value=iter([CommonInput(index, routed)])):
            self.load()
        with closing(sqlite3.connect(self.store.path)) as db:
            self.assertEqual(db.execute("SELECT boot_elapsed_s FROM time_position").fetchone(), (1.25,))
            self.assertEqual(db.execute("SELECT count(*) FROM time_position p JOIN value_basis b ON p.time_basis_id=b.basis_id AND p.common_run_id=b.common_run_id").fetchone(), (1,))

    def test_late_verifier_failure_rolls_back_every_insert_and_can_retry(self):
        def interrupted(*args, **kwargs):
            iterator = iter_common_inputs(*args, **kwargs)
            try:
                yield next(iterator)
                raise ValueError("Input changed after the first yielded row")
            finally:
                iterator.close()
        with patch("cerberus_engine.persistence.common.iter_common_inputs", interrupted):
            with self.assertRaises(ValueError):
                self.load()
        self.assertEqual(self.count("common_run"), 0)
        self.assertEqual(self.count("app_info"), 0)
        self.load()
        self.assertEqual(self.count("app_info"), 2)

    def test_cancellation_leaves_no_partial_execution(self):
        event = Event()
        event.set()
        with self.assertRaises((InterruptedError, ParserError)):
            self.load(cancel=event)
        self.assertEqual(self.count("common_run"), 0)

    def test_existing_unrelated_database_is_not_migrated(self):
        path = self.fixture.directory / "unrelated.sqlite3"
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE preserve(value TEXT)")
        with self.assertRaises(ValueError):
            CommonStore(path).initialize(ROOT / "database/common/migrations/0001_init.sql")
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall(), [("preserve",)])

    def test_null_unknown_basis_and_missing_field_reasons_survive_sqlite_loading(self):
        fixture = self.fixture
        mapper = RecordMapper(lambda value: MappingResult((ObservationDraft("raw_position_x", value.fields[0]),)),
            run_id=fixture.mapping_run, parser_version="fixture", mapping_version="fixture")
        provider = lambda *_: (NormalizationRule("time_position", "position_x_m", "local"),)
        router = CommonRecordRouter(provider, run_id=uuid4(), version="fixture")
        pairs = []
        fields = (ParsedField("position_x", None, data_type="null", value_state="null", locator={"row": 0}),
                  ParsedField("position_x", 12.5, data_type="float", locator={"row": 1}),
                  ParsedField("position_x", value_state="absent", locator={"row": 2}))
        for number, field in enumerate(fields):
            record = ParsedRecord(fixture.attempt, fixture.target, fixture.input, fixture.file, "sample", (field,),
                {"row": number}, "fixture-v1", platform="ios", execution=fixture.execution)
            row = mapper.map(record, MappingSource("fixture.log", "a" * 64))
            source = {"source_input_ref": fixture.input.hex, "source_file_ref": fixture.file.hex,
                "run_id": row["run_id"], "record_id": row["record_ref"]["record_id"],
                "profile_id": row["profile_id"], "profile_revision": "1", "snapshot_id": None,
                "observation_id": None, "path": None}
            router.register_evidence(row, source)
            pairs.append((row, source))
        router.seal_evidence()
        index = {"input_source_id": fixture.input.hex, "file_entry_id": fixture.file.hex,
            "parse_run_id": fixture.attempt.hex, "case_id": fixture.case.hex, "execution": fixture.execution.to_dict()}
        routed = [CommonInput(index, router.route(row, source_ref=source)) for row, source in pairs]
        self.assertEqual(pairs[1][0]["observations"][0]["raw_value"], 12.5)
        with patch("cerberus_engine.persistence.common.iter_common_inputs", return_value=iter(routed)):
            self.load()
        with closing(sqlite3.connect(self.store.path)) as db:
            cells = db.execute("SELECT position_x_m,quality_json FROM time_position ORDER BY position_id").fetchall()
            self.assertEqual([value for value, _ in cells], [None, None])
            qualities = [json.loads(value)["position_x_m"] for _, value in cells]
            self.assertEqual([(q["status"], q["reason_code"]) for q in qualities],
                [("source_null", "NORMALIZATION_SOURCE_NULL"), ("unavailable", "NORMALIZATION_UNIT_UNCONFIRMED")])
            metadata = json.loads(db.execute("SELECT source_manifest_json FROM common_run").fetchone()[0])
            diagnostics = list(metadata["record_diagnostics"].values())
            self.assertTrue(any(issue["code"] == "MAPPING_SOURCE_MISSING"
                for record in diagnostics for issue in record["mapping_issues"]))
            self.assertEqual(db.execute("SELECT count(*) FROM source_record").fetchone()[0], 3)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
