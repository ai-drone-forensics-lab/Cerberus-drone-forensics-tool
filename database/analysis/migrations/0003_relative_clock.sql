-- Seconds on a relative clock (spec 11, step 1). A record without a UTC time may hold seconds on a counter of its
-- source (COMMON value_basis.time_basis 'relative'). They are kept apart from the UTC columns, with the clock
-- stretch they belong to; seconds of two stretches are never compared.
--   norm_record.rel_s, rel_clock          the seconds and the clock stretch of the record
--   flight_session.rel_clock, rel_start_s, rel_end_s
--                                         the span of a session that has no UTC span, on one clock stretch
--   session_link.time_relation            how a session without a UTC span was compared, by side: the relation
--                                         of its clock stretch to UTC (records, seconds covered, residual), or
--                                         status unconfirmed; NULL when both sessions are on UTC
-- No UTC is made of a relative second: start_utc_s, end_utc_s and utc_s stay NULL when COMMON has no UTC, and
-- offset_s stays the offset between two UTC clocks.

-- Runs only on user_version 2.
CREATE TEMP TABLE migration_guard (user_version INTEGER CHECK (user_version = 2));
INSERT INTO migration_guard SELECT user_version FROM pragma_user_version;
DROP TABLE migration_guard;

BEGIN IMMEDIATE;

ALTER TABLE norm_record ADD COLUMN rel_s REAL;
ALTER TABLE norm_record ADD COLUMN rel_clock TEXT CHECK ((rel_clock IS NULL) = (rel_s IS NULL));

ALTER TABLE flight_session ADD COLUMN rel_clock TEXT;
ALTER TABLE flight_session ADD COLUMN rel_start_s REAL CHECK (rel_start_s IS NULL OR rel_clock IS NOT NULL);
ALTER TABLE flight_session ADD COLUMN rel_end_s REAL CHECK (rel_end_s IS NULL OR rel_clock IS NOT NULL);

ALTER TABLE session_link ADD COLUMN time_relation TEXT
    CHECK (time_relation IS NULL OR (json_valid(time_relation) AND json_type(time_relation) = 'object'));

PRAGMA user_version = 3;
COMMIT;
