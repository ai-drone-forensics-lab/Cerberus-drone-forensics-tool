-- Code meanings, warning intervals and the overlaps of state, control input and warning stretches (spec 11, step 4,
-- issue #134). The meaning of a reported code comes from a codebook a plugin names in COMMON quality_json, under
-- the common keys of spec 9.6 (code_meaning, warning_bits); the engine checks it against the COMMON value and keeps
-- it beside that value. It is the meaning of a code in that codebook, not a fact the engine confirmed, a request, an
-- execution or an actor, so event.meaning keeps its reading (confirmed only where COMMON itself fixes it).
--   event.reference        the codebook entry of the value of a state event (codebook, scope, code, label, basis,
--                          enum, evidence) or, for a warning observation, the codes it holds active
--   warning_interval       one stretch of one active warning code in one stream: its first and last record, the
--                          records in between, how it ended and the codebook definitions of the code
--   event_overlap          the time a state event shares with a control input stretch or a warning interval of the
--                          same source on one timeline; a shared time, no cause

-- Runs only on user_version 3.
CREATE TEMP TABLE migration_guard (user_version INTEGER CHECK (user_version = 3));
INSERT INTO migration_guard SELECT user_version FROM pragma_user_version;
DROP TABLE migration_guard;

BEGIN IMMEDIATE;

ALTER TABLE event ADD COLUMN reference TEXT
    CHECK (reference IS NULL OR (json_valid(reference) AND json_type(reference) = 'object'));

CREATE TABLE warning_interval (
    interval_id     INTEGER PRIMARY KEY,
    record_id       INTEGER NOT NULL REFERENCES norm_record (record_id),
    until_record_id INTEGER NOT NULL REFERENCES norm_record (record_id),
    code            TEXT NOT NULL,
    records         INTEGER NOT NULL CHECK (records >= 1),
    ended_by        TEXT NOT NULL CHECK (ended_by IN ('cleared', 'gap', 'reset', 'unread', 'stream_end')),
    reference       TEXT NOT NULL CHECK (json_valid(reference) AND json_type(reference) = 'object')
) STRICT;

CREATE INDEX ix_warning_interval_record ON warning_interval (record_id);

CREATE TRIGGER trg_warning_interval_same_run
BEFORE INSERT ON warning_interval
BEGIN
    SELECT RAISE(ABORT, 'until_record_id must belong to the same analysis run')
    WHERE (SELECT analysis_run_id FROM norm_record WHERE record_id = NEW.until_record_id)
       <> (SELECT analysis_run_id FROM norm_record WHERE record_id = NEW.record_id);
END;

CREATE TABLE event_overlap (
    event_id   INTEGER NOT NULL REFERENCES event (event_id),
    other_kind TEXT NOT NULL CHECK (other_kind IN ('control_input', 'warning')),
    other_id   INTEGER NOT NULL,
    timeline   TEXT NOT NULL,
    from_at    REAL NOT NULL,
    to_at      REAL NOT NULL CHECK (to_at >= from_at),
    PRIMARY KEY (event_id, other_kind, other_id)
) STRICT;

PRAGMA user_version = 4;
COMMIT;
