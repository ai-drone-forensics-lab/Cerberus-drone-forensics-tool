-- Optional processing metadata. Does not change Common value columns/user_version.
CREATE TABLE IF NOT EXISTS processing_job (
    job_key TEXT PRIMARY KEY,
    case_ref BLOB NOT NULL CHECK(length(case_ref)=16),
    scope_key TEXT NOT NULL,
    request_json TEXT NOT NULL CHECK(json_valid(request_json)),
    state TEXT NOT NULL CHECK(state IN ('COMPLETE','PARTIAL','SUPERSEDED')),
    result_json TEXT NOT NULL CHECK(json_valid(result_json)),
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS processing_job_run (
    job_key TEXT NOT NULL REFERENCES processing_job(job_key),
    common_run_id TEXT NOT NULL REFERENCES common_run(common_run_id),
    PRIMARY KEY(job_key,common_run_id)
);
CREATE TABLE IF NOT EXISTS processing_history (
    attempt_id TEXT PRIMARY KEY,
    job_key TEXT NOT NULL,
    state TEXT NOT NULL,
    detail_json TEXT NOT NULL CHECK(json_valid(detail_json)),
    occurred_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS processing_history_job ON processing_history(job_key);
CREATE INDEX IF NOT EXISTS processing_job_scope ON processing_job(scope_key);
