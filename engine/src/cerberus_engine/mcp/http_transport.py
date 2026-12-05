"""MCP over Streamable HTTP, for clients that reach the server by URL: ChatGPT connectors, the mcp tool of the
OpenAI Responses API, Codex with url, Claude Code with --transport http.

    POST   /mcp       one JSON-RPC message or a batch. A request is answered with JSON, or with one SSE event when
                      the client accepts only text/event-stream; notifications and responses alone get 202
    GET    /mcp       405: the server opens no stream of its own
    DELETE /mcp       ends the session named in Mcp-Session-Id
    GET    /health    200, without authentication

With a token, a request gets in when it carries "Authorization: Bearer <token>", or when its path is /mcp/<token>,
for a client that sends no header of its own (a ChatGPT connector without OAuth). A secret in the path ends up in
the logs of whatever forwards the traffic, so the header is the better way where a client has one.

initialize opens a session (Mcp-Session-Id). A request naming a session the server does not know is answered 404,
so that the client initializes again; a request naming none is served, for clients that keep no session. The
Origin header, when a browser sends one, must be a loopback origin, a ChatGPT origin or one given with
--allow-origin (DNS rebinding). Every tool call runs in one worker thread, the one that opened the databases.
"""

import hmac
import json
import logging
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from .server import PROTOCOL_VERSIONS, Server

LOG = logging.getLogger(__name__)
PATH = "/mcp"
MAX_BODY = 4 * 1024 * 1024
SESSIONS_MAX, SESSION_SECONDS = 256, 24 * 3600
LOOPBACK = {"127.0.0.1", "::1", "localhost"}
CHATGPT_ORIGINS = {"https://chatgpt.com", "https://chat.openai.com"}


class _HttpServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False     # on Windows it would let a second server take the same port


class Sessions:
    def __init__(self) -> None:
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()

    def open(self) -> str:
        with self._lock:
            now = time.monotonic()
            for key in [key for key, seen in self._seen.items() if now - seen > SESSION_SECONDS]:
                del self._seen[key]
            while len(self._seen) >= SESSIONS_MAX:
                del self._seen[min(self._seen, key=self._seen.get)]
            key = secrets.token_hex(16)
            self._seen[key] = now
            return key

    def known(self, key: str) -> bool:
        with self._lock:
            if key in self._seen and time.monotonic() - self._seen[key] <= SESSION_SECONDS:
                self._seen[key] = time.monotonic()
                return True
            return False

    def close(self, key: str) -> bool:
        with self._lock:
            return self._seen.pop(key, None) is not None


class HttpTransport:
    def __init__(self, server: Server, host: str = "127.0.0.1", port: int = 8722, token: str | None = None,
                 origins: list[str] | None = None):
        self.server = server
        self.token = token
        self.origins = {origin.rstrip("/") for origin in origins or []} | CHATGPT_ORIGINS
        self.sessions = Sessions()
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mcp-tools")
        self.http = _HttpServer((host, port), _handler(self))

    @property
    def port(self) -> int:
        return self.http.server_address[1]

    def handle(self, message: object) -> object:
        return self._worker.submit(self.server.handle, message).result()

    def serve_forever(self) -> None:
        self.http.serve_forever()

    def close(self) -> None:
        self.http.shutdown()
        self.http.server_close()
        self._worker.submit(self.server.workspace.close).result()
        self._worker.shutdown()

    def origin_allowed(self, origin: str | None) -> bool:
        if not origin:      # clients outside a browser send none
            return True
        found = urlsplit(origin)
        return found.hostname in LOOPBACK or origin.rstrip("/") in self.origins

    def authorized(self, path: str, authorization: str | None) -> bool | None:
        """True to let in, False for 401, None when the path is not the endpoint (404)."""
        if path.rstrip("/") == PATH:
            if self.token is None:
                return True
            scheme, _, value = (authorization or "").partition(" ")
            return scheme.lower() == "bearer" and hmac.compare_digest(value.strip().encode(), self.token.encode())
        if self.token is not None and path.startswith(PATH + "/") and hmac.compare_digest(
                path[len(PATH) + 1:].rstrip("/").encode(), self.token.encode()):
            return True
        return None


