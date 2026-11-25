# Stage 3 for one mapped JSONL: every line is read, checked and written again with its normalization object.
# The input is a published mapped file with its manifest; the output is <normalization run id>.normalized.jsonl
# with a manifest. Nothing is published when the input cannot be read to its end as the manifest describes it.
# The file is read twice: the first pass collects what the records say about each other (facts.py: the start of
# each video, the phone time and first tick of each flight file), the second one normalizes the lines.
import hashlib
import uuid
from collections import Counter
from pathlib import Path

from ..mapping.jsonl import (SCHEMA_VERSION, JsonlWriter, StageFailed, read_json, read_lines, target_ranges,
                             write_json_atomic)
from .facts import Facts
from .normalizer import Run, normalize_line, usable
from .rules import NORMALIZATION_VERSION

MODULE = 'potensic_atom2.normalization'
MAPPED_MANIFEST = 'cerberus.mapped_manifest.v1'
MANIFEST_VERSION = 'cerberus.normalized_manifest.v1'


class NormalizeFailed(StageFailed):
    """An input that cannot be normalized as a whole."""
    MODULE = MODULE


def _dispositions(line, result):
    """Where each mapped observation of a line went: written by normalization, left out, or loaded as mapped."""
    observations = line.get('observations')
    total = len(observations) if isinstance(observations, list) else 0
    rejected = [i for i in result['issues'] if i['stage'] == 'normalization_input']
    if any('observation_id' not in i for i in rejected):     # the record itself was refused
        return {'excluded': total}
    used = {r['observation_id'] for rec in result['records'] for q in rec['quality'].values()
            for r in q['source_refs'] if r['observation_id'] is not None}
    return {'normalized': len(used), 'excluded': len(rejected), 'direct': total - len(used) - len(rejected)}


def collect_facts(path, name, ranges, source_input_ref):
    """Facts of the lines of the targets that finished. A line the second pass will refuse ends the collection."""
    facts, at, seq = Facts(source_input_ref), 0, 0
    for _, _, line in read_lines(path, name, NormalizeFailed):
        while at < len(ranges) and ranges[at][1] < seq:
            at += 1
        if at == len(ranges) or ranges[at][0] > seq or line.get('record_seq') != seq:
            break
        if ranges[at][3]:
            facts.add(line, ranges[at][2], usable(line))
        seq += 1
    return facts


def normalize_file(manifest_path, out_dir, run_id=None, *, normalizer=normalize_line):
    """Writes <run_id>.normalized.jsonl and <run_id>.normalized.manifest.json into out_dir; returns the manifest.

    manifest_path: the manifest of a mapped JSONL, next to the file it describes. run_id is the id of this
    normalization run; the run_id of the lines stays the one of the parsing and mapping run.
    """
    manifest_path = Path(manifest_path)
    mapped = read_json(manifest_path, 'mapped manifest', NormalizeFailed)
    if mapped.get('manifest_version') != MAPPED_MANIFEST or mapped.get('schema_version') != SCHEMA_VERSION:
        raise NormalizeFailed('UNSUPPORTED_VERSION', 'mapped manifest or JSONL version is not supported',
                              manifest_version=mapped.get('manifest_version'),
                              schema_version=mapped.get('schema_version'))
    described, name = mapped['file'], mapped['file']['name']
    ranges, at = [(a, b, t['file_entry_id'], t['status'] == 'parsed') for a, b, t in target_ranges(mapped)], 0
    facts = collect_facts(manifest_path.with_name(name), name, ranges, mapped['input_source_id'])
    run = Run(run_id or str(uuid.uuid4()), mapped['input_source_id'], facts)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    writer = JsonlWriter(out_dir / f'{run.run_id}.normalized.jsonl')
    digest, size, seq = hashlib.sha256(), 0, 0
    statuses, columns, issues, dispositions = Counter(), {}, Counter(), Counter()
    try:
        for number, raw, line in read_lines(manifest_path.with_name(name), name, NormalizeFailed):
            digest.update(raw)
            size += len(raw)
            if line.get('schema_version') != SCHEMA_VERSION:
                raise NormalizeFailed('UNSUPPORTED_VERSION', f'{name} line {number}: schema_version '
                                      f'{line.get("schema_version")!r}', line=number)
            while at < len(ranges) and ranges[at][1] < seq:
                at += 1
            if line.get('run_id') != mapped['run_id'] or line.get('record_seq') != seq or at == len(ranges) \
                    or ranges[at][0] > seq:
                raise NormalizeFailed('UNSUPPORTED_FORMAT', f'{name} line {number}: run_id or record_seq does not '
                                      'follow the manifest', line=number)
            result = line['normalization'] = normalizer(line, run, ranges[at][2], ranges[at][3])
            writer.write(line)
            statuses[result['status']] += 1
            for rec in result['records']:
                for column, q in rec['quality'].items():
                    columns.setdefault(f'{rec["table"]}.{column}', Counter())[q['status']] += 1
            issues.update(i['code'] for i in result['issues'])
            dispositions.update(_dispositions(line, result))
            seq += 1
        read = {'sha256': digest.hexdigest(), 'size_bytes': size, 'record_count': seq}
        if any(described.get(k) != v for k, v in read.items()):
            raise NormalizeFailed('NORMALIZE_FAILED', f'{name} is not the file its manifest describes',
                                  expected={k: described.get(k) for k in read}, actual=read)
        published = writer.publish()
    except BaseException:
        writer.abandon()
        raise
    manifest = {
        'manifest_version': MANIFEST_VERSION, 'schema_version': SCHEMA_VERSION, 'run_id': mapped['run_id'],
        'status': 'completed',
        'normalization': {'run_id': run.run_id, 'version': NORMALIZATION_VERSION, 'config_hash': run.config_hash,
                          'config': run.config},
        'manufacturer': mapped.get('manufacturer'), 'platform': mapped.get('platform'),
        'parser_version': mapped.get('parser_version'), 'mapping_version': mapped.get('mapping_version'),
        'case_id': mapped.get('case_id'), 'input_source_id': mapped['input_source_id'],
        'input': {'manifest': manifest_path.name, 'status': mapped.get('status'), **read, 'name': name},
        'file': published,
        'normalization_status_counts': dict(sorted(statuses.items())),
        'observation_counts': {k: dispositions[k] for k in ('direct', 'normalized', 'excluded')},
        'column_status_counts': {k: dict(sorted(v.items())) for k, v in sorted(columns.items())},
        'issue_counts': dict(sorted(issues.items())),
        'bases': list(run.bases.values()),
    }
    write_json_atomic(out_dir / f'{run.run_id}.normalized.manifest.json', manifest)
    return manifest
