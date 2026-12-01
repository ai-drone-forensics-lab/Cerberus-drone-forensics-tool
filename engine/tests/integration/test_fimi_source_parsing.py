"""Verify FIMI source parsing and mapping through evidence-backed prepared targets."""

from contextlib import closing, contextmanager
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import plistlib
import sqlite3
import struct
from tempfile import TemporaryDirectory
import unittest
from uuid import UUID, uuid4

from PIL import Image

from cerberus_engine.cases.session import CaseSession
from cerberus_engine.detection.models import ParsingTarget, PreparedParsingInput, TargetFile
from cerberus_engine.evidence.intake import EvidenceInput, open_inputs
from cerberus_engine.parsing.handoff import run_prepared_input
from cerberus_engine.plugin_runtime import PluginRegistry
from plugins.fimi_x8_se.parsing.ios_crypto import format_key
from plugins.fimi_x8_se.mapping.jsonl import map_prepared_inputs


ROOT = Path(__file__).resolve().parents[3]
NOW = "2026-01-01T00:00:00Z"
PROFILE_PREFIX = "fimi.x8_se_2022_v2"


def _fields(record):
    return {item.field_path: item for item in record.fields}


def _playback(group, payload, elapsed):
    message = b"\xfe" + bytes(15) + group + bytes(2) + payload
    return b"\xfd\x00" + struct.pack("<Hi", len(message) + 8, elapsed) + message


def _box(kind, size, tick, fields):
    frame = bytearray(size)
    struct.pack_into("<BHB3sI", frame, 0, 0xAA, size, kind, b"\x02\x00\x00", tick)
    if kind == 0x0A and size == 431:
        frame[18], frame[158] = 0x43, 0xF0
    for offset, data_type, value in fields:
        struct.pack_into("<" + data_type, frame, offset + 11, value)
    struct.pack_into("<H", frame, size - 2, sum(frame[:-2]) & 0xFFFF)
    return bytes(frame)


