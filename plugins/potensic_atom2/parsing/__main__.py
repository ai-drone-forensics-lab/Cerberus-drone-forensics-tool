# python -m potensic_atom2.parsing <evidence.db> [--out records.jsonl]   (run from plugins/)
# Writes one ParsedRecord per line for inspection. This is not the mapped JSONL of stage 2.
import argparse
import json
import sqlite3
import sys

from ..detection.file_access import DfvfsReader
from . import ParseFailed, parse_target, targets_from_db


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('db')
    ap.add_argument('--out')
    args = ap.parse_args()
    con = sqlite3.connect(f'file:{args.db}?mode=ro', uri=True)
    reader, fat_cache = DfvfsReader(), {}
    out = open(args.out, 'w', encoding='utf-8', newline='\n') if args.out else None
    failed = 0
    for t in targets_from_db(con, reader):
        if t.status != 'READY':
            print(f'  skip  {t.status:28s}  {t.primary.logical_path}')
            continue
        try:
            n = 0
            for rec in parse_target(con, t, reader, fat_cache):
                n += 1
                if out:
                    out.write(json.dumps(rec.to_dict(), ensure_ascii=False, sort_keys=True) + '\n')
            print(f'{n:6d}  {t.profile.key if t.profile else "-":28s}  {t.primary.logical_path}')
        except ParseFailed as ex:
            failed += 1
            print(f'FAILED  {t.primary.logical_path}: {json.dumps(ex.error(), ensure_ascii=False)}')
    if out:
        out.close()
    return 1 if failed else 0


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    sys.exit(main())
