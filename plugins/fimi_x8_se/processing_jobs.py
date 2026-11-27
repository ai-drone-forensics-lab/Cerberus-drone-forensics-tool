"""Track completed FIMI bundles across case restarts.

Store job metadata in Common and keep published files and Evidence attempts as history.
"""
from contextlib import closing
from dataclasses import asdict
from datetime import UTC, datetime
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from uuid import UUID, uuid4

from cerberus_engine.parsing.handoff import ParserRunner
from cerberus_engine.parsing.errors import ParserError
from cerberus_engine.persistence.common_database import open_common_database, _statements, MIGRATIONS
from cerberus_engine.persistence.evidence import EvidenceStore
from cerberus_engine.workspaces.workspace import local_path, write_json
from .mapping_handoff import _source_metadata, _app_scopes
from .mapping_rules import MAPPING_VERSION
from .normalization import VERSION, _number, _key
from .physical_evidence import index_physical_evidence


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"),
                      default=lambda x: x.hex() if isinstance(x, bytes) else str(x) if isinstance(x, (Path, UUID)) else asdict(x))


def digest(value):
    return sha256(canonical(value).encode()).hexdigest()


def now():
    return datetime.now(UTC).isoformat()


def plan(case, prepared, registry, output, app_scopes, proofs, session_tolerance, anchor_tolerance):
    metadata = _source_metadata(case, prepared, Path(output).absolute())
    scopes = _app_scopes(metadata, app_scopes)
    runner = ParserRunner(registry)
    targets = []
    for item in prepared:
        store = EvidenceStore(Path(item.database_path))
        for received in item.targets:
            snap = store.describe_target(received.target_id, case_id=case.case_id, input_source_id=item.input_source_id)
            try:
                plugin = registry.resolve(snap.profile_id, snap.profile_revision)
            except ParserError as error:
                if error.diagnostic.code != 'PARSER_PROFILE_NOT_FOUND':
                    raise
                plugin = None
            targets.append({"input_id": str(item.input_source_id), "target_id": str(snap.target_id),
                "fingerprint": snap.target_fingerprint, "profile": snap.profile_id, "revision": snap.profile_revision,
                "plugin": plugin.plugin_id if plugin else None, "plugin_version": plugin.plugin_version if plugin else None,
                "parser_version": plugin.parser_ruleset_version if plugin else None, "contract": plugin.output_contract_version if plugin else None,
                "parser_config": runner.configuration_hash(plugin) if plugin else None,
                "members": sorted((str(f.file_entry_id), f.role, f.sha256, f.required) for f in snap.members)})
            if snap.target_status != 'READY':
                targets[-1]['target_status'] = snap.target_status
    targets.sort(key=lambda t: (t["input_id"], t["fingerprint"], t["profile"]))
    session = _number(session_tolerance)
    if session is None or session < 0:
        raise ValueError("Session tolerance must be finite and nonnegative.")
    anchor = anchor_tolerance if type(anchor_tolerance) is int else _number(anchor_tolerance)
    if anchor is not None and anchor < 0:
        anchor = None
    indexed = index_physical_evidence(proofs)
    physical = [(scope, {k: dict(v) for k, v in sorted(kinds.items())}) for scope, kinds in sorted(indexed.items())]
    norm = {"version": VERSION, "anchor_tolerance_ms": anchor}
    profiles = {t["profile"].rsplit(".", 1)[-1] for t in targets}
    if any(p.startswith("playback") for p in profiles) and any(p.startswith("additional_log") for p in profiles):
        norm["session_tolerance_ms"] = session_tolerance
    if physical:
        norm["physical_evidence"] = physical
    request = {"contract": "fimi.processing-job.v1", "case_id": str(case.case_id), "mapping_version": MAPPING_VERSION,
        "normalization_version": VERSION, "loader_version": "fimi.common.v1", "targets": targets,
        "app_scopes": {str(k): v for k, v in sorted(scopes.items())}, "physical_evidence": physical,
        "session_tolerance_ms": session, "anchor_tolerance_ms": anchor, "normalization_config_hash": _key(norm)}
    stable = {**request, "targets": [{k: v for k, v in t.items() if k != "target_id"} for t in targets]}
    scope = [(t["input_id"], t["profile"], [(m[0], m[1]) for m in t["members"]]) for t in targets]
    return {"job_key": digest(stable), "scope_key": digest([str(case.case_id), sorted(scope)]), "request": request}


def ensure(db):
    for statement in _statements(MIGRATIONS / "extensions/fimi_processing_jobs_v1.sql"):
        db.execute(statement)


