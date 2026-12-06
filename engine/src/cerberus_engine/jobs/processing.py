"""Track job identity, committed results and interrupted executions."""
from contextlib import closing
from datetime import UTC, datetime
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from uuid import UUID, uuid4

from cerberus_engine.parsing.handoff import ParserRunner
from cerberus_engine.parsing.errors import ParserError
from cerberus_engine.persistence.common_database import open_common_database
from cerberus_engine.persistence.evidence import EvidenceStore
from cerberus_engine.workspaces.workspace import local_path, write_json


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def digest(value):
    return sha256(canonical(value).encode()).hexdigest()


def now():
    return datetime.now(UTC).isoformat()


def plan(case, prepared, registry, settings):
    """Identity from registered targets, parser configuration and caller settings.

    Target IDs and order are retained: the returned handoff depends on both.
    Workspace paths, output paths and attempt UUIDs are deliberately excluded.
    """
    runner = ParserRunner(registry)
    targets = []
    selected = set()
    copy_aliases = {}
    for item in prepared:
        if item.case_id != case.case_id or local_path(item.database_path) != local_path(
                case.evidence_dir / f"{item.input_source_id}.sqlite3"):
            raise ValueError("The prepared input is outside this case's registered Evidence database.")
        store = EvidenceStore(item.database_path)
        for received in item.targets:
            identity = (item.input_source_id, received.target_id)
            if identity in selected:
                raise ValueError('A processing bundle cannot select the same registered target twice.')
            selected.add(identity)
            snap = store.describe_target(received.target_id, case_id=case.case_id,
                                         input_source_id=item.input_source_id)
            members = sorted((str(m.file_entry_id), m.role, m.sha256, m.required) for m in snap.members)
            supplied = sorted((str(m.file_entry_id), m.file_role, m.content_hash_snapshot, m.is_required)
                              for m in received.files)
            if (snap.target_status != 'READY' or members != supplied
                    or (received.profile_key, received.profile_version) != (snap.profile_id, snap.profile_revision)):
                raise ValueError("The prepared target differs from its registered READY target.")
            try:
                plugin = registry.resolve(snap.profile_id, snap.profile_revision)
            except ParserError as error:
                if error.diagnostic.code != 'PARSER_PROFILE_NOT_FOUND':
                    raise
                plugin = None
            targets.append({"input_id": str(item.input_source_id), "target_id": str(snap.target_id),
                            "fingerprint": snap.target_fingerprint, "profile": snap.profile_id,
                            "revision": snap.profile_revision,
                            "parser_config": runner.configuration_hash(plugin) if plugin else None,
                            "parser_version": plugin.parser_ruleset_version if plugin else None,
                            "members": members})
        from cerberus_engine.persistence.detection_store import content_copy_aliases
        copy_aliases[str(item.input_source_id)] = content_copy_aliases(
            item.database_path, case.case_id, item.input_source_id, {t.target_id for t in item.targets})
    request = {"contract": "cerberus.processing-job.v1", "case_id": str(case.case_id),
               "targets": targets, "settings": settings}
    scope = sorted((t['input_id'], t['target_id']) for t in targets)
    return {"job_key": digest(request), "scope_key": digest([str(case.case_id), scope]), "request": request,
            "copy_target_aliases": copy_aliases}


def connection(case):
    return open_common_database(case.case_dir / 'common.sqlite3',
                                case_ref=case.case_id.bytes, schema_version=5)


def _entries(db, case_id=None):
    query = 'SELECT common_run_id,case_ref,run_status,source_manifest_json FROM common_run'
    parameters = ()
    if case_id is not None:
        query += ' WHERE case_ref=?'
        parameters = (UUID(str(case_id)).bytes,)
    for row in db.execute(query, parameters):
        manifest = json.loads(row[3])
        yield row, manifest, manifest.get('processing_job')


def completed(db, job):
    entries = list(_entries(db, job['request']['case_id']))
    matches = [(row, metadata) for row, _, metadata in entries
               if metadata and metadata.get('job_key') == job['job_key']]
    if not matches:
        return None
    metadata = matches[0][1]
    if canonical(metadata['request']) != canonical(job['request']):
        raise ValueError('The processing job identity has conflicting metadata.')
    if metadata['state'] != 'COMPLETE':
        return None
    ids = metadata['common_run_ids']
    value = metadata['result']
    rows = {row[0]: (row, item) for row, item in matches}
    if (set(rows) != set(ids) or len(ids) != value['common_runs']
            or any(row[2] != 'SUCCEEDED' or item != metadata for row, item in rows.values())):
        raise ValueError('The completed job no longer matches its committed Common rows.')
    count = sum(db.execute('SELECT count(*) FROM source_record WHERE common_run_id=?',
                           (run_id,)).fetchone()[0] for run_id in ids)
    if count != value['source_records']:
        raise ValueError('The completed job no longer matches its committed Common rows.')
    return value


def lookup(case, job):
    with closing(connection(case)) as db:
        return completed(db, job)


def _attempt_path(db):
    filename = next(row[2] for row in db.execute('PRAGMA database_list') if row[1] == 'main')
    return Path(filename).parent / '.processing-attempts.json'


def _attempts(path):
    return json.loads(path.read_text(encoding='utf8')) if path.exists() else []


