"""Opt-in real-engine transport checks: CERBERUS_ENGINE_CONFIG must be configured."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import plistlib
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
CONFIG = os.environ.get("CERBERUS_ENGINE_CONFIG")


@unittest.skipUnless(CONFIG, "Set CERBERUS_ENGINE_CONFIG to run real-engine checks")
class DesktopBridgeTests(unittest.TestCase):
    def setUp(self):
        directory = ROOT / ".local/desktop-integration/tests"
        directory.mkdir(parents=True, exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=directory)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.config = json.loads(Path(CONFIG).read_text("utf-8-sig"))
        self.request = {"manufacturer": "HOVERAir", "model": "X1 Pro", "sourceFolders": {"ios": str(self.source)},
                        "flightRecords": [], "caseDirectory": str(self.root / "case")}

    def invoke(self):
        path = self.root / "request.json"
        path.write_text(json.dumps(self.request), "utf-8")
        completed = subprocess.run([self.config["python"], str(ROOT / "eng/desktop_bridge.py"), "--request", str(path), "--config", CONFIG],
                                   capture_output=True, text=True, encoding="utf-8", env={**os.environ, "PYTHONUTF8": "1"}, timeout=90)
        return completed, [json.loads(line) for line in completed.stdout.splitlines()]

    def fixture(self):
        (self.source / ".com.apple.mobile_container_manager.metadata.plist").write_bytes(plistlib.dumps({"MCMMetadataIdentifier": "com.zerozerorobotics.hover"}))
        path = self.source / "Library/Preferences/com.zerozerorobotics.hover.plist"
        path.parent.mkdir(parents=True)
        path.write_bytes(plistlib.dumps({"loginAccount": "bridge-fixture@example.invalid"}))

    def test_real_pipeline_and_database_completion(self):
        self.fixture()
        before = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in self.source.rglob("*") if p.is_file()}
        completed, messages = self.invoke()
        self.assertEqual(completed.returncode, 0, completed.stderr)
        stages = [m["stage"] for m in messages if m["type"] == "progress"]
        self.assertEqual(list(dict.fromkeys(stages)), ["Detection", "Parsing", "Mapping", "Normalization", "CommonDatabase", "Analysis", "AnalysisDatabase"])
        result = messages[-1]["result"]
        with closing(sqlite3.connect(Path(result["analysisDatabase"]).as_uri() + "?mode=ro", uri=True)) as db:
            self.assertEqual(db.execute("SELECT status FROM analysis_run").fetchone()[0], "done")
            self.assertEqual(result["recordCount"], db.execute("SELECT count(*) FROM norm_record").fetchone()[0])
        self.assertEqual(before, {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in self.source.rglob("*") if p.is_file()})

    def test_multiple_sources_append_before_one_analysis(self):
        self.fixture()
        android = self.root / "android"
        android.mkdir()
        (android / "2026-10-19.log").write_text("2026-10-19 12:00:00.123 child DEBUG CUSTOM # cn.zerozero.proto.h130.FlightRealtimeLog@a1 boot_timestamp:100 realtime_info{timestamp:1792387095000}\n", "utf-8")
        self.request["sourceFolders"]["android"] = str(android)
        completed, messages = self.invoke()
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(sum(m["type"] == "source" for m in messages), 2)
        result = messages[-1]["result"]
        with closing(sqlite3.connect(Path(result["analysisDatabase"]).as_uri() + "?mode=ro", uri=True)) as db:
            self.assertEqual({r[0] for r in db.execute("SELECT DISTINCT source_type FROM norm_record")}, {"ios", "android"})
            self.assertEqual(db.execute("SELECT count(*) FROM analysis_run").fetchone()[0], 1)

    def test_no_ready_target_has_error_and_no_success(self):
        (self.source / "unrecognized.txt").write_text("unsupported", "utf-8")
        completed, messages = self.invoke()
        self.assertNotEqual(completed.returncode, 0)
        self.assertEqual(messages[-1]["type"], "error")
        self.assertFalse(any(m["type"] == "result" for m in messages))
        self.assertFalse((self.root / "case/analysis.sqlite3").exists())

    def test_existing_case_is_never_overwritten(self):
        path = self.root / "case"
        path.mkdir()
        sentinel = path / "keep.txt"
        sentinel.write_text("preserve", "utf-8")
        completed, messages = self.invoke()
        self.assertNotEqual(completed.returncode, 0)
        self.assertEqual(messages[-1]["type"], "error")
        self.assertEqual(sentinel.read_text("utf-8"), "preserve")
        self.assertEqual(list(path.iterdir()), [sentinel])

    def test_unavailable_complete_plugin_is_not_simulated(self):
        self.request.update(manufacturer="Unknown", model="Unsupported")
        completed, messages = self.invoke()
        self.assertNotEqual(completed.returncode, 0)
        self.assertEqual(messages[-1]["type"], "error")
        self.assertFalse((self.root / "case").exists())


if __name__ == "__main__":
    unittest.main()
