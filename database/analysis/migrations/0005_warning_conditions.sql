-- Warning conditions (spec 11, step 4, issue #140). A plugin may say what it found when it held a definition of an
-- active warning code against the values of the same record (COMMON warning_bits.conditions, spec 9.6). The
-- observation keeps that in event.reference; in an interval, each definition of the code is followed record by
-- record and kept as condition stretches, so that one record's result is never taken for the whole interval.
--   warning_condition   records in a row of one interval with one result of one method for one definition of its
--                       code: satisfied, not_satisfied, unknown, or not_assessed for records without a result.
--                       satisfied is a reading of the record's values by the plugin's method, not a warning an app
--                       showed or spoke.

-- Runs only on user_version 4.
CREATE TEMP TABLE migration_guard (user_version INTEGER CHECK (user_version = 4));
INSERT INTO migration_guard SELECT user_version FROM pragma_user_version;
DROP TABLE migration_guard;

BEGIN IMMEDIATE;

CREATE TABLE warning_condition (
    condition_id    INTEGER PRIMARY KEY,
    interval_id     INTEGER NOT NULL REFERENCES warning_interval (interval_id),
    definition      INTEGER NOT NULL CHECK (definition >= 0),
    result          TEXT NOT NULL CHECK (result IN ('satisfied', 'not_satisfied', 'unknown', 'not_assessed')),
    method          TEXT CHECK ((method IS NULL) = (result = 'not_assessed')),
    record_id       INTEGER NOT NULL REFERENCES norm_record (record_id),
    until_record_id INTEGER NOT NULL REFERENCES norm_record (record_id),
    records         INTEGER NOT NULL CHECK (records >= 1)
) STRICT;

CREATE INDEX ix_warning_condition_interval ON warning_condition (interval_id);

CREATE TRIGGER trg_warning_condition_same_run
BEFORE INSERT ON warning_condition
BEGIN
    SELECT RAISE(ABORT, 'a warning condition must lie in the analysis run of its interval')
    WHERE (SELECT analysis_run_id FROM norm_record WHERE record_id = NEW.until_record_id)
       <> (SELECT analysis_run_id FROM norm_record WHERE record_id = NEW.record_id)
       OR (SELECT n.analysis_run_id FROM warning_interval w JOIN norm_record n ON n.record_id = w.record_id
           WHERE w.interval_id = NEW.interval_id)
       <> (SELECT analysis_run_id FROM norm_record WHERE record_id = NEW.record_id);
END;

PRAGMA user_version = 5;
COMMIT;
