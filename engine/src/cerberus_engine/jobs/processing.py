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
from cerberus_engine.persistence.common_database import MIGRATIONS, _statements, open_common_database
from cerberus_engine.persistence.evidence import EvidenceStore
from cerberus_engine.workspaces.workspace import local_path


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
    request = {"contract": "cerberus.processing-job.v1", "case_id": str(case.case_id),
               "targets": targets, "settings": settings}
    scope = sorted((t['input_id'], t['target_id']) for t in targets)
    return {"job_key": digest(request), "scope_key": digest([str(case.case_id), scope]), "request": request}


def ensure(db):
    for statement in _statements(MIGRATIONS / 'extensions/processing_jobs_v1.sql'):
        db.execute(statement)


def connection(case):
    db = open_common_database(case.case_dir / 'common.sqlite3', case_ref=case.case_id.bytes, schema_version=5)
    try:
        with db:
            ensure(db)
    except BaseException:
        db.close()
        raise
    return db


def completed(db, job):
    row = db.execute("SELECT state,result_json,request_json FROM processing_job WHERE job_key=? AND case_ref=?",
                     (job['job_key'], UUID(job['request']['case_id']).bytes)).fetchone()
    if row is None or row['state'] != 'COMPLETE':
        return None
    if row['request_json'] != canonical(job['request']):
        raise ValueError("The processing job identity has conflicting metadata.")
    value = json.loads(row['result_json'])
    runs = db.execute("SELECT r.run_status,r.source_manifest_json FROM common_run r "
                      "JOIN processing_job_run j USING(common_run_id) WHERE j.job_key=?", (job['job_key'],)).fetchall()
    count = db.execute("SELECT count(*) FROM source_record s JOIN processing_job_run j USING(common_run_id) "
                       "WHERE j.job_key=?", (job['job_key'],)).fetchone()[0]
    if (len(runs) != value['common_runs'] or count != value['source_records']
            or any(r['run_status'] != 'SUCCEEDED' for r in runs)):
        raise ValueError("The completed job no longer matches its committed Common rows.")
    return value


def lookup(case, job):
    with closing(connection(case)) as db:
        return completed(db, job)


def begin_attempt(case, job):
    execution_id = str(uuid4())
    with closing(connection(case)) as db, db:
        db.execute("INSERT INTO processing_history VALUES (?,?,?,?,?)",
                   (execution_id, job['job_key'], 'RUNNING', canonical({
                       'execution_id': execution_id, 'case_owner': case.parse_owner,
                       'request': job['request']}), now()))
    return execution_id


def end_attempt(db, job, execution_id, state, detail=None):
    db.execute("INSERT INTO processing_history VALUES (?,?,?,?,?)", (str(uuid4()), job['job_key'], state,
               canonical({'execution_id': execution_id, **(detail or {})}), now()))


def finish_attempt(case, job, state, detail=None):
    """Do not label an already committed execution failed after a report error."""
    with closing(connection(case)) as db, db:
        terminal = db.execute("SELECT 1 FROM processing_history WHERE state<>'RUNNING' "
            "AND json_extract(detail_json,'$.execution_id')=? LIMIT 1", (job['execution_id'],)).fetchone()
        if terminal is None:
            end_attempt(db, job, job['execution_id'], state, detail)


def record(db, job, state, value, run_ids, *, execution_id=None):
    ensure(db)
    ids = tuple(str(r) for r in run_ids)
    db.execute("""INSERT INTO processing_job VALUES (?,?,?,?,?,?,?)
        ON CONFLICT(job_key) DO UPDATE SET state=excluded.state,result_json=excluded.result_json,
        updated_at=excluded.updated_at""", (job['job_key'], UUID(job['request']['case_id']).bytes,
            job['scope_key'], canonical(job['request']), state, canonical(value), now()))
    db.executemany("INSERT OR IGNORE INTO processing_job_run VALUES (?,?)", [(job['job_key'], r) for r in ids])
    end_attempt(db, job, execution_id, state, {**value, 'common_run_ids': ids})


