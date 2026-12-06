"""Run the engine command from registration through verified Common persistence."""

from contextlib import closing, redirect_stdout
import io
import json
from pathlib import Path
import plistlib
import sqlite3
import tempfile
import unittest

from cerberus_engine.__main__ import main
from cerberus_engine.cases.session import CaseSession
from cerberus_engine.evidence.intake import EvidenceInput, open_inputs


class CasePipelineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.sources = self.root / "input"
        self.sources.mkdir()

    def register(self):
        case_dir = self.root / "case"
        with CaseSession(case_dir, aircraft_model="Hover X1 Pro") as case:
            opened, = open_inputs(case, ios=EvidenceInput(self.sources)).evidence
            self.assertEqual(opened.status, "SUCCEEDED")
        return case_dir, opened

    def command(self, case_dir, opened, *extra):
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(["--case-dir", str(case_dir), "--input-source-id", str(opened.input_source_id),
                         "--output-dir", str(self.root / "results"), *extra])
        return code, json.loads(output.getvalue())

    def test_cli_detects_calls_hover_once_and_loads_common_v5(self):
        (self.sources / ".com.apple.mobile_container_manager.metadata.plist").write_bytes(plistlib.dumps({
            "MCMMetadataIdentifier": "com.zerozerorobotics.hover"}))
        path = self.sources / "Library/Preferences/com.zerozerorobotics.hover.plist"
        path.parent.mkdir(parents=True)
        path.write_bytes(plistlib.dumps({"loginAccount": "fixture@example.invalid"}))
        case_dir, opened = self.register()
        code, result = self.command(case_dir, opened)
        self.assertEqual(code, 0, result)
        self.assertEqual(result["status"], "SUCCEEDED")
        self.assertEqual(result["prepared_targets"], 2)
        self.assertEqual(result["mapped"]["record_count"], 3)
        self.assertEqual(result["normalized"]["status_counts"], {"completed": 3})
        self.assertIn("basis", result)
        with closing(sqlite3.connect(opened.database_path)) as evidence:
            self.assertEqual(evidence.execute("SELECT count(*) FROM parse_run").fetchone()[0], 2)
            self.assertEqual(evidence.execute("SELECT count(DISTINCT target_id) FROM parse_run").fetchone()[0], 2)
        with closing(sqlite3.connect(result["common_db"])) as common:
            self.assertEqual(common.execute("PRAGMA user_version").fetchone()[0], 5)
            self.assertEqual(common.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertFalse(common.execute("PRAGMA foreign_key_check").fetchall())
            self.assertEqual(common.execute("SELECT account_email FROM app_info WHERE account_email IS NOT NULL").fetchall(),
                             [("fixture@example.invalid",)])

    def test_no_ready_target_is_not_reported_as_success(self):
        (self.sources / "unrecognized.txt").write_text("unrecognized fixture", encoding="utf-8")
        case_dir, opened = self.register()
        code, result = self.command(case_dir, opened)
        self.assertEqual(code, 1)
        self.assertEqual(result["status"], "NO_READY_TARGETS")
        self.assertEqual(result["prepared_targets"], 0)
        self.assertFalse((self.root / "results/common.sqlite3").exists())

    def test_two_case_inputs_append_to_one_common_database(self):
        second = self.root / 'second-input'
        second.mkdir()
        opened_inputs = []
        case_dir = self.root / 'case'
        with CaseSession(case_dir, aircraft_model='Hover X1 Pro') as case:
            for source, email in ((self.sources, 'first@example.invalid'), (second, 'second@example.invalid')):
                (source / '.com.apple.mobile_container_manager.metadata.plist').write_bytes(plistlib.dumps({
                    'MCMMetadataIdentifier': 'com.zerozerorobotics.hover'}))
                path = source / 'Library/Preferences/com.zerozerorobotics.hover.plist'
                path.parent.mkdir(parents=True)
                path.write_bytes(plistlib.dumps({'loginAccount': email}))
                opened, = open_inputs(case, ios=EvidenceInput(source)).evidence
                opened_inputs.append(opened)
        common_paths = []
        for index, opened in enumerate(opened_inputs):
            output = io.StringIO()
            with redirect_stdout(output):
                code = main(['--case-dir', str(case_dir), '--input-source-id', str(opened.input_source_id),
                             '--output-dir', str(self.root / ('results-' + str(index)))])
            result = json.loads(output.getvalue())
            self.assertEqual(code, 0, result)
            common_paths.append(result['common_db'])
        self.assertEqual(common_paths[0], common_paths[1])
        self.assertEqual(Path(common_paths[0]), case_dir / 'common.sqlite3')
        with closing(sqlite3.connect(common_paths[0])) as common:
            self.assertEqual(common.execute('SELECT count(DISTINCT source_input_ref) FROM source_record').fetchone()[0], 2)
            self.assertEqual(common.execute('SELECT count(DISTINCT case_ref) FROM common_run').fetchone()[0], 1)
            self.assertCountEqual(common.execute('SELECT account_email FROM app_info WHERE account_email IS NOT NULL').fetchall(),
                                  [('first@example.invalid',), ('second@example.invalid',)])
            self.assertFalse(common.execute('PRAGMA foreign_key_check').fetchall())

    def test_registered_platform_conflict_is_rejected_before_parsing(self):
        (self.sources / "unrecognized.txt").write_text("fixture", encoding="utf-8")
        case_dir, opened = self.register()
        errors = io.StringIO()
        from contextlib import redirect_stderr
        with redirect_stderr(errors):
            code = main(["--case-dir", str(case_dir), "--input-source-id", str(opened.input_source_id),
                         "--output-dir", str(self.root / "results"), "--platform", "android"])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(errors.getvalue())["error"]["code"], "PIPELINE_INPUT_INVALID")
        with closing(sqlite3.connect(opened.database_path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM parse_run").fetchone()[0], 0)

    def test_missing_migrations_fail_before_any_parse_attempt(self):
        (self.sources / ".com.apple.mobile_container_manager.metadata.plist").write_bytes(plistlib.dumps({
            "MCMMetadataIdentifier": "com.zerozerorobotics.hover"}))
        case_dir, opened = self.register()
        migrations = self.root / "empty-migrations"
        migrations.mkdir()
        errors = io.StringIO()
        from contextlib import redirect_stderr
        with redirect_stderr(errors):
            code = main(["--case-dir", str(case_dir), "--input-source-id", str(opened.input_source_id),
                         "--output-dir", str(self.root / "results"), "--common-migrations", str(migrations)])
        self.assertEqual(code, 2)
        with closing(sqlite3.connect(opened.database_path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM parse_run").fetchone()[0], 0)
