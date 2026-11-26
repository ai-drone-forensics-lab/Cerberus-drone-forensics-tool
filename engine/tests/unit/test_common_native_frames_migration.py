"""Check the optional native-frame migration using only SQLite and the standard library."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import unittest
from uuid import uuid4


MIGRATIONS = Path(__file__).resolve().parents[3] / "database/common/migrations"
EXTENSION = MIGRATIONS / "0005_native_source_frames.sql"


class CommonNativeFramesMigrationTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        for version in range(1, 5):
            paths = list(MIGRATIONS.glob(f"{version:04d}_*.sql"))
            self.assertEqual(len(paths), 1, "Each canonical version must have exactly one migration")
            self.db.executescript(paths[0].read_text(encoding="utf-8-sig"))
        self.run, self.source = str(uuid4()), str(uuid4())
        self.input, self.file = uuid4().bytes, uuid4().bytes
        self.db.execute("""INSERT INTO common_run
            (common_run_id,case_ref,plugin_id,mapping_version,normalization_version,schema_version,
             config_hash,run_status,started_at_utc,source_manifest_json,source_input_ref,source_parse_run_id)
            VALUES (?,?,'fixture','fixture','fixture','4',?,'SUCCEEDED','2026-11-26T00:00:00Z',?,?,?)""",
            (self.run, uuid4().bytes, "a" * 64, json.dumps({"inputs": {}, "files": {}}), self.input, uuid4().bytes))
        self.db.execute("""INSERT INTO source_record
            (source_record_id,common_run_id,source_input_ref,source_file_ref,platform,record_kind,
             record_locator,record_identity_key) VALUES (?,?,?,?,'ios','fixture','{"row":0}','original-record')""",
            (self.source, self.run, self.input, self.file))
        self.basis("original-wgs84", "WGS84", "deg")
        self.position("original-wgs84", latitude_deg=37.5, longitude_deg=127.1)
        self.db.execute("""INSERT INTO control
            (common_run_id,source_record_id,occurrence,evidence_file_id,source_location,quality_json,event_role,request_result)
            VALUES (?,?,0,?,'{"row":0}','{}','response','1')""", (self.run, self.source, self.file))
        self.db.commit()

    def basis(self, key, frame, unit, *, kind="position"):
        self.db.execute("""INSERT INTO value_basis
            (basis_id,common_run_id,basis_kind,basis_key,unit,coordinate_frame,reference_key,definition_json)
            VALUES (?,?,?,?,?,?,?,'{"description":"original source coordinates"}')""",
            (key, self.run, kind, key, unit, frame, key))

    def position(self, basis, *, file_id=None, **values):
        occurrence = self.db.execute("SELECT count(*) FROM time_position").fetchone()[0]
        payload = {"common_run_id": self.run, "source_record_id": self.source, "occurrence": occurrence,
            "evidence_file_id": self.file if file_id is None else file_id, "source_location": '{"row":0}',
            "quality_json": "{}", "pos_basis_id": basis, **values}
        columns = tuple(payload)
        self.db.execute(f"INSERT INTO time_position({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})",
                        tuple(payload[name] for name in columns))

    def apply(self):
        self.db.executescript(EXTENSION.read_text(encoding="utf-8-sig"))

    def triggers(self):
        return dict(self.db.execute("SELECT name,sql FROM sqlite_master WHERE type='trigger'"))

    def test_existing_rows_ids_and_all_v4_triggers_are_preserved(self):
        tables = ("common_run", "source_record", "value_basis", "time_position", "control")
        before = {name: self.db.execute(f"SELECT * FROM {name}").fetchall() for name in tables}
        triggers = self.triggers()
        self.assertEqual(len(triggers), 18)
        self.apply()
        self.assertEqual(self.db.execute("PRAGMA user_version").fetchone(), (5,))
        self.assertEqual({name: self.db.execute(f"SELECT * FROM {name}").fetchall() for name in tables}, before)
        self.assertEqual(self.triggers(), triggers)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(self.db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
        self.assertEqual(self.db.execute("PRAGMA legacy_alter_table").fetchone(), (0,))

    def test_native_degree_and_source_local_metre_frames_store_original_values(self):
        self.apply()
        self.basis("native-gps", "GNSS_NATIVE", "deg")
        self.position("native-gps", latitude_deg=37.25, longitude_deg=127.75)
        self.basis("local-source", "SOURCE_LOCAL", "m")
        self.position("local-source", position_x_m=-1.5, position_y_m=2.25, position_z_m=-3.0)
        self.assertEqual(self.db.execute("""SELECT p.latitude_deg,p.longitude_deg,b.coordinate_frame
            FROM time_position p JOIN value_basis b ON b.basis_id=p.pos_basis_id
            WHERE b.basis_id='native-gps'""").fetchone(), (37.25, 127.75, "GNSS_NATIVE"))
        self.assertEqual(self.db.execute("""SELECT p.position_x_m,p.position_y_m,p.position_z_m,b.coordinate_frame
            FROM time_position p JOIN value_basis b ON b.basis_id=p.pos_basis_id
            WHERE b.basis_id='local-source'""").fetchone(), (-1.5, 2.25, -3.0, "SOURCE_LOCAL"))
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_frame_units_and_position_basis_kinds_are_still_enforced(self):
        self.apply()
        for frame, unit, kind in (("GNSS_NATIVE", "m", "position"), ("SOURCE_LOCAL", "deg", "position"),
                                  (None, "m", "position"), ("GNSS_NATIVE", "deg", "height")):
            with self.subTest(frame=frame, unit=unit, kind=kind):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.basis(str(uuid4()), frame, unit, kind=kind)

    def test_source_foreign_keys_and_immutable_basis_definitions_remain_enforced(self):
        self.apply()
        self.basis("local-source", "SOURCE_LOCAL", "m")
        with self.assertRaises(sqlite3.IntegrityError):
            self.position("local-source", file_id=uuid4().bytes, position_x_m=1.0)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "not overwritten"):
            self.db.execute("UPDATE value_basis SET definition_json='{}' WHERE basis_id='original-wgs84'")
        with self.assertRaises(sqlite3.IntegrityError):
            self.position("missing-basis", latitude_deg=37.0, longitude_deg=127.0)

    def test_v4_boolean_text_forms_remain_unchanged(self):
        self.apply()
        for word in ("true", "false", "TRUE", "False"):
            with self.subTest(word=word):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.db.execute("UPDATE control SET request_result=?", (word,))
        for value in ("0", "1"):
            self.db.execute("UPDATE control SET request_result=?", (value,))
            self.assertEqual(self.db.execute("SELECT request_result FROM control").fetchone(), (value,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE control SET event_role='invented'")

    def test_non_v4_guard_rejects_without_changing_existing_data(self):
        self.apply()
        before = list(self.db.iterdump())
        with self.assertRaises(sqlite3.IntegrityError):
            self.apply()
        self.assertEqual(list(self.db.iterdump()), before)
        self.assertEqual(self.db.execute("PRAGMA user_version").fetchone(), (5,))
