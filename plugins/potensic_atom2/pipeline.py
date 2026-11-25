# Stage 1 -> stage 2 for one Evidence DB: every READY target is parsed record by record, each record is mapped in
# memory and written as one line of the mapped JSONL (normalization = null), followed by a manifest.
#
#   python -m potensic_atom2.pipeline <evidence.db> --out <dir> [--run-id ID]      (run from plugins/)
#
# The Evidence DB is only read. parse_run rows belong to the executor; the manifest carries what it needs
# (per target: status, record count, record_seq range, error object).
#
# EngineRecords writes the same two files from the records of the engine's common parser (plugin.py), so a
# target the common parser has read is not parsed again.
import argparse
import json
import sqlite3
import sys
import uuid
from collections import Counter
from pathlib import Path

from .mapping.jsonl import SCHEMA_VERSION, JsonlWriter, write_json_atomic
from .mapping.mapper import UNEXPECTED, map_record
from .mapping.rules import MAPPING_VERSION
from .parsing import (PARSER_VERSION, PLUGIN_ID, RECORD_KEY, ParseFailed, finisher, input_platform, parse_target,
                      raw_from_json, targets_from_db)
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


class _Run:
    """One mapped JSONL being written: the lines, their counts and the manifest entries of the targets."""

    def __init__(self, con, out_dir, run_id, mapper):
        self.con = con
        self.run_id = run_id or str(uuid.uuid4())
        self.out_dir = Path(out_dir)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.case_id, self.platform = input_platform(con)
        self.input_source_id = bytes(con.execute('select input_source_id from input_source').fetchone()[0])
        self.writer = JsonlWriter(self.out_dir / f'{self.run_id}.mapped.jsonl')
        self.mapper = mapper
        self.entries, self.counts, self.parse_counts, self.seq = [], Counter(), Counter(), 0

    def entry(self, t):
        """The manifest entry of a target; a target that is not READY or has no profile is marked skipped."""
        entry = {'target_id': t.target_id.hex(), 'target_fingerprint': t.fingerprint,
                 'profile_id': t.profile.profile_id if t.profile else None,
                 'profile_revision': t.profile.revision if t.profile else None,
                 'source_file': t.primary.logical_path, 'file_entry_id': t.primary.file_entry_id.hex(),
                 'members': [{'role': m.role, 'file_entry_id': m.file_entry_id.hex(), 'sha256': m.sha256}
                             for m in t.members]}
        self.entries.append(entry)
        if t.status != 'READY' or t.profile is None:
            entry.update(status='skipped', reason=f'target_status {t.status}' if t.status != 'READY'
                         else 'no parsing profile', records=0)
        return entry

    def add(self, t, parsed):
        line = _line(parsed.to_dict(), self.run_id, self.seq, self.platform, t.profile.model, self.mapper)
        self.writer.write(line)
        self.counts[line['mapping_status']] += 1
        self.parse_counts[line['parsed_snapshot']['parse_status']] += 1
        self.seq += 1

    def close_entry(self, entry, first):
        entry.update(records=self.seq - first, record_seq_first=first if self.seq > first else None,
                     record_seq_last=self.seq - 1 if self.seq > first else None)

    def parse(self, t, entry, reader, fat_cache):
        """Parses one target with the plugin's own runner and writes its lines."""
        first = self.seq
        try:
            for rec in parse_target(self.con, t, reader, fat_cache):
                self.add(t, rec)
            entry['status'] = 'parsed'
        except ParseFailed as ex:
            entry.update(status='failed', error=ex.error())
        self.close_entry(entry, first)

    def publish(self):
        published = self.writer.publish()
        failed = [e for e in self.entries if e['status'] == 'failed']
        seq = self.seq
        manifest = {
            'manifest_version': MANIFEST_VERSION, 'schema_version': SCHEMA_VERSION, 'run_id': self.run_id,
            'status': 'incomplete' if failed else 'completed', 'manufacturer': MANUFACTURER, 'platform': self.platform,
            'parser_version': PARSER_VERSION, 'mapping_version': MAPPING_VERSION,
            'case_id': self.case_id.hex(), 'input_source_id': self.input_source_id.hex(),
            'file': {**published, 'record_seq_first': 0 if seq else None, 'record_seq_last': seq - 1 if seq else None},
            'mapping_status_counts': dict(sorted(self.counts.items())),
            'parse_status_counts': dict(sorted(self.parse_counts.items())),
            'targets': self.entries,
        }
        write_json_atomic(self.out_dir / f'{self.run_id}.mapped.manifest.json', manifest)
        return manifest


