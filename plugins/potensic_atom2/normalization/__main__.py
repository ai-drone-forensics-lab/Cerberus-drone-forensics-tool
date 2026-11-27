# python -m potensic_atom2.normalization <run>.mapped.manifest.json --out <dir> [--run-id ID]   (run from plugins/)
import argparse
import json
import sys

from . import NormalizeFailed, normalize_file


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('manifest', help='manifest of the mapped JSONL')
    ap.add_argument('--out', required=True)
    ap.add_argument('--run-id', help='id of this normalization run')
    args = ap.parse_args(argv)
    try:
        m = normalize_file(args.manifest, args.out, args.run_id)
    except NormalizeFailed as ex:
        print('FAILED', json.dumps(ex.error(), ensure_ascii=False))
        return 1
    print(json.dumps({k: m[k] for k in ('run_id', 'status', 'file', 'normalization_status_counts',
                                        'observation_counts', 'column_status_counts', 'issue_counts')},
                     ensure_ascii=False, indent=1))
    return 0


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    sys.exit(main())
