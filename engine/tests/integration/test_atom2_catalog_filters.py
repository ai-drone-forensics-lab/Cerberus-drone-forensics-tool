import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from engine.src.cerberus_engine.cases.session import CaseSession
from engine.src.cerberus_engine.detection.catalog import catalog_rules
from engine.src.cerberus_engine.detection.service import detect_artifacts
from engine.src.cerberus_engine.evidence.intake import EvidenceInput, open_inputs


def _native_log(level: int, app_version: str) -> bytes:
    header = json.dumps({"lv": level, "av": app_version, "fv": "4.5.2"}).encode("utf-8")
    return b"\x00" + len(header).to_bytes(2, "little") + header + b"\x01\x34\x00" + bytes(52)


class Atom2CatalogFiltersTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.source = self.root / "source"
        self.source.mkdir()

    def _write(self, path: str, data: bytes) -> Path:
        destination = self.source / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        return destination

    def _detect(self, *keys: str, role: str = "aircraft"):
        rules = tuple(rule for rule in catalog_rules() if rule.key in keys)
        with CaseSession(self.root / "case", aircraft_model="Potensic Atom2") as case:
            evidence, = open_inputs(case, **{role: EvidenceInput(self.source)}).evidence
            return {item.original_path: item for item in detect_artifacts(case, evidence.input_source_id, rules=rules).candidates}

    def test_native_logs_keep_expected_paths_and_structure_instead_of_generic_txt(self):
        self._write("notes.txt", b"Ordinary notes.")
        self._write("files/FlightReplay/incomplete.txt", b"Not a complete Native record.")
        self._write("Documents/FlightLogFiles/device/incomplete.txt", b"Not a complete Native record.")
        self._write("unfamiliar/renamed-android.data", _native_log(2, "3.4.2"))
        self._write("unfamiliar/renamed-ios.data", _native_log(0, "2.0.4(501)"))

        candidates = self._detect("POT03", "POT08")
        self.assertNotIn("notes.txt", candidates)
        self.assertEqual(candidates["files/FlightReplay/incomplete.txt"].status, "UNCONFIRMED")
        self.assertEqual(candidates["Documents/FlightLogFiles/device/incomplete.txt"].status, "UNCONFIRMED")
        self.assertEqual(candidates["unfamiliar/renamed-android.data"].artifact_key, "POT03")
        self.assertEqual(candidates["unfamiliar/renamed-ios.data"].artifact_key, "POT08")

    def test_pot09_only_retains_matching_dumpsys_text(self):
        dump = b"Packages:\n  Package [com.ipotensic.atom] (1234abcd):\n    versionName=2.0.4\n"
        self._write("meta/dumpsys_package.txt", dump)
        self._write("moved.data", dump)
        self._write("AndroidManifest.xml", b'<manifest package="com.ipotensic.atom"/>')
        for filename in ("apk/base.apk", "apk/split_config.arm64_v8a.apk", "bundle.zip"):
            archive_path = self._write(filename, b"")
            with ZipFile(archive_path, "w") as archive:
                archive.writestr("AndroidManifest.xml", b'<manifest package="com.ipotensic.atom"/>')
                if filename.endswith(".apk"):
                    archive.writestr("classes.dex", b"dex fixture")
                    archive.writestr("other.txt", b"\n" + dump)
                else:
                    archive.writestr("other.txt", b"Unrelated notes.")

        candidates = self._detect("POT09", role="android")
        self.assertEqual(candidates.keys(), {"meta/dumpsys_package.txt", "moved.data"})
        self.assertEqual({(item.artifact_key, item.data_format) for item in candidates.values()}, {("POT09", "text")})

    def test_fimi_filters_preserve_specific_provenance_and_external_account_keys(self):
        preferences = b'<map><string name="key">value</string></map>'
        self._write("data/user/0/com.ipotensic.atom/shared_prefs/atom.xml", preferences)
        self._write("data/user/0/com.fimi.app.x8h/shared_prefs/renamed.xml", preferences)
        self._write("moved-account.json", b'{"sp_key_user_detail":{"email":"example@example.invalid"}}')
        realm = bytes(16) + b"T-DB" + bytes(12)
        self._write("Library/AtomAppDB/AtomAppDB.realm", realm)
        self._write("AppDomain-com.fimi.x8h/Documents/ServiceKit/Medias/renamed.realm", realm)

        candidates = self._detect("FIM06", "FIM10", role="ios")
        self.assertEqual({name: item.artifact_key for name, item in candidates.items()}, {
            "data/user/0/com.fimi.app.x8h/shared_prefs/renamed.xml": "FIM06",
            "moved-account.json": "FIM06",
            "AppDomain-com.fimi.x8h/Documents/ServiceKit/Medias/renamed.realm": "FIM10",
        })