def connection(case):
    db = open_common_database(case.case_dir / "common.sqlite3", case_ref=case.case_id.bytes, schema_version=5)
    with db:
        ensure(db)
    return db


def completed(db, job):
    row = db.execute("SELECT state,result_json FROM fimi_processing_job WHERE job_key=? AND case_ref=?",
                     (job["job_key"], UUID(job["request"]["case_id"]).bytes)).fetchone()
    if row is None or row["state"] != "COMPLETE":
        return None
    payload = json.loads(row["result_json"])
    runs = db.execute("SELECT r.common_run_id,r.run_status,r.source_manifest_json FROM common_run r "
                      "JOIN fimi_processing_job_run j USING(common_run_id) WHERE j.job_key=?", (job["job_key"],)).fetchall()
    count = db.execute("SELECT count(*) FROM source_record s JOIN fimi_processing_job_run j USING(common_run_id) "
                       "WHERE j.job_key=?", (job["job_key"],)).fetchone()[0]
    if len(runs) != payload["common_runs"] or count != payload["source_records"] or any(r["run_status"] != "SUCCEEDED" for r in runs):
        raise ValueError("The completed Common job no longer matches its committed rows.")
    return payload


def payload(result, manifest, final_path):
    mapping_root = final_path.parent.parent / "mapped"
    candidate = mapping_root / "manifest.json"
    if not candidate.is_file() or json.loads(candidate.read_text(encoding="utf8")).get("mapping_run_id") != manifest["mapping_run_id"]:
        mapping_root = None
    return {**{k: str(v) if isinstance(v, Path) else v for k, v in asdict(result).items()},
            "publication": {"root": str(final_path.parent), "mapping_root":str(mapping_root) if mapping_root else None,
                            "manifest": manifest}}


def record(db, job, state, value, run_ids, *, execution_id=None):
    run_ids = tuple(str(r) for r in run_ids)
    db.execute("INSERT INTO fimi_processing_history VALUES (?,?,?,?,?)",
               (str(uuid4()), job["job_key"], state,
                canonical({**value, "execution_id":execution_id, "common_run_ids":run_ids}), now()))
    db.execute("""INSERT INTO fimi_processing_job VALUES (?,?,?,?,?,?,?)
        ON CONFLICT(job_key) DO UPDATE SET state=excluded.state,result_json=excluded.result_json,updated_at=excluded.updated_at""",
        (job["job_key"], UUID(job["request"]["case_id"]).bytes, job["scope_key"], canonical(job["request"]), state, canonical(value), now()))
    db.executemany("INSERT OR IGNORE INTO fimi_processing_job_run VALUES (?,?)", [(job["job_key"], str(r)) for r in run_ids])


def begin_attempt(db, job, manifest, final_path, *, owner=None):
    from cerberus_engine.workspaces.parse_owner import CURRENT
    ensure(db)
    execution_id = str(uuid4())
    db.execute("INSERT INTO fimi_processing_history VALUES (?,?,?,?,?)", (execution_id,job['job_key'],'RUNNING',
        canonical({'execution_id':execution_id,'case_owner':owner or CURRENT.get(),
                   'normalization_run_id':manifest['normalization_run_id'],'artifact_path':str(final_path),
                   'confirmed_parse_runs':manifest['confirmed_parse_runs'],
                   'expected_records':manifest['artifacts']['normalized']['record_count']}),now()))
    return execution_id


def end_attempt(db, job, execution_id, state, detail=None):
    db.execute("INSERT INTO fimi_processing_history VALUES (?,?,?,?,?)", (str(uuid4()),job['job_key'],state,
        canonical({'execution_id':execution_id, **(detail or {})}),now()))