class FimiSourceParsingTests(unittest.TestCase):
    def setUp(self):
        self.registry = PluginRegistry()
        self.registry.load_path(ROOT / "plugins/fimi_x8_se/plugin.py")

    @contextmanager
    def _prepared(self, profile, relative_path, payload, *, format_version=None):
        directory = Path(self.enterContext(TemporaryDirectory())).resolve()
        acquisition = directory / "source"
        source = acquisition / relative_path
        source.parent.mkdir(parents=True)
        source.write_bytes(payload)
        platform, _, _ = profile.partition(".")
        profile_id = f"{PROFILE_PREFIX}.{profile}"
        digest = sha256(payload).hexdigest()
        with CaseSession(directory / "case", case_name="FIMI prepared fixture", aircraft_model="FIMI X8 SE 2022 V2",
                         workspace_root=directory / "workspace") as case:
            evidence, = open_inputs(case, **{platform: EvidenceInput(acquisition)}).evidence
            target_id = uuid4()
            with closing(sqlite3.connect(evidence.database_path)) as db, db:
                db.execute("PRAGMA foreign_keys = ON")
                file_id, original_path, stored_digest, locator_json, access_state, size = db.execute("""
                    SELECT file_entry_id, logical_path, sha256, vfs_path_spec, access_state, size_bytes FROM file_entry
                    WHERE entry_type = 'file' AND input_source_id = ?
                """, (evidence.input_source_id.bytes,)).fetchone()
                self.assertEqual(stored_digest, digest)
                # This fixture supplies an already selected READY target. No detection runs here.
                db.execute("""
                    INSERT INTO parsing_target (
                        target_id, case_id, manufacturer, device_model, data_format, format_version,
                        profile_key, profile_version, decision_source, decision_basis, target_fingerprint,
                        target_status, created_at
                    ) VALUES (?, ?, 'FIMI', 'X8 SE 2022 V2', 'binary', ?, ?, '1', 'TEST',
                              'Explicit prepared FIMI fixture', ?, 'READY', ?)
                """, (target_id.bytes, case.case_id.bytes, format_version, profile_id, target_id.hex, NOW))
                db.execute("""
                    INSERT INTO target_file (
                        target_file_id, target_id, file_entry_id, file_role, is_required, content_hash_snapshot
                    ) VALUES (?, ?, ?, 'primary', 1, ?)
                """, (uuid4().bytes, target_id.bytes, file_id, digest))
                self.assertEqual(db.execute("SELECT COUNT(*) FROM parse_run").fetchone(), (0,))

            locator = json.loads(locator_json)
            work_path = evidence.workspace_path / locator.pop("work_relative_path")
            member = TargetFile(UUID(bytes=file_id), "primary", True, original_path, locator,
                                work_path, access_state, digest, size, None)
            target = ParsingTarget(
                target_id=target_id, case_id=case.case_id, input_source_id=evidence.input_source_id,
                source_platform=platform, source_kind="FS_FOLDER", original_uri=acquisition.as_uri(),
                acquisition_source=None, acquired_at=None, source_metadata={}, manufacturer="FIMI",
                device_model="X8 SE 2022 V2", data_format="binary", format_version=format_version,
                profile_key=profile_id, profile_version="1", decision_source="TEST",
                decision_basis="Explicit prepared FIMI fixture", decision_detail={}, files=(member,),
            )
            prepared = PreparedParsingInput(case.case_id, evidence.input_source_id, evidence.database_path,
                                            evidence.workspace_path, (target,))
            yield case, prepared
        self.assertEqual(source.read_bytes(), payload)

    def _parse(self, profile, relative_path, payload, *, format_version=None):
        with self._prepared(profile, relative_path, payload, format_version=format_version) as (_, prepared):
            target, = prepared.targets
            member, = target.files
            records = []
            outcome, = run_prepared_input(prepared, self.registry, records.append)
            self.assertIsNotNone(outcome.result, outcome.to_dict())
            self.assertEqual(outcome.result.status, "SUCCEEDED", outcome.to_dict())
            self.assertTrue(outcome.result.persistence_confirmed)
            self.assertEqual(outcome.records, len(records))
            for index, record in enumerate(records):
                self.assertEqual(record.file_ref, member.file_entry_id)
                self.assertEqual(record.input_source_id, prepared.input_source_id)
                self.assertEqual(record.context["original_file_locator"]["original_path"], member.original_path)
                self.assertEqual(record.source_sequence, index)
            with closing(sqlite3.connect(prepared.database_path)) as db:
                self.assertEqual(db.execute("""
                    SELECT attempt_number, parse_status, parsed_record_count FROM parse_run WHERE target_id = ?
                """, (target.target_id.bytes,)).fetchall(), [(1, "SUCCEEDED", len(records))])
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        return records

    def test_mobile_sport_state_keeps_reported_home_distance(self):
        payload = struct.pack("<ddfhhhhhhf", 126.5, 37.5, 6.91, 131, -5,
                              20, -30, 900, 0, 20.51)
        for platform in ("android", "ios"):
            with self.subTest(platform=platform):
                records = self._parse(f"{platform}.playback", "flight.playback",
                                      _playback(b"\x0c\x02", payload, 200))
                distance = _fields(records[0])["homeDistance"]
                self.assertAlmostEqual(distance.value, 20.51, places=4)
                self.assertEqual(distance.data_type, "float32 LE")
                self.assertEqual(distance.locator["byte_offset"], 60)

    def test_short_sport_state_does_not_read_home_distance_from_another_record(self):
        records = self._parse("ios.playback", "flight.playback",
                              _playback(b"\x0c\x02", bytes(30), 200))
        self.assertEqual(records[0].context["parse_status"], "unsupported")
        self.assertNotIn("homeDistance", _fields(records[0]))

    def test_mapping_publishes_source_fields_and_manifest_after_parse_persists(self):
        payload = _box(0x0A, 431, 1200, ((153, "d", 37.5), (161, "d", 127.25)))
        with self._prepared("aircraft.blackbox", "BLACKBOX/000001.BOX", payload) as (case, prepared):
            output = prepared.database_path.parent.parent / "mapped-fixture"
            result = map_prepared_inputs(case, (prepared,), output, registry=self.registry)
            self.assertFalse((case.case_dir / "common.sqlite3").exists())
            target, = prepared.targets
            member, = target.files
            with closing(sqlite3.connect(prepared.database_path)) as db:
                parse_run, = db.execute("SELECT parse_run_id FROM parse_run WHERE parse_status = 'SUCCEEDED'").fetchone()
        self.assertEqual((result.status, result.mapped_count), ("completed", 1))
        self.assertIsNone(result.partial)
        body = result.mapped.read_bytes()
        row, = map(json.loads, body.splitlines())
        self.assertIsNone(row["normalization"])
        self.assertEqual(row["record_seq"], 0)
        ref = row["record_ref"]
        self.assertEqual(ref["source"]["source_sha256"], sha256(payload).hexdigest())
        self.assertEqual(ref["source"]["source_file"], member.original_path)
        self.assertEqual(ref["structure"]["box_file_group_key"], f"{prepared.input_source_id}/{member.file_entry_id}")
        observations = {item["role"]: item for item in row["observations"]}
        home = observations["home_point.raw_latitude"]
        self.assertEqual(home["raw_value"], 37.5)
        self.assertEqual(home["source_fields"], [next(field for field in row["parsed_snapshot"]["fields"]
                                                     if field["field_path"] == "home_lat")])
        self.assertEqual(home["source_fields"][0]["locator"]["offset"], 164)
        handoff = json.loads(result.mapped_manifest.read_bytes())
        run_id = str(UUID(bytes=parse_run))
        self.assertEqual(handoff["confirmed_parse_runs"], [run_id])
        self.assertEqual(handoff["record_ranges_by_parse_run"], {
            run_id: {"artifact": "mapped", "first_record_seq": 0, "count": 1},
        })
        self.assertEqual(handoff["artifact"]["sha256"], sha256(body).hexdigest())
        self.assertEqual(handoff["inputs"][0]["targets"][0]["target_id"], str(target.target_id))

    def test_failed_parser_prefix_is_kept_out_of_the_mapped_handoff(self):
        payload = _playback(b"\x0c\x06", struct.pack("<dd", 127.25, 37.5), -10) + b"\x00broken"
        with self._prepared("android.playback", "playback/capture.playback", payload) as (case, prepared):
            output = prepared.database_path.parent.parent / "partial-fixture"
            result = map_prepared_inputs(case, (prepared,), output, registry=self.registry)
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.mapped.read_bytes(), b"")
        rows = [json.loads(line) for line in result.partial.read_bytes().splitlines()]
        self.assertEqual(rows[0]["record_ref"]["structure"]["record_structure"], "playback / 0C:06 / HomeInfo")
        self.assertTrue(all(row["normalization"] is None for row in rows))
        handoff = json.loads(result.mapped_manifest.read_bytes())
        self.assertEqual(handoff["confirmed_parse_runs"], [])
        self.assertEqual(handoff["partial_artifact"]["record_count"], len(rows))

    def test_mobile_app_scope_uses_the_registered_original_input(self):
        payload = _playback(b"\x0c\x06", struct.pack("<dd", 127.25, 37.5), -10)
        with self._prepared("android.playback", "playback/capture.playback", payload) as (case, prepared):
            output = prepared.database_path.parent.parent / "scoped-fixture"
            for scopes in ({prepared.input_source_id: " "}, {uuid4(): "phone-one"}):
                with self.subTest(scopes=scopes), self.assertRaisesRegex(ValueError, "app evidence scope"):
                    map_prepared_inputs(case, (prepared,), output, registry=self.registry, app_evidence_scopes=scopes)
                self.assertFalse(output.exists())
            result = map_prepared_inputs(case, (prepared,), output, registry=self.registry,
                                         app_evidence_scopes={prepared.input_source_id: "phone-one"})
        self.assertEqual((result.status, result.mapped_count), ("completed", 1))
        row, = map(json.loads, result.mapped.read_bytes().splitlines())
        reference = row["record_ref"]
        self.assertEqual(reference["locator_space"], "source")
        self.assertEqual(reference["locator"]["source_input_ref"], str(prepared.input_source_id))
        self.assertEqual(reference["structure"]["app_evidence_scope"], "phone-one")

    def test_aircraft_box_preserves_reported_home_and_independent_attitude_frame(self):
        navigation = _box(0x0A, 431, 1000, (
            (153, "d", 37.25), (161, "d", 126.5), (251, "d", 37.5), (243, "d", 126.75),
        ))
        attitude = _box(0x32, 519, 1050, ((331, "f", -1.25),))
        nav, att = self._parse("aircraft.blackbox", "BLACKBOX/000001.BOX", navigation + attitude)

        self.assertEqual(nav.context["structure"]["checksum_status"], "verified")
        self.assertEqual(_fields(nav)["home_lat"].value, 37.25)
        self.assertEqual(_fields(nav)["home_lat"].locator["byte_offset"], 164)
        self.assertEqual(_fields(nav)["home_lon"].value, 126.5)
        self.assertEqual(_fields(nav)["lat"].value, 37.5)
        self.assertEqual(_fields(att)["rel_alt"].value, -1.25)
        self.assertEqual(_fields(att)["rel_alt"].locator["byte_offset"], 431 + 342)
        self.assertEqual(_fields(att)["ts"].value, 1050)

    def test_mobile_home_records_keep_repeated_pairs_and_signed_app_time(self):
        payload = b"".join(_playback(b"\x0c\x06", struct.pack("<dd", longitude, latitude), elapsed)
                           for longitude, latitude, elapsed in ((126.5, 37.25, -10), (126.75, 37.5, 250)))
        for platform in ("android", "ios"):
            with self.subTest(platform=platform):
                first, second = self._parse(f"{platform}.playback", "playback/capture.playback", payload)
                for record, offset, latitude, elapsed in ((first, 0, 37.25, -10), (second, 44, 37.5, 250)):
                    self.assertEqual(record.record_kind, "raw_record")
                    self.assertEqual(record.context["structure"]["record_structure"], "playback / 0C:06 / HomeInfo")
                    fields = _fields(record)
                    self.assertEqual((fields["home_lat"].value, fields["home_lat"].data_type), (latitude, "float64 LE"))
                    self.assertEqual(fields["home_lat"].locator["byte_offset"], offset + 36)
                    self.assertEqual(fields["home_lon"].locator["byte_offset"], offset + 28)
                    self.assertEqual((fields["경과시간"].value, fields["경과시간"].data_type), (elapsed, "int32 LE"))
                    self.assertEqual(fields["경과시간"].locator["byte_offset"], offset + 4)

    def test_protected_home_record_keeps_original_byte_range_and_plaintext_field_offset(self):
        try:
            from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
            from cryptography.hazmat.primitives.ciphers import Cipher, modes
            from cryptography.hazmat.primitives.padding import PKCS7
        except ImportError:
            self.skipTest("The FIMI cryptography dependency is required for protected fixtures.")
        clear = _playback(b"\x0c\x06", struct.pack("<dd", 126.5, 37.25), -10)
        padder = PKCS7(64).padder()
        encrypt = Cipher(TripleDES(format_key("playback") * 3), modes.ECB()).encryptor()
        encrypted = encrypt.update(padder.update(clear[8:]) + padder.finalize()) + encrypt.finalize()
        payload = clear[:2] + struct.pack("<H", 8 + len(encrypted)) + clear[4:8] + encrypted

        record, = self._parse("ios.playback_encrypted", "playback/capture.playback", payload,
                              format_version="fd-block-ios-1")

        self.assertEqual(record.locator_space, "source_file")
        self.assertEqual(record.locator["byte_length"], len(payload))
        self.assertEqual(record.context["original_locator"]["offset"], 0)
        self.assertEqual(record.context["structure"]["internal_decode"]["ciphertext_reproduced"], True)
        elapsed, latitude = (_fields(record)[name] for name in ("경과시간", "home_lat"))
        self.assertEqual(elapsed.locator["byte_offset"], 4)
        self.assertEqual(latitude.locator["basis"], "decoded_record")
        self.assertEqual(latitude.locator["relative_byte_offset"], 36)
        self.assertNotIn("byte_offset", latitude.locator)

    def test_additional_log_preserves_native_fc_clock_and_barometric_height(self):
        content = bytearray(64)
        content[:2] = b"\x0a\x31"
        struct.pack_into("<H", content, 4, 19)
        struct.pack_into("<f", content, 12, 12.5)
        payload = b"\xfd" + struct.pack("<H", len(content) + 3) + content
        record, = self._parse("android.additional_log", "box/event.fc", payload)
        self.assertEqual(record.context["structure"]["record_structure"], "fc / 0A:31 / 64B")
        fields = _fields(record)
        self.assertEqual((fields["fc_flight_time"].value, fields["fc_flight_time"].data_type), (19, "uint16 LE"))
        self.assertEqual(fields["baro_alt"].value, 12.5)
        self.assertEqual(fields["baro_alt"].locator["byte_offset"], 15)

    def test_setting_duplicate_keys_keep_raw_body_and_diagnostics(self):
        payload = b'{"startupTime":"1","startupTime":"2"}'
        record, = self._parse("android.setting_json", "box/event.setting", payload, format_version="plain-json")
        self.assertEqual(record.context["parse_status"], "partial")
        self.assertEqual(_fields(record)["raw_json"].value, payload)
        self.assertIn("FIMI_SETTING_DUPLICATE_KEY", {issue["code"] for issue in record.context["parse_errors"]})
        occurrences = [item for item in record.fields if item.field_path == "startupTime"]
        self.assertEqual([item.value_state for item in occurrences], ["unreadable", "unreadable"])

    def test_account_plist_data_and_jpeg_file_metadata(self):
        plist, = self._parse("ios.preferences", "Library/Preferences/Login/UserInfo.plist",
                            plistlib.dumps({"lastEmail": b"fixture@example.test"}))
        self.assertEqual(_fields(plist)["lastEmail"].value, b"fixture@example.test")
        self.assertEqual(_fields(plist)["lastEmail_utf8"].value, "fixture@example.test")
        with BytesIO() as stream, Image.new("RGB", (7, 11)) as image:
            image.save(stream, format="JPEG")
            payload = stream.getvalue()
        media, = self._parse("aircraft.sd_media", "DCIM/100MEDIA/001.JPG", payload)
        fields = _fields(media)
        self.assertEqual(fields["논리 경로"].value, "DCIM/100MEDIA/001.JPG")
        self.assertEqual(fields["확장자"].value, ".JPG")
        self.assertEqual(media.context["structure"]["media_format"], "JPEG")
