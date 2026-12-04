"""Load a verified FIMI handoff in one case transaction."""

from contextlib import ExitStack, closing
from hashlib import sha256
from pathlib import Path
from cerberus_engine.cases.session import CaseSession
from cerberus_engine.persistence.common_database import COMMON_SCHEMA_VERSION, open_common_database
from cerberus_engine.workspaces.workspace import write_json
from plugins.fimi_x8_se.mapping.rules import APP_SAMPLE_TIME_MAPPING_VERSIONS, MAPPING_VERSIONS, PROFILE_PREFIX
from plugins.fimi_x8_se.normalization.rules import COMPACT_CLOCK_VERSIONS, VERSION as NORMALIZATION_VERSION
from plugins.fimi_x8_se.normalization.normalizer import _validate
from plugins.fimi_x8_se.loading.evidence import _Evidence, _apply_session_link, _flight_verifier, _parse_spans, _source_location, _verify_flight_claim
from plugins.fimi_x8_se.loading.handoff import _load_handoff
from plugins.fimi_x8_se.loading.metadata import _job_payload, _job_result
from plugins.fimi_x8_se.loading.models import CommonIngestionResult, _cancel_if_requested
from plugins.fimi_x8_se.loading.rules import _COMMON_LOAD_VERSION, _NORMALIZATION_VERSIONS
from plugins.fimi_x8_se.loading.serialization import _load
from plugins.fimi_x8_se.loading.storage import _finish_runs, _start_run, _store_row, _value_columns
from plugins.fimi_x8_se.loading.app_clock import AppClockVerifier


def _read_final(db, final_path, artifact, manifest, spans, evidence, cancel):
    columns = _value_columns(db)
    runs = {}
    span_iter = iter(spans)
    span = next(span_iter, None)
    digest = sha256()
    count = 0
    rule_versions = None
    clock_proofs = {}
    flight_claims = {}
    flight_verifier = _flight_verifier(final_path.parent, manifest, evidence, cancel)
    app_clocks = AppClockVerifier(flight_verifier[1])
    with final_path.open("rb") as stream:
        for index, line in enumerate(stream):
            _cancel_if_requested(cancel)
            digest.update(line)
            if span is not None and index == span.start + span.count:
                span = next(span_iter, None)
            if span is None or not line.endswith(b"\n"):
                raise ValueError("Final JSONL has an unconfirmed or incomplete record.")
            try:
                row = _validate(_load(line.decode("utf-8")))
                final = row["normalization"]
                if (row["record_seq"] != index or row["run_id"] != manifest["mapping_run_id"]
                        or row["profile_id"] != span.profile or row["profile_revision"] != span.revision
                        or not span.profile.startswith(f"{PROFILE_PREFIX}.{row['platform']}.")
                        or row["parser_version"] != span.parser_version or not final
                        or final["run_id"] != manifest["normalization_run_id"]
                        or final["status"] not in {"completed", "partial", "failed"}):
                    raise ValueError("Final JSONL does not match its confirmed execution.")
                if (row["mapping_version"] not in MAPPING_VERSIONS or final["version"] not in _NORMALIZATION_VERSIONS
                        or row["mapping_version"] in APP_SAMPLE_TIME_MAPPING_VERSIONS
                        and final["version"] != NORMALIZATION_VERSION):
                    raise ValueError("Final JSONL uses an unsupported FIMI mapping or normalization version.")
                versions = (row["mapping_version"], final["version"], final["config_hash"])
                if rule_versions is None:
                    rule_versions = versions
                elif rule_versions != versions:
                    raise ValueError("Rules or normalization settings changed within the same final artifact.")
                input_id, file_id = _source_location(row, span, evidence)
                if any(key in row for key in ('_verified_fimi_flight', '_verified_fimi_box_boot',
                                              '_verified_fimi_app_clock', '_verified_fimi_height')):
                    raise ValueError('A normalized artifact cannot grant a private verification receipt.')
                claim = final.get('flight_correspondence')
                if claim is not None:
                    if flight_verifier is None:
                        flight_verifier = _flight_verifier(final_path.parent, manifest, evidence, cancel)
                    proof = _verify_flight_claim(row, claim, flight_claims, flight_verifier, evidence)
                else:
                    proof = None
                box_boot = flight_verifier[0].box_boot_evidence.proof_for(row)
                row = _apply_session_link(row, evidence, input_id, file_id)
                app_clock = app_clocks.verify(row)
                if app_clock is not None:
                    row = {**row, '_verified_fimi_app_clock': app_clock}
                if box_boot is not None:
                    row = {**row, '_verified_fimi_box_boot': box_boot}
                if proof is not None:
                    row = {**row, '_verified_fimi_flight': proof}
                height = flight_verifier[0].box_height_evidence.for_row(row, proof, app_clock)
                if height is not None:
                    row = {**row, '_verified_fimi_height': height}
                key = span.parse_run_id, input_id
                if key not in runs:
                    runs[key] = _start_run(db, manifest, final_path, artifact, span, input_id, evidence, row)
                run = runs[key]
                if proof is not None:
                    run.manifest.setdefault('fimi_flights', {}).setdefault(proof['key'], proof)
                published = clock_proofs if final["version"] in COMPACT_CLOCK_VERSIONS else None
                _store_row(db, columns, run, row, file_id, published)
            except (KeyError, TypeError, ValueError, OverflowError) as error:
                raise ValueError(f"Invalid final JSONL at record {index}: {error}") from error
            count += 1
    if count != artifact["record_count"] or digest.hexdigest() != artifact["sha256"]:
        raise ValueError("Final JSONL size or SHA-256 does not match the processing manifest.")
    return runs