def _candidate_runs(db, job, case=None):
    """Find Common runs whose input and files belong to this bundle."""
    requested = {}
    for t in job["request"]["targets"]:
        requested.setdefault((t["input_id"], t["profile"]), set()).update(m[0] for m in t["members"])
    by_input = {}
    for (input_id, _), members in requested.items():
        by_input.setdefault(input_id,set()).update(members)
    result = []
    for row in db.execute("SELECT * FROM common_run WHERE case_ref=? AND plugin_id='fimi_x8_se'",
                          (UUID(job["request"]["case_id"]).bytes,)):
        meta = json.loads(row["source_manifest_json"])
        handoff = meta.get("handoff", {})
        key = handoff.get("parser_input_ref"), handoff.get("profile_id")
        members = {str(UUID(bytes=f[0])) for f in db.execute("SELECT DISTINCT source_file_ref FROM source_record WHERE common_run_id=?", (row["common_run_id"],))}
        wanted = requested.get(key)
        if wanted is None:
            wanted = by_input.get(str(UUID(bytes=row['source_input_ref'])),set())
        if wanted and members and members <= wanted:
            result.append((dict(row), meta))
            continue
        # Common references the original file; the decoder target belongs to the
        # processed input. Use Evidence to find the target's files.
        linked = False
        if case is not None:
            possible = {key[0]} & by_input.keys() if key[0] else set(meta.get('inputs',{})) & by_input.keys()
            for input_id in possible:
                with closing(sqlite3.connect((case.evidence_dir/f'{input_id}.sqlite3').as_uri()+'?mode=ro',uri=True)) as ev:
                    files = {str(UUID(bytes=r[0])) for r in ev.execute('SELECT tf.file_entry_id FROM parse_run r JOIN target_file tf USING(target_id) WHERE r.parse_run_id=?',(row['source_parse_run_id'],))}
                if files and files <= by_input[input_id]:
                    result.append((dict(row),meta));linked=True;break
        if not linked and wanted and members & wanted:
            raise ValueError('The older Common run spans additional files; reprocess the full legacy bundle to replace it safely.')
    return result


def _legacy_complete(case, db, job, candidates):
    # Older runs may store scope on individual records. Adopt them only when
    # their targets, settings and row counts match the current bundle.
    groups = {}
    expected = {t["target_id"].replace("-", ""): t for t in job["request"]["targets"]}
    for row, meta in candidates:
        handoff = meta.get("handoff", {})
        if (row["run_status"] != "SUCCEEDED" or row["mapping_version"] != MAPPING_VERSION
                or row["normalization_version"] != VERSION
                or handoff.get("normalization_config_hash") != job["request"]["normalization_config_hash"]):
            continue
        if (any(not isinstance(handoff.get(k), str) or not handoff[k]
                for k in ("parser_input_ref", "normalization_run_id", "path"))
                or handoff["parser_input_ref"] not in {t["input_id"] for t in expected.values()}):
            continue  # Reprocess when the old handoff lacks the references needed for adoption.
        input_id = handoff["parser_input_ref"]
        with closing(sqlite3.connect((case.evidence_dir / f"{input_id}.sqlite3").as_uri()+"?mode=ro", uri=True)) as ev:
            run = ev.execute("SELECT target_id,config_hash,parse_status,parsed_record_count FROM parse_run WHERE parse_run_id=?", (row["source_parse_run_id"],)).fetchone()
            started = ev.execute("SELECT event_detail FROM audit_event WHERE parse_run_id=? AND event_type='parse_started'", (row["source_parse_run_id"],)).fetchone()
        target = expected.get(run[0].hex()) if run else None
        if (not target or not started or run[1] != target["parser_config"] or run[2] != "SUCCEEDED"
                or json.loads(started[0]).get("target_snapshot", {}).get("target_fingerprint") != target["fingerprint"]
                or row["parser_version"] != target["parser_version"]):
            continue
        scopes = [r[0] for r in db.execute("SELECT DISTINCT json_extract(record_locator,'$.structure.app_evidence_scope') FROM source_record WHERE common_run_id=?", (row["common_run_id"],))]
        if scopes != [job["request"]["app_scopes"].get(input_id)]:
            continue
        counts = meta.get("counts", {})
        count = db.execute("SELECT count(*) FROM source_record WHERE common_run_id=?", (row["common_run_id"],)).fetchone()[0]
        if (count != counts.get("source_records") or count != handoff.get('parse_record_count') or count != run[3]
                or counts.get("normalization_failures", 0) or counts.get("rejected_records", 0)):
            continue
        group = groups.setdefault(handoff["normalization_run_id"], {})
        group[run[0].hex()] = row, meta
    valid = [g for g in groups.values() if g.keys() == expected.keys()]
    if not valid:
        return None
    chosen = max(valid, key=lambda g: max(r[0]["finished_at_utc"] for r in g.values()))
    rows = list(chosen.values())
    path = Path(rows[0][1]["handoff"]["path"])
    root = path.parent / "manifest.json"
    if not root.is_file():
        return None
    manifest = json.loads(root.read_text(encoding="utf8"))
    if manifest.get("status") != "completed" or {t for i in manifest["inputs"] for t in i["prepared_target_ids"]} != {t["target_id"] for t in expected.values()}:
        return None
    from cerberus_engine.persistence.fimi_common_ingestion import CommonIngestionResult
    result = CommonIngestionResult(case.case_dir / "common.sqlite3", sum(m["counts"]["source_records"] for _, m in rows),
        sum(m["counts"]["result_rows"] for _, m in rows), len(rows), log=path.parent / f"{manifest['normalization_run_id']}.common_load.json")
    return payload(result, manifest, path), {r["common_run_id"] for r, _ in rows}


