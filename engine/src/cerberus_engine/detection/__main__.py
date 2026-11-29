"""Run artifact detection for one registered input."""

import argparse
import json
import sqlite3
import sys
from dataclasses import asdict
from pathlib import Path
from uuid import UUID

from filelock import Timeout

from ..cases.session import CaseSession
from ..evidence.errors import error_detail
from ..evidence.limits import ResourceLimitError
from .integrity import detect_registered_files


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Check file structure for one registered evidence input.",
    )
    parser.add_argument("--case-dir", required=True, type=Path, help="Case storage folder")
    parser.add_argument("--input-source-id", required=True, type=UUID, help="Registered evidence input ID")
    parser.add_argument("--workspace-root", type=Path, help="Optional parent for temporary workspaces")
    args = parser.parse_args()

    try:
        with CaseSession(args.case_dir, workspace_root=args.workspace_root) as case:
            result = detect_registered_files(case, args.input_source_id)
    except (OSError, ValueError, sqlite3.Error, Timeout, ResourceLimitError) as error:
        print(json.dumps(error_detail(error, module=__name__)), file=sys.stderr)
        return 2
    except KeyboardInterrupt as error:
        print(json.dumps(error_detail(error, module=__name__)), file=sys.stderr)
        return 130
    print(json.dumps(asdict(result), default=str, indent=2))
    if result.status == "INCOMPLETE":
        return 2
    return 1 if result.has_invalid_files else 0


if __name__ == "__main__":
    raise SystemExit(main())
