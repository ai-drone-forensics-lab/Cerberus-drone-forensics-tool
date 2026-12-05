"""A read-only MCP server over the results of an analysis case (docs/mcp-server.md).

    python -m cerberus_engine.mcp --case <case folder>                       stdio: Claude Desktop, Claude Code, Codex
    python -m cerberus_engine.mcp --transport http --case <case folder>      Streamable HTTP: ChatGPT, OpenAI API, Codex

Its tools read the Analysis DB of a case and, for the evidence behind a result, its COMMON and Evidence DBs; none of
them writes.
"""

from . import search  # noqa: F401 - registers search and fetch
from .server import Server
from .tools import TOOLS, Workspace

__all__ = ["Server", "TOOLS", "Workspace"]