def _handler(transport: HttpTransport) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "cerberus-mcp"

        def log_message(self, format: str, *args: object) -> None:      # noqa: A002 - the name the base class uses
            LOG.info("%s %s", self.address_string(), format % args)

        def _send(self, status: int, body: bytes = b"", content_type: str | None = None,
                  headers: dict[str, str] | None = None) -> None:
            self.send_response(status)
            if content_type:
                self.send_header("Content-Type", content_type)
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if body:
                self.wfile.write(body)

        def _json_error(self, status: int, code: int, message: str) -> None:
            body = json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": code, "message": message}},
                              ensure_ascii=False).encode("utf-8")
            self._send(status, body, "application/json")

        def _gate(self, initialize: bool = False) -> bool:
            """The checks every endpoint request passes; False when an answer was already sent. An initialize
            request is not held to the protocol version or the session in its headers: it negotiates the one in
            its body and opens a new session (a client may send the newest version it knows, or a session of a
            server that has since restarted)."""
            path = urlsplit(self.path).path
            allowed = transport.authorized(path, self.headers.get("Authorization"))
            if allowed is None:
                self._send(404, b"not found", "text/plain")
                return False
            if not transport.origin_allowed(self.headers.get("Origin")):
                self._send(403, b"origin not allowed", "text/plain")
                return False
            if not allowed:
                self._send(401, b"unauthorized", "text/plain", {"WWW-Authenticate": 'Bearer realm="cerberus-mcp"'})
                return False
            if initialize:
                LOG.info("initialize, MCP-Protocol-Version header %s", self.headers.get("MCP-Protocol-Version"))
                return True
            version = self.headers.get("MCP-Protocol-Version")
            if version is not None and version not in PROTOCOL_VERSIONS:
                LOG.info("400: MCP-Protocol-Version %s is not supported (%s)", version, getattr(self, "method", None))
                self._json_error(400, -32600, f"지원하지 않는 MCP-Protocol-Version입니다: {version}")
                return False
            session = self.headers.get("Mcp-Session-Id")
            if session is not None and not transport.sessions.known(session):
                LOG.info("404: unknown session")
                self._json_error(404, -32001, "세션이 없거나 끝났습니다. initialize부터 다시 하세요.")
                return False
            return True

        def do_GET(self) -> None:       # noqa: N802 - the name BaseHTTPRequestHandler calls
            if urlsplit(self.path).path == "/health":
                self._send(200, b"ok", "text/plain")
            elif self._gate():
                self._send(405, b"this server opens no SSE stream; POST messages", "text/plain", {"Allow": "POST, DELETE"})

        def do_DELETE(self) -> None:    # noqa: N802
            if not self._gate():
                return
            session = self.headers.get("Mcp-Session-Id")
            if session is None:
                self._send(400, b"Mcp-Session-Id is needed", "text/plain")
            else:
                transport.sessions.close(session)
                self._send(200)

        def do_POST(self) -> None:      # noqa: N802
            length = self.headers.get("Content-Length")
            if length is None or not length.isdigit():
                self.close_connection = True
                self._send(411, b"Content-Length is needed", "text/plain")
                return
            if int(length) > MAX_BODY:
                self.close_connection = True
                self._send(413, b"message too large", "text/plain")
                return
            body = self.rfile.read(int(length))     # read before any answer, so a kept connection stays in step
            try:
                message, problem = json.loads(body.decode("utf-8-sig")), None
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                message, problem = None, error
            self.method = message.get("method") if isinstance(message, dict) else None
            if not self._gate(initialize=self.method == "initialize"):
                return
            if problem is not None:
                LOG.info("400: unreadable JSON: %s", problem)
                self._json_error(400, -32700, f"JSON을 읽을 수 없습니다: {problem}")
                return
            answer = transport.handle(message)
            if answer is None:
                self._send(202)
                return
            headers = {}
            if isinstance(message, dict) and message.get("method") == "initialize" and "result" in answer:
                headers["Mcp-Session-Id"] = transport.sessions.open()
            data = json.dumps(answer, ensure_ascii=False, default=str)
            accept = self.headers.get("Accept", "")
            if "text/event-stream" in accept and "application/json" not in accept:
                self._send(200, f"event: message\ndata: {data}\n\n".encode("utf-8"), "text/event-stream", headers)
            else:
                self._send(200, data.encode("utf-8"), "application/json", headers)

    return Handler


def run_http(server: Server, host: str, port: int, token: str | None, origins: list[str]) -> None:
    transport = HttpTransport(server, host, port, token, origins)
    base = f"http://{host if ':' not in host else f'[{host}]'}:{transport.port}{PATH}"
    LOG.warning("Cerberus MCP (Streamable HTTP) at %s", base)
    if token is None:
        LOG.warning("no authentication: anyone who reaches this address reads the cases")
    else:
        LOG.warning("send Authorization: Bearer <token>, or use %s/<token> for a client without headers", base)
    try:
        transport.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        transport.close()
