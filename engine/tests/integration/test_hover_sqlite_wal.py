"""Read committed HOVER rows that exist only in a registered SQLite WAL."""

from contextlib import closing
from dataclasses import replace
import hashlib
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from uuid import uuid4

from cerberus_engine.parsing.errors import ParserError
from cerberus_engine.parsing.models import ParsingTarget, TargetFile
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.plugin_runtime import PluginRegistry
from plugins.hover_x1_pro.parsing.aircraft import MEDIA_COLUMNS, get_profiles as aircraft_profiles
from plugins.hover_x1_pro.parsing.ios import get_profiles as ios_profiles


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class HoverSqliteWalTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def fixture(self, platform, name):
        path = self.folder / (name + ".sqlite")
        connection = sqlite3.connect(path)
        self.addCleanup(connection.close)
        if name == "analytics":
            connection.execute("CREATE TABLE ZZDataCache(id INTEGER,timeStamp INTEGER,content TEXT,type INTEGER)")
            table, insert, values = "ZZDataCache", "INSERT INTO ZZDataCache VALUES(?,?,?,?)", (
                1, 1792387095000, '{"attributes":{"sn":"WAL-SN"}}', 0)
        else:
            connection.execute("CREATE TABLE MEDIADATA(" + ",".join('"' + key + '"' for key in MEDIA_COLUMNS) + ")")
            connection.execute("CREATE TABLE MEDIATOTAL(video,picture,userid)")
            values = [None] * len(MEDIA_COLUMNS)
            values[MEDIA_COLUMNS.index("uuid")] = "WAL-MEDIA"
            table, insert = "MEDIADATA", "INSERT INTO MEDIADATA VALUES(" + ",".join("?" for _ in values) + ")"
        connection.commit()
        self.assertEqual(connection.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        connection.execute("PRAGMA wal_autocheckpoint=0")
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        connection.execute(insert, values)
        connection.commit()
        wal = Path(str(path) + "-wal")
        self.assertGreater(wal.stat().st_size, 0)
        main_only = self.folder / (name + "-without-wal.sqlite")
        shutil.copyfile(path, main_only)
        with closing(sqlite3.connect(main_only.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)
        input_id = uuid4()
        files = tuple(TargetFile(uuid4(), input_id, name + suffix, role, required, source,
                                digest(source), digest(source), source_platform=platform)
                      for source, suffix, role, required in ((path, ".sqlite", "primary", True),
                                                            (wal, ".sqlite-wal", "WAL", False)))
        profile_id = f"hover.x1_pro.{platform}.{name}"
        target = ParsingTarget(uuid4(), uuid4(), profile_id, "1", "READY", files,
                               manufacturer="Hover", device_model="Hover X1 Pro")
        profiles = ios_profiles() if platform == "ios" else aircraft_profiles()
        profile = next(item for item in profiles if item.profile_key == profile_id)
        return target, profile, path, wal

    def check_wal_row(self, platform, name, expected_field, expected):
        target, profile, path, wal = self.fixture(platform, name)
        before = digest(path), digest(wal)
        registry = PluginRegistry()
        registry.register(profile)
        result = ParserRunner(registry).run(target)
        self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
        self.assertEqual(result.produced_record_count, 1)
        fields = {field.field_path: field.value for record in result.records for field in record.fields}
        self.assertEqual(fields[expected_field], expected)
        self.assertEqual((digest(path), digest(wal)), before)

    def test_ios_analytics_reads_uppercase_wal_without_changing_original_bytes(self):
        self.check_wal_row("ios", "analytics", "ZZDataCache.content.attributes.sn", "WAL-SN")

    def test_aircraft_media_reads_uppercase_wal_without_changing_original_bytes(self):
        self.check_wal_row("aircraft", "media_db", "MEDIADATA.uuid", "WAL-MEDIA")

    def test_registered_optional_wal_without_a_work_path_cannot_succeed_with_zero_rows(self):
        target, profile, path, wal = self.fixture("ios", "analytics")
        target = replace(target, files=(target.files[0], replace(target.files[1], path=None)))
        registry = PluginRegistry()
        registry.register(profile)
        before = digest(path), digest(wal)
        result = ParserRunner(registry).run(target)
        self.assertEqual(result.status, "FAILED")
        self.assertEqual(result.produced_record_count, 0)
        self.assertIn("INPUT_NOT_FOUND", {item.code for item in result.diagnostics})
        self.assertEqual((digest(path), digest(wal)), before)

    def test_declared_required_wal_cannot_succeed_as_an_empty_main_database(self):
        target, profile, _, _ = self.fixture("ios", "analytics")
        target = replace(target, files=target.files[:1])
        profile = replace(profile, extractions=tuple(replace(item, options={
            **item.options, "required_companions": ("wal",)}) for item in profile.extractions))
        registry = PluginRegistry()
        registry.register(profile)
        try:
            result = ParserRunner(registry).run(target)
        except ParserError as error:
            self.assertEqual(error.diagnostic.code, "INPUT_NOT_FOUND")
        else:
            self.assertEqual(result.status, "FAILED")
            self.assertIn("INPUT_NOT_FOUND", {item.code for item in result.diagnostics})
            self.assertEqual(result.produced_record_count, 0)


if __name__ == "__main__":
    unittest.main()
