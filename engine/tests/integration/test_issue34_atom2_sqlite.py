import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from engine.src.cerberus_engine.cases.session import CaseSession
from engine.src.cerberus_engine.detection.catalog import catalog_rules
from engine.src.cerberus_engine.detection.models import ParserProfile
from engine.src.cerberus_engine.detection.service import detect_artifacts, prepare_parsing_input
from engine.src.cerberus_engine.evidence.intake import EvidenceInput, open_inputs


_MAP_SCHEMA = """
    CREATE TABLE flightitemheader (
        id INTEGER PRIMARY KEY AUTOINCREMENT, date INTEGER, maxdistance INTEGER, uploadtag INTEGER,
        takeoffimg TEXT, batterysn TEXT, flightsn TEXT, lostimg TEXT, flightlogfile TEXT, maxwind REAL,
        userid INTEGER, miles INTEGER, duration INTEGER, maxheight INTEGER, flightno INTEGER,
        firdir TEXT, rcsn TEXT, dronetype INTEGER
    );
    CREATE TABLE localfileitem (
        id INTEGER PRIMARY KEY AUTOINCREMENT, altitude REAL, wb_cct INTEGER, isedit INTEGER, iso INTEGER,
        wbmode INTEGER, latitude REAL, makermodel TEXT, isvideo INTEGER, filesize INTEGER, isstar INTEGER,
        longitude_min REAL, longitude_sec REAL, lrv_filesize TEXT, capturetime TEXT, fnum_den INTEGER,
        fnum_num INTEGER, height INTEGER, longitude REAL, maincode INTEGER, venctype TEXT, isselect INTEGER,
        oldname TEXT, createtime TEXT, localabspath TEXT UNIQUE, fps REAL, latitude_sec REAL, latitude_min REAL,
        latituderef TEXT, exptime_den INTEGER, expmode INTEGER, width INTEGER, isdatehead INTEGER,
        exptime_num INTEGER, ev_den INTEGER, longituderef TEXT, ev_num INTEGER, mediatype INTEGER,
        filetime INTEGER, ratio TEXT
    );
"""
_CACHE_SCHEMA = """
    CREATE TABLE cfurl_cache_response (
        entry_ID, version, hash_value, storage_policy, request_key, time_stamp, partition
    );
    CREATE TABLE cfurl_cache_blob_data (entry_ID, response_object, request_object, proto_props, user_info);
    CREATE TABLE cfurl_cache_receiver_data (entry_ID, isDataOnFS, receiver_data);
"""