def replace_runs(db, candidates, keep=()):
    doomed = [(r, m) for r, m in candidates if r["common_run_id"] not in keep]
    if not doomed:
        return
    ids = [r["common_run_id"] for r, _ in doomed]
    db.execute("PRAGMA defer_foreign_keys=ON")
    for r, m in doomed:
        db.execute("INSERT INTO fimi_processing_history VALUES (?,?,?,?,?)",
            (str(uuid4()), "legacy/"+r["common_run_id"], "REPLACED", canonical({"common_run":r, "manifest":m}), now()))
    # Keep the published files and Evidence attempts when replacing Common rows.
    marks = ','.join('?' for _ in ids)
    jobs = [r[0] for r in db.execute(f"SELECT DISTINCT job_key FROM fimi_processing_job_run WHERE common_run_id IN ({marks})", ids)]
    for key in jobs:
        db.execute("UPDATE fimi_processing_job SET state='SUPERSEDED',updated_at=? WHERE job_key=?", (now(),key))
    tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    for table in tables:
        if 'common_run_id' in {c[1] for c in db.execute('PRAGMA table_info("'+table+'")')}:
            db.execute(f'DELETE FROM "{table}" WHERE common_run_id IN ({marks})', ids)


def lookup(case, job):
    with closing(connection(case)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        value = completed(db, job)
        if value is not None:
            return value
        candidates = _candidate_runs(db, job, case)
        adopted = _legacy_complete(case, db, job, candidates)
        if adopted is not None:
            value, keep = adopted
            replace_runs(db, candidates, keep)
            record(db, job, "COMPLETE", value, keep)
            return value
    return None


def validate_spans(job, spans):
    targets = {t["target_id"]:t for t in job["request"]["targets"]}
    for s in spans:
        t = targets.get(str(s.target_id))
        if not t or (s.parser_config,s.parser_version,s.profile,s.revision) != (t['parser_config'],t['parser_version'],t['profile'],t['revision']):
            raise ValueError("The Common handoff differs from the processing job's parser configuration.")


def published_completion(db, manifest):
    """Reuse the active publication and reject handoffs that have been replaced."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='fimi_processing_job'").fetchone():
        return None
    run = manifest['normalization_run_id']
    row = db.execute("""SELECT job_key,scope_key,request_json,state FROM fimi_processing_job
        WHERE json_extract(result_json,'$.publication.manifest.normalization_run_id')=?""", (run,)).fetchone()
    if row and row['state'] == 'COMPLETE':
        return completed(db, {'job_key':row['job_key'], 'scope_key':row['scope_key'], 'request':json.loads(row['request_json'])})
    if row and row['state'] == 'PARTIAL':
        return None  # Let the existing replay path handle the same partial handoff.
    historical = db.execute("""SELECT 1 FROM fimi_processing_history WHERE
        json_extract(detail_json,'$.publication.manifest.normalization_run_id')=? OR
        json_extract(detail_json,'$.manifest.handoff.normalization_run_id')=? LIMIT 1""", (run,run)).fetchone()
    if row or historical:
        raise ValueError("This handoff was superseded; reprocess its bundle instead of reactivating historical rows.")
    return None


def result_from(value, *, reused=True):
    from cerberus_engine.persistence.fimi_common_ingestion import CommonIngestionResult
    fields = {k:v for k,v in value.items() if k != "publication"}
    for key in ("database", "log"):
        if fields.get(key) is not None:
            fields[key] = Path(fields[key])
    fields['reused'] = reused
    fields['new_source_records'] = 0 if reused else fields['source_records']
    report = fields.get('log')
    if reused and report is not None and local_path(report.parent).is_dir() and not local_path(report).exists():
        manifest = value['publication']['manifest']
        write_json(report, {
            'schema_version':'cerberus.common_load.v1', 'case_id':manifest['case_id'],
            'mapping_run_id':manifest['mapping_run_id'], 'normalization_run_id':manifest['normalization_run_id'],
            'artifact':{k:manifest['artifacts']['normalized'][k] for k in ('path','sha256','record_count')}, 'database':str(fields['database']),
            'common_schema_version':5, 'status':'completed', 'reused':True, 'new_source_records':0,
            **{k:fields[k] for k in ('source_records','result_rows','common_runs','normalization_failures','rejected_records')},
            'rejections':[],
        })
    return CommonIngestionResult(**fields)
