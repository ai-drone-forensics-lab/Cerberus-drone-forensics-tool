"""Exercise the final HOVER entry without pre-created parsing targets."""

from contextlib import closing
from pathlib import Path
import plistlib
import sqlite3
import unittest

import test_hover_detection_pipeline as fixtures
from cerberus_engine.cases.session import CaseSession
from cerberus_engine.evidence.intake import EvidenceInput, open_inputs
from plugins.hover_x1_pro.loading.pipeline import run_registered_pipeline


class HoverRegisteredPipelineTests(unittest.TestCase):
    def test_registered_preferences_reach_common_without_manual_targets_or_reparsing(self):
        fixture = fixtures.HoverDetectionPipelineTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.write(".com.apple.mobile_container_manager.metadata.plist", plistlib.dumps({"MCMMetadataIdentifier": "com.zerozerorobotics.hover"}))
        fixture.write("Library/Preferences/com.zerozerorobotics.hover.plist", plistlib.dumps({"loginAccount": "test@example.invalid"}))
        migration = Path(__file__).resolve().parents[3] / "database/common/migrations/0001_init.sql"
        with CaseSession(fixture.folder / "case", aircraft_model="Hover X1 Pro") as case:
            opened = open_inputs(case, ios=EvidenceInput(fixture.folder / "input")).evidence[0]
            result = run_registered_pipeline(case, opened.input_source_id, fixture.folder / "results",
                platform="ios", migration_path=migration, registry=fixture.registry)
            self.assertEqual(result["prepared_targets"], 2)
            self.assertEqual({outcome.status for outcome in result["mapped"]["outcomes"]}, {"parsed"})
            with closing(sqlite3.connect(opened.database_path)) as evidence:
                self.assertEqual(evidence.execute("SELECT count(*) FROM parse_run").fetchone()[0], 2)
            with closing(sqlite3.connect(result["common_db"])) as common:
                self.assertEqual(common.execute("SELECT account_email FROM app_info WHERE account_email IS NOT NULL").fetchall(), [("test@example.invalid",)])
                self.assertEqual(common.execute("PRAGMA user_version").fetchone()[0], 5)
                self.assertEqual(common.execute("SELECT count(*) FROM sqlite_schema WHERE type='trigger' AND name='trg_control_text_form'").fetchone()[0], 1)
                self.assertEqual(common.execute("PRAGMA integrity_check").fetchone(), ("ok",))
                self.assertFalse(common.execute("PRAGMA foreign_key_check").fetchall())