class Atom2SQLiteTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.rules = {rule.key: rule for rule in catalog_rules() if rule.key in {"POT05", "POT12"}}

    def test_map_database_requires_identifying_columns_and_only_prepares_an_empty_journal(self):
        source = self.root / "android"
        map_path = "data/user/0/com.ipotensic.atom/databases/map.db"
        nonempty_journal_path = "journal/databases/map.db"
        samples = {
            map_path: _MAP_SCHEMA,
            nonempty_journal_path: _MAP_SCHEMA,
            "other/databases/map.db": (
                "CREATE TABLE flightitemheader (id INTEGER PRIMARY KEY);"
                "CREATE TABLE localfileitem (id INTEGER PRIMARY KEY);"
            ),
        }
        for name, schema in samples.items():
            path = source / name
            path.parent.mkdir(parents=True)
            with closing(sqlite3.connect(path)) as db:
                db.executescript(schema)
        (source / (map_path + "-journal")).write_bytes(b"")
        (source / (nonempty_journal_path + "-journal")).write_bytes(b"Unverified rollback journal.")

        profile = ParserProfile("fixture.atom2.android.map", "1", "POT05", None, data_format="sqlite")
        with CaseSession(self.root / "map-case", aircraft_model="Potensic Atom2") as case:
            evidence, = open_inputs(case, android=EvidenceInput(source)).evidence
            result = detect_artifacts(case, evidence.input_source_id, rules=(self.rules["POT05"],),
                                      parser_profiles=(profile,), available_profiles=((profile.key, profile.version),))
            self.assertEqual(
                {candidate.original_path: (candidate.status, candidate.reason) for candidate in result.candidates},
                {
                    map_path: ("READY", "TARGET_READY"),
                    nonempty_journal_path: ("READY", "TARGET_READY"),
                    "other/databases/map.db": ("UNCONFIRMED", "FORMAT_UNCONFIRMED"),
                },
            )
            prepared = prepare_parsing_input(case, evidence.input_source_id)
            self.assertIsNotNone(prepared)
            target, = prepared.targets
            self.assertEqual((target.profile_key, target.data_format), (profile.key, "sqlite"))
            files = {member.file_role: member for member in target.files}
            self.assertEqual(set(files), {"primary", "journal"})
            self.assertEqual(files["primary"].original_path, map_path)
            journal = files["journal"]
            self.assertEqual(journal.original_path, map_path + "-journal")
            self.assertEqual(journal.work_path, files["primary"].work_path.with_name("map.db-journal"))
            self.assertEqual(journal.work_path.read_bytes(), b"")
            self.assertFalse(journal.is_required)
            failed = next(item for item in result.candidates if item.original_path == nonempty_journal_path)
            with closing(sqlite3.connect(evidence.database_path)) as db:
                self.assertEqual(db.execute(
                    "SELECT reason_code FROM audit_event "
                    "WHERE event_type = 'artifact_target_preparation_failed' AND target_id = ?",
                    (failed.target_id.bytes,),
                ).fetchall(), [("UNSAFE_WORKSPACE_LAYOUT",)])

    def test_url_cache_prepares_with_optional_registered_shm(self):
        live = self.root / "live.db"
        suffixes = {"primary": "", "wal": "-wal", "shm": "-shm"}
        with closing(sqlite3.connect(live)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA wal_autocheckpoint=0")
            db.executescript(_CACHE_SCHEMA)
            db.execute("INSERT INTO cfurl_cache_response (entry_ID) VALUES (1)")
            db.commit()
            snapshot = {role: live.with_name(live.name + suffix).read_bytes() for role, suffix in suffixes.items()}

        profile = ParserProfile("fixture.atom2.ios.cache", "1", "POT12", None, data_format="sqlite")
        for include_shm in (False, True):
            with self.subTest(include_shm=include_shm):
                source = self.root / f"ios-{include_shm}"
                database = source / "Library" / "Caches" / "com.ipotensic.potensiceve" / "Cache.db"
                database.parent.mkdir(parents=True)
                expected_roles = set(suffixes) if include_shm else {"primary", "wal"}
                for role in expected_roles:
                    database.with_name(database.name + suffixes[role]).write_bytes(snapshot[role])

                with CaseSession(self.root / f"cache-case-{include_shm}", aircraft_model="Potensic Atom2") as case:
                    evidence, = open_inputs(case, ios=EvidenceInput(source)).evidence
                    result = detect_artifacts(case, evidence.input_source_id, rules=(self.rules["POT12"],),
                                              parser_profiles=(profile,),
                                              available_profiles=((profile.key, profile.version),))
                    candidate = next(item for item in result.candidates if item.original_path.endswith("/Cache.db"))
                    self.assertEqual((candidate.status, candidate.reason), ("READY", "TARGET_READY"))
                    prepared = prepare_parsing_input(case, evidence.input_source_id)
                    self.assertIsNotNone(prepared)
                    target, = prepared.targets
                    self.assertEqual(candidate.target_id, target.target_id)
                    files = {file.file_role: file for file in target.files}
                    self.assertEqual(set(files), expected_roles)
                    self.assertTrue(files["wal"].is_required)
                    if include_shm:
                        self.assertFalse(files["shm"].is_required)
                    primary_path = files["primary"].work_path
                    for role, member in files.items():
                        self.assertEqual(member.work_path, primary_path.with_name(primary_path.name + suffixes[role]))
                        self.assertEqual(member.work_path.read_bytes(), snapshot[role])
                    self.assertEqual(
                        {item["relation_type"] for item in target.decision_detail["relations"]},
                        {"HAS_WAL", "HAS_SHM"} if include_shm else {"HAS_WAL"},
                    )

                    if not include_shm:
                        primary_path.with_name(primary_path.name + "-shm").write_bytes(snapshot["shm"])
                        self.assertIsNone(prepare_parsing_input(case, evidence.input_source_id))
                        with closing(sqlite3.connect(evidence.database_path)) as db:
                            self.assertEqual(db.execute(
                                "SELECT reason_code FROM audit_event WHERE event_type = 'artifact_target_preparation_failed'"
                            ).fetchall(), [("UNSAFE_WORKSPACE_LAYOUT",)])
