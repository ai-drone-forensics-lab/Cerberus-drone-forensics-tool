"""MCP over stdio: JSON-RPC 2.0 messages, one per line, on stdin and stdout.

The server answers initialize, ping, tools/list and tools/call, and empty lists for resources and prompts. It
never calls a model; which tool to call is the client's choice. stdout carries the protocol only, as UTF-8 bytes
whatever the console code page; logs go to stderr.

A tool that fails on its arguments or its data answers with isError and a message, so that the model can change
its call. A tool name the server does not have is a protocol error (-32602), as the specification says.
"""

import json
import logging
import sqlite3
import sys
from typing import BinaryIO

from ..analysis.errors import AnalysisError
from .cases import ToolError
from .tools import TOOLS, Workspace

LOG = logging.getLogger(__name__)
PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
SERVER_INFO = {"name": "cerberus-forensics", "title": "Cerberus 드론 포렌식 분석 결과", "version": "0.1.0"}
PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL_ERROR = -32700, -32600, -32601, -32602, -32603

INSTRUCTIONS = """Cerberus 드론 포렌식 분석 결과를 읽기만 하는 서버다. 해석 규칙: 시각은 모두 UTC다. utc가 null인 기록은 rel_s·rel_clock(상대 시계)만 있으며 UTC로 바꾸거나 다른 시계와 빼지 않는다. 회차는 원천(aircraft·android·ios)마다 따로라 비행 횟수로 더하지 않고, 같은 비행인지는 session_link state=linked로만 말한다. undetermined·insufficient는 근거 부족이지 없었다는 뜻이 아니다. 궤적 첫·끝 점은 이륙·착륙 지점이 아니다. 식별값은 가린 값이라 사람으로 단정하지 않는다. null은 미확인이다. 결론에는 record_id 등 근거 번호를 붙인다.
순서: list_cases(없으면 open_case) → case_overview → list_sessions·get_session → query_events, list_actions·get_action, get_track, list_identities, list_assessments → 원본 파일과 위치는 trace_record. 다른 도구로 안 되는 집계는 describe_schema 뒤 run_sql. search·fetch는 모든 사건에서 글자로 찾고 결과 하나를 읽는다.
사건 기록 건수는 기록 수이지 실제로 일어난 횟수가 아니다. 이륙·착륙은 takeoff_record_id, landing_record_id, boundary의 takeoff/landing이 있을 때만 말한다. break_before가 있는 곳에서 궤적은 끊긴다. 판정과 함께 missing_links, missing_requirements, limits를 적는다."""