def replace_runs(db, case_id, run_ids):
    """Replace only explicit runs, retaining a snapshot in history in the same transaction."""
    ids = tuple(set(map(str, run_ids)))
    if not ids:
        return
    marks = ','.join('?' for _ in ids)
    rows = db.execute(f"SELECT * FROM common_run WHERE common_run_id IN ({marks})", ids).fetchall()
    if len(rows) != len(ids) or any(r['case_ref'] != UUID(str(case_id)).bytes for r in rows):
        raise ValueError("Replacement runs do not belong to the processing case.")
    db.execute('PRAGMA defer_foreign_keys=ON')
    for row in rows:
        detail = {k: (v.hex() if isinstance(v, bytes) else v) for k,v in dict(row).items()}
        db.execute("INSERT INTO processing_history VALUES (?,?,?,?,?)", (str(uuid4()), 'replaced/'+row['common_run_id'],
                   'REPLACED', canonical(detail), now()))
    keys = [r[0] for r in db.execute(f"SELECT DISTINCT job_key FROM processing_job_run WHERE common_run_id IN ({marks})", ids)]
    for key in keys:
        db.execute("UPDATE processing_job SET state='SUPERSEDED',updated_at=? WHERE job_key=?", (now(),key))
    tables = [r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    for table in tables:
        quoted = '"'+table.replace('"','""')+'"'
        if any(c[1] == 'common_run_id' for c in db.execute(f'PRAGMA table_info({quoted})')):
            db.execute(f'DELETE FROM {quoted} WHERE common_run_id IN ({marks})', ids)


def prepare(db, job):
    """Recheck completion under the caller's write transaction, then replace old scope results."""
    ensure(db)
    value = completed(db, job)
    if value is not None:
        return value
    ids = [r[0] for r in db.execute("SELECT jr.common_run_id FROM processing_job_run jr "
            "JOIN processing_job j USING(job_key) WHERE j.scope_key=? AND j.case_ref=?",
            (job['scope_key'], UUID(job['request']['case_id']).bytes))]
    replace_runs(db, job['request']['case_id'], [*ids, *job.get('legacy_run_ids', ())])
    return None


def published_completion(db, publication_id):
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='processing_job'").fetchone():
        return None
    row = db.execute("SELECT * FROM processing_job WHERE json_extract(result_json,'$.publication_id')=?",
                     (publication_id,)).fetchone()
    if row and row['state'] == 'COMPLETE':
        return completed(db, {'job_key':row['job_key'], 'request':json.loads(row['request_json'])})
    if row and row['state'] == 'PARTIAL':
        return None
    old = db.execute("SELECT 1 FROM processing_history WHERE json_extract(detail_json,'$.publication_id')=? LIMIT 1",
                     (publication_id,)).fetchone()
    if row or old:
        raise ValueError("This publication was superseded; reprocess its bundle instead.")
    return None


def recover_attempts(db, case_id, terminated):
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='processing_history'").fetchone():
        return
    rows = db.execute("SELECT attempt_id,job_key,detail_json FROM processing_history WHERE state='RUNNING'").fetchall()
    for attempt, key, detail in rows:
        owner = json.loads(detail).get('case_owner') or {}
        finished = db.execute("SELECT 1 FROM processing_history WHERE state<>'RUNNING' "
                              "AND json_extract(detail_json,'$.execution_id')=? LIMIT 1", (attempt,)).fetchone()
        registered = terminated.get(owner.get('session_id'))
        if (not finished and registered is not None and owner.get('case_id') == str(case_id)
                and all(owner.get(k) == registered.get(k) for k in ('case_id','session_id','pid','process_token'))):
            end_attempt(db, {'job_key':key}, attempt, 'INTERRUPTED', {'reason_code':'CASE_OWNER_TERMINATED'})
