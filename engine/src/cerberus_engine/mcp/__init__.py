"""A read-only MCP server over the results of an analysis case (docs/mcp-server.md).

    python -m cerberus_engine.mcp --case <case folder>

MCP clients such as Claude Desktop and Claude Code start it and talk to it over stdio. Its tools read the Analysis
DB of a case and, for the evidence behind a result, its COMMON and Evidence DBs; none of them writes.
"""

from .server import Server
from .tools import TOOLS, Workspace

__all__ = ["Server", "TOOLS", "Workspace"]
