# python -m potensic_atom2.loading <run>.normalized.manifest.json --common <common.db>
#        (--evidence <evidence.db> | --parse-runs <json>) [--report-dir DIR]                 (run from plugins/)
#
# --evidence takes the latest parse_run of each target from the Evidence DB. --parse-runs names a JSON object
# {target_id hex: parse_run_id hex}; the executor passes the attempts that produced the JSONL this way.
# Exit code: 0 when the file was loaded, 1 when the load stopped or a run ended FAILED. A PARTIAL run is a
# finished load; what it left out is in the load log.
import argparse
import json
import sqlite3
import sys

from . import LoadFailed, load_file, parse_runs_from_evidence


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('manifest', help='manifest of the final JSONL')
    ap.add_argument('--common', required=True, help='COMMON DB; created from the migrations when it does not exist')
    source = ap.add_mutually_exclusive_group(required=True)
    source.add_argument('--evidence', help='Evidence DB whose parse_run rows name the parsing attempts')
    source.add_argument('--parse-runs', help='JSON file {target_id: parse_run_id}')
    ap.add_argument('--report-dir')
    args = ap.parse_args(argv)
    if args.evidence:
        con = sqlite3.connect(f'file:{args.evidence}?mode=ro', uri=True)
        parse_runs = parse_runs_from_evidence(con)
        con.close()
    else:
        with open(args.parse_runs, encoding='utf-8') as f:
            parse_runs = json.load(f)
    try:
        report = load_file(args.manifest, args.common, parse_runs, report_dir=args.report_dir)
    except LoadFailed as ex:
        print('FAILED', json.dumps(ex.error(), ensure_ascii=False))
        return 1
    print(json.dumps({k: report[k] for k in ('run_status_counts', 'row_counts', 'issue_counts')},
                     ensure_ascii=False, indent=1))
    return 1 if report['run_status_counts'].get('FAILED') else 0


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    sys.exit(main())
