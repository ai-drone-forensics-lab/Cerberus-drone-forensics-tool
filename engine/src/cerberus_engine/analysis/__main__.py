"""python -m cerberus_engine.analysis --common <common.db> --analysis <analysis.db>"""

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from .errors import AnalysisError
from .runner import run_analysis


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cerberus_engine.analysis")
    parser.add_argument("--common", required=True, type=Path, help="COMMON DB to read")
    parser.add_argument("--analysis", required=True, type=Path, help="analysis result DB; created when missing")
    parser.add_argument("--common-run", action="append", help="COMMON run to read; repeat for several")
    parser.add_argument("--previous-run", type=int, help="analysis run this one repeats")
    args = parser.parse_args(argv)
    try:
        summary = run_analysis(
            args.common, args.analysis, common_run_ids=args.common_run, previous_run_id=args.previous_run
        )
    except AnalysisError as error:
        print(json.dumps({"code": error.code, "message": error.message}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(asdict(summary), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
