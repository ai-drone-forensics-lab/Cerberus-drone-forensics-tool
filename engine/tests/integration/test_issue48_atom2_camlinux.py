"""Exercise CAMLinux intake, detection, and target preparation."""

import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from engine.src.cerberus_engine.cases.session import CaseSession
from engine.src.cerberus_engine.detection.catalog import catalog_rules
from engine.src.cerberus_engine.detection.models import ParserProfile
from engine.src.cerberus_engine.detection.service import detect_and_prepare_inputs
from engine.src.cerberus_engine.evidence.intake import EvidenceInput, open_inputs


_ANDROID = "files/FlightLog/Fixture/flight-CAMLinux.bin"
_IOS = "Documents/FCFPVLogsFiles/Fixture-Atom-Drone/flight-CAMLinux.bin"
_CAMLINUX = (
    b"\0[12:30:15:123]:CameraLog(31):transition to uav mode(manual_flying)\r\n"
    b"\x1b[m\0[12:30:15:124]:CameraLog(32):frame captured\n"
    b"[12:30:16:000]:CameraLog(33):frame received\n"
)
_LEGACY = b"[12:30:15:123] uav_mode: manual_flying\n"
_XOR_TABLE = bytes(value ^ 0x55 for value in range(256))


class Atom2CamLinuxTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.rules = tuple(rule for rule in catalog_rules() if rule.key in {"POT07", "POT14"})
        self.profiles = (
            ParserProfile("potensic.atom2.android.camlinux", "1", "POT07", None),
            ParserProfile("potensic.atom2.ios.camlinux", "1", "POT14", None),
        )
        self.available = {(profile.key, profile.version) for profile in self.profiles}

    @staticmethod
    def _write(path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def _register(self, case, platform, evidence_input):
        evidence, = open_inputs(case, **{platform: evidence_input}).evidence
        self.assertEqual(evidence.status, "SUCCEEDED")
        return evidence.input_source_id

    def _detect(self, case, input_id):
        result, = detect_and_prepare_inputs(
            case, (input_id,), rules=self.rules,
            parser_profiles=self.profiles, available_profiles=self.available,
        )
        return result

    def _check_target(self, detection, prepared, profile, content):
        self.assertIsNotNone(prepared)
        target, = prepared.targets
        ready, = (item for item in detection.candidates if item.status == "READY")
        self.assertEqual((ready.artifact_key, ready.target_id), (profile.artifact_key, target.target_id))
        self.assertEqual((target.profile_key, target.profile_version), (profile.key, profile.version))
        self.assertEqual(target.data_format, "text")
        file, = target.files
        self.assertEqual(file.file_entry_id, ready.file_entry_id)
        self.assertEqual(file.content_hash_snapshot, hashlib.sha256(content).hexdigest())
        self.assertEqual(file.work_path.read_bytes(), content)
        return target

    def test_prepares_native_logs_without_replacing_the_registered_bytes(self):
        content = _CAMLINUX.translate(_XOR_TABLE)
        with CaseSession(self.root / "case", aircraft_model="Potensic Atom2") as case:
            for platform, path, profile in zip(("android", "ios"), (_ANDROID, _IOS), self.profiles, strict=True):
                with self.subTest(platform=platform):
                    root = self.root / platform
                    source = self._write(root / path, content)
                    input_id = self._register(case, platform, EvidenceInput(root))
                    target = self._check_target(*self._detect(case, input_id), profile, content)
                    self.assertEqual(target.decision_detail["original_links"], [])
                    probe = next(item for item in target.decision_detail["probes"]
                                 if item["rule"] == profile.artifact_key)
                    self.assertEqual(probe["details"]["encoding"], "xor_0x55")
                    self.assertEqual(source.read_bytes(), content)

    def test_native_logs_require_matching_source_path_and_complete_camera_records(self):
        content = _CAMLINUX.translate(_XOR_TABLE)
        generic = b"[12:30:15:123]:Quick Shot\n[12:30:15:124]:uav_mode is manual\n"
        truncated = b"\0[12:30:15:123]:CameraLog(31"
        mixed = _CAMLINUX + b"unstructured record\nanother bad record\n"
        cases = (
            ("android", "elsewhere/flight-CAMLinux.bin", content),
            ("ios", _ANDROID, content),
            ("android", _IOS, content),
            ("android", _ANDROID, generic.translate(_XOR_TABLE)),
            ("ios", _IOS, truncated.translate(_XOR_TABLE)),
            ("ios", _IOS, mixed.translate(_XOR_TABLE)),
            ("ios", _IOS, _CAMLINUX),
        )
        with CaseSession(self.root / "case", aircraft_model="Potensic Atom2") as case:
            for index, (platform, path, value) in enumerate(cases):
                with self.subTest(platform=platform, path=path, sample=index):
                    root = self.root / f"sample-{index}"
                    self._write(root / path, value)
                    input_id = self._register(case, platform, EvidenceInput(root))
                    detection, prepared = self._detect(case, input_id)
                    self.assertIsNone(prepared)
                    self.assertTrue(detection.candidates)
                    self.assertTrue(all(item.target_id is None for item in detection.candidates))

    def test_plaintext_requires_a_verified_original_and_processing_method(self):
        native = self.root / "native"
        self._write(native / _ANDROID, _CAMLINUX.translate(_XOR_TABLE))
        with CaseSession(self.root / "case", aircraft_model="Potensic Atom2") as case:
            original_id = self._register(case, "android", EvidenceInput(native))
            for index, content in enumerate((_CAMLINUX, _LEGACY)):
                with self.subTest(sample=index):
                    source = self._write(self.root / f"recovered-{index}.txt", content)
                    options = {"original_evidence_id": original_id, "original_file_path": _ANDROID}
                    for missing in ("link", "method"):
                        with self.subTest(missing=missing):
                            incomplete = (EvidenceInput(source, external_processing="decoded")
                                          if missing == "link" else EvidenceInput(source, **options))
                            input_id = self._register(case, "android", incomplete)
                            _, prepared = self._detect(case, input_id)
                            self.assertIsNone(prepared)
                    linked = EvidenceInput(source, external_processing="decoded", **options)
                    input_id = self._register(case, "android", linked)
                    target = self._check_target(*self._detect(case, input_id), self.profiles[0], content)
                    link, = target.decision_detail["original_links"]
                    self.assertEqual(link["original_input_source_id"], str(original_id))