def begin_attempt(case, job):
    execution_id = str(uuid4())
    path = case.case_dir / '.processing-attempts.json'
    attempts = _attempts(path)
    attempts.append({'execution_id': execution_id, 'job_key': job['job_key'],
                     'case_owner': case.parse_owner.copy(), 'state': 'RUNNING', 'updated_at': now()})
    write_json(path, attempts)
    return execution_id


def end_attempt(db, job, execution_id, state, detail=None):
    if execution_id is None:
        return
    path = _attempt_path(db)
    attempts = _attempts(path)
    for attempt in attempts:
        if attempt['execution_id'] == execution_id and attempt['state'] == 'RUNNING':
            attempt.update(state=state, detail=detail or {}, updated_at=now())
            write_json(path, attempts)
            break


def finish_attempt(case, job, state, detail=None):
    with closing(connection(case)) as db:
        committed = next((metadata for _, _, metadata in _entries(db, case.case_id)
                          if metadata and metadata.get('execution_id') == job['execution_id']), None)
        end_attempt(db, job, job['execution_id'], committed['state'] if committed else state, detail)


def record(db, job, state, value, run_ids, *, execution_id=None):
    ids = list(dict.fromkeys(map(str, run_ids)))
    if not ids:
        raise ValueError('A processing result must contain Common runs.')
    metadata = {'job_key': job['job_key'], 'scope_key': job['scope_key'],
                'request': job['request'], 'state': state, 'result': value,
                'common_run_ids': ids, 'execution_id': execution_id,
                'replaced_publications': job.get('_replaced_publications', []), 'updated_at': now()}
    for run_id in ids:
        row = db.execute('SELECT case_ref,source_manifest_json FROM common_run WHERE common_run_id=?',
                         (run_id,)).fetchone()
        if row is None or row[0] != UUID(job['request']['case_id']).bytes:
            raise ValueError('The Common run does not belong to the processing case.')
        manifest = json.loads(row[1])
        manifest['processing_job'] = metadata
        db.execute('UPDATE common_run SET source_manifest_json=? WHERE common_run_id=?',
                   (canonical(manifest), run_id))
    # Completion is committed with the Common rows; the sidecar is only attempt metadata.


def replace_runs(db, case_id, run_ids):
    ids = tuple(set(map(str, run_ids)))
    if not ids:
        return []
    marks = ','.join('?' for _ in ids)
    rows = db.execute(f'SELECT case_ref,source_manifest_json FROM common_run WHERE common_run_id IN ({marks})', ids).fetchall()
    if len(rows) != len(ids) or any(row[0] != UUID(str(case_id)).bytes for row in rows):
        raise ValueError('Replacement runs do not belong to the processing case.')
    publications = set()
    for row in rows:
        metadata = json.loads(row[1]).get('processing_job') or {}
        publications.update(metadata.get('replaced_publications', []))
        publication = metadata.get('result', {}).get('publication_id')
        if publication:
            publications.add(publication)
    db.execute('PRAGMA defer_foreign_keys=ON')
    tables = [row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    for table in tables:
        quoted = '"' + table.replace('"', '""') + '"'
        if any(column[1] == 'common_run_id' for column in db.execute(f'PRAGMA table_info({quoted})')):
            db.execute(f'DELETE FROM {quoted} WHERE common_run_id IN ({marks})', ids)
    return sorted(publications)


def prepare(db, job):
    value = completed(db, job)
    if value is not None:
        return value
    wanted = {(t['input_id'],t['target_id']) for t in job['request']['targets']}
    aliases = job.get('copy_target_aliases', {})
    def same_scope(metadata):
        if metadata.get('scope_key') == job['scope_key']:
            return True
        old = metadata.get('request', {}).get('targets', ())
        return bool(old) and {(t['input_id'], aliases.get(t['input_id'], {}).get(t['target_id'], t['target_id']))
                              for t in old} == wanted
    ids = [row[0] for row, _, metadata in _entries(db, job['request']['case_id'])
           if metadata and same_scope(metadata)]
    replaced = replace_runs(db, job['request']['case_id'], [*ids, *job.get('legacy_run_ids', ())])
    job['_replaced_publications'] = sorted(set(replaced) | set(job.get('legacy_publication_ids', ())))
    return None


def published_completion(db, publication_id):
    for _, _, metadata in _entries(db):
        if not metadata:
            continue
        if metadata['result'].get('publication_id') == publication_id:
            return completed(db, metadata)
        if publication_id in metadata.get('replaced_publications', []):
            raise ValueError('This publication was superseded; reprocess its bundle instead.')
    return None


def recover_attempts(db, case_id, terminated):
    path = _attempt_path(db)
    attempts = _attempts(path)
    committed = {(metadata.get('execution_id'), metadata.get('job_key')): metadata['state']
                 for _, _, metadata in _entries(db, case_id) if metadata}
    changed = False
    for attempt in attempts:
        if attempt['state'] != 'RUNNING':
            continue
        owner = attempt.get('case_owner') or {}
        if owner.get('case_id') != str(case_id):
            continue
        registered = terminated.get(owner.get('session_id'))
        state = committed.get((attempt['execution_id'], attempt.get('job_key')))
        if state is None and registered is not None and owner.get('case_id') == str(case_id):
            if all(owner.get(key) == registered.get(key)
                   for key in ('case_id', 'session_id', 'pid', 'process_token')):
                state = 'INTERRUPTED'
        if state is not None:
            attempt.update(state=state, updated_at=now())
            changed = True
    if changed:
        write_json(path, attempts)
