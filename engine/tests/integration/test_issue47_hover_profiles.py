"""Exercise HOVER format variants through automatic target preparation."""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import plistlib
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from engine.src.cerberus_engine.cases.session import CaseSession
from engine.src.cerberus_engine.detection.catalog import catalog_rules
from engine.src.cerberus_engine.detection.models import CompanionRule, ParserProfile
from engine.src.cerberus_engine.detection.service import detect_and_prepare_inputs
from engine.src.cerberus_engine.evidence.intake import EvidenceInput, open_inputs


_PACKAGE = "com.zerozerorobotics.hover"
_SESSION = f"data/user/0/{_PACKAGE}/files/.crashlytics.v3/{_PACKAGE}/open-sessions"
_PROFILE_PREFIX = "hover.x1_pro."
_MODEL = "Hover X1 Pro"
_PLUGIN_PATH = Path(__file__).resolve().parents[3] / "plugins" / "hover_x1_pro" / "plugin.py"
_PREFERENCES = {"loginAccount": "fixture@example.invalid"}
_CONTAINER = {"MCMMetadataIdentifier": _PACKAGE}
_SAMPLES = {
    "aircraft": {
        "persist/hover.sn": (b"board=TEST\nhover=SN-TEST\n", "HOV05", "text", "serial"),
        "persist/configs/captain_trajectory_settings.prototxt": (
            b'unit_info { version: "1" }\ncaptain_trajectory_settings { public_settings { gesture_return_enable: true } }\n',
            "HOV05", "prototxt", "trajectory_settings",
        ),
    },
    "android": {
        f"{_SESSION}/same/native/app.json": (
            json.dumps({"app_identifier": _PACKAGE, "version_name": "1", "version_code": 1}).encode(),
            "HOV13", "json", "stored_app",
        ),
        f"{_SESSION}/same/native/device.json": (
            b'{"build_model":"fixture","state":0}', "HOV13", "json", "stored_device",
        ),
    },
    "ios": {
        f"Library/Preferences/{_PACKAGE}.plist": (plistlib.dumps(_PREFERENCES), "HOV10", "plist", "preferences"),
        ".com.apple.mobile_container_manager.metadata.plist": (
            plistlib.dumps(_CONTAINER), "HOV10", "plist", "container_metadata",
        ),
    },
}


class HoverProfileHandoffTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.inputs_by_platform = {}
        for platform, files in _SAMPLES.items():
            path = self.root / platform
            for name, (value, _, _, _) in files.items():
                self._write(path / name, value)
            self.inputs_by_platform[platform] = EvidenceInput(path)
        self.rules = tuple(rule for rule in catalog_rules() if rule.key in {"HOV05", "HOV10", "HOV13"})

    @staticmethod
    def _write(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value)

    def test_verified_variants_select_one_prepared_profile_and_keep_the_companion(self):
        rejected_paths = {
            "aircraft": (),
            "android": (
                f"{_SESSION}/orphan/native/device.json",
                f"{_SESSION}/foreign/native/app.json",
                f"{_SESSION}/foreign/native/device.json",
                f"{_SESSION}/mixed/native/app.json",
            ),
            "ios": (f"conflict/Library/Preferences/{_PACKAGE}.plist",),
        }
        for name, content in zip(rejected_paths["android"], (
            b'{"build_model":"orphan"}',
            b'{"app_identifier":"fixture.other.vendor","version_name":"1","version_code":1}',
            b'{"build_model":"foreign"}',
            json.dumps({"app_identifier": _PACKAGE, "version_name": "1", "version_code": 1,
                        "build_model": "ambiguous"}).encode(),
        ), strict=True):
            self._write(self.root / "android" / name, content)
        self._write(self.root / "ios" / rejected_paths["ios"][0], plistlib.dumps({**_PREFERENCES, **_CONTAINER}))
        companion = CompanionRule(None, "session_app", True, "SAME_CRASH_SESSION",
                                  verified_file_key="companion_app_file_id")
        profiles = tuple(
            ParserProfile(f"{_PROFILE_PREFIX}{platform}.{variant}", "1", artifact, None,
                          aircraft_model=_MODEL, manufacturer="Hover",
                          companions=(companion,) if variant == "stored_device" else (),
                          data_format=data_format, format_variant=variant)
            for platform, files in _SAMPLES.items() for _, artifact, data_format, variant in files.values()
        )
        available = {(profile.key, profile.version) for profile in profiles}
        with CaseSession(self.root / "case", aircraft_model=_MODEL) as case:
            evidence = open_inputs(case, **self.inputs_by_platform).evidence
            self.assertEqual([item.status for item in evidence], ["SUCCEEDED"] * 3)
            results = detect_and_prepare_inputs(
                case, (item.input_source_id for item in evidence),
                rules=self.rules, parser_profiles=profiles, available_profiles=available,
            )

            for platform, (detection, prepared) in zip(_SAMPLES, results, strict=True):
                with self.subTest(platform=platform):
                    expected = _SAMPLES[platform]
                    targets = {next(file.original_path for file in target.files if file.file_role == "primary"): target
                               for target in prepared.targets}
                    self.assertEqual(set(targets), set(expected))
                    self.assertEqual(len(prepared.targets), len(expected))
                    by_path = {candidate.original_path: candidate for candidate in detection.candidates}
                    for name, (value, artifact, data_format, variant) in expected.items():
                        candidate, target = by_path[name], targets[name]
                        profile_key = f"{_PROFILE_PREFIX}{platform}.{variant}"
                        self.assertEqual((candidate.status, candidate.artifact_key, candidate.target_id),
                                         ("READY", artifact, target.target_id))
                        self.assertEqual((target.input_source_id, target.source_metadata["input_role"]),
                                         (detection.input_source_id, platform))
                        self.assertEqual((target.data_format, target.format_version, target.device_model,
                                          target.profile_key, target.profile_version, target.decision_detail["format_variant"]),
                                         (data_format, None, _MODEL, profile_key, "1", variant))
                        self.assertEqual(target.decision_detail["profile_candidates"], [[profile_key, "1"]])
                        primary = next(file for file in target.files if file.file_role == "primary")
                        self.assertEqual(primary.file_entry_id, candidate.file_entry_id)
                        self.assertEqual(primary.content_hash_snapshot, hashlib.sha256(value).hexdigest())
                        self.assertEqual((self.root / platform / name).read_bytes(), value)
                        if variant == "stored_device":
                            app = next(file for file in target.files if file.file_role == "session_app")
                            self.assertTrue(app.is_required)
                            self.assertEqual(app.original_path, f"{_SESSION}/same/native/app.json")
                            self.assertEqual(app.content_hash_snapshot,
                                             hashlib.sha256(expected[app.original_path][0]).hexdigest())
                    for path in rejected_paths[platform]:
                        rejected = by_path[path]
                        self.assertNotEqual(rejected.status, "READY")
                        self.assertIsNone(rejected.target_id)
                    with closing(sqlite3.connect(prepared.database_path)) as db:
                        self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    @unittest.skipUnless(_PLUGIN_PATH.is_file(), "Requires the HOVER plugin and common parser")
    def test_bound_metadata_runs_once_per_prepared_target(self):
        from cerberus_engine.parsing.pipeline import detect_and_parse_inputs
        from cerberus_engine.plugin_runtime import PluginRegistry

        registry = PluginRegistry()
        registry.load_path(_PLUGIN_PATH)
        records = []
        with CaseSession(self.root / "case", aircraft_model=_MODEL) as case:
            evidence = open_inputs(case, **self.inputs_by_platform).evidence
            self.assertEqual([item.status for item in evidence], ["SUCCEEDED"] * 3)
            outcomes = detect_and_parse_inputs(
                case, (item.input_source_id for item in evidence), registry, records.append, rules=self.rules,
            )
            for platform, outcome, source in zip(_SAMPLES, outcomes, evidence, strict=True):
                with self.subTest(platform=platform):
                    expected = {f"{_PROFILE_PREFIX}{platform}.{variant}"
                                for _, _, _, variant in _SAMPLES[platform].values()}
                    self.assertEqual(len(outcome.prepared_target_ids), len(expected))
                    self.assertEqual({target.target.profile_id for target in outcome.targets}, expected)
                    self.assertTrue(all(target.result is not None and target.result.status == "SUCCEEDED"
                                        and target.result.persistence_confirmed for target in outcome.targets))
                    with closing(sqlite3.connect(source.database_path)) as db:
                        attempts = db.execute("SELECT target_id, COUNT(*) FROM parse_run GROUP BY target_id").fetchall()
                        self.assertCountEqual(attempts, [(target.bytes, 1) for target in outcome.prepared_target_ids])
                        self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                    for name, (value, _, _, _) in _SAMPLES[platform].items():
                        self.assertEqual((self.root / platform / name).read_bytes(), value)
            self.assertEqual({record.execution.profile_id for record in records},
                             {f"{_PROFILE_PREFIX}{platform}.{variant}" for platform, samples in _SAMPLES.items()
                              for _, _, _, variant in samples.values()})
