# Stage 1 -> stage 2 for one Evidence DB: every READY target is parsed record by record, each record is mapped in
# memory and written as one line of the mapped JSONL (normalization = null), followed by a manifest.
#
#   python -m potensic_atom2.pipeline <evidence.db> --out <dir> [--run-id ID]      (run from plugins/)
#
# The Evidence DB is only read. parse_run rows belong to the executor; the manifest carries what it needs
# (per target: status, record count, record_seq range, error object).
import argparse
import json
import sqlite3
import sys
import uuid
from collections import Counter
from pathlib import Path

from .detection import detector
from .mapping.jsonl import SCHEMA_VERSION, JsonlWriter, write_json_atomic
from .mapping.mapper import UNEXPECTED, map_record
from .mapping.rules import MAPPING_VERSION
from .parsing import PARSER_VERSION, ParseFailed, parse_target, targets_from_db
from .parsing.profiles import MANUFACTURER

MANIFEST_VERSION = 'cerberus.mapped_manifest.v1'


def _line(parsed, run_id, seq, platform, model, mapper):
    rid = parsed['record_ref']['record_id']
    try:
        observations, issues, status = mapper(parsed)
    except Exception as ex:    # the parsed record is kept even when mapping fails
        observations, status = [], 'error'
        issues = [{'issue_id': f'{rid}.m0', 'stage': 'mapping', 'code': UNEXPECTED, 'severity': 'error',
                   'message': f'{type(ex).__name__}: {ex}', 'record_id': rid, 'field_path': None, 'locator': None,
                   'rule_id': None, 'cause_issue_ids': []}]
    return {
        'schema_version': SCHEMA_VERSION, 'run_id': run_id, 'record_seq': seq, 'manufacturer': MANUFACTURER,
        'model': model, 'platform': platform, 'profile_id': parsed['profile_id'],
        'profile_revision': parsed['profile_revision'], 'parser_version': PARSER_VERSION,
        'mapping_version': MAPPING_VERSION, 'record_ref': parsed['record_ref'],
        'parsed_snapshot': parsed['parsed_snapshot'], 'observations': observations, 'analysis_observations': [],
        'mapping_status': status, 'issues': issues, 'normalization': None,
    }


def parse_and_map(con, reader, out_dir, run_id=None, *, targets=None, mapper=map_record):
    """Writes <run_id>.mapped.jsonl and <run_id>.mapped.manifest.json into out_dir and returns the manifest.

    targets: ParsingTarget objects to run (default: every target of the DB). A target that cannot be parsed to
    its end is listed as failed
    and the run is reported as incomplete; its lines written so far stay in the file.
    """
    run_id = run_id or str(uuid.uuid4())
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    case_id, platform = detector._platform(con)
    input_source_id = bytes(con.execute('select input_source_id from input_source').fetchone()[0])
    writer = JsonlWriter(out_dir / f'{run_id}.mapped.jsonl')
    entries, counts, parse_counts, fat_cache, seq = [], Counter(), Counter(), {}, 0
    try:
        for t in (targets_from_db(con, reader) if targets is None else targets):
            entry = {'target_id': t.target_id.hex(), 'target_fingerprint': t.fingerprint,
                     'profile_id': t.profile.profile_id if t.profile else None,
                     'profile_revision': t.profile.revision if t.profile else None,
                     'source_file': t.primary.logical_path, 'file_entry_id': t.primary.file_entry_id.hex(),
                     'members': [{'role': m.role, 'file_entry_id': m.file_entry_id.hex(), 'sha256': m.sha256}
                                 for m in t.members]}
            entries.append(entry)
            if t.status != 'READY' or t.profile is None:
                entry.update(status='skipped', reason=f'target_status {t.status}' if t.status != 'READY'
                             else 'no parsing profile', records=0)
                continue
            first = seq
            try:
                for rec in parse_target(con, t, reader, fat_cache):
                    line = _line(rec.to_dict(), run_id, seq, platform, t.profile.model, mapper)
                    writer.write(line)
                    counts[line['mapping_status']] += 1
                    parse_counts[line['parsed_snapshot']['parse_status']] += 1
                    seq += 1
                entry['status'] = 'parsed'
            except ParseFailed as ex:
                entry.update(status='failed', error=ex.error())
            entry.update(records=seq - first, record_seq_first=first if seq > first else None,
                         record_seq_last=seq - 1 if seq > first else None)
        published = writer.publish()
    except BaseException:
        writer.abandon()
        raise
    failed = [e for e in entries if e['status'] == 'failed']
    manifest = {
        'manifest_version': MANIFEST_VERSION, 'schema_version': SCHEMA_VERSION, 'run_id': run_id,
        'status': 'incomplete' if failed else 'completed', 'manufacturer': MANUFACTURER, 'platform': platform,
        'parser_version': PARSER_VERSION, 'mapping_version': MAPPING_VERSION,
        'case_id': case_id.hex(), 'input_source_id': input_source_id.hex(),
        'file': {**published, 'record_seq_first': 0 if seq else None, 'record_seq_last': seq - 1 if seq else None},
        'mapping_status_counts': dict(sorted(counts.items())), 'parse_status_counts': dict(sorted(parse_counts.items())),
        'targets': entries,
    }
    write_json_atomic(out_dir / f'{run_id}.mapped.manifest.json', manifest)
    return manifest


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('db')
    ap.add_argument('--out', required=True)
    ap.add_argument('--run-id')
    args = ap.parse_args(argv)
    from .detection.file_access import DfvfsReader
    con = sqlite3.connect(f'file:{args.db}?mode=ro', uri=True)
    m = parse_and_map(con, DfvfsReader(), args.out, args.run_id)
    print(json.dumps({k: m[k] for k in ('run_id', 'status', 'file', 'mapping_status_counts', 'parse_status_counts')},
                     ensure_ascii=False, indent=1))
    for e in m['targets']:
        if e['status'] == 'failed':
            print('FAILED', e['source_file'], json.dumps(e['error'], ensure_ascii=False))
    return 0 if m['status'] == 'completed' else 1


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    sys.exit(main())
