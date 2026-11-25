import json
import sqlite3
import stat
import unittest
from collections import Counter
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from engine.src.cerberus_engine.cases.session import CaseSession
from engine.src.cerberus_engine.detection.catalog import catalog_rules
from engine.src.cerberus_engine.detection.models import ParserProfile
from engine.src.cerberus_engine.detection.service import detect_artifacts, prepare_parsing_targets
from engine.src.cerberus_engine.evidence.intake import EvidenceInput, open_inputs


_PROFILE_SUFFIXES = {
    "POT19": "hostapd_conf",
    "POT20": "last_index",
    "POT21": "single_value",
    "POT22": "symlink",
    "POT23": "raw_byte",
}
_DATA = {
    "config/wifi/hostapd_2.4G.conf": b"interface=wlan0\nssid=fixture\n",
    "config/wifi/hostapd_5G.conf": b"ssid=fixture\r\n",
    "config/wifi/hostapd_rid.conf": b"ssid=fixture\n",
    "last_index": b"LastIndex=12;\n",
    "config/cellphone_id": b"fixture\n",
    "config/token": b"fixture",
    "config/wifi/country_code.txt": b"KR\n",
    "upgrading/big_pack_md5": b"fixture\n",
    "upgrading/big_pack_version": b"v1\n",
    "upgrading/dev_id/esc": b"\x00",
}


def _newc(files, links=None):
    archive = bytearray()
    entries = [(name, stat.S_IFREG | 0o644, data) for name, data in files.items()]
    entries += [(name, stat.S_IFLNK | 0o777, data) for name, data in (links or {}).items()]
    entries.append(("TRAILER!!!", 0, b""))
    for inode, (name, mode, payload) in enumerate(entries, 1):
        encoded = name.encode("utf-8") + b"\0"
        fields = (inode, mode, 0, 0, 1, 0, len(payload), 0, 0, 0, 0, len(encoded), 0)
        archive.extend(("070701" + "".join(f"{value:08x}" for value in fields)).encode("ascii"))
        archive.extend(encoded)
        archive.extend(bytes(-len(archive) % 4))
        archive.extend(payload)
        archive.extend(bytes(-len(archive) % 4))
    return bytes(archive)


class Atom2AircraftSettingsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.rules = tuple(rule for rule in catalog_rules() if rule.key in _PROFILE_SUFFIXES)
        self.profiles = tuple(ParserProfile(f"potensic.atom2.aircraft.{suffix}", "1", key, None)
                              for key, suffix in _PROFILE_SUFFIXES.items())

    def _detect(self, case, evidence):
        available = tuple((profile.key, profile.version) for profile in self.profiles)
        return detect_artifacts(case, evidence.input_source_id, rules=self.rules,
                                parser_profiles=self.profiles, available_profiles=available)

    def test_one_or_two_aircraft_acquisitions_preserve_links_and_prepare_regular_files(self):
        single = {"POT19": 3, "POT20": 1, "POT21": 6, "POT22": 1, "POT23": 1}
        for copies in (1, 2):
            with self.subTest(copies=copies):
                source = self.root / f"acquisitions-{copies}.zip"
                with ZipFile(source, "w") as archive:
                    for index in range(copies):
                        scope = f"ATOM2_ACQ_{index}"
                        archive.writestr(f"{scope}/data_files.cpio", _newc(_DATA, {"config/rid": b"/missing/rid"}))
                        archive.writestr(f"{scope}/rootfs_files.cpio", _newc({"etc/fs-version": b"firmware\n"}))
                with CaseSession(self.root / f"case-{copies}", aircraft_model="Potensic Atom2") as case:
                    evidence, = open_inputs(case, aircraft=EvidenceInput(source)).evidence
                    result = self._detect(case, evidence)
                    prepared = prepare_parsing_targets(case, evidence.input_source_id)

                self.assertEqual(Counter(item.artifact_key for item in result.candidates),
                                 {key: count * copies for key, count in single.items()})
                self.assertTrue(all(item.status == "READY" for item in result.candidates if item.artifact_key != "POT22"))
                self.assertEqual(len(prepared), 11 * copies)
                for link in (item for item in result.candidates if item.artifact_key == "POT22"):
                    self.assertEqual((link.data_format, link.status, link.reason, link.target_id),
                                     ("symlink", "BLOCKED", "METADATA_ONLY_ARTIFACT", None))
                    with closing(sqlite3.connect(evidence.database_path)) as db:
                        state, digest, locator_json = db.execute(
                            "SELECT access_state, sha256, vfs_path_spec FROM file_entry WHERE file_entry_id = ?",
                            (link.file_entry_id.bytes,),
                        ).fetchone()
                        audit_json, = db.execute(
                            """SELECT event_detail FROM audit_event
                               WHERE file_entry_id = ? AND event_type = 'artifact_detection_decision'""",
                            (link.file_entry_id.bytes,),
                        ).fetchone()
                    self.assertEqual((state, digest), ("NOT_FOLLOWED", None))
                    locator = json.loads(locator_json)
                    self.assertEqual(locator["link_target"], "/missing/rid")
                    self.assertIsNone(locator["work_relative_path"])
                    self.assertEqual(json.loads(audit_json)["probes"][0]["details"]["link_target"], "/missing/rid")

    def test_lookalike_files_do_not_confirm(self):
        source = self.root / "decoys"
        for name, content in {
            "config/rid": b"/missing/rid",
            "nested/last_index": b"LastIndex=12;\n",
            "nested!last_index": b"LastIndex=12;\n",
            "config/wifi/hostapd_2.4G.conf": b"#ssid=comment\n",
            "config/token": b" \t\r\n",
            "upgrading/dev_id/esc": b"",
        }.items():
            path = source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        with CaseSession(self.root / "case-decoys", aircraft_model="Potensic Atom2") as case:
            evidence, = open_inputs(case, aircraft=EvidenceInput(source)).evidence
            result = self._detect(case, evidence)
        self.assertEqual({item.original_path for item in result.candidates}, {
            "nested/last_index", "nested!last_index", "config/wifi/hostapd_2.4G.conf", "config/token", "upgrading/dev_id/esc",
        })
        self.assertTrue(all(item.status == "UNCONFIRMED" and item.target_id is None for item in result.candidates))
