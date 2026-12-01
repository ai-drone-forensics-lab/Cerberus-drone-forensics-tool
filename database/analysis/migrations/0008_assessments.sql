-- What the observations of a session establish together under a rule, and what they cannot (spec 11, step 10, issue
-- #179). The rules are in docs/contracts/analysis-assessments.md. No request, execution or action is made of an
-- assessment, and the tables of the earlier steps are made as before.
--   assessment            one evaluation of one rule in one session.
--                           observed      a flow of observations the records establish
--                           candidate     the conditions of a rule for an event are met; the event is not confirmed
--                           insufficient  the rule could not be applied: missing_requirements names what is missing
--                         A rule that is not met has no row. limits names what the assessment does not say
--   assessment_evidence   the observations an assessment rests on: rows of the earlier steps (a state interval, a
--                         part of control input, a warning interval, a measurement series, a boundary record), each
--                         with its role in the rule and what of it lies in the assessment

-- Runs only on user_version 7.
CREATE TEMP TABLE migration_guard (user_version INTEGER CHECK (user_version = 7));
INSERT INTO migration_guard SELECT user_version FROM pragma_user_version;
DROP TABLE migration_guard;

BEGIN IMMEDIATE;

CREATE TABLE assessment (
    assessment_id        INTEGER PRIMARY KEY,
    analysis_run_id      INTEGER NOT NULL REFERENCES analysis_run (analysis_run_id),
    session_id           INTEGER NOT NULL REFERENCES flight_session (session_id),
    rule_id              TEXT NOT NULL,
    rule_version         TEXT NOT NULL,
    parameters           TEXT NOT NULL CHECK (json_valid(parameters) AND json_type(parameters) = 'object'),
    status               TEXT NOT NULL CHECK (status IN ('observed', 'candidate', 'insufficient')),
    record_id            INTEGER NOT NULL REFERENCES norm_record (record_id),
    until_record_id      INTEGER NOT NULL REFERENCES norm_record (record_id),
    timeline             TEXT NOT NULL,
    clock                TEXT,
    from_at              REAL NOT NULL,
    to_at                REAL NOT NULL CHECK (to_at >= from_at),
    missing_requirements TEXT NOT NULL
                         CHECK (json_valid(missing_requirements) AND json_type(missing_requirements) = 'array'),
    limits               TEXT NOT NULL CHECK (json_valid(limits) AND json_type(limits) = 'array'),
    detail               TEXT NOT NULL CHECK (json_valid(detail) AND json_type(detail) = 'object'),
    CHECK ((status = 'insufficient') = (json_array_length(missing_requirements) > 0))
) STRICT;

CREATE INDEX ix_assessment_session ON assessment (session_id, rule_id);

CREATE TRIGGER trg_assessment_same_run
BEFORE INSERT ON assessment
BEGIN
    SELECT RAISE(ABORT, 'an assessment must lie in the analysis run of its session')
    WHERE (SELECT analysis_run_id FROM flight_session WHERE session_id = NEW.session_id) IS NOT NEW.analysis_run_id
       OR (SELECT analysis_run_id FROM norm_record WHERE record_id = NEW.record_id) IS NOT NEW.analysis_run_id
       OR (SELECT analysis_run_id FROM norm_record WHERE record_id = NEW.until_record_id) IS NOT NEW.analysis_run_id;
END;

CREATE TABLE assessment_evidence (
    assessment_id   INTEGER NOT NULL REFERENCES assessment (assessment_id),
    seq             INTEGER NOT NULL CHECK (seq >= 0),
    role            TEXT NOT NULL,
    kind            TEXT NOT NULL CHECK (kind IN ('state_interval', 'control_input_part', 'warning_interval',
                                                  'measurement_series', 'boundary')),
    event_id        INTEGER REFERENCES event (event_id),
    part_id         INTEGER REFERENCES control_input_part (part_id),
    interval_id     INTEGER REFERENCES warning_interval (interval_id),
    series_id       INTEGER REFERENCES measurement_series (series_id),
    record_id       INTEGER NOT NULL REFERENCES norm_record (record_id),
    until_record_id INTEGER NOT NULL REFERENCES norm_record (record_id),
    from_at         REAL NOT NULL,
    to_at           REAL NOT NULL CHECK (to_at >= from_at),
    detail          TEXT CHECK (detail IS NULL OR (json_valid(detail) AND json_type(detail) = 'object')),
    PRIMARY KEY (assessment_id, seq),
    CHECK ((kind = 'state_interval') = (event_id IS NOT NULL)),
    CHECK ((kind = 'control_input_part') = (part_id IS NOT NULL)),
    CHECK ((kind = 'warning_interval') = (interval_id IS NOT NULL)),
    CHECK ((kind = 'measurement_series') = (series_id IS NOT NULL))
) STRICT, WITHOUT ROWID;

CREATE TRIGGER trg_assessment_evidence_same_run
BEFORE INSERT ON assessment_evidence
BEGIN
    SELECT RAISE(ABORT, 'evidence must lie in the analysis run of its assessment')
    WHERE (SELECT analysis_run_id FROM norm_record WHERE record_id = NEW.record_id)
       IS NOT (SELECT analysis_run_id FROM assessment WHERE assessment_id = NEW.assessment_id);
END;

PRAGMA user_version = 8;
COMMIT;
