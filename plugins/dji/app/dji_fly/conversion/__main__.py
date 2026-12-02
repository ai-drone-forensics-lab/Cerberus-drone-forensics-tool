"""Command-line entry point that a future WPF process can invoke."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .runner import convert_files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Convert original DJI Fly iOS v14 FlightRecords")
    parser.add_argument("--source-dir", required=True, type=Path, help="directory of original FlightRecord TXT files")
    parser.add_argument("--keys", required=True, type=Path, help="local key and initial-IV notes TXT")
    parser.add_argument("--output-dir", required=True, type=Path, help="new prepared-file directory")
    parser.add_argument("--file", action="append", dest="filenames", help="original filename; repeat to select multiple (default: all entries in key TXT)")
    args = parser.parse_args(argv)
    try:
        results = convert_files(args.source_dir, args.keys, args.output_dir, args.filenames)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"conversion failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps([
        {
            "source": str(result.source),
            "output": str(result.output),
            "source_sha256": result.verification.source_sha256,
            "output_sha256": result.verification.output_sha256,
            "record_count": result.verification.record_count,
            "aes_record_count": result.verification.aes_record_count,
            "xor_record_count": result.verification.xor_record_count,
        }
        for result in results
    ], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
