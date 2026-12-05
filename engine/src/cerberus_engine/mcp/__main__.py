"""python -m cerberus_engine.mcp [--case <folder>]... [--cases-root <folder>]... [--max-result-chars N]"""

import argparse
import logging
import sys
from pathlib import Path

from .cases import ToolError, resolve
from .server import run_stdio
from .tools import Workspace


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m cerberus_engine.mcp",
                                     description="Cerberus analysis results as a read-only MCP server over stdio.")
    parser.add_argument("--case", action="append", default=[], type=Path,
                        help="case folder, desktop-result.json, external-analysis.json or analysis DB; repeat for several")
    parser.add_argument("--cases-root", action="append", default=[], type=Path,
                        help="folder whose cases are registered at start; open_case then accepts paths under it only")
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
    run_stdio(workspace)
    return 0


if __name__ == "__main__":
    sys.exit(main())