def ingest_fimi_results(case: CaseSession, results_root: Path, *, cancel=None, job=None) -> CommonIngestionResult:
    """Load a published FIMI result directory or normalization manifest in one transaction."""
    case.require_open()
    _cancel_if_requested(cancel)
    manifest, final_path, artifact, log_path = _load_handoff(case, results_root)
    from cerberus_engine.jobs import processing as jobs
    if job is not None and job['request']['case_id'] != str(case.case_id):
        raise ValueError('The processing job belongs to another case.')
    case.activate()
    database = case.case_dir / "common.sqlite3"
    if database.is_symlink():
        raise ValueError("The case's Common database cannot be a symbolic link.")
    with ExitStack() as stack:
        evidence = _Evidence(case, stack)
        spans = _parse_spans(manifest, evidence, artifact["record_count"])
        db = stack.enter_context(closing(open_common_database(
            database, case_ref=case.case_id.bytes, schema_version=COMMON_SCHEMA_VERSION,
        )))
        with db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM common_run WHERE case_ref <> ? LIMIT 1", (case.case_id.bytes,)).fetchone():
                raise ValueError("The Common database belongs to another case.")
            if job is None:
                prior = jobs.published_completion(db, manifest['normalization_run_id'])
            else:
                expected = {t['target_id']:t for t in job['request']['targets']}
                for span in spans:
                    target = expected.get(str(span.target_id))
                    if target is None or (span.parser_config,span.parser_version,span.profile,span.revision) != (
                            target['parser_config'],target['parser_version'],target['profile'],target['revision']):
                        raise ValueError('The handoff differs from the processing request.')
                prior = jobs.prepare(db, job)
            if prior is not None:
                if job is not None:
                    jobs.end_attempt(db, job, job.get('execution_id'), 'REUSED')
                return _job_result(prior)
            runs = _read_final(db, final_path, artifact, manifest, spans, evidence, cancel)
            _cancel_if_requested(cancel)
            _finish_runs(db, runs)
            _cancel_if_requested(cancel)
            if job is not None:
                result = CommonIngestionResult(database, sum(r.source_records for r in runs.values()),
                    sum(r.result_rows for r in runs.values()), len(runs),
                    sum(r.normalization_failures for r in runs.values()), sum(len(r.rejections) for r in runs.values()),
                    log_path, new_source_records=sum(r.source_records for r in runs.values()))
                complete = (manifest['status'] == 'completed' and not result.normalization_failures
                            and not result.rejected_records and
                            all(t.get('parse_status') == 'SUCCEEDED' and t.get('persistence_confirmed')
                                for i in manifest['inputs'] for t in i['targets']))
                jobs.record(db, job, 'COMPLETE' if complete else 'PARTIAL',
                            _job_payload(result, manifest, final_path), (r.id for r in runs.values()),
                            execution_id=job.get('execution_id'))
    rejections = sorted((item for run in runs.values() for item in run.rejections),
                        key=lambda item: item["record_seq"])
    result = CommonIngestionResult(database, sum(run.source_records for run in runs.values()),
                                   sum(run.result_rows for run in runs.values()), len(runs),
                                   sum(run.normalization_failures for run in runs.values()), len(rejections), log_path,
                                   new_source_records=sum(r.source_records for r in runs.values()) if job else None)
    report = {
        "schema_version": _COMMON_LOAD_VERSION, "case_id": manifest["case_id"],
        "mapping_run_id": manifest["mapping_run_id"], "normalization_run_id": manifest["normalization_run_id"],
        "artifact": artifact, "database": str(result.database), "common_schema_version": COMMON_SCHEMA_VERSION,
        "status": "partial" if result.normalization_failures or rejections else "completed",
        "source_records": result.source_records, "result_rows": result.result_rows, "common_runs": result.common_runs,
        "normalization_failures": result.normalization_failures, "rejected_records": result.rejected_records,
        "rejections": rejections,
    }
    try:
        write_json(log_path, report)
    except OSError as error:
        if job is None:
            raise
        from dataclasses import replace
        result = replace(result, diagnostics=({'code':'COMMON_LOAD_REPORT_WRITE_FAILED', 'detail':str(error)},))
    return result
