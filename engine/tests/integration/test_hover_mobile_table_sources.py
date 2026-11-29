"""Exercise mobile table sources through the common parser and mapping boundary."""

import hashlib
from pathlib import Path
import plistlib
import struct
import tempfile
import unittest
from uuid import uuid4

from cerberus_engine.mapping.models import MappingSource
from cerberus_engine.mapping.records import RecordMapper
from cerberus_engine.normalization.routing import CommonRecordRouter
from cerberus_engine.parsing.models import ParsingTarget, TargetFile
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.plugin_runtime import PluginRegistry
from plugins.hover_x1_pro.mapping import map_record
from plugins.hover_x1_pro.normalization import rules_for
from plugins.hover_x1_pro.plugin import get_plugins


def _varint(value):
    result = bytearray()
    while value > 127:
        result.append((value & 127) | 128)
        value >>= 7
    return bytes(result + bytes((value,)))


def _mmkv(entries):
    data = b"\x01"
    for name, value in entries:
        name, value = name.encode(), value.encode()
        value = _varint(len(value)) + value
        data += _varint(len(name)) + name + _varint(len(value)) + value
    return struct.pack("<I", len(data)) + data


class HoverMobileTableSourceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        registry = PluginRegistry()
        for plugin in get_plugins():
            registry.register(plugin)
        self.runner = ParserRunner(registry)

    def parse(self, platform, profile, data):
        if isinstance(data, str):
            data = data.encode()
        path = self.folder / (uuid4().hex + ".bin")
        path.write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        logical = ("data/user/0/com.zerozerorobotics.hover/files/mmkv/mmkv.default" if platform == "android"
                   else "Library/Caches/Logs/input.log")
        source = TargetFile(uuid4(), uuid4(), logical, "primary", True, path, digest, digest,
                            source_platform=platform)
        target = ParsingTarget(uuid4(), uuid4(), f"hover.x1_pro.{platform}.{profile}", "1", "READY", (source,),
                               manufacturer="Hover", device_model="Hover X1 Pro")
        result = self.runner.run(target)
        self.assertEqual(result.status, "SUCCEEDED", result.diagnostics)
        mapper = RecordMapper(map_record, run_id=uuid4(), parser_version="test", mapping_version="test")
        return [(record, mapper.map(record, MappingSource(logical, digest))) for record in result.records]

    def route(self, record, row):
        source = {"source_input_ref": record.input_source_id.hex, "source_file_ref": record.file_ref.hex,
            "run_id": row["run_id"], "record_id": row["record_ref"]["record_id"],
            "profile_id": row["profile_id"], "profile_revision": row["profile_revision"],
            "snapshot_id": row["record_ref"]["snapshot_id"], "observation_id": None, "path": None}
        router = CommonRecordRouter(rules_for, run_id=uuid4(), version="test")
        router.register_evidence(row, source)
        router.seal_evidence()
        return router.route(row, source_ref=source)

    def test_ios_stored_follow_setting_is_not_a_runtime_control_action(self):
        text = ("12:00:00.123 INFO ble <H130PBRpcResponse 0x1>: {id:4 "
                "get_all_flight_modes_settings_response {follow_settings {dynamic_control_enable:false} "
                "direct_follow_settings {dynamic_control_enable:true}}}\n")
        record, row = self.parse("ios", "app_log", text)[0]
        observed = [item for item in row["observations"] if item["common_field"] == "manual_control_enabled"]
        self.assertEqual(len(observed), 1)
        self.assertIs(observed[0]["raw_value"], False)
        self.assertEqual(observed[0]["source_semantics"]["setting_scope"], "follow_settings")
        result = self.route(record, row)
        control = [part for part in result.common_records if part["table"] == "control"
                   and "manual_control_enabled" in part["values"]]
        self.assertEqual(len(control), 1)
        self.assertEqual(control[0]["values"]["manual_control_enabled"], 0)
        self.assertIsNone(control[0]["values"]["event_role"])
        self.assertEqual(control[0]["quality"]["manual_control_enabled"]["context"]["capability_scope"], "stored_setting")

    def test_ios_activation_serial_uses_the_explicit_manufacture_info_path(self):
        text = ("12:00:00.123 INFO ble <H130PBRpcResponse 0x1>: {id:8 "
                "get_activate_state_response {manufacture_info {sn:\"SN-TEST\"}}}\n")
        record, row = self.parse("ios", "app_log", text)[0]
        result = self.route(record, row)
        self.assertTrue(any(part["values"].get("serial_number") == "SN-TEST" for part in result.common_records))

    def test_android_mmkv_serial_and_email_preserve_independent_sources(self):
        records = self.parse("android", "mmkv_account", _mmkv((
            ("key_support_params_latest_sn", "SN-ANDROID"), ("KEY_LATEST_LOGIN_ACCOUNT", "stored@example.test"))))
        values = [part["values"] for record, row in records for part in self.route(record, row).common_records]
        self.assertTrue(any(item.get("serial_number") == "SN-ANDROID" for item in values))
        self.assertTrue(any(item.get("account_email") == "stored@example.test" for item in values))

    def test_ios_email_account_is_supported_but_phone_and_opaque_names_remain_raw(self):
        for account in ("stored@example.test", "+821012345678", "opaque-account"):
            record, row = next((record, row) for record, row in
                              self.parse("ios", "preferences", plistlib.dumps({"loginAccount": account}))
                              if any(item.field_path == "loginAccount" for item in record.fields))
            observed = [item for item in row["observations"] if item["common_field"] == "account_email"]
            self.assertEqual(bool(observed), account == "stored@example.test")
            self.assertEqual(next(item.value for item in record.fields if item.field_path == "loginAccount"), account)
            if observed:
                self.assertTrue(any(part["values"].get("account_email") == account
                                    for part in self.route(record, row).common_records))


if __name__ == "__main__":
    unittest.main()
