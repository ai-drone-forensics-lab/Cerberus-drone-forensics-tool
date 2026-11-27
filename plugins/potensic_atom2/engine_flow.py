# From a registered input of an engine case to the COMMON DB in one call.
#
# The engine does detection, preparation and parsing: its common parser loads plugin.py and calls the decoders of
# this plugin. This module is the caller: it hands the engine the function that receives the records
# (pipeline.EngineRecords), tells it when the input is done, and continues with normalization and the COMMON load.
#
#   python -m potensic_atom2.engine_flow --case-dir <case folder> (--aircraft | --android | --ios) <input file>
#          --out <dir> --common <common.db> [--plugins <plugins folder>]        (run from plugins/)
#
# The engine (cerberus_engine with artifact detection and the common parser) has to be importable.
import argparse
import json
import sqlite3
import sys
from pathlib import Path

from .loading import load_file, parse_runs_from_evidence
from .normalization.runner import normalize_file
from .pipeline import EngineRecords

MODEL = 'Potensic Atom2'


def process_input(case, opened, registry, out_dir, common_db, *, run_id=None):
    """Runs one registered input through the engine's parser and this plugin's stages.

    case: the open CaseSession of the engine. opened: the intake result of the input (input_source_id,
    database_path). registry: the engine's PluginRegistry with this plugin loaded.
    Returns the mapped manifest, the final manifest and the load report.
    """
    from cerberus_engine.parsing.pipeline import detect_and_parse_inputs

    out_dir = Path(out_dir)
    run_id = run_id or str(opened.input_source_id)
    con = sqlite3.connect(f'file:{Path(opened.database_path).as_posix()}?mode=ro', uri=True)
    try:
        sink = EngineRecords(con, out_dir, run_id)
        outcome = detect_and_parse_inputs(case, [opened.input_source_id], registry, sink.consume)[0]
        mapped = sink.close()
        final = normalize_file(out_dir / f'{run_id}.mapped.manifest.json', out_dir, f'{run_id}.norm')
        report = load_file(out_dir / f'{run_id}.norm.normalized.manifest.json', common_db,
                           parse_runs_from_evidence(con), report_dir=out_dir)
    finally:
        con.close()
    return {'detection': outcome.detection, 'prepared_targets': len(outcome.prepared_target_ids),
            'mapped': mapped, 'final': final, 'load': report}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--case-dir', required=True)
    source = ap.add_mutually_exclusive_group(required=True)
    for role in ('aircraft', 'android', 'ios'):
        source.add_argument(f'--{role}')
    ap.add_argument('--out', required=True)
    ap.add_argument('--common', required=True, help='COMMON DB; created from the migrations when it does not exist')
    ap.add_argument('--plugins', default=str(Path(__file__).resolve().parents[1]))
    ap.add_argument('--run-id')
    args = ap.parse_args(argv)

    from cerberus_engine.cases.session import CaseSession
    from cerberus_engine.evidence.intake import EvidenceInput, open_inputs
    from cerberus_engine.plugin_runtime import PluginRegistry

    role = next(r for r in ('aircraft', 'android', 'ios') if getattr(args, r))
    registry = PluginRegistry()
    registry.load_directory(Path(args.plugins))
    with CaseSession(Path(args.case_dir), aircraft_model=MODEL, case_name=Path(args.case_dir).name) as case:
        opened = open_inputs(case, **{role: EvidenceInput(Path(getattr(args, role)))}).evidence[0]
        result = process_input(case, opened, registry, args.out, args.common, run_id=args.run_id)
    mapped, final, load = result['mapped'], result['final'], result['load']
    failed = [t for t in mapped['targets'] if t['status'] == 'failed']
    print(json.dumps({
        'input_source_id': str(opened.input_source_id), 'registration': opened.status,
        'evidence_db': str(opened.database_path), 'prepared_targets': result['prepared_targets'],
        'mapped': {'status': mapped['status'], 'lines': mapped['file'].get('record_count'),
                   'targets': {s: sum(t['status'] == s for t in mapped['targets']) for s in ('parsed', 'failed', 'skipped')},
                   'mapping_status_counts': mapped['mapping_status_counts']},
        'failed_targets': [{'file': t['source_file'], 'code': t['error']['code']} for t in failed],
        'normalization': {'status': final.get('status'), 'counts': final.get('normalization_status_counts')},
        'load': {'status': load.get('status'), 'runs': load.get('run_status_counts'), 'rows': load.get('row_counts'),
                 'issues': load.get('issue_counts')},
    }, ensure_ascii=False, indent=1))
    return 0 if mapped['status'] == 'completed' and load.get('status') == 'completed' and not load.get('issue_counts') else 1


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    sys.exit(main())
