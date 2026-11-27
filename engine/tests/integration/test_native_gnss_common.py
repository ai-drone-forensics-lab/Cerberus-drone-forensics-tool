"""Keep usable native coordinates, honest datum quality, and existing Common rows."""

from contextlib import closing
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import unittest

import test_hover_mapping_pipeline as fixtures
from cerberus_engine.normalization.bundle import iter_common_inputs, normalize_bundle
from cerberus_engine.normalization.context import native
from cerberus_engine.normalization.validation import validate_normalized_record
from cerberus_engine.persistence.common import CommonStore
from plugins.hover_x1_pro.normalization import rules_for
from plugins.hover_x1_pro.loading.pipeline import run_prepared_pipeline


MIGRATION = Path(__file__).resolve().parents[3] / "database/common/migrations/0001_init.sql"


class NativeGnssCommonTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.HoverMappingPipelineTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.path = self.fixture.root / "common.sqlite3"
        self.store = CommonStore(self.path)

    def prepare(self, latitude=37.5, longitude=127.1, *, native=True, zero_sentinel=False):
        payload = ("12:00:00.123 INFO ble <H130PBFlightRealtimeLog 0xa>: {realtime_info {"
                   f"position_e {{type:POSITION_TYPE_GPS x:{latitude} y:{longitude}}}" + "}}\n")
        target = self.fixture.register("app_log", payload.encode())
        mapped = self.fixture.run_mapping(target)
        self.assertEqual(mapped["outcomes"][0].result.status, "SUCCEEDED")

        def provider(row, observation):
            rules = rules_for(row, observation)
            if observation["common_field"] in {"raw_latitude", "raw_longitude"}:
                return tuple(replace(rule, parameters={"source_unit": "deg",
                    "crs": "GNSS_NATIVE_UNVERIFIED" if native else "EPSG:4326",
                    "zero_pair_is_not_recorded": zero_sentinel}) for rule in rules)
            return rules

        normalized = normalize_bundle(mapped["manifest_path"], self.fixture.root / "normalized",
                                      provider, version="native-gps-test", config={})
        self.mapped, self.normalized, self.provider = mapped, normalized, provider
        return [json.loads(line) for line in normalized["normalized_path"].read_text(encoding="utf-8").splitlines()]

    def load(self):
        return self.store.load_bundle(self.mapped["manifest_path"], self.normalized["manifest_path"], self.provider)

    def query(self, sql):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(sql).fetchall()

    @staticmethod
    def position(row):
        return next(result for result in row["normalization"]["records"] if result["table"] == "time_position")

    def test_verified_bundles_load_original_degree_values_and_unverified_datum(self):
        self.prepare()
        self.store.initialize(MIGRATION, native_coordinates=True)
        self.load()
        value, = self.query("SELECT latitude_deg,longitude_deg,quality_json FROM time_position")
        self.assertEqual(value[:2], (37.5, 127.1))
        quality = json.loads(value[2])
        for name in ("latitude_deg", "longitude_deg"):
            self.assertEqual(quality[name]["status"], "preserved")
            self.assertEqual(quality[name]["coordinate_frame"], "GNSS_NATIVE")
            self.assertEqual(quality[name]["context"]["datum_status"], "unverified")
            self.assertEqual(quality[name]["reason_code"], "NORMALIZATION_COORDINATE_BASIS_UNCONFIRMED")
        basis, = self.query("SELECT coordinate_frame,unit,definition_json,uncertainty_json FROM value_basis")
        self.assertEqual(basis[:2], ("GNSS_NATIVE", "deg"))
        self.assertEqual(json.loads(basis[2])["datum_status"], "unverified")
        self.assertEqual(json.loads(basis[3])["datum"], "unverified")
        self.assertEqual(self.query("PRAGMA foreign_key_check"), [])
        self.assertEqual(self.query("PRAGMA integrity_check"), [("ok",)])

    def test_native_gnss_files_have_distinct_scoped_bases_in_one_bundle(self):
        targets = []
        for latitude in (37.5, 37.6):
            payload = ("12:00:00.123 INFO ble <H130PBFlightRealtimeLog 0xa>: {realtime_info {"
                       f"position_e {{type:POSITION_TYPE_GPS x:{latitude} y:127.1}}" + "}}\n")
            targets.append(self.fixture.register("app_log", payload.encode()))
        mapped = self.fixture.run_mapping(*targets)

        def provider(row, observation):
            rules = rules_for(row, observation)
            if observation["common_field"] in {"raw_latitude", "raw_longitude"}:
                return tuple(replace(rule, parameters={"source_unit": "deg",
                    "crs": "GNSS_NATIVE_UNVERIFIED"}) for rule in rules)
            return rules

        normalized = normalize_bundle(mapped["manifest_path"], self.fixture.root / "multi-file-normalized",
                                      provider, version="native-gps-test", config={})
        self.store.initialize(MIGRATION, native_coordinates=True)
        self.store.load_bundle(mapped["manifest_path"], normalized["manifest_path"], provider)
        self.assertEqual(self.query("SELECT latitude_deg,longitude_deg FROM time_position ORDER BY latitude_deg"),
                         [(37.5, 127.1), (37.6, 127.1)])
        self.assertEqual(self.query("SELECT count(DISTINCT basis_key) FROM value_basis"), [(2,)])
        self.assertEqual(self.query("PRAGMA foreign_key_check"), [])

    def test_default_prepared_entrypoint_does_not_claim_a_verified_datum(self):
        payload = ("12:00:00.123 INFO ble <H130PBFlightRealtimeLog 0xa>: {realtime_info {"
                   "position_e {type:POSITION_TYPE_GPS x:37.5 y:127.1}}}\n")
        fixture = self.fixture
        target = fixture.register("app_log", payload.encode())
        prepared = SimpleNamespace(case_id=fixture.case, input_source_id=fixture.input,
            database_path=fixture.database, workspace_path=fixture.workspace, targets=(target,))
        result = run_prepared_pipeline(prepared, fixture.root / "pipeline", platform="ios", migration_path=MIGRATION)
        with closing(sqlite3.connect(result["common_db"])) as db:
            self.assertEqual(db.execute("SELECT latitude_deg,longitude_deg FROM time_position").fetchall(), [(37.5, 127.1)])
            self.assertEqual(db.execute("SELECT coordinate_frame FROM value_basis").fetchall(), [("GNSS_NATIVE",)])
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_out_of_range_native_coordinates_still_cannot_be_saved_as_a_route(self):
        rows = self.prepare(latitude=95.0)
        self.assertTrue(next(row for row in rows if row["observations"])["normalization"]["issues"])
        self.store.initialize(MIGRATION, native_coordinates=True)
        self.load()
        self.assertEqual(self.query("SELECT latitude_deg,longitude_deg FROM time_position"), [])
        self.assertFalse(self.query("SELECT basis_id FROM value_basis"))

    def test_explicit_zero_sentinel_is_not_recorded_as_a_gulf_of_guinea_flight(self):
        self.prepare(latitude=0, longitude=0, zero_sentinel=True)
        self.store.initialize(MIGRATION, native_coordinates=True)
        self.load()
        latitude, longitude, metadata = self.query("SELECT latitude_deg,longitude_deg,quality_json FROM time_position")[0]
        self.assertEqual((latitude, longitude), (None, None))
        qualities = json.loads(metadata)
        self.assertEqual({qualities[name]["status"] for name in ("latitude_deg", "longitude_deg")}, {"not_recorded"})
        self.assertFalse(self.query("SELECT basis_id FROM value_basis"))

    def test_native_values_and_datum_cannot_be_tampered_into_verified_coordinates(self):
        self.prepare()
        projection = next(item.record for item in iter_common_inputs(self.mapped["manifest_path"],
            self.normalized["manifest_path"], self.provider) if item.record.common_records)
        row = projection.row
        row["normalization"]["records"] = native(projection.common_records)
        row["normalization"]["bases"] = native(projection.common_bases)
        validate_normalized_record(row)
        changed = deepcopy(row)
        self.position(changed)["values"]["latitude_deg"] += 1
        with self.assertRaises(ValueError):
            validate_normalized_record(changed)
        changed = deepcopy(row)
        changed["normalization"]["bases"][0]["definition"]["datum_status"] = "verified"
        with self.assertRaises(ValueError):
            validate_normalized_record(changed)
        self.store.initialize(MIGRATION, native_coordinates=True)
        data = self.normalized["normalized_path"].read_bytes()
        self.normalized["normalized_path"].write_bytes(data.replace(b'"raw_value":37.5', b'"raw_value":38.5'))
        self.assertNotEqual(self.normalized["normalized_path"].read_bytes(), data)
        with self.assertRaises(ValueError):
            self.load()
        self.assertEqual(self.query("SELECT count(*) FROM common_run"), [(0,)])

    def test_populated_v4_database_extends_without_changing_ids_or_links(self):
        self.prepare(native=False)
        self.store.initialize(MIGRATION)
        self.load()
        before = {name: self.query("SELECT * FROM " + name)
                  for name in ("common_run", "source_record", "value_basis", "time_position")}
        self.assertEqual(self.query("PRAGMA user_version"), [(4,)])
        self.store.initialize(MIGRATION, native_coordinates=True)
        self.store.initialize(MIGRATION, native_coordinates=True)
        self.assertEqual(self.query("PRAGMA user_version"), [(5,)])
        for name, original in before.items():
            self.assertEqual(self.query("SELECT * FROM " + name), original)
        self.assertEqual(self.query("PRAGMA foreign_key_check"), [])
        self.assertEqual(self.query("PRAGMA integrity_check"), [("ok",)])


if __name__ == "__main__":
    unittest.main()
