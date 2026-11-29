"""Validate normalized fixtures against the migration using test-only PK allocation."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import plistlib
import sqlite3
import tempfile
import unittest
from uuid import UUID, uuid4

from cerberus_engine.mapping.models import MappingResult, MappingSource, ObservationDraft
from cerberus_engine.mapping.records import COMMON_FIELDS, RecordMapper, canonical
from cerberus_engine.normalization.columns import COMMON_COLUMNS, JSON_COLUMNS, TABLE_COLUMNS
from cerberus_engine.normalization.models import NormalizationRule
from cerberus_engine.normalization.runtime import Normalizer
from cerberus_engine.parsing.models import ParseExecution, ParsedField, ParsedRecord, ParsingTarget, TargetFile
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.persistence.common import CommonStore
from cerberus_engine.plugin_runtime import PluginRegistry
from plugins.hover_x1_pro.mapping import MAPPING_VERSION, PARSER_BUNDLE_VERSION, map_record
from plugins.hover_x1_pro.normalization import FIELD_COVERAGE, NORMALIZATION_VERSION, rules_for
from plugins.hover_x1_pro.plugin import get_plugins


ROOT = Path(__file__).resolve().parents[3]
MIGRATION = ROOT / "database/common/migrations/0001_init.sql"
RESULT_PKS = {"aircraft": "aircraft_id", "device": "device_id", "time_position": "position_id",
              "behavior": "behavior_id", "control": "control_id", "media": "media_record_id", "app_info": "app_info_id"}
LINK_COLUMNS = {"aircraft_result_ref": "aircraft_id", "device_result_ref": "device_id", "session_key": "session_key",
                "time_basis_ref": "time_basis_id", "pos_basis_ref": "pos_basis_id", "height_basis_ref": "height_basis_id"}


class NormalizationCommonSchemaTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.database = self.folder / "common-test.sqlite3"
        CommonStore(self.database).initialize(MIGRATION, native_coordinates=True)
        self.db = sqlite3.connect(self.database)
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.case_id, self.input_id, self.file_id = uuid4(), uuid4(), uuid4()
        self.allocated = {table: 0 for table in RESULT_PKS}
        self.registry = PluginRegistry()
        for profile in get_plugins():
            self.registry.register(profile)

    def insert(self, table, values):
        allowed = {row[1] for row in self.db.execute("PRAGMA table_info(" + table + ")")}
        self.assertTrue(set(values) <= allowed)
        names = tuple(values)
        self.db.execute("INSERT INTO " + table + " (" + ",".join(names) + ") VALUES ("
                        + ",".join("?" for _ in names) + ")", tuple(values[name] for name in names))

    def raw_hover(self, platform, profile, payload):
        path = self.folder / (uuid4().hex + ".input")
        path.write_bytes(payload)
        logical = "Library/metadata.plist" if platform == "ios" else "persist/hover.sn"
        digest = hashlib.sha256(payload).hexdigest()
        target = ParsingTarget(uuid4(), self.case_id, f"hover.x1_pro.{platform}.{profile}", "1", "READY",
            (TargetFile(self.file_id, self.input_id, logical, "primary", True, path, digest, digest,
                        source_platform=platform),), manufacturer="Hover", device_model="Hover X1 Pro")
        parsed = ParserRunner(self.registry).run(target)
        self.assertEqual(parsed.status, "SUCCEEDED", parsed.diagnostics)
        mapper = RecordMapper(map_record, run_id=uuid4(), parser_version=PARSER_BUNDLE_VERSION, mapping_version=MAPPING_VERSION)
        rows = tuple(mapper.map(record, MappingSource(logical, digest)) for record in parsed.records)
        observed, = (row for row in rows if row["observations"])
        return self.normalize(observed, rules_for)

    def source(self, row):
        return {"source_input_ref": self.input_id.hex, "source_file_ref": self.file_id.hex, "run_id": row["run_id"],
                "record_id": row["record_ref"]["record_id"], "profile_id": row["profile_id"],
                "profile_revision": row["profile_revision"], "snapshot_id": row["record_ref"]["snapshot_id"],
                "observation_id": None, "path": None}

    def normalize(self, row, provider):
        normalizer = Normalizer(provider, run_id=uuid4(), version=NORMALIZATION_VERSION, config={})
        normalizer.register_evidence(row, self.source(row), target_status="parsed")
        normalizer.seal_evidence()
        before = deepcopy(row)
        result = normalizer.normalize(row, source_ref=self.source(row))
        self.assertEqual({**result, "normalization": None}, before)
        return result

    def generic(self, values, specs):
        execution = ParseExecution("fixture.common.aircraft.confirmed", "1", "confirmed_test_profile", "1",
            "fixture-parser-v1", "parsed-v1", manufacturer="Fixture", model="Schema fixture")
        fields = tuple(ParsedField(key, value, data_type=type(value).__name__, locator={"row": 0, "field": key})
                       for key, value in values.items())
        record = ParsedRecord(uuid4(), uuid4(), self.input_id, self.file_id, "state_sample", fields, {"row": 0},
                              execution.parser_ruleset_version, platform="aircraft", execution=execution)
        mapper = RecordMapper(lambda raw: MappingResult(tuple(ObservationDraft(field.field_path, field) for field in raw.fields)),
                              run_id=uuid4(), parser_version="fixture-parser-bundle-v1", mapping_version="fixture-mapping-v1")
        row = mapper.map(record, MappingSource("fixtures/confirmed.dat", "a" * 64))

        def provider(_, observation):
            key = observation["common_field"]
            table, column = COMMON_COLUMNS[key]
            spec = specs[key]
            return (NormalizationRule(table, column, spec["operation"], parameters=spec.get("parameters", {}),
                                      group=spec.get("group", "default"), context=spec.get("context", {})),)

        return self.normalize(row, provider)

    def allocate_for_test(self, row):
        """Exercise the DDL only; this is deliberately not a production loader."""
        norm = row["normalization"]
        common_run, source_id = str(uuid4()), str(uuid4())
        self.insert("common_run", {"common_run_id": common_run, "case_ref": self.case_id.bytes,
            "plugin_id": "schema-fixture", "manufacturer": row["manufacturer"], "parser_version": row["parser_version"],
            "mapping_version": row["mapping_version"], "normalization_version": norm["version"],
            "schema_version": "common-schema-fixture-v1", "config_hash": norm["config_hash"],
            "run_status": "SUCCEEDED" if norm["status"] == "completed" else "PARTIAL", "started_at_utc": "2026-11-25T00:00:00Z",
            "finished_at_utc": "2026-11-25T00:00:01Z", "source_input_ref": self.input_id.bytes,
            "source_parse_run_id": uuid4().bytes, "source_manifest_json": canonical({"inputs": {self.input_id.hex: {}},
                                                                                     "files": {self.file_id.hex: {}}})})
        self.insert("source_record", {"source_record_id": source_id, "common_run_id": common_run,
            "source_input_ref": self.input_id.bytes, "source_file_ref": self.file_id.bytes, "parent_record_id": None,
            "platform": row["platform"], "record_kind": row["record_ref"]["record_kind"],
            "record_locator": canonical(row["record_ref"]["locator"]), "source_sequence": row["record_ref"]["source_sequence"],
            "record_identity_key": row["record_ref"]["record_id"]})
        bases, results = {}, {}
        for basis in norm["bases"]:
            basis_id = str(uuid4())
            self.insert("value_basis", {"basis_id": basis_id, "common_run_id": common_run, "basis_kind": basis["kind"],
                "basis_key": basis["key"], "unit": basis["unit"], "time_basis": basis["time_basis"],
                "coordinate_frame": basis["coordinate_frame"], "reference_key": basis["reference_key"],
                "anchor_record_id": source_id if basis["anchor_record_ref"] else None,
                "definition_json": canonical(basis["definition"]), "uncertainty_json": canonical(basis["uncertainty"])})
            bases[basis["basis_ref"]] = basis_id
        for result in norm["records"]:
            table = result["table"]
            self.allocated[table] += 1
            pk = str(uuid4()) if table in {"aircraft", "device"} else self.allocated[table]
            values = {column: canonical(value) if column in JSON_COLUMNS and value is not None else value
                      for column, value in result["values"].items()}
            links = {}
            for name, reference in result["links"].items():
                if name.endswith("basis_ref"):
                    value = bases[reference] if reference is not None else None
                elif name.endswith("result_ref"):
                    value = results[reference] if reference is not None else None
                else:
                    value = reference
                links[LINK_COLUMNS[name]] = value
            self.insert(table, {RESULT_PKS[table]: pk, "common_run_id": common_run, "source_record_id": source_id,
                "occurrence": result["occurrence"], "observation_role": result["observation_role"],
                "evidence_file_id": self.file_id.bytes, "source_location": canonical(result["source_location"]),
                "quality_json": canonical(result["quality"]), **links, **values})
            results[result["result_id"]] = pk
        self.db.commit()
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(self.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        return common_run, source_id, results

    def physical_fixture(self):
        specs = {
            "raw_sample_time": {"operation": "time", "parameters": {"source_unit": "ms", "epoch": "unix"}, "group": "clock"},
            **{key: {"operation": "coordinate", "parameters": {"source_unit": "deg", "crs": "EPSG:4326"}, "group": "gps"}
               for key in ("raw_latitude", "raw_longitude")},
            "raw_altitude": {"operation": "height", "parameters": {"source_unit": "m", "direction": "up", "datum": "MSL",
                "takeoff_datum": "MSL", "takeoff_height": 100.0}, "group": "gps"},
            **{key: {"operation": "local", "parameters": {"source_unit": "m", "frame": "NED",
                "origin": {"x": 2.0, "y": 3.0, "z": 4.0}}, "group": "local"}
               for key in ("raw_position_x", "raw_position_y", "raw_position_z")},
        }
        row = self.generic({"raw_sample_time": 1735689600123, "raw_latitude": 37.5, "raw_longitude": 127.0,
            "raw_altitude": 105.0, "raw_position_x": 10.0, "raw_position_y": 12.0, "raw_position_z": 8.0}, specs)
        self.assertEqual(row["normalization"]["status"], "completed", row["normalization"]["issues"])
        return row

    def test_normalized_column_catalog_matches_approved_migration(self):
        names = {row[0] for row in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertEqual(names, {"common_run", "source_record", "value_basis", "aircraft", "device", "time_position",
                                 "behavior", "control", "media", "app_info", "analysis_input"})
        self.assertEqual(len(COMMON_COLUMNS), 55)
        self.assertEqual(set(COMMON_COLUMNS), set(COMMON_FIELDS) | {"on_ground"})
        self.assertEqual(len(FIELD_COVERAGE), 54)
        self.assertNotIn("on_ground", FIELD_COVERAGE)
        infrastructure = {"common_run_id", "source_record_id", "occurrence", "observation_role", "evidence_file_id",
                          "source_location", "quality_json", "aircraft_id", "device_id", "session_key",
                          "time_basis_id", "pos_basis_id", "height_basis_id"}
        for table, columns in TABLE_COLUMNS.items():
            actual = {row[1] for row in self.db.execute("PRAGMA table_info(" + table + ")")}
            self.assertEqual(columns, actual - infrastructure - {RESULT_PKS[table]}, table)

    def test_actual_hover_serial_and_app_id_fit_common_without_raw_value_tables(self):
        serial = self.raw_hover("aircraft", "serial", b"hover=TEST-HOVER-001\nboard=TEST-BOARD\n")
        app = self.raw_hover("ios", "container_metadata", plistlib.dumps({"MCMMetadataIdentifier": "com.zerozerorobotics.hover"}))
        self.allocate_for_test(serial)
        self.allocate_for_test(app)
        self.assertEqual(self.db.execute("SELECT serial_number,typeof(aircraft_id) FROM aircraft").fetchone(), ("TEST-HOVER-001", "text"))
        self.assertEqual(self.db.execute("SELECT app_id,typeof(app_info_id) FROM app_info").fetchone(), ("com.zerozerorobotics.hover", "integer"))
        self.assertEqual(self.db.execute("SELECT DISTINCT typeof(source_file_ref),length(source_file_ref) FROM source_record").fetchall(), [("blob", 16)])

    def test_confirmed_utc_coordinates_and_takeoff_values_fit_real_basis_constraints(self):
        row = self.physical_fixture()
        self.allocate_for_test(row)
        values = self.db.execute("SELECT sample_time_utc_s,latitude_deg,longitude_deg,height_m,position_x_m,position_y_m,position_z_m FROM time_position ORDER BY occurrence").fetchall()
        self.assertEqual(values, [(1735689600.123, None, None, None, None, None, None),
                                 (None, 37.5, 127.0, 5.0, None, None, None),
                                 (None, None, None, None, 8.0, 9.0, -4.0)])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM value_basis").fetchone()[0], 4)
        self.assertEqual(self.db.execute("SELECT DISTINCT typeof(position_id),typeof(latitude_deg) FROM time_position WHERE latitude_deg IS NOT NULL").fetchall(), [("integer", "real")])

    def test_native_json_and_false_are_stored_once_with_actual_sql_types(self):
        row = self.generic({"request_command": "takeoff", "request_parameters": {"flags": [False, True], "count": 0},
                            "manual_control_enabled": False, "warning_event": [{"id": 0}]}, {
            "request_command": {"operation": "text", "group": "request", "context": {"event_role": "request"}},
            "request_parameters": {"operation": "json", "group": "request", "context": {"event_role": "request"}},
            "manual_control_enabled": {"operation": "boolean", "group": "input", "context": {"event_role": "control_input"}},
            "warning_event": {"operation": "json"},
        })
        self.assertEqual(row["normalization"]["status"], "completed", row["normalization"]["issues"])
        self.allocate_for_test(row)
        self.assertEqual(self.db.execute("SELECT json_type(request_parameters_json),json_type(request_parameters_json,'$.flags[0]') FROM control WHERE request_parameters_json IS NOT NULL").fetchone(), ("object", "false"))
        self.assertEqual(self.db.execute("SELECT manual_control_enabled,typeof(manual_control_enabled) FROM control WHERE manual_control_enabled IS NOT NULL").fetchone(), (0, "integer"))
        self.assertEqual(self.db.execute("SELECT json_type(warning_events_json),json_extract(warning_events_json,'$[0].id') FROM behavior").fetchone(), ("array", 0))

    def test_unknown_units_remain_null_with_reason_and_fit_schema(self):
        row = self.generic({"roll": 0.25}, {"roll": {"operation": "angle"}})
        self.assertEqual(row["normalization"]["status"], "partial")
        self.allocate_for_test(row)
        value, status, reason = self.db.execute("SELECT roll_deg,json_extract(quality_json,'$.roll_deg.status'),json_extract(quality_json,'$.roll_deg.reason_code') FROM behavior").fetchone()
        self.assertIsNone(value)
        self.assertEqual((status, reason), ("unavailable", "NORMALIZATION_UNIT_UNCONFIRMED"))

    def test_sql_rejects_corrupt_ranges_types_missing_basis_and_wrong_source_fk(self):
        self.allocate_for_test(self.physical_fixture())
        statements = (
            ("UPDATE time_position SET latitude_deg=91 WHERE latitude_deg IS NOT NULL", ()),
            ("UPDATE time_position SET longitude_deg=NULL WHERE latitude_deg IS NOT NULL", ()),
            ("UPDATE time_position SET time_basis_id=NULL WHERE sample_time_utc_s IS NOT NULL", ()),
            ("UPDATE time_position SET pos_basis_id=NULL WHERE latitude_deg IS NOT NULL", ()),
            ("UPDATE time_position SET height_basis_id=NULL WHERE height_m IS NOT NULL", ()),
            ("UPDATE time_position SET sample_time_utc_s='invalid' WHERE sample_time_utc_s IS NOT NULL", ()),
            ("UPDATE time_position SET pos_basis_id='missing' WHERE latitude_deg IS NOT NULL", ()),
            ("UPDATE time_position SET evidence_file_id=?", (uuid4().bytes,)),
            ("UPDATE time_position SET source_location='{}'", ()),
        )
        for statement, parameters in statements:
            with self.subTest(statement=statement):
                self.db.execute("SAVEPOINT invalid_fixture")
                try:
                    with self.assertRaises(sqlite3.IntegrityError):
                        self.db.execute(statement, parameters)
                finally:
                    self.db.execute("ROLLBACK TO invalid_fixture")
                    self.db.execute("RELEASE invalid_fixture")
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])


if __name__ == "__main__":
    unittest.main()
