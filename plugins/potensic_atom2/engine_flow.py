# From a registered input of an engine case to the COMMON DB of the case in one call.
#
# The engine does detection, preparation and parsing: its common parser loads plugin.py and calls the decoders of
# this plugin. processing.process_input is the caller: it runs the input once with the engine's processing jobs
# (issue #106), so the same input with the same settings is not parsed or loaded a second time, and hands the
# records to pipeline.EngineRecords, then to normalization and to the load into the case's COMMON DB.
#
#   python -m potensic_atom2.engine_flow --case-dir <case folder> (--aircraft | --android | --ios) <input file>
#          --out <dir> [--plugins <plugins folder>]                          (run from plugins/)
#   python -m potensic_atom2.engine_flow --case-dir <case folder> --input-id <registered input> --out <dir>
#
# A file given with --aircraft, --android or --ios is registered as a new input of the case first; --input-id
# processes an input the case already holds again. The COMMON DB is <case folder>/common.sqlite3.
# The engine (cerberus_engine with artifact detection, the common parser and the processing jobs) has to be
# importable.
import argparse
import json
import sys
from pathlib import Path

from .processing import ProcessingRefused, process_input

MODEL = 'Potensic Atom2'


def _summary(case, input_id, registration, result):
    out = {'input_source_id': str(input_id), 'registration': registration,
           'common_db': str(case.case_dir / 'common.sqlite3'), 'prepared_targets': result['prepared_targets'],
           'job_key': result['job_key'], 'state': result.get('state'), 'reused': result['reused']}
    if result['reused']:
        committed = result['committed']
        out['committed'] = {k: committed.get(k) for k in ('common_runs', 'source_records', 'run_status_counts',
                                                          'artifacts')}
        return out
    if 'load' not in result:
        return out
    mapped, final, load = result['mapped'], result['final'], result['load']
    failed = [t for t in mapped['targets'] if t['status'] == 'failed']
    out.update({
        'out': result['out_dir'],
        'mapped': {'status': mapped['status'], 'lines': mapped['file'].get('record_count'),
                   'targets': {s: sum(t['status'] == s for t in mapped['targets']) for s in ('parsed', 'failed', 'skipped')},
                   'mapping_status_counts': mapped['mapping_status_counts']},
        'failed_targets': [{'file': t['source_file'], 'code': t['error']['code']} for t in failed],
        'normalization': {'status': final.get('status'), 'counts': final.get('normalization_status_counts')},
        'load': {'status': load.get('status'), 'runs': load.get('run_status_counts'), 'rows': load.get('row_counts'),
                 'issues': load.get('issue_counts')},
        'diagnostics': result['diagnostics'],
    })
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--case-dir', required=True)
    source = ap.add_mutually_exclusive_group(required=True)
    for role in ('aircraft', 'android', 'ios'):
        source.add_argument(f'--{role}')
    source.add_argument('--input-id', help='an input the case already holds, processed again')
    ap.add_argument('--out', required=True)
    ap.add_argument('--plugins', default=str(Path(__file__).resolve().parents[1]))
    ap.add_argument('--run-id')
    args = ap.parse_args(argv)

    from cerberus_engine.cases.session import CaseSession
    from cerberus_engine.evidence.intake import EvidenceInput, open_inputs
    from cerberus_engine.plugin_runtime import PluginRegistry

    registry = PluginRegistry()
    registry.load_directory(Path(args.plugins))
    with CaseSession(Path(args.case_dir), aircraft_model=MODEL, case_name=Path(args.case_dir).name) as case:
        if args.input_id:
            input_id, registration = args.input_id, 'registered'
        else:
            role = next(r for r in ('aircraft', 'android', 'ios') if getattr(args, r))
            opened = open_inputs(case, **{role: EvidenceInput(Path(getattr(args, role)))}).evidence[0]
            input_id, registration = opened.input_source_id, opened.status
        try:
            result = process_input(case, input_id, registry, args.out, run_id=args.run_id)
        except ProcessingRefused as refused:
            print(json.dumps({'input_source_id': str(input_id), 'refused': refused.code, 'message': str(refused),
                              **refused.detail}, ensure_ascii=False, indent=1))
            return 1
        summary = _summary(case, input_id, registration, result)
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    if result['reused']:
        return 0
    load = result.get('load') or {}
    return 0 if result.get('state') == 'COMPLETE' and not load.get('issue_counts') else 1


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    sys.exit(main())
