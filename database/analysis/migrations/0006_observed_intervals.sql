-- Observed state intervals, the raw values of the control axes and the flow of a session (spec 11, steps 4 and 8,
-- issue #167). They keep what the records show, with or without a request: none of them is a request, an execution
-- or an action, and the chains and verdicts of the action table are made as before.
--   state_interval      the records in a row of one stream that hold the value of a state event: the last record
--                       of the value, how many records hold it, the longest silence between two of them, the event
--                       the next record of the stream opens and how the interval ended. to_at is the last
--                       observation of the value, not the time it ended; the change lies between to_at and next_at
--   control_input_axis  the raw values of one control axis over a stretch of control input, as COMMON holds them.
--                       COMMON names no neutral position, unit or direction of an axis, so no deflection is read
--                       and activity is undetermined
--   session_flow        what the records of a session show in time order on one timeline: its events, warning
--                       intervals, track segments and boundaries, and for a linked pair with a clock offset the
--                       items of the device session placed on the aircraft clock. Times of two timelines are never
--                       put in one order

-- Runs only on user_version 5.
CREATE TEMP TABLE migration_guard (user_version INTEGER CHECK (user_version = 5));
INSERT INTO migration_guard SELECT user_version FROM pragma_user_version;
DROP TABLE migration_guard;

BEGIN IMMEDIATE;

CREATE TABLE state_interval (
    event_id        INTEGER PRIMARY KEY REFERENCES event (event_id),
    until_record_id INTEGER NOT NULL REFERENCES norm_record (record_id),
    next_event_id   INTEGER REFERENCES event (event_id),
    records         INTEGER NOT NULL CHECK (records >= 1),
    repeated_times  INTEGER NOT NULL CHECK (repeated_times >= 0 AND repeated_times < records),
    widest_step_s   REAL NOT NULL CHECK (widest_step_s >= 0),
    ended_by        TEXT NOT NULL CHECK (ended_by IN ('changed', 'asked_again', 'gap', 'reset', 'stream_end')),
    timeline        TEXT NOT NULL,
    clock           TEXT,
    from_at         REAL NOT NULL,
    to_at           REAL NOT NULL CHECK (to_at >= from_at),
    next_at         REAL CHECK (next_at IS NULL OR next_at >= to_at),
    CHECK ((next_event_id IS NULL) = (ended_by = 'stream_end')),
    CHECK ((next_event_id IS NULL) = (next_at IS NULL))
) STRICT;

CREATE INDEX ix_state_interval_next ON state_interval (next_event_id);

CREATE TRIGGER trg_state_interval_event
BEFORE INSERT ON state_interval
BEGIN
    SELECT RAISE(ABORT, 'a state interval belongs to a state_change event')
    WHERE (SELECT event_type FROM event WHERE event_id = NEW.event_id) IS NOT 'state_change'
       OR (NEW.next_event_id IS NOT NULL
           AND (SELECT event_type FROM event WHERE event_id = NEW.next_event_id) IS NOT 'state_change');
    SELECT RAISE(ABORT, 'until_record_id must belong to the same analysis run')
    WHERE (SELECT analysis_run_id FROM norm_record WHERE record_id = NEW.until_record_id)
       IS NOT (SELECT n.analysis_run_id FROM event e JOIN norm_record n ON n.record_id = e.record_id
               WHERE e.event_id = NEW.event_id);
END;

CREATE TABLE control_input_axis (
    event_id        INTEGER NOT NULL REFERENCES event (event_id),
    axis            TEXT NOT NULL CHECK (axis IN ('aileron', 'elevator', 'throttle', 'rudder')),
    records         INTEGER NOT NULL CHECK (records >= 1),
    repeated_times  INTEGER NOT NULL CHECK (repeated_times >= 0 AND repeated_times < records),
    min_value       REAL NOT NULL,
    max_value       REAL NOT NULL CHECK (max_value >= min_value),
    first_value     REAL NOT NULL,
    last_value      REAL NOT NULL,
    distinct_values INTEGER NOT NULL CHECK (distinct_values >= 1 AND distinct_values <= records),
    changes         INTEGER NOT NULL CHECK (changes >= 0 AND changes < records),
    activity        TEXT NOT NULL CHECK (activity = 'undetermined'),
    PRIMARY KEY (event_id, axis)
) STRICT;

CREATE TRIGGER trg_control_input_axis_event
BEFORE INSERT ON control_input_axis
BEGIN
    SELECT RAISE(ABORT, 'a control axis belongs to a control_input event')
    WHERE (SELECT event_type FROM event WHERE event_id = NEW.event_id) IS NOT 'control_input';
END;

CREATE TABLE session_flow (
    flow_id         INTEGER PRIMARY KEY,
    session_id      INTEGER NOT NULL REFERENCES flight_session (session_id),
    timeline        TEXT NOT NULL,
    seq             INTEGER NOT NULL CHECK (seq >= 0),
    from_at         REAL NOT NULL,
    to_at           REAL NOT NULL CHECK (to_at >= from_at),
    kind            TEXT NOT NULL CHECK (kind IN ('event', 'warning_interval', 'track_segment', 'boundary')),
    item            TEXT NOT NULL,
    event_id        INTEGER REFERENCES event (event_id),
    interval_id     INTEGER REFERENCES warning_interval (interval_id),
    record_id       INTEGER NOT NULL REFERENCES norm_record (record_id),
    until_record_id INTEGER NOT NULL REFERENCES norm_record (record_id),
    reading         TEXT NOT NULL CHECK (reading IN ('confirmed', 'reference', 'unknown')),
    placed_by       TEXT NOT NULL CHECK (placed_by IN ('own_clock', 'link_offset')),
    link_id         INTEGER REFERENCES session_link (link_id),
    shift_s         REAL NOT NULL,
    time_error_s    REAL CHECK (time_error_s IS NULL OR time_error_s >= 0),
    clock           TEXT,
    detail          TEXT CHECK (detail IS NULL OR (json_valid(detail) AND json_type(detail) = 'object')),
    UNIQUE (session_id, timeline, seq),
    CHECK ((kind = 'event') = (event_id IS NOT NULL)),
    CHECK ((kind = 'warning_interval') = (interval_id IS NOT NULL)),
    CHECK ((placed_by = 'link_offset') = (link_id IS NOT NULL)),
    CHECK (placed_by = 'link_offset' OR (shift_s = 0 AND time_error_s = 0))
) STRICT;

CREATE INDEX ix_session_flow_event ON session_flow (event_id);
CREATE INDEX ix_session_flow_record ON session_flow (record_id);

CREATE TRIGGER trg_session_flow_same_run
BEFORE INSERT ON session_flow
BEGIN
    SELECT RAISE(ABORT, 'a flow item must lie in the analysis run of its session')
    WHERE (SELECT analysis_run_id FROM norm_record WHERE record_id = NEW.record_id)
       IS NOT (SELECT analysis_run_id FROM flight_session WHERE session_id = NEW.session_id)
       OR (SELECT analysis_run_id FROM norm_record WHERE record_id = NEW.until_record_id)
       IS NOT (SELECT analysis_run_id FROM flight_session WHERE session_id = NEW.session_id);
    SELECT RAISE(ABORT, 'a flow item placed by a link belongs to the aircraft session of that link')
    WHERE NEW.link_id IS NOT NULL
      AND (SELECT aircraft_session_id FROM session_link WHERE link_id = NEW.link_id) IS NOT NEW.session_id;
END;

PRAGMA user_version = 6;
COMMIT;
