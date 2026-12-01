"""FIMI request settings and conservative adoption of pre-job handoffs.

Completion, attempts, replacement and recovery are owned by engine.jobs.
"""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from uuid import UUID
from cerberus_engine.jobs import processing as jobs
from plugins.fimi_x8_se.mapping.jsonl import _source_metadata, _resolve_app_scopes
from plugins.fimi_x8_se.loading.rules import _LOADER_VERSION
from plugins.fimi_x8_se.mapping.rules import MAPPING_VERSION
from plugins.fimi_x8_se.normalization.rules import VERSION
from plugins.fimi_x8_se.normalization.validation import _key, _number
from plugins.fimi_x8_se.normalization.physical_evidence import index_physical_evidence

def plan(case, prepared, registry, output, scopes, proofs, session_tolerance, anchor_tolerance):
    metadata = _source_metadata(case, prepared, Path(output).absolute())
    diagnostics = []
    scopes, scope_contexts = _resolve_app_scopes(metadata, scopes, prepared, diagnostics)
    session = _number(session_tolerance)
    if session is None or session < 0:
        raise ValueError('Session tolerance must be finite and nonnegative.')
    indexed = index_physical_evidence(proofs)
    physical = [(list(scope), {k:dict(v) for k,v in sorted(kinds.items())})
                for scope,kinds in sorted(indexed.items())]
    settings = {'mapping_version':MAPPING_VERSION, 'normalization_version':VERSION,
                'loader_version':_LOADER_VERSION, 'app_scopes':{str(k):v for k,v in scopes.items()},
                'physical_evidence':physical, 'session_tolerance_ms':session,
                'anchor_tolerance_ms':anchor_tolerance}
    job = jobs.plan(case, prepared, registry, settings)
    # Compatibility metadata is interpreted only here, outside engine.jobs.
    job['request'].update(settings)
    norm = {'version':VERSION, 'anchor_tolerance_ms':anchor_tolerance}
    profiles = {t['profile'].rsplit('.',1)[-1] for t in job['request']['targets']}
    if any(p.startswith('playback') for p in profiles) and any(p.startswith('additional_log') for p in profiles):
        norm['session_tolerance_ms'] = session_tolerance
    if physical:
        norm['physical_evidence'] = physical
    job['request']['normalization_config_hash'] = _key(norm)
    job['job_key'] = jobs.digest(job['request'])
    job['legacy_adoption_allowed'] = not bool(scope_contexts)
    job['scope_diagnostics'] = diagnostics
    return job


def lookup(case, job):
    # A completed bundle needs no write transaction. In rollback-journal mode,
    # even committing a read-only BEGIN IMMEDIATE can wait for analysis readers.
    prior = jobs.lookup(case, job)
    if prior is not None:
        return prior
    with closing(jobs.connection(case)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        prior = jobs.completed(db, job)
        if prior is not None:
            return prior
        candidates = _candidate_runs(db, job, case)
        adopted = _legacy_complete(case, db, job, candidates) if job.get('legacy_adoption_allowed', True) else None
        if adopted is not None:
            value, keep = adopted
            discarded = [(r, m) for r, m in candidates if r['common_run_id'] not in keep]
            replaced = jobs.replace_runs(db, case.case_id, [r['common_run_id'] for r, _ in discarded])
            job['_replaced_publications'] = sorted(set(replaced) | set(_legacy_publications(discarded)))
            jobs.record(db, job, 'COMPLETE', value, keep)
            return value
        job['legacy_run_ids'] = [r['common_run_id'] for r,_ in candidates]
        job['legacy_publication_ids'] = _legacy_publications(candidates)
    return None

def _legacy_publications(candidates):
    return sorted({publication for _, metadata in candidates
                   if isinstance(publication := metadata.get('handoff', {}).get('normalization_run_id'), str)})


def payload(result, manifest, final_path):
    from plugins.fimi_x8_se.loading.metadata import _job_payload
    return _job_payload(result, manifest, final_path)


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
        if key[0] is not None and key[1] is not None and wanted is None:
            continue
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
        if (handoff.get("loader_version") != _LOADER_VERSION
                or row["run_status"] != "SUCCEEDED" or row["mapping_version"] != MAPPING_VERSION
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
        if target['profile'].endswith('.aircraft.blackbox'):
            source_groups = db.execute("SELECT source_file_ref,json_extract(record_locator,'$.structure.box_file_group_key') "
                                "FROM source_record WHERE common_run_id=?", (row['common_run_id'],))
            if not all(group == input_id+'/'+str(UUID(bytes=file_id)) for file_id,group in source_groups):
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
    from plugins.fimi_x8_se.loading.models import CommonIngestionResult
    result = CommonIngestionResult(case.case_dir / "common.sqlite3", sum(m["counts"]["source_records"] for _, m in rows),
        sum(m["counts"]["result_rows"] for _, m in rows), len(rows), log=path.parent / f"{manifest['normalization_run_id']}.common_load.json")
    return payload(result, manifest, path), {r["common_run_id"] for r, _ in rows}


def result_from(value):
    from plugins.fimi_x8_se.loading.metadata import _job_result
    return _job_result(value)


def attempt_failure_state(cancel=None, *, error=None, mapping_status=None):
    """Keep cancellation and interruption distinct from processing failures."""
    from .loading.models import CommonIngestionCancelled
    from .normalization.normalizer import FimiNormalizationCancelled

    code = getattr(getattr(error, "diagnostic", None), "code", None)
    if ((error is not None and not isinstance(error, Exception))
            or code == "PARSE_INTERRUPTED" or mapping_status == "interrupted"):
        return "INTERRUPTED"
    if ((cancel is not None and cancel.is_set())
            or isinstance(error, (CommonIngestionCancelled, FimiNormalizationCancelled))
            or code == "PARSE_CANCELLED" or mapping_status in {"canceled", "cancelled"}):
        return "CANCELLED"
    return "FAILED"