class Server:
    def __init__(self, workspace: Workspace):
        self.workspace = workspace
        self.protocol_version: str | None = None

    def handle(self, message: object) -> dict | list | None:
        """The answer to one message or one batch; None for a notification."""
        if isinstance(message, list):
            if not message:
                return _error(None, INVALID_REQUEST, "빈 배치입니다.")
            answers = [answer for answer in (self._one(item) for item in message) if answer is not None]
            return answers or None
        return self._one(message)

    def _one(self, message: object) -> dict | None:
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
            if isinstance(message, dict) and "method" not in message and ("result" in message or "error" in message):
                return None     # an answer to a request the server never sends
            return _error(message.get("id") if isinstance(message, dict) else None, INVALID_REQUEST,
                          "JSON-RPC 2.0 요청이 아닙니다.")
        method, params = message["method"], message.get("params") or {}
        if "id" not in message:     # a notification: initialized, cancelled, ... get no answer
            return None
        request_id = message["id"]
        if not isinstance(params, dict):
            return _error(request_id, INVALID_PARAMS, "params는 객체여야 합니다.")
        handler = {"initialize": self._initialize, "ping": lambda _: {}, "tools/list": self._tools_list,
                   "tools/call": self._tools_call, "resources/list": lambda _: {"resources": []},
                   "resources/templates/list": lambda _: {"resourceTemplates": []},
                   "prompts/list": lambda _: {"prompts": []}, "logging/setLevel": lambda _: {}}.get(method)
        if handler is None:
            return _error(request_id, METHOD_NOT_FOUND, f"지원하지 않는 메서드입니다: {method}")
        try:
            return {"jsonrpc": "2.0", "id": request_id, "result": handler(params)}
        except _ProtocolError as error:
            return _error(request_id, error.code, str(error))
        except Exception as error:      # noqa: BLE001 - one request must not end the server
            LOG.exception("request %s failed", method)
            return _error(request_id, INTERNAL_ERROR, f"{type(error).__name__}: {error}")

    def _initialize(self, params: dict) -> dict:
        asked = params.get("protocolVersion")
        self.protocol_version = asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
        return {"protocolVersion": self.protocol_version, "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO, "instructions": INSTRUCTIONS}

    def _tools_list(self, _params: dict) -> dict:
        tools = []
        for item in TOOLS.values():
            found = {"name": item.name, "title": item.title, "description": item.description, "inputSchema": item.schema,
                     "annotations": {"title": item.title, "readOnlyHint": True, "destructiveHint": False,
                                     "idempotentHint": True, "openWorldHint": False}}
            if item.output_schema is not None:
                found["outputSchema"] = item.output_schema
            tools.append(found)
        return {"tools": tools}

    def _tools_call(self, params: dict) -> dict:
        name, arguments = params.get("name"), params.get("arguments") or {}
        if name not in TOOLS:
            raise _ProtocolError(INVALID_PARAMS, f"없는 도구입니다: {name}")
        if not isinstance(arguments, dict):
            return _tool_error("arguments는 객체여야 합니다.")
        problem = _check(TOOLS[name].schema, arguments)
        if problem:
            return _tool_error(problem)
        try:
            value = TOOLS[name].handler(self.workspace, arguments)
        except ToolError as error:
            return _tool_error(str(error))
        except AnalysisError as error:
            return _tool_error(f"{error.code}: {error.message}")
        except (sqlite3.Error, OSError, ValueError, json.JSONDecodeError) as error:
            LOG.exception("tool %s failed", name)
            return _tool_error(f"{type(error).__name__}: {error}")
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
        if len(text) > self.workspace.max_chars:
            text = (text[:self.workspace.max_chars] + f"\n…응답이 {len(text):,}자라 {self.workspace.max_chars:,}자에서 "
                    "잘렸습니다. limit·max_points를 줄이거나 조건을 좁혀 다시 부르세요.")
        answer = {"content": [{"type": "text", "text": text}], "isError": False}
        if TOOLS[name].output_schema is not None:      # the same value, for clients that read structured results
            answer["structuredContent"] = value
        return answer

    def serve(self, reader: BinaryIO, writer: BinaryIO) -> None:
        for raw in reader:
            line = raw.strip()
            if not line:
                continue
            try:
                message = json.loads(line.decode("utf-8-sig"))      # Windows PowerShell 5.1 puts a BOM before piped text
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                answer: dict | list | None = _error(None, PARSE_ERROR, f"JSON을 읽을 수 없습니다: {error}")
            else:
                answer = self.handle(message)
            if answer is not None:
                writer.write(json.dumps(answer, ensure_ascii=False, default=str).encode("utf-8") + b"\n")
                writer.flush()


class _ProtocolError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


def _error(request_id: object, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def _tool_error(message: str) -> dict:
    return {"content": [{"type": "text", "text": message}], "isError": True}


def _check(schema: dict, arguments: dict) -> str | None:
    """The first way the arguments break the tool's schema: an unknown or missing argument, a wrong type, a value
    outside its enum or its bounds."""
    properties = schema["properties"]
    unknown = sorted(set(arguments) - set(properties))
    if unknown:
        return f"모르는 인자입니다: {', '.join(unknown)}. 받는 인자: {', '.join(properties) or '없음'}"
    missing = [name for name in schema["required"] if name not in arguments]
    if missing:
        return f"필수 인자가 없습니다: {', '.join(missing)}"
    for name, value in arguments.items():
        rule = properties[name]
        kinds = rule.get("type", [])
        kinds = [kinds] if isinstance(kinds, str) else kinds
        if kinds and not any(_is(value, kind) for kind in kinds):
            return f"{name}의 형식이 맞지 않습니다(기대: {'/'.join(kinds)})."
        if "enum" in rule and value not in rule["enum"]:
            return f"{name}은 {', '.join(map(str, rule['enum']))} 중 하나여야 합니다."
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if "minimum" in rule and value < rule["minimum"] or "maximum" in rule and value > rule["maximum"]:
                return f"{name}은 {rule.get('minimum', '')}~{rule.get('maximum', '')} 범위여야 합니다."
        if "items" in rule and isinstance(value, list):
            item_kinds = rule["items"].get("type", [])
            item_kinds = [item_kinds] if isinstance(item_kinds, str) else item_kinds
            if any(not any(_is(item, kind) for kind in item_kinds) for item in value):
                return f"{name}의 항목 형식이 맞지 않습니다(기대: {'/'.join(item_kinds)})."
    return None


def _is(value: object, kind: str) -> bool:
    return {"string": isinstance(value, str), "boolean": isinstance(value, bool),
            "integer": isinstance(value, int) and not isinstance(value, bool),
            "number": isinstance(value, (int, float)) and not isinstance(value, bool),
            "array": isinstance(value, list), "object": isinstance(value, dict), "null": value is None}[kind]


def run_stdio(workspace: Workspace) -> None:
    server = Server(workspace)
    try:
        server.serve(sys.stdin.buffer, sys.stdout.buffer)
    finally:
        workspace.close()
