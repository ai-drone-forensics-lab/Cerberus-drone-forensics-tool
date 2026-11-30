"""Observation reports preserve completed runs, evidence pointers and unknowns."""

from contextlib import closing, redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
import sqlite3
import unittest

from cerberus_engine.analysis.errors import AnalysisError
from cerberus_engine.analysis.report import build_report, main, render_markdown
import test_analysis_run as fixtures


class AnalysisReportTests(fixtures.EngineCase):
    def seed(self):
        run = self.common.run("report-run")
        for name, when, mode in (("a", 100, "Follow"), ("b", 101, "Follow"), ("c", 102, "Return")):
            self.common.record(run, name, "android")
            self.common.sample(run, name, when, role="State", lat=37.5, lon=126.5)
            self.common.behavior(run, name, flight_mode=mode)
            self.common.control(run, name, when, event_role="control_input", stick=(512, 900, 512, 512))
        self.common.record(run, "untimed", "ios")
        self.common.behavior(run, "untimed", tracking_state="raw20")
        return self.analyse()

    def test_report_does_not_modify_databases_or_make_actions_from_states(self):
        summary = self.seed()
        before = self.analysis.read_bytes(), self.common.path.read_bytes()
        report = build_report(self.analysis)
        self.assertEqual(report["analysis_run"]["analysis_run_id"], summary.analysis_run_id)
        self.assertEqual(report["coverage"]["records"], 4)
        self.assertEqual(report["coverage"]["without_time"], 1)
        self.assertEqual(report["actions"], [])
        self.assertTrue(report["states"])
        self.assertTrue(all(row["activity"] == "undetermined" for row in report["control_axes"]))
        self.assertTrue(all(row["neutral"] == row["non_neutral"] == 0 for row in report["control_parts"]))
        self.assertEqual(report["coverage"]["unresolved_analysis_record_ids"], [])
        self.assertEqual(before, (self.analysis.read_bytes(), self.common.path.read_bytes()))
        self.assertEqual(build_report(self.analysis), report)

    def test_multi_run_selection_cannot_mix_old_results(self):
        first = self.seed()
        second = self.analyse()
        with self.assertRaisesRegex(AnalysisError, "Select --run"):
            build_report(self.analysis)
        for selected in (first.analysis_run_id, second.analysis_run_id):
            report = build_report(self.analysis, run_id=selected)
            self.assertEqual(report["analysis_run"]["analysis_run_id"], selected)
            self.assertTrue(all(row["analysis_run_id"] == selected for row in report["sessions"]))
            expected = set(r[0] for r in self.rows("SELECT record_id FROM norm_record WHERE analysis_run_id=?", selected))
            self.assertLessEqual({int(r) for r in report["record_refs"]}, expected)
        with self.assertRaisesRegex(AnalysisError, "does not exist"):
            build_report(self.analysis, run_id=999)

    def test_invalid_schema_and_incomplete_run_are_rejected_without_creating_input(self):
        missing = self.folder / "absent.db"
        with self.assertRaises(FileNotFoundError):
            build_report(missing)
        self.assertFalse(missing.exists())
        self.seed()
        with closing(sqlite3.connect(self.analysis)) as db, db:
            db.execute("UPDATE analysis_run SET status='failed'")
        with self.assertRaisesRegex(AnalysisError, "completed"):
            build_report(self.analysis)
        with closing(sqlite3.connect(self.analysis)) as db, db:
            db.execute("PRAGMA user_version=6")
        with self.assertRaisesRegex(AnalysisError, "schema 7"):
            build_report(self.analysis)

    def test_cli_refuses_overwrites_duplicate_outputs_and_invalid_timezone(self):
        self.seed()
        output = self.folder / "report.md"
        output.write_text("keep", encoding="utf-8")
        with redirect_stderr(StringIO()), redirect_stdout(StringIO()):
            self.assertEqual(main(["--analysis", str(self.analysis), "--markdown", str(output)]), 1)
            self.assertEqual(main(["--analysis", str(self.analysis), "--json", str(output), "--markdown", str(output)]), 1)
            self.assertEqual(main(["--analysis", str(self.analysis), "--json", str(self.analysis)]), 1)
            new = self.folder / "new.json"
            self.assertEqual(main(["--analysis", str(self.analysis), "--json", str(new), "--markdown",
                                   str(self.folder / "new.md"), "--timezone", "invalid-zone"]), 1)
        self.assertEqual(output.read_text(encoding="utf-8"), "keep")
        self.assertFalse(new.exists())

    def test_markdown_preserves_unknowns_and_escapes_source_labels(self):
        self.seed()
        report = build_report(self.analysis)
        report["states"][0]["reference"] = {"label": "<script>|break\nheading`"}
        text = render_markdown(report, timezone="Asia/Seoul")
        self.assertIn("+09:00", text)
        self.assertIn("&lt;script&gt;\\|break heading\\`", text)
        self.assertNotIn("<script>", text)
        self.assertIn("RC unknown은 중립이 아닙니다", text)
        self.assertIn("미확정", text)
        self.assertIn("세션 밖", text)

    def test_measurement_references_values_and_relative_clocks_are_preserved(self):
        f = fixtures.ContractTest()
        f.setUp()
        self.addCleanup(f.doCleanups)
        run = f.common.run(fixtures.uid("measurement-run"))
        for name, elapsed, height in (("r1", 10.0, -1.5), ("r2", 11.0, 3.0)):
            f.rec(run, name, "aircraft")
            item = f.item(run, name, "height", height, clock="relative")
            f.common.sample(run, fixtures.uid(name), elapsed=("boot_elapsed_s", elapsed),
                            role="State", quality=f.envelope([item]))
        f.analyse()
        report = build_report(f.analysis, include_values=True)
        self.assertEqual(report["coverage"]["measurement_samples"], 2)
        self.assertEqual([row["value"] for row in report["measurement_values"]], [-1.5, 3.0])
        self.assertTrue(all(row["reference_status"] == "unconfirmed" for row in report["measurements"]))
        self.assertTrue(all(row["utc_s"] is None for row in report["record_refs"].values()))
        self.assertEqual(report["coverage"]["unresolved_analysis_record_ids"], [])
        text = render_markdown(report)
        self.assertNotIn("1970-", text)
        self.assertIn("boot", text)

    def test_json_and_markdown_cli_match_and_input_hash_is_unchanged(self):
        self.seed()
        digest = sha256(self.analysis.read_bytes()).hexdigest()
        js, md = self.folder / "out.json", self.folder / "out.md"
        with redirect_stdout(StringIO()):
            self.assertEqual(main(["--analysis", str(self.analysis), "--json", str(js),
                                   "--markdown", str(md), "--timezone", "Asia/Seoul"]), 0)
        report = json.loads(js.read_text(encoding="utf-8"))
        self.assertEqual(md.read_text(encoding="utf-8"), render_markdown(report, timezone="Asia/Seoul"))
        self.assertEqual(sha256(self.analysis.read_bytes()).hexdigest(), digest)

    def test_existing_actions_keep_their_steps_and_evidence(self):
        f = fixtures.EventActionTest()
        f.setUp()
        self.addCleanup(f.doCleanups)
        run = f.common.run("action-run")
        f.keyed(run, "start", 100.0, "F")
        f.keyed(run, "end", 200.0, "F")
        f.ctl(run, "req", 110.0, event_role="request", command="ai", params='{"code":6}')
        f.ctl(run, "rep", 110.1, event_role="response", result="1")
        f.ctl(run, "exec", 110.2, event_role="command_state", state='{"code":6,"now":"run"}', role="Ai")
        f.analyse()
        report = build_report(f.analysis)
        self.assertEqual(len(report["actions"]), 1)
        self.assertEqual(len(report["action_events"]), 3)
        self.assertEqual(report["actions"][0]["execute_verdict"], "user_request")
        self.assertTrue(all(str(row["record_id"]) in report["record_refs"] for row in report["action_events"]))
        self.assertEqual(report["coverage"]["unresolved_analysis_record_ids"], [])
        self.assertIn("user_request", render_markdown(report))


if __name__ == "__main__":
    unittest.main()
