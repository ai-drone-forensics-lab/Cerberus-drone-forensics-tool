"""Persist RPC payloads and their independent clocks through the production loader."""
from contextlib import closing
import json
from pathlib import Path
import plistlib
import sqlite3
import tempfile
import unittest

from cerberus_engine.cases.session import CaseSession
from cerberus_engine.evidence.intake import EvidenceInput, open_inputs
from plugins.hover_x1_pro.loading.pipeline import run_registered_pipeline

ROOT = Path(__file__).resolve().parents[3]


class HoverRpcClockCommonTests(unittest.TestCase):
    def test_rpc_payloads_remain_direct_while_clocks_reach_common(self):
        response = r'id:1 future_response:{same:1 same:2 blobs:["\377\000",null]}'
        request = r'id:2 future_request:{mode:6 state:{value:"AI_START" value:"IDLE"} data:"\377\000"}'
        for platform in ("aircraft", "android", "ios"):
            with self.subTest(platform=platform), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                source = root / "input"
                if platform == "aircraft":
                    log = source / "control_engine.log"
                    content = "[1.0 2026-10-19 14:32:10] [I|Rpc]: [rpc] {" + response + "}\n"
                    content += ("[2 2026-10-19 14:32:11] [I|InterfaceWifi]: [rpc] Req:50 Rep:60 - "
                                "data length too long: 6579, ignore print. spent time:251\n")
                elif platform == "android":
                    log = source / "data/user/0/com.zerozerorobotics.hover/files/appLog/HoverX1/2026-10-30_android_mx.log"
                    content = ("2026-10-30 12:00:00.123 child DEBUG CUSTOM # "
                               "cn.zerozero.proto.h130.RpcResponse@a1 " + response + "\n")
                    content = ("2026-10-30 12:00:00.100 child DEBUG CUSTOM # "
                               "cn.zerozero.proto.h130.FlightRealtimeLog@a1 "
                               "boot_timestamp:100 realtime_info{timestamp:0}\n") + content
                else:
                    source.mkdir()
                    (source / ".com.apple.mobile_container_manager.metadata.plist").write_bytes(
                        plistlib.dumps({"MCMMetadataIdentifier": "com.zerozerorobotics.hover"}))
                    log = source / "Library/Caches/Logs/2026-10-19.log"
                    content = ("12:00:00.100 INFO ble <H130PBFlightRealtimeLog 0xa>: "
                               "{boot_timestamp:100 realtime_info{timestamp:0}}\n")
                    content += "12:00:00.123 INFO ble <H130PBRpcResponse 0xa>: {" + response + "}\n"
                    content += "12:00:01.123 INFO ble <H130PBRpcRequest 0xa>: {" + request + "}\n"
                log.parent.mkdir(parents=True, exist_ok=True)
                log.write_bytes(content.encode())
                original = log.read_bytes()
                with CaseSession(root / "case", aircraft_model="Hover X1 Pro") as case:
                    saved, = open_inputs(case, **{platform: EvidenceInput(source)}).evidence
                    result = run_registered_pipeline(case, saved.input_source_id, root / "output",
                        platform=platform, migration_path=ROOT / "database/common/migrations/0001_init.sql")
                    self.assertIn(result["status"], {"SUCCEEDED", "PARTIAL"})
                    with closing(sqlite3.connect(result["common_db"])) as db:
                        response_rows = db.execute(
                            "SELECT request_result,quality_json FROM control WHERE event_role='response'").fetchall()
                        self.assertEqual(len(response_rows), 1)
                        payload = json.loads(response_rows[0][0])["payload"]
                        self.assertEqual([(m["name"], m["occurrence"]) for m in payload["members"][:2]],
                                         [("same", 0), ("same", 1)])
                        self.assertEqual(payload["members"][2]["node"]["items"][0]["value"], "/wA=")
                        self.assertEqual(json.loads(response_rows[0][1])["request_result"]["context"]["handling"], "direct")
                        self.assertGreater(db.execute("SELECT count(*) FROM time_position").fetchone()[0], 0)
                        if platform == "aircraft":
                            self.assertEqual({r[0] for r in db.execute(
                                "SELECT boot_elapsed_s FROM time_position WHERE boot_elapsed_s IS NOT NULL")},
                                {0.001, 0.002})
                        else:
                            # Runtime preparation may establish a log-relative clock; it cannot supply a timezone.
                            self.assertEqual(db.execute("SELECT count(*) FROM time_position t JOIN control c "
                                "ON c.source_record_id=t.source_record_id WHERE c.event_role IN ('request','response') "
                                "AND t.sample_time_utc_s IS NOT NULL").fetchone()[0], 0)
                            clock_rows = db.execute("SELECT t.log_elapsed_s,t.time_basis_id,t.quality_json "
                                "FROM time_position t JOIN control c ON c.source_record_id=t.source_record_id "
                                "WHERE c.event_role IN ('request','response') AND t.log_elapsed_s IS NOT NULL").fetchall()
                            self.assertTrue(clock_rows)
                            for elapsed, basis_id, quality in clock_rows:
                                self.assertGreaterEqual(elapsed, 0)
                                self.assertIsNotNone(db.execute("SELECT basis_id FROM value_basis WHERE basis_id=?",
                                                               (basis_id,)).fetchone())
                                self.assertEqual(json.loads(quality)["log_elapsed_s"]["status"], "valid")
                        if platform == "ios":
                            parameters, quality = db.execute("SELECT request_parameters_json,quality_json "
                                "FROM control WHERE event_role='request'").fetchone()
                            members = json.loads(parameters)["payload"]["members"]
                            self.assertEqual([(m["name"], m["occurrence"]) for m in members[1]["node"]["members"]],
                                             [("value", 0), ("value", 1)])
                            self.assertEqual(members[2]["node"]["value"], "/wA=")
                            self.assertEqual(json.loads(quality)["request_parameters_json"]["context"]["handling"], "direct")
                        self.assertEqual(db.execute("PRAGMA quick_check").fetchone(), ("ok",))
                        self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(log.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
