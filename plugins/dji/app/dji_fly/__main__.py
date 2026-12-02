"""CLI for a future WPF process to run the DJI Fly app pipeline."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .runner import run_dji_fly


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run DJI Fly v14 app evidence pipeline")
    parser.add_argument("--extraction", type=Path)
    parser.add_argument("--keys", type=Path)
    parser.add_argument("--prepared-file", action="append", type=Path)
    parser.add_argument("--case-dir", required=True, type=Path)
    parser.add_argument("--platform", choices=("ios", "android"), default="ios")
    args = parser.parse_args(argv)
    try:
        if args.prepared_file:
            if args.extraction or args.keys:
                parser.error('choose prepared files or extraction plus keys')
            from .prepared_runner import run_prepared_files
            result = run_prepared_files(args.prepared_file,args.case_dir,platform=args.platform)
        else:
            if not args.extraction or not args.keys:
                parser.error('extraction and keys are required for encrypted originals')
            result = run_dji_fly(args.extraction, args.keys, args.case_dir,
                                 platform=args.platform)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"DJI Fly pipeline failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps([{
        "evidence_db": str(item.evidence_db),
        "common_db": str(item.common_db),
        "source": str(item.source),
        "prepared": str(item.prepared) if item.prepared else None,
        "jsonl": str(item.jsonl),
        "target_id": str(item.target_id),
        "parse_run_id": str(item.parse_run_id),
        "model": item.model,
        "record_count": item.record_count,
        "kind": item.kind,
        "processing_status": item.processing_status,
    } for item in result], ensure_ascii=False))
    batch_path = args.case_dir/'batch_report.json'
    if not args.prepared_file and batch_path.is_file():
        failures=json.loads(batch_path.read_text(encoding='utf-8')).get('failures',[])
        if failures:
            print(f'{len(failures)} inputs failed; see {batch_path}',file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