def parse_and_map(con, reader, out_dir, run_id=None, *, targets=None, mapper=map_record):
    """Writes <run_id>.mapped.jsonl and <run_id>.mapped.manifest.json into out_dir and returns the manifest.

    targets: ParsingTarget objects to run (default: every target of the DB). A target that cannot be parsed to
    its end is listed as failed
    and the run is reported as incomplete; its lines written so far stay in the file.
    """
    run = _Run(con, out_dir, run_id, mapper)
    fat_cache = {}
    try:
        for t in (targets_from_db(con) if targets is None else targets):
            entry = run.entry(t)
            if entry.get('status') != 'skipped':
                run.parse(t, entry, reader, fat_cache)
        return run.publish()
    except BaseException:
        run.writer.abandon()
        raise


class EngineRecords:
    """Maps the records the engine's common parser got from this plugin's decoders (plugin.py).

    consume(record) takes one record of the runtime and writes its mapped line; close() writes the manifest and
    returns it. The records of one target arrive together and in order. A READY target the common parser has no
    successful run for is listed as failed with the error code of its run.
    """

    def __init__(self, con, out_dir, run_id=None, *, mapper=map_record):
        self._con = con
        self._run = _Run(con, out_dir, run_id, mapper)
        self._targets, self._done, self._open = {}, set(), None

    def _target(self, target_id):
        if target_id not in self._targets:      # the targets are written by detection, after this object may exist
            self._targets = {t.target_id: t for t in targets_from_db(self._con)}
        return self._targets[target_id]

    def _end_target(self):
        if self._open is not None:
            target, entry, first, _ = self._open
            entry['status'] = 'parsed'
            self._run.close_entry(entry, first)
            self._done.add(target.target_id)
            self._open = None

    def consume(self, record):
        """True when the record belongs to this plugin and was written."""
        execution = getattr(record, 'execution', None)
        text = record.context.get(RECORD_KEY) if getattr(execution, 'plugin_id', None) == PLUGIN_ID else None
        if text is None:
            return False
        try:
            target = self._target(record.target_id.bytes)
            if self._open is None or self._open[0].target_id != target.target_id:
                self._end_target()
                if target.target_id in self._done:
                    raise ValueError('the records of a target must arrive together')
                self._open = (target, self._run.entry(target), self._run.seq, finisher(self._con, target))
            self._run.add(target, self._open[3](record.source_sequence, raw_from_json(text)))
        except BaseException:
            self._run.writer.abandon()
            raise
        return True

    def close(self):
        try:
            self._end_target()
            runs = {bytes(t): (status, code) for t, status, code in self._con.execute(
                'select target_id, parse_status, error_code from parse_run order by target_id, attempt_number')}
            for t in targets_from_db(self._con):
                if t.target_id in self._done:
                    continue
                entry = self._run.entry(t)
                if entry.get('status') == 'skipped':
                    continue
                status, code = runs.get(t.target_id, (None, None))
                if status == 'SUCCEEDED':      # read by the common parser, no records in the file
                    entry['status'] = 'parsed'
                    self._run.close_entry(entry, self._run.seq)
                else:
                    entry.update(status='failed', error=ParseFailed(
                        code or 'INPUT_READ_FAILED', 'the common parser has no successful run for this target',
                        file=t.primary.logical_path).error())
                    self._run.close_entry(entry, self._run.seq)
            return self._run.publish()
        except BaseException:
            self._run.writer.abandon()
            raise


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('db')
    ap.add_argument('--out', required=True)
    ap.add_argument('--run-id')
    args = ap.parse_args(argv)
    from .parsing.file_access import DfvfsReader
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
