import argparse
import json
import sqlite3
import sys

from .detector import detect, write
from .file_access import DfvfsReader


def main():
    ap = argparse.ArgumentParser(description='Run Atom2 detection on one Evidence DB.')
    ap.add_argument('evidence_db')
    ap.add_argument('--write', action='store_true', help='write parsing_target, target_file and file_relation')
    args = ap.parse_args()
    con = sqlite3.connect(args.evidence_db)
    con.execute('pragma foreign_keys = on')
    result = detect(con, DfvfsReader())
    written = write(con, result) if args.write else 0
    summary = {
        'platform': result.platform,
        'targets': len(result.targets),
        'blocked': sum(1 for t in result.targets if t.status == 'BLOCKED'),
        'written': written,
        'rejected': [{'detection_id': d, 'logical_path': p, 'reason': r} for d, p, r in result.rejected],
    }
    json.dump(summary, sys.stdout, ensure_ascii=False, indent=1)
    print()


if __name__ == '__main__':
    main()
