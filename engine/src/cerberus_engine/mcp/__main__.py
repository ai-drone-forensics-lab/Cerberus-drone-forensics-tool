"""python -m cerberus_engine.mcp [--case <folder>]... [--cases-root <folder>]... [--transport stdio|http] ..."""

import argparse
import ipaddress
import logging
import os
import secrets
import sys
from pathlib import Path

from .cases import ToolError, resolve
from .server import Server, run_stdio
from .tools import Workspace


def _loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m cerberus_engine.mcp",
                                     description="Cerberus analysis results as a read-only MCP server.")
    parser.add_argument("--case", action="append", default=[], type=Path,
                        help="case folder, desktop-result.json, external-analysis.json or analysis DB; repeat for several")
    parser.add_argument("--cases-root", action="append", default=[], type=Path,
                        help="folder whose cases are registered at start; open_case then accepts paths under it only")
    parser.add_argument("--transport", choices=("stdio", "http"), default="stdio",
                        help="stdio (Claude Desktop, Claude Code, Codex) or Streamable HTTP (ChatGPT, OpenAI API, Codex)")
    parser.add_argument("--host", default="127.0.0.1", help="http: address to listen on (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8722, help="http: port (default 8722)")
    parser.add_argument("--token", default=os.environ.get("CERBERUS_MCP_TOKEN"),
                        help="http: bearer token, also accepted as /mcp/<token> (default $CERBERUS_MCP_TOKEN; "
                             "a new one is made and logged when neither is given)")
    parser.add_argument("--no-auth", action="store_true", help="http: accept requests without a token (loopback only)")
    parser.add_argument("--allow-origin", action="append", default=[],
                        help="http: browser origin to accept besides loopback and ChatGPT; repeat for several")
    parser.add_argument("--max-result-chars", type=int, default=40_000, help="longest tool answer in characters")
    parser.add_argument("--log-level", default="WARNING", help="log level of the stderr log")
    args = parser.parse_args(argv)
    logging.basicConfig(stream=sys.stderr, level=args.log_level.upper(),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    workspace = Workspace(args.cases_root, args.max_result_chars)
    for path in args.case:
        try:
            workspace.add(resolve(path))
        except ToolError as error:
            print(f"cerberus mcp: {error}", file=sys.stderr)
            return 2
    workspace.scan()
    if args.transport == "stdio":
        run_stdio(workspace)
        return 0
    token = None if args.no_auth else args.token
    if args.no_auth and not _loopback(args.host):
        print("cerberus mcp: --no-auth is only allowed on a loopback address", file=sys.stderr)
        return 2
    if token is None and not args.no_auth:
        token = secrets.token_urlsafe(24)
        print(f"cerberus mcp: token for this run: {token}  (set CERBERUS_MCP_TOKEN to keep one)", file=sys.stderr)
    from .http_transport import run_http
    run_http(Server(workspace), args.host, args.port, token, args.allow_origin)
    return 0


if __name__ == "__main__":
    sys.exit(main())
