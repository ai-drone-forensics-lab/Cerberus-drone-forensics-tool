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
from .service import detect_artifacts


def _profile_component(value: str) -> str:
    if not value.strip():
        raise argparse.ArgumentTypeError("Profile keys and versions must be nonempty.")
    return value


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Detect artifacts in one registered evidence input and save the decisions.",
        epilog="Use an open Python case session to prepare the saved READY targets.",
    )
    parser.add_argument("--case-dir", required=True, type=Path, help="Case storage folder")
    parser.add_argument("--input-source-id", required=True, type=UUID, help="Registered evidence input ID")
    parser.add_argument("--workspace-root", type=Path, help="Optional parent for temporary workspaces")
    parser.add_argument(
        "--available-profile", action="append", nargs=2, metavar=("KEY", "VERSION"),
        type=_profile_component, default=[], help="Report a loadable version of a configured parser profile (repeatable).",
    )
    args = parser.parse_args()
    available_profiles = tuple(dict.fromkeys((key, version) for key, version in args.available_profile))

    try:
        with CaseSession(args.case_dir, workspace_root=args.workspace_root) as case:
            result = detect_artifacts(case, args.input_source_id, available_profiles=available_profiles)
    except (OSError, ValueError, sqlite3.Error, Timeout) as error:
        print(json.dumps(error_detail(error, module=__name__)), file=sys.stderr)
        return 2
    except KeyboardInterrupt as error:
        print(json.dumps(error_detail(error, module=__name__)), file=sys.stderr)
        return 130
    report = asdict(result)
    report["available_profiles"] = [{"key": key, "version": version} for key, version in available_profiles]
    print(json.dumps(report, default=str, indent=2))
    return 2 if result.status == "INCOMPLETE" else 0


if __name__ == "__main__":
    raise SystemExit(main())
