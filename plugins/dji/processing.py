"""DJI aircraft adapters for the existing engine processing-job contract."""
from contextlib import closing
from contextvars import ContextVar
from pathlib import Path
import sqlite3

CURRENT = ContextVar("dji_processing_job", default=None)


def run(case, target, *, jsonl_path, common_db_path, settings, execute, model="neo"):
    from cerberus_engine.jobs import processing as jobs
    from cerberus_engine.persistence.common_database import open_common_database
    from importlib import import_module
    if model not in {"neo", "neo2", "mavic_air2"}:
        raise ValueError("Unsupported DJI processing-job model")
    if model == "mavic_air2":
        from types import SimpleNamespace
        from plugins.dji.mavic_air2.aircraft.mapping.mapper import MAPPING_VERSION
        from plugins.dji.mavic_air2.aircraft.normalization.normalizer import VERSION
        from plugins.dji.mavic_air2.aircraft.records import PARSER_VERSION
        contract = SimpleNamespace(MAPPING_VERSION=MAPPING_VERSION,NORMALIZATION_VERSION=VERSION)
        parser_version = PARSER_VERSION
    else:
        contract = import_module(f"plugins.dji.{model}.aircraft.contract_v4")
        parser_version = import_module(f"plugins.dji.{model}.aircraft.records").PARSER_VERSION
    from plugins.dji.evidence.runner import AircraftRunResult
    from uuid import UUID

    case.require_open()
    case.activate()
    if (target.case_id != case.case_id or target.evidence_db_path.resolve() !=
            (case.evidence_dir / target.evidence_db_path.name).resolve()):
        raise ValueError("DJI processing input must belong to the active case")
    db_path = Path(common_db_path).resolve()
    if db_path != (case.case_dir / "common.sqlite3").resolve():
        raise ValueError("Processing jobs use the active case common.sqlite3")
    request = {"contract": "cerberus.processing-job.v1", "case_id": str(case.case_id),
               "targets": [{"input_id": str(target.files[0].input_source_id),
                            "target_id": str(target.target_id),
                            "fingerprint": target.target_fingerprint,
                            "profile": target.profile_key, "revision": target.profile_version,
                            "parser_version": parser_version,
                            "mapping_version": contract.MAPPING_VERSION,
                            "normalization_version": contract.NORMALIZATION_VERSION,
                            "members": sorted((str(f.file_entry_id),f.role,f.content_hash_snapshot,f.required)
                                              for f in target.files)}],
               "settings": settings or {}}
    job = {"request": request, "job_key": jobs.digest(request),
           "scope_key": jobs.digest([str(case.case_id), [(request["targets"][0]["input_id"],
                                                        str(target.target_id))]])}
    # Completion reads never acquire a writer lock or initialize a schema.
    if db_path.exists():
        with closing(sqlite3.connect(db_path.as_uri()+"?mode=ro",uri=True)) as db:
            value = jobs.completed(db, job)
        if value is not None:
            return AircraftRunResult(target.target_id, UUID(value["parse_run_id"]), model,
                                     value["source_records"], Path(value["jsonl_path"]),db_path,True)
    with closing(open_common_database(db_path,case_ref=case.case_id.bytes,schema_version=5)):
        pass
    job["execution_id"] = jobs.begin_attempt(case, job)
    token = CURRENT.set(job)
    try:
        result = execute()
    except BaseException as error:
        jobs.finish_attempt(case, job, "INTERRUPTED" if isinstance(error,(KeyboardInterrupt,GeneratorExit))
                            else "FAILED", {"error": type(error).__name__})
        raise
    else:
        jobs.finish_attempt(case, job, "FAILED")
        return result
    finally:
        CURRENT.reset(token)
