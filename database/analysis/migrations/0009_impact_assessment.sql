-- The measured relation of the two clocks of a linked pair, and assessments that weigh evidence for and against a
-- rule and put the observations of a linked session beside those of the other (spec 11, steps 3 and 10, issue #196).
-- The rules are in docs/contracts/analysis-assessments.md.
--   session_link.clock_relation   how the clock of the aircraft session and the clock of the device session of a
--                                 linked pair correspond, as measured: aircraft time = device time + a shift, the
--                                 error of that shift, the clocks it holds between, the times it was measured over
--                                 and the records it rests on; or why it could not be measured. NULL for a pair
--                                 that is not linked. offset_s is kept as the steps before read it
--   assessment.status             not_met is added: the rule was applied, nothing it requires is missing, and its
--                                 conditions are not met. detail names the conditions that are not met and the
--                                 evidence against. A rule that has nothing to be applied to has no row, as before
--   assessment_evidence.bearing   what the observation does for the rule: supports, opposes, or context (it is
--                                 named and decides nothing). NULL in a rule that weighs nothing
--   assessment_evidence.link_id   the observation is of the other session of this linked pair. Its from_at and
--                                 to_at are on its own clock; shift_s moves them onto the clock of the assessment
--                                 and time_error_s is the error of that, from session_link.clock_relation

-- Runs only on user_version 8.
CREATE TEMP TABLE migration_guard (user_version INTEGER CHECK (user_version = 8));
INSERT INTO migration_guard SELECT user_version FROM pragma_user_version;
DROP TABLE migration_guard;

BEGIN IMMEDIATE;

ALTER TABLE session_link ADD COLUMN clock_relation TEXT
    CHECK (clock_relation IS NULL OR (json_valid(clock_relation) AND json_type(clock_relation) = 'object'));

CREATE TABLE new_assessment_evidence (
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
    bearing         TEXT CHECK (bearing IN ('supports', 'opposes', 'context')),
    link_id         INTEGER REFERENCES session_link (link_id),
    shift_s         REAL,
    time_error_s    REAL CHECK (time_error_s >= 0),
    PRIMARY KEY (assessment_id, seq),
    CHECK ((kind = 'state_interval') = (event_id IS NOT NULL)),
    CHECK ((kind = 'control_input_part') = (part_id IS NOT NULL)),
    CHECK ((kind = 'warning_interval') = (interval_id IS NOT NULL)),
    CHECK ((kind = 'measurement_series') = (series_id IS NOT NULL)),
    CHECK ((link_id IS NULL) = (shift_s IS NULL)),
    CHECK ((link_id IS NULL) = (time_error_s IS NULL))
) STRICT, WITHOUT ROWID;

INSERT INTO new_assessment_evidence (assessment_id, seq, role, kind, event_id, part_id, interval_id, series_id,
                                     record_id, until_record_id, from_at, to_at, detail)
SELECT assessment_id, seq, role, kind, event_id, part_id, interval_id, series_id, record_id, until_record_id,
       from_at, to_at, detail
FROM assessment_evidence;

DROP TABLE assessment_evidence;

CREATE TABLE new_assessment (
    assessment_id        INTEGER PRIMARY KEY,
    analysis_run_id      INTEGER NOT NULL REFERENCES analysis_run (analysis_run_id),
    session_id           INTEGER NOT NULL REFERENCES flight_session (session_id),
    rule_id              TEXT NOT NULL,
    rule_version         TEXT NOT NULL,
    parameters           TEXT NOT NULL CHECK (json_valid(parameters) AND json_type(parameters) = 'object'),
    status               TEXT NOT NULL CHECK (status IN ('observed', 'candidate', 'not_met', 'insufficient')),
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

INSERT INTO new_assessment
SELECT assessment_id, analysis_run_id, session_id, rule_id, rule_version, parameters, status, record_id,
       until_record_id, timeline, clock, from_at, to_at, missing_requirements, limits, detail
FROM assessment;

DROP TABLE assessment;
ALTER TABLE new_assessment RENAME TO assessment;
ALTER TABLE new_assessment_evidence RENAME TO assessment_evidence;

CREATE INDEX ix_assessment_session ON assessment (session_id, rule_id);

CREATE TRIGGER trg_assessment_same_run
BEFORE INSERT ON assessment
BEGIN
    SELECT RAISE(ABORT, 'an assessment must lie in the analysis run of its session')
    WHERE (SELECT analysis_run_id FROM flight_session WHERE session_id = NEW.session_id) IS NOT NEW.analysis_run_id
       OR (SELECT analysis_run_id FROM norm_record WHERE record_id = NEW.record_id) IS NOT NEW.analysis_run_id
       OR (SELECT analysis_run_id FROM norm_record WHERE record_id = NEW.until_record_id) IS NOT NEW.analysis_run_id;
END;

CREATE TRIGGER trg_assessment_evidence_same_run
BEFORE INSERT ON assessment_evidence
BEGIN
    SELECT RAISE(ABORT, 'evidence must lie in the analysis run of its assessment')
    WHERE (SELECT analysis_run_id FROM norm_record WHERE record_id = NEW.record_id)
       IS NOT (SELECT analysis_run_id FROM assessment WHERE assessment_id = NEW.assessment_id)
       OR (SELECT analysis_run_id FROM norm_record WHERE record_id = NEW.until_record_id)
       IS NOT (SELECT analysis_run_id FROM assessment WHERE assessment_id = NEW.assessment_id);
END;

-- evidence of another session comes through a linked pair that the session of the assessment is part of
CREATE TRIGGER trg_assessment_evidence_link
BEFORE INSERT ON assessment_evidence
WHEN NEW.link_id IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'evidence through a link must be of a linked pair of the session of its assessment')
    WHERE NOT EXISTS (
        SELECT 1 FROM session_link l JOIN assessment a ON a.assessment_id = NEW.assessment_id
        WHERE l.link_id = NEW.link_id AND l.state = 'linked'
          AND a.session_id IN (l.aircraft_session_id, l.device_session_id));
END;

PRAGMA user_version = 9;
COMMIT;
