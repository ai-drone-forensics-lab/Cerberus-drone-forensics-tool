from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from engine.src.cerberus_engine.cases.session import CaseSession
from engine.src.cerberus_engine.detection.catalog import catalog_rules
from engine.src.cerberus_engine.detection.models import ParserProfile
from engine.src.cerberus_engine.detection.service import detect_artifacts, prepare_parsing_targets
from engine.src.cerberus_engine.evidence.intake import EvidenceInput, open_inputs


_TIME = "2026-10-14 16:55:18.460"
_ANDROID_HEADERS = (
    f"{_TIME} I/GlobalDataManager: countryCode = XX\n"
    f"{_TIME} I/MyApplication: onCreate\n"
    f"{_TIME} I/FirmLogRecorder: connect\n"
)
_IOS_HEADERS = (
    f"{_TIME}: add header appVersion V1.0.0\n"
    f"{_TIME}: add header phoneType iPhone\n"
    f"{_TIME}: add header timesZone UTC\n"
)


class Atom2AppLogTest(unittest.TestCase):
    def _detect(self, platform, artifact, samples):
        root = Path(self.enterContext(TemporaryDirectory()))
        source = root / "source"
        for relative, text in samples.items():
            path = source / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        rule, = (rule for rule in catalog_rules() if rule.key == artifact)
        profile = ParserProfile(f"test.atom2.{platform}.app_log", "1", artifact, None, data_format="text")
        with CaseSession(root / "case", aircraft_model="Potensic Atom2") as case:
            evidence, = open_inputs(case, **{platform: EvidenceInput(source)}).evidence
            result = detect_artifacts(
                case, evidence.input_source_id, rules=(rule,), parser_profiles=(profile,),
                available_profiles={(profile.key, profile.version)},
            )
            targets = prepare_parsing_targets(case, evidence.input_source_id)
        by_name = {Path(candidate.original_path).name: candidate for candidate in result.candidates}
        prepared = {Path(target.files[0].original_path).name for target in targets}
        self.assertEqual(prepared, {name for name, candidate in by_name.items() if candidate.status == "READY"})
        return by_name

    def test_android_structural_and_path_scoped_app_logs(self):
        samples = {
            "Files/Logs/APP_LOG_boot.log": _ANDROID_HEADERS,
            "Files/Logs/APP_LOG_generic.log": f"{_TIME} I/MyApplication: onCreate\n",
            "Files/Logs/APP_LOG_damaged.log": _ANDROID_HEADERS + f"{_TIME} I/Atom: FlightRevGps(lat=1,lng=2",
            "copied/APP_LOG_moved.log": _ANDROID_HEADERS,
            "copied/renamed.bin": (
                f"{_TIME} I/Atom: link=0 FlightRevGps(lat=1,lng=2,horizontalSpeed=0,verticalSpeed=-0.5)\n"
            ),
            "Files/Logs/APP_LOG_wrong_date.log": _ANDROID_HEADERS.replace("2026-10-14", "2026-02-31"),
        }
        rows = self._detect("android", "POT04", samples)
        self.assertEqual(rows["APP_LOG_boot.log"].status, "READY")
        self.assertEqual((rows["renamed.bin"].status, rows["renamed.bin"].match_stages), ("READY", ("S3",)))
        for name in ("APP_LOG_generic.log", "APP_LOG_damaged.log", "APP_LOG_moved.log", "APP_LOG_wrong_date.log"):
            self.assertEqual((rows[name].status, rows[name].reason), ("UNCONFIRMED", "FORMAT_UNCONFIRMED"))

    def test_ios_non_wire_headers_require_scope_and_do_not_hide_invalid_wire(self):
        samples = {
            "Documents/AppLogs/iOS_APP_LOG_boot.log": _IOS_HEADERS,
            "Documents/AppLogs/iOS_APP_LOG_generic.log": f"{_TIME}: Application opened\n",
            "Documents/AppLogs/iOS_APP_LOG_damaged.log": (
                _IOS_HEADERS + f"{_TIME}: [Send_fpv] msgID:fixture data:fffd0300010201\n"
            ),
            "Documents/AppLogs/iOS_APP_LOG_incomplete.log": (
                _IOS_HEADERS + f"{_TIME}: [Send_fpv] data:fffd0300010200\n"
            ),
            "Documents/AppLogs/iOS_APP_LOG_incomplete_plain.log": (
                _IOS_HEADERS + f"{_TIME}: Send: fffd0300?\n"
            ),
            "copied/iOS_APP_LOG_moved.log": _IOS_HEADERS,
            "copied/renamed.bin": (
                "unrelated line\n" * 400 + f"{_TIME}: [Send_fpv] msgID:fixture data:fffd0300010200\n"
            ),
        }
        rows = self._detect("ios", "POT13", samples)
        self.assertEqual(rows["iOS_APP_LOG_boot.log"].status, "READY")
        self.assertEqual((rows["renamed.bin"].status, rows["renamed.bin"].match_stages), ("READY", ("S3",)))
        self.assertEqual(rows["iOS_APP_LOG_damaged.log"].reason, "INVALID_FORMAT")
        for name in (
            "iOS_APP_LOG_generic.log", "iOS_APP_LOG_incomplete.log",
            "iOS_APP_LOG_incomplete_plain.log", "iOS_APP_LOG_moved.log",
        ):
            self.assertEqual((rows[name].status, rows[name].reason), ("UNCONFIRMED", "FORMAT_UNCONFIRMED"))
