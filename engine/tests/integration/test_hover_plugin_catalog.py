"""Exercise the HOVER package through generic dispatch and bounded companions."""

import hashlib
from pathlib import Path
import struct
import tempfile
import unittest
from uuid import uuid4

from cerberus_engine.parsing.errors import ParserError
from cerberus_engine.parsing.handoff import available_profiles
from cerberus_engine.parsing.models import ParsedField, ParsingTarget, ReadRecord, TargetFile
from cerberus_engine.parsing.readers.source import ReaderSource
from cerberus_engine.parsing.readers.ulog_reader import ULogReader
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.plugin_runtime import PluginRegistry
from cerberus_engine.plugin_runtime.contracts import ExtractionDefinition, PluginSpec


ROOT = Path(__file__).resolve().parents[3]


class HoverCatalogTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.registry = PluginRegistry()
        self.registry.load_path(ROOT / "plugins/hover_x1_pro/plugin.py")

    def target(self, profile, contents, logical_path):
        source = self.folder / uuid4().hex
        source.write_bytes(contents)
        digest = hashlib.sha256(contents).hexdigest()
        member = TargetFile(uuid4(), uuid4(), logical_path, "primary", True,
                            source, digest, digest, size_bytes=len(contents))
        return ParsingTarget(uuid4(), uuid4(), profile, "1", "READY", (member,))

    def test_loaded_profiles_advertise_only_callable_common_readers(self):
        loaded = self.registry.available()
        identities = {(item.profile_key, item.profile_version) for item in loaded}
        self.assertEqual(len(identities), len(loaded))
        self.assertEqual(identities, set(available_profiles(self.registry)))
        for profile in ("aircraft.ffc_sensor_gps", "aircraft.captain_rc_recv_info", "aircraft.app_log",
                        "android.app_log", "android.mmkv_account", "android.stored_device",
                        "ios.app_log", "ios.preferences", "ios.analytics"):
            self.assertIn(("hover.x1_pro." + profile, "1"), identities)

    def test_media_profiles_keep_original_metadata_and_signature(self):
        for platform, logical in (
            ("aircraft", "sda/p06/.mediathumb/HOVER_X1PRO_0123_still.jpg"),
            ("android", "data/user/0/com.zerozerorobotics.hover/cache/thumb/HOVER_0123.jpg"),
            ("ios", "Library/LastFrame/0123.jpg"),
        ):
            with self.subTest(platform=platform):
                target = self.target(f"hover.x1_pro.{platform}.acquired_media", b"\xff\xd8\xffexample", logical)
                result = ParserRunner(self.registry).run(target)
                self.assertEqual(result.status, "SUCCEEDED")
                record, = result.records
                values = {item.field_path: item.value for item in record.fields}
                self.assertEqual(values["__parsed.acquired_media_path"], logical)
                self.assertEqual(values["__parsed.acquired_media_type"], "image/jpeg")
                self.assertEqual(record.execution.profile_id, target.profile_key)

    def test_media_rejects_sdk_paths_and_missing_signatures(self):
        for logical, payload in (
            ("Library/SDKResources/template.jpg", b"\xff\xd8\xffexample"),
            ("Library/LastFrame/template.jpg", b"not an image"),
            ("data/user/0/evilcom.zerozerorobotics.hover/cache/thumb/HOVER_1.jpg", b"\xff\xd8\xffexample"),
        ):
            platform = "android" if logical.startswith("data/") else "ios"
            result = ParserRunner(self.registry).run(self.target(
                f"hover.x1_pro.{platform}.acquired_media", payload, logical))
            self.assertEqual(result.status, "FAILED")
            self.assertEqual(result.diagnostics[-1].code, "UNSUPPORTED_FORMAT")

    def test_aircraft_video_scope_and_ftyp_bounds_are_checked(self):
        valid = (16).to_bytes(4, "big") + b"ftypisom" + b"\x00" * 4
        for path, payload in (("usr/share/templates/HOVER_X1PRO_1.mp4", valid),
                              ("sda/p09_media/SDK/HOVER_X1PRO_1.mp4", valid),
                              ("sda/p09_media/HOVER_X1PRO_1.mp4", (4096).to_bytes(4, "big") + valid[4:])):
            with self.subTest(path=path):
                result = ParserRunner(self.registry).run(self.target(
                    "hover.x1_pro.aircraft.acquired_media", payload, path))
                self.assertEqual(result.status, "FAILED")
        result = ParserRunner(self.registry).run(self.target(
            "hover.x1_pro.aircraft.acquired_media", valid, "sda/p09_media/HOVER_X1PRO_1.mp4"))
        self.assertEqual(result.status, "SUCCEEDED")

    def test_bounded_companion_exposes_verified_identity_without_search(self):
        target = self.target("synthetic.example.android.companion", b"primary", "session/device.json")
        child = self.folder / "app.json"
        child.write_bytes(b"companion")
        digest = hashlib.sha256(child.read_bytes()).hexdigest()
        member = TargetFile(uuid4(), target.files[0].input_source_id, "session/app.json", "session_app", True,
                            child, digest, digest)
        target = ParsingTarget(target.target_id, target.case_id, target.profile_key, "1", "READY", (*target.files, member))
        observed = []
        def decode(source):
            companion = source.companion("session_app")
            observed.append((companion.context.file_ref, companion.context.logical_path, companion.read_document()))
            with companion.open() as cursor:
                self.assertFalse(hasattr(cursor, "write"))
                with self.assertRaises(ParserError):
                    cursor.seek(companion.size + 1)
            with self.assertRaises(ParserError):
                source.companion("unregistered")
            yield ReadRecord((ParsedField("value", "primary", locator={"byte_offset": 0, "byte_length": 7}),),
                             {"kind": "binary", "byte_offset": 0, "byte_length": 7})
        registry = PluginRegistry()
        registry.register(PluginSpec("synthetic", "1", target.profile_key, "1", "1", "cerberus-parsed-record-draft-v1", (
            ExtractionDefinition("primary", "decoder-v1", "sample", {
                "companions": {"session_app": "session_app"}, "required_companions": ("session_app",),
            }, file_decoder=decode),)))
        result = ParserRunner(registry).run(target)
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual(observed, [(member.file_entry_id, "session/app.json", b"companion")])
        child.write_bytes(b"tampered!")
        with self.assertRaises(ParserError) as caught:
            ParserRunner(registry).run(target)
        self.assertEqual(caught.exception.diagnostic.code, "INPUT_HASH_MISMATCH")
        self.assertEqual(len(observed), 1)
        missing = ParsingTarget(target.target_id, target.case_id, target.profile_key, "1", "READY", target.files[:1])
        with self.assertRaises(ParserError) as caught:
            ParserRunner(registry).run(missing)
        self.assertEqual(caught.exception.diagnostic.code, "INPUT_NOT_FOUND")

    def test_required_ulog_dataset_is_checked_before_successful_zero_rows(self):
        def message(kind, payload):
            return struct.pack("<H", len(payload)) + kind.encode("ascii") + payload
        data = (b"ULog\x01\x12\x35\x01" + struct.pack("<Q", 0) +
                message("F", b"sample:uint64_t timestamp;float value;") +
                message("A", struct.pack("<BH", 0, 1) + b"sample") +
                message("D", struct.pack("<HQf", 1, 1, 2.0)))
        source = self.folder / "sample.ulg"
        source.write_bytes(data)
        self.assertEqual(list(ULogReader().read_source(ReaderSource(source), {"dataset": "missing"})), [])
        with self.assertRaises(ParserError) as caught:
            list(ULogReader().read_source(ReaderSource(source), {
                "dataset": "missing", "required_datasets": ("missing",),
            }))
        self.assertEqual(caught.exception.diagnostic.code, "PARSE_MISSING_DATASET")


if __name__ == "__main__":
    unittest.main()
