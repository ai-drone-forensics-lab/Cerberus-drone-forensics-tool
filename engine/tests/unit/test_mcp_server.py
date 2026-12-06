"""The read-only MCP server over an analysis case (cerberus_engine.mcp).

The Analysis DB is built from the repository migrations, so the constraints of the real schema apply to every row.
"""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "engine" / "src"))

from cerberus_engine.mcp import Server, Workspace  # noqa: E402
from cerberus_engine.mcp.cases import resolve  # noqa: E402
from cerberus_engine.mcp.http_transport import HttpTransport  # noqa: E402

T0 = 1791953290.5     # 2026-10-14T04:48:10.500Z


def build_analysis(path: Path) -> None:
    db = sqlite3.connect(path)
    for script in sorted((REPO / "database/analysis/migrations").glob("[0-9]*.sql")):
        db.executescript(script.read_text(encoding="utf-8"))
    db.executescript(f"""
        INSERT INTO analysis_run (analysis_run_id, started_utc_s, finished_utc_s, status, scope, engine_version)
        VALUES (1, {T0}, {T0 + 5}, 'done', '{{}}', 'test');
        INSERT INTO flight_session (session_id, analysis_run_id, model, source_type, start_utc_s, end_utc_s,
                                    duration_s, time_status, track_pos_kind)
        VALUES (1, 1, 'Test drone', 'aircraft', {T0}, {T0 + 60}, 60, 'confirmed', 'gnss'),
               (2, 1, 'Test drone', 'ios', {T0 + 1}, {T0 + 59}, 58, 'confirmed', NULL);
        INSERT INTO norm_record (record_id, analysis_run_id, source_record_id, source_type, session_id, source_order,
                                 utc_s, time_status, pos_kind, lat, lon, alt_m, height_ref, pos_status, segment_no,
                                 break_before, rel_s, rel_clock)
        VALUES (1, 1, 's1', 'aircraft', 1, 1, {T0}, 'confirmed', 'gnss', 37.0, 127.0, 1.0, 'relative', 'valid', 0, NULL, NULL, NULL),
               (2, 1, 's2', 'aircraft', 1, 2, {T0 + 10}, 'confirmed', 'gnss', 37.001, 127.0, 5.0, 'relative', 'valid', 0, NULL, NULL, NULL),
               (3, 1, 's3', 'aircraft', 1, 3, {T0 + 30}, 'confirmed', 'gnss', 37.002, 127.001, 6.0, 'relative', 'valid', 1, 'gap', NULL, NULL),
               (4, 1, 's4', 'ios', 2, 1, {T0 + 2}, 'confirmed', NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL),
               (5, 1, 's5', 'ios', 2, 2, NULL, 'unconfirmed', NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, 12.5, 'phone|boot#0');
        INSERT INTO session_link (link_id, aircraft_session_id, device_session_id, state, matched)
        VALUES (1, 1, 2, 'linked', '{{"position":{{"records":[[1,4],[2,4],[3,4]]}}}}');
        INSERT INTO action (action_id, session_id, function_name, link_state, request_verdict, execute_verdict,
                            missing_links, exec_from_utc_s)
        VALUES (1, 2, 'take_photo', 'linked', 'user_request', 'undetermined', '[{{"step":"execute"}}]', {T0 + 2});
        INSERT INTO event (event_id, record_id, action_id, step, step_no, event_type, function_name, value, meaning)
        VALUES (1, 4, 1, 'request', 0, 'request', 'take_photo', '"촬영 요청"', 'confirmed'),
               (2, 5, NULL, NULL, NULL, 'warning', NULL, '"배터리 부족"', 'unknown');
    """)
    db.commit()
    db.close()


class McpServerTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.case = self.folder / "moved" / "case"
        self.case.mkdir(parents=True)
        self.analysis = self.case / "analysis.sqlite3"
        build_analysis(self.analysis)
        # recorded where the case was made, as the desktop app writes it; the case has since been moved
        recorded = "D:\\elsewhere\\case"
        (self.case / "desktop-result.json").write_text(json.dumps({
            "caseDirectory": recorded, "analysisDatabase": recorded + "\\analysis.sqlite3",
            "commonDatabase": recorded + "\\common.sqlite3", "analysisRunId": 1, "sources": []}), encoding="utf-8")
        self.workspace = Workspace()
        self.addCleanup(self.workspace.close)
        self.workspace.add(resolve(self.folder / "moved"))
        self.server = Server(self.workspace)

    def call(self, name: str, **arguments: object) -> tuple[bool, object]:
        answer = self.server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                     "params": {"name": name, "arguments": arguments}})
        result = answer["result"]
        text = result["content"][0]["text"]
        return result["isError"], text if result["isError"] else json.loads(text)

    def test_handshake_and_tools(self) -> None:
        answer = self.server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                     "params": {"protocolVersion": "1999-01-01", "capabilities": {}}})["result"]
        self.assertEqual(answer["protocolVersion"], "2025-11-25")
        self.assertIn("UTC", answer["instructions"])
        self.assertIsNone(self.server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        tools = self.server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
        self.assertIn("trace_record", [item["name"] for item in tools])
        self.assertTrue(all(item["annotations"]["readOnlyHint"] for item in tools))

    def test_a_moved_case_is_read_in_the_folder_it_is_in(self) -> None:
        failed, cases = self.call("list_cases")
        self.assertFalse(failed)
        found = cases["cases"][0]
        self.assertEqual((found["name"], found["analysis_db"]), ("moved", str(self.analysis)))
        self.assertIsNone(found["common_db"])
        self.assertTrue(found["notes"])

    def test_sessions_events_and_track(self) -> None:
        _, sessions = self.call("list_sessions")
        first = sessions["sessions"][0]
        self.assertEqual((first["session_id"], first["start"]), (1, "2026-10-14T04:48:10.500Z"))
        self.assertEqual(first["links"], [{"link_id": 1, "session_id": 2, "state": "linked"}])
        _, events = self.call("query_events")
        self.assertEqual([e["event_id"] for e in events["events"]], [1, 2])
        self.assertEqual(events["events"][1], {**events["events"][1], "utc": None, "rel_s": 12.5,
                                               "rel_clock": "phone|boot#0"})
        _, timed = self.call("query_events", from_utc="2026-10-14T04:48:00Z", to_utc="2026-10-14T04:49:00Z")
        self.assertEqual(timed["total"], 1)     # the record on a relative clock is never placed in UTC
        failed, message = self.call("query_events", from_utc="2026-10-14 04:48:00")
        self.assertTrue(failed and "Z" in message)
        _, track = self.call("get_track", session_id=1, max_points=2)
        self.assertEqual([s["points"] for s in track["segments"]], [2, 1])
        self.assertEqual(track["points"][-1]["break_before"], "gap")
        _, session = self.call("get_session", session_id=1)
        self.assertEqual(session["links"][0]["matched"]["position"]["records"], [[1, 4], [2, 4], [3, 4]])
        _, action = self.call("get_action", action_id=1)
        self.assertEqual(action["action"]["exec_from"], "2026-10-14T04:48:12.500Z")
        self.assertEqual(action["steps"][0]["value"], '"촬영 요청"')

    def test_sql_only_reads(self) -> None:
        before = hashlib.sha256(self.analysis.read_bytes()).hexdigest()
        failed, rows = self.call("run_sql", sql="SELECT count(*) FROM norm_record WHERE session_id = ?", parameters=["1"])
        self.assertEqual((failed, rows["rows"]), (False, [[3]]))
        for sql in ("DELETE FROM event", "SELECT 1; DROP TABLE event", "PRAGMA user_version = 1",
                    "ATTACH DATABASE 'other.db' AS other", "CREATE TABLE x (y)"):
            failed, _ = self.call("run_sql", sql=sql)
            self.assertTrue(failed, sql)
        self.assertEqual(hashlib.sha256(self.analysis.read_bytes()).hexdigest(), before)

    def test_mistakes_go_back_to_the_caller(self) -> None:
        unknown = self.server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "nope"}})
        self.assertEqual(unknown["error"]["code"], -32602)
        for arguments in ({"bogus": 1}, {"limit": 0}, {"source_type": "drone"}):
            failed, _ = self.call("list_sessions", **arguments)
            self.assertTrue(failed, arguments)
        failed, message = self.call("get_session", session_id=99)
        self.assertTrue(failed and "99" in message)
        failed, _ = self.call("trace_record", row_id=1)     # no COMMON DB in this case
        self.assertTrue(failed)
        self.assertEqual(self.server.handle({"jsonrpc": "2.0", "id": 4, "method": "nope"})["error"]["code"], -32601)

    def test_search_and_fetch(self) -> None:
        answer = self.server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                     "params": {"name": "search", "arguments": {"query": "촬영"}}})["result"]
        results = answer["structuredContent"]["results"]
        self.assertEqual(json.loads(answer["content"][0]["text"])["results"], results)
        self.assertIn("moved/event/1", [item["id"] for item in results])
        self.assertIn("moved/action/1", [item["id"] for item in self.call("search", query="take_photo")[1]["results"]])
        self.assertEqual([item["id"] for item in self.call("search", query="회차 2")[1]["results"]][:1], ["moved/session/2"])
        failed, found = self.call("fetch", id="moved/event/1")
        self.assertFalse(failed)
        self.assertEqual((found["url"], found["metadata"]["kind"]), ("cerberus://moved/event/1", "event"))
        self.assertEqual(json.loads(found["text"])["event"]["utc"], "2026-10-14T04:48:12.500Z")
        self.assertIn("take_photo", json.loads(self.call("fetch", id="moved/action/1")[1]["text"])["action"]["function_name"])
        self.assertTrue(self.call("fetch", id="other/event/1")[0])
        tools = self.server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
        schemas = {item["name"]: item for item in tools}
        self.assertEqual(schemas["search"]["inputSchema"]["required"], ["query"])
        self.assertIn("outputSchema", schemas["fetch"])
        self.assertNotIn("outputSchema", schemas["list_cases"])

    def test_streamable_http(self) -> None:
        transport = HttpTransport(self.server, port=0, token="secret-token")
        threading.Thread(target=transport.serve_forever, daemon=True).start()
        self.addCleanup(transport.close)
        base = f"http://127.0.0.1:{transport.port}"

        def post(body: object, path: str = "/mcp", accept: str = "application/json, text/event-stream",
                 **headers: str) -> tuple[int, dict, bytes]:
            request = urllib.request.Request(base + path, json.dumps(body).encode(), method="POST",
                                             headers={"Content-Type": "application/json", "Accept": accept, **headers})
            try:
                with urllib.request.urlopen(request, timeout=30) as answer:
                    return answer.status, dict(answer.headers), answer.read()
            except urllib.error.HTTPError as error:
                return error.code, dict(error.headers), error.read()

        bearer = {"Authorization": "Bearer secret-token"}
        initialize = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}
        self.assertEqual(post(initialize)[0], 401)
        self.assertEqual(post(initialize, "/mcp/wrong")[0], 404)
        self.assertEqual(post(initialize, Origin="https://evil.example", **bearer)[0], 403)
        newer = {**initialize, "params": {"protocolVersion": "2099-01-01"}}   # a client newer than the server
        status, _, body = post(newer, **{**bearer, "MCP-Protocol-Version": "2099-01-01", "Mcp-Session-Id": "old"})
        self.assertEqual((status, json.loads(body)["result"]["protocolVersion"]), (200, "2025-11-25"))
        status, headers, body = post(initialize, **bearer)
        self.assertEqual((status, json.loads(body)["result"]["protocolVersion"]), (200, "2025-06-18"))
        session = {"Mcp-Session-Id": headers["Mcp-Session-Id"], "MCP-Protocol-Version": "2025-06-18", **bearer}
        self.assertEqual(post({"jsonrpc": "2.0", "method": "notifications/initialized"}, **session)[:1], (202,))
        call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {"name": "query_events", "arguments": {"event_type": "warning"}}}
        status, _, body = post(call, **session)
        self.assertIn("배터리 부족", json.loads(body)["result"]["content"][0]["text"])
        status, headers, body = post(call, "/mcp/secret-token", accept="text/event-stream", Origin="https://chatgpt.com")
        self.assertEqual((status, headers["Content-Type"]), (200, "text/event-stream"))
        self.assertTrue(body.decode().startswith("event: message\ndata: {"))
        self.assertEqual(post(call, **{**bearer, "Mcp-Session-Id": "unknown"})[0], 404)
        self.assertEqual(post(call, **{**bearer, "MCP-Protocol-Version": "1999-01-01"})[0], 400)
        with self.assertRaises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(urllib.request.Request(base + "/mcp", headers=bearer), timeout=30)
        self.assertEqual(refused.exception.code, 405)
        ended = urllib.request.Request(base + "/mcp", method="DELETE", headers=session)
        self.assertEqual(urllib.request.urlopen(ended, timeout=30).status, 200)
        self.assertEqual(post(call, **session)[0], 404)
        with urllib.request.urlopen(base + "/health", timeout=30) as health:
            self.assertEqual(health.read(), b"ok")

    def test_stdio(self) -> None:
        messages = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                     "params": {"name": "query_events", "arguments": {"event_type": "warning"}}}]
        environment = {**os.environ, "PYTHONPATH": str(REPO / "engine" / "src")}
        piped = "﻿" + "\n".join(json.dumps(m, ensure_ascii=False) for m in messages)   # Windows PowerShell 5.1 adds the BOM
        done = subprocess.run([sys.executable, "-m", "cerberus_engine.mcp", "--case", str(self.case)],
                              input=piped.encode("utf-8") + b"\nnot json\n",
                              capture_output=True, env=environment, timeout=60, check=True)
        answers = [json.loads(line) for line in done.stdout.decode("utf-8").splitlines()]
        self.assertEqual([a.get("id") for a in answers], [1, 2, None])
        self.assertEqual(answers[0]["result"]["protocolVersion"], "2025-06-18")
        self.assertIn("배터리 부족", answers[1]["result"]["content"][0]["text"])
        self.assertEqual(answers[2]["error"]["code"], -32700)


if __name__ == "__main__":
    unittest.main()
