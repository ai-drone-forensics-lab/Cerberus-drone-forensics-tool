from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from engine.src.cerberus_engine.cases.session import CaseSession
from engine.src.cerberus_engine.detection.catalog import catalog_rules
from engine.src.cerberus_engine.detection.models import CompanionRule, ParserProfile
from engine.src.cerberus_engine.detection.service import detect_artifacts, prepare_parsing_input
from engine.src.cerberus_engine.evidence.intake import EvidenceInput, open_inputs


class Atom2DetectionPolicyTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.case = self.enterContext(CaseSession(root / "case", aircraft_model="Potensic Atom2"))
        self.source = root / "source"
        self.source.mkdir()

    def _rule(self, artifact_key):
        return next(rule for rule in catalog_rules() if rule.key == artifact_key)

    def test_only_a_selected_profile_can_persist_a_blocked_target(self):
        dcim = self.source / "ATOM_001" / "DCIM"
        dcim.mkdir(parents=True)
        (dcim / "PTSC_0001.SRT").write_text(
            "1\n00:00:00,000 --> 00:00:01,000\nH:0m D:0m HS:0m/s DS:0m/s GPS:(0.000000,0.000000)\n\n",
            encoding="utf-8",
        )
        (dcim / "PTSC_0002.SRT").write_text(
            "1\n00:00:00,000 --> 00:00:01,000\nRegular captions\n\n", encoding="utf-8",
        )
        evidence, = open_inputs(self.case, aircraft=EvidenceInput(self.source)).evidence
        rules = (self._rule("POT15"),)
        unselected = detect_artifacts(self.case, evidence.input_source_id, rules=rules, parser_profiles=())
        outcomes = {Path(item.original_path).name: item for item in unselected.candidates}
        self.assertEqual((outcomes["PTSC_0001.SRT"].status, outcomes["PTSC_0001.SRT"].reason, outcomes["PTSC_0001.SRT"].target_id),
                         ("BLOCKED", "NO_COMPATIBLE_PROFILE", None))
        self.assertEqual((outcomes["PTSC_0002.SRT"].status, outcomes["PTSC_0002.SRT"].target_id), ("UNCONFIRMED", None))
        with closing(sqlite3.connect(evidence.database_path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM parsing_target").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM audit_event WHERE event_type='artifact_detection_decision'").fetchone(), (2,))

        profile = ParserProfile(
            "atom2.srt", "1", "POT15", outcomes["PTSC_0001.SRT"].format_version,
            companions=(CompanionRule(".companion", "companion", True, "REQUIRES_COMPANION"),),
        )
        selected = detect_artifacts(
            self.case, evidence.input_source_id, rules=rules, parser_profiles=(profile,),
            available_profiles={(profile.key, profile.version)},
        )
        blocked = next(item for item in selected.candidates if item.original_path.endswith("PTSC_0001.SRT"))
        self.assertEqual((blocked.status, blocked.reason), ("BLOCKED", "REQUIRED_FILE_UNAVAILABLE"))
        self.assertIsNotNone(blocked.target_id)
        with closing(sqlite3.connect(evidence.database_path)) as db:
            self.assertEqual(db.execute("SELECT target_status FROM parsing_target").fetchall(), [("BLOCKED",)])
        self.assertIsNone(prepare_parsing_input(self.case, evidence.input_source_id))

    def test_ios_app_log_without_wire_frames_stays_unconfirmed(self):
        logs = self.source / "Documents" / "AppLogs"
        logs.mkdir(parents=True)
        (logs / "iOS_APP_LOG_20261012101022.log").write_text(
            "2026-10-12 10:10:22.000 [INFO] Application opened\n", encoding="utf-8",
        )
        evidence, = open_inputs(self.case, ios=EvidenceInput(self.source)).evidence
        found = detect_artifacts(self.case, evidence.input_source_id, rules=(self._rule("POT13"),))
        candidate, = found.candidates
        self.assertEqual((candidate.status, candidate.reason, candidate.target_id),
                         ("UNCONFIRMED", "FORMAT_UNCONFIRMED", None))
