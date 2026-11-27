-- FIMI job history for Common v5. No manufacturer value columns are added.
CREATE TABLE IF NOT EXISTS fimi_processing_job (
 job_key TEXT PRIMARY KEY,
 case_ref BLOB NOT NULL CHECK(length(case_ref)=16),
 scope_key TEXT NOT NULL,
 request_json TEXT NOT NULL CHECK(json_valid(request_json)),
 state TEXT NOT NULL CHECK(state IN ('COMPLETE','PARTIAL','SUPERSEDED')),
 result_json TEXT NOT NULL CHECK(json_valid(result_json)),
 updated_at TEXT NOT NULL
) STRICT;
CREATE INDEX IF NOT EXISTS ix_fimi_job_scope ON fimi_processing_job(scope_key,state);
CREATE TABLE IF NOT EXISTS fimi_processing_job_run (
 job_key TEXT NOT NULL REFERENCES fimi_processing_job(job_key),
 common_run_id TEXT NOT NULL REFERENCES common_run(common_run_id),
 PRIMARY KEY(job_key,common_run_id)
) STRICT;
CREATE TABLE IF NOT EXISTS fimi_processing_history (
 attempt_id TEXT PRIMARY KEY,
 job_key TEXT NOT NULL,
 state TEXT NOT NULL,
 detail_json TEXT NOT NULL CHECK(json_valid(detail_json)),
 recorded_at TEXT NOT NULL
) STRICT;
CREATE VIEW IF NOT EXISTS fimi_processing_attempt_status AS
 SELECT start.attempt_id AS execution_id, start.job_key, start.recorded_at AS started_at,
   COALESCE((SELECT finish.state FROM fimi_processing_history finish
     WHERE finish.state <> 'RUNNING' AND json_extract(finish.detail_json,'$.execution_id')=start.attempt_id
     ORDER BY finish.recorded_at DESC,finish.attempt_id DESC LIMIT 1),'RUNNING') AS state,
   (SELECT finish.recorded_at FROM fimi_processing_history finish
     WHERE finish.state <> 'RUNNING' AND json_extract(finish.detail_json,'$.execution_id')=start.attempt_id
     ORDER BY finish.recorded_at DESC,finish.attempt_id DESC LIMIT 1) AS finished_at,
   json_extract(start.detail_json,'$.normalization_run_id') AS normalization_run_id
 FROM fimi_processing_history start WHERE start.state='RUNNING';
