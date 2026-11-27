import json
import sqlite3
import stat
import unittest
from collections import Counter
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from engine.src.cerberus_engine.cases.session import CaseSession
from engine.src.cerberus_engine.detection import service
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

    def test_one_or_two_aircraft_acquisitions_prepare_links_and_regular_files(self):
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
                self.assertTrue(all(item.status == "READY" for item in result.candidates))
                self.assertEqual(len(prepared), 12 * copies)
                targets = {item.target_id: item for item in prepared}
                for link in (item for item in result.candidates if item.artifact_key == "POT22"):
                    self.assertEqual((link.data_format, link.reason), ("symlink", "TARGET_READY"))
                    target = targets[link.target_id]
                    self.assertEqual((target.data_format, target.profile_key, target.profile_version),
                                     ("symlink", "potensic.atom2.aircraft.symlink", "1"))
                    self.assertEqual(target.decision_detail["link_target"], "/missing/rid")
                    member, = target.files
                    self.assertEqual((member.file_entry_id, member.file_role, member.is_required),
                                     (link.file_entry_id, "primary", True))
                    self.assertEqual((member.access_state, member.work_path, member.content_hash_snapshot),
                                     ("NOT_FOLLOWED", None, None))
                    self.assertEqual(member.original_locator["link_target"], "/missing/rid")
                    with closing(sqlite3.connect(evidence.database_path)) as db:
                        state, digest, hash_status, locator_json = db.execute(
                            """SELECT access_state, sha256, hash_status, vfs_path_spec
                               FROM file_entry WHERE file_entry_id = ?""",
                            (link.file_entry_id.bytes,),
                        ).fetchone()
                        stored_member = db.execute(
                            """SELECT file_role, is_required, content_hash_snapshot FROM target_file
                               WHERE target_id = ? AND file_entry_id = ?""",
                            (link.target_id.bytes, link.file_entry_id.bytes),
                        ).fetchone()
                        audit_json, = db.execute(
                            """SELECT event_detail FROM audit_event
                               WHERE file_entry_id = ? AND event_type = 'artifact_detection_decision'""",
                            (link.file_entry_id.bytes,),
                        ).fetchone()
                    self.assertEqual((state, digest, hash_status), ("NOT_FOLLOWED", None, "NOT_APPLICABLE"))
                    self.assertEqual(stored_member, ("primary", 1, None))
                    locator = json.loads(locator_json)
                    self.assertEqual(locator["link_target"], "/missing/rid")
                    self.assertIsNone(locator["work_relative_path"])
                    self.assertEqual(json.loads(audit_json)["probes"][0]["details"]["link_target"], "/missing/rid")

    def test_link_requires_a_matching_available_profile(self):
        source = self.root / "links.cpio"
        source.write_bytes(_newc({}, {"config/rid": b"/missing/rid", "config/other": b"/missing/other"}))
        profile = next(item for item in self.profiles if item.artifact_key == "POT22")
        identity = (profile.key, profile.version)
        cases = (
            ((), ()),
            ((replace(profile, data_format="text"),), (identity,)),
            ((profile,), ()),
        )
        with CaseSession(self.root / "case-links", aircraft_model="Potensic Atom2") as case:
            evidence, = open_inputs(case, aircraft=EvidenceInput(source)).evidence
            for profiles, available in cases:
                with self.subTest(profiles=profiles, available=available):
                    result = detect_artifacts(case, evidence.input_source_id, rules=self.rules,
                                              parser_profiles=profiles, available_profiles=available)
                    candidate, = result.candidates
                    self.assertEqual((candidate.artifact_key, candidate.status, candidate.target_id),
                                     ("POT22", "BLOCKED", None))
            self.assertEqual(prepare_parsing_targets(case, evidence.input_source_id), ())
            with closing(sqlite3.connect(evidence.database_path)) as db:
                link_count, = db.execute("SELECT count(*) FROM file_entry WHERE entry_type = 'symlink'").fetchone()
                target_count, = db.execute("SELECT count(*) FROM parsing_target").fetchone()
            self.assertEqual((link_count, target_count), (2, 0))
            confirmed = self._detect(case, evidence)
            candidate, = confirmed.candidates
            self.assertEqual(candidate.original_path, "config/rid")
            self.assertEqual((candidate.status, candidate.reason), ("READY", "TARGET_READY"))

    def test_preparation_rejects_a_changed_link_target_string(self):
        source = self.root / "changed.cpio"
        source.write_bytes(_newc({}, {"config/rid": b"/missing/rid"}))
        with CaseSession(self.root / "case-changed", aircraft_model="Potensic Atom2") as case:
            evidence, = open_inputs(case, aircraft=EvidenceInput(source)).evidence
            candidate, = self._detect(case, evidence).candidates
            self.assertEqual(candidate.status, "READY")
            with closing(sqlite3.connect(evidence.database_path)) as db, db:
                db.execute("""UPDATE file_entry SET vfs_path_spec = json_set(vfs_path_spec, '$.link_target', ?)
                              WHERE file_entry_id = ?""", ("/different/rid", candidate.file_entry_id.bytes))
            self.assertEqual(prepare_parsing_targets(case, evidence.input_source_id), ())
            with closing(sqlite3.connect(evidence.database_path)) as db:
                status, = db.execute("SELECT target_status FROM parsing_target WHERE target_id = ?",
                                     (candidate.target_id.bytes,)).fetchone()
            self.assertEqual(status, "BLOCKED")

    def test_link_prepares_when_the_evidence_workspace_cannot_be_restored(self):
        for with_file in (False, True):
            with self.subTest(with_file=with_file):
                name = "mixed" if with_file else "link-only"
                source = self.root / f"{name}.cpio"
                case_dir = self.root / f"case-{name}"
                files = {"config/token": b"fixture"} if with_file else {}
                source.write_bytes(_newc(files, {"config/rid": b"/missing/rid"}))
                with CaseSession(case_dir, aircraft_model="Potensic Atom2") as case:
                    evidence, = open_inputs(case, aircraft=EvidenceInput(source)).evidence
                    candidates = {item.artifact_key: item for item in self._detect(case, evidence).candidates}
                    self.assertEqual({item.status for item in candidates.values()}, {"READY"})
                source.rename(source.with_suffix(".unavailable"))

                with CaseSession(case_dir) as case, patch.object(
                    service, "_current_workspace", wraps=service._current_workspace,
                ) as restore:
                    prepared, = prepare_parsing_targets(case, evidence.input_source_id)
                self.assertEqual(prepared.target_id, candidates["POT22"].target_id)
                self.assertEqual(restore.called, with_file)
                if with_file:
                    with closing(sqlite3.connect(evidence.database_path)) as db:
                        failure, = db.execute("""SELECT reason_code FROM audit_event WHERE target_id = ?
                                                  AND event_type = 'artifact_target_preparation_failed'""",
                                               (candidates["POT21"].target_id.bytes,)).fetchone()
                    self.assertEqual(failure, "WORKSPACE_RESTORE_FAILED")

    def test_regular_files_still_require_hash_snapshot_and_work_path(self):
        source = self.root / "members.cpio"
        source.write_bytes(_newc({"config/token": b"fixture", "last_index": b"LastIndex=12;\n"},
                                 {"config/rid": b"/missing/rid"}))
        with CaseSession(self.root / "case-members", aircraft_model="Potensic Atom2") as case:
            evidence, = open_inputs(case, aircraft=EvidenceInput(source)).evidence
            result = self._detect(case, evidence)
            candidates = {item.artifact_key: item for item in result.candidates}
            self.assertEqual({item.status for item in candidates.values()}, {"READY"})
            with closing(sqlite3.connect(evidence.database_path)) as db, db:
                db.execute("UPDATE target_file SET content_hash_snapshot = NULL WHERE target_id = ?",
                           (candidates["POT21"].target_id.bytes,))
                db.execute("""UPDATE file_entry SET vfs_path_spec = json_set(vfs_path_spec, '$.work_relative_path', NULL)
                              WHERE file_entry_id = ?""", (candidates["POT20"].file_entry_id.bytes,))
            prepared, = prepare_parsing_targets(case, evidence.input_source_id)
            self.assertEqual(prepared.target_id, candidates["POT22"].target_id)
            with closing(sqlite3.connect(evidence.database_path)) as db:
                failures = dict(db.execute("""SELECT target_id, reason_code FROM audit_event
                                              WHERE event_type = 'artifact_target_preparation_failed'"""))
            self.assertEqual(failures, {candidates[key].target_id.bytes: "REQUIRED_FILE_UNAVAILABLE"
                                        for key in ("POT20", "POT21")})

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
