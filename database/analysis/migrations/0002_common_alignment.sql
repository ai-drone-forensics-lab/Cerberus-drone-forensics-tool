-- Align with the COMMON DB.
-- source_type follows COMMON source_record.platform and is NULL when the platform is unconfirmed.
-- The takeoff origin is applied in normalization, so norm_record keeps the COMMON values and points at
-- their COMMON value_basis rows (pos_basis_ref, height_basis_ref) instead of choosing its own height_origin.
-- Existing height_origin values are dropped.

-- Runs only on user_version 1. A second run would clear pos_basis_ref and height_basis_ref.
CREATE TEMP TABLE migration_guard (user_version INTEGER CHECK (user_version = 1));
INSERT INTO migration_guard SELECT user_version FROM pragma_user_version;
DROP TABLE migration_guard;

-- Rebuilds time_basis, flight_session and norm_record with foreign keys off. PRAGMA foreign_key_check lists rows
-- that break a foreign key, and stops the script when a foreign key no longer matches its parent table.
PRAGMA foreign_keys = OFF;
BEGIN IMMEDIATE;

-- Triggers on other tables read the rebuilt tables, so they are recreated after the rebuild.
DROP TRIGGER trg_session_link_sessions;
DROP TRIGGER trg_action_same_run;
DROP TRIGGER trg_action_same_run_update;
DROP TRIGGER trg_event_same_run;
DROP TRIGGER trg_event_same_run_update;

CREATE TABLE new_time_basis (
    basis_id         INTEGER PRIMARY KEY,
    analysis_run_id  INTEGER NOT NULL REFERENCES analysis_run (analysis_run_id),
    basis_kind       TEXT NOT NULL CHECK (basis_kind IN ('power_on', 'clock_align')),
    method           TEXT NOT NULL,
    source_type      TEXT CHECK (source_type IN ('aircraft', 'android', 'ios')),
    evidence_file_id BLOB CHECK (length(evidence_file_id) = 16),
    ref_raw          TEXT,
    ref_utc_s        REAL,
    rate             REAL,
    offset_s         REAL,
    basis_records    TEXT CHECK (basis_records IS NULL OR (json_valid(basis_records) AND json_type(basis_records) = 'array')),
    UNIQUE (analysis_run_id, basis_id),
    CHECK (offset_s IS NULL OR basis_kind = 'clock_align')
) STRICT;

INSERT INTO new_time_basis (
    basis_id, analysis_run_id, basis_kind, method, source_type, evidence_file_id,
    ref_raw, ref_utc_s, rate, offset_s, basis_records)
SELECT
    basis_id, analysis_run_id, basis_kind, method, source_type, evidence_file_id,
    ref_raw, ref_utc_s, rate, offset_s, basis_records
FROM time_basis;

DROP TABLE time_basis;
ALTER TABLE new_time_basis RENAME TO time_basis;

CREATE TABLE new_flight_session (
    session_id        INTEGER PRIMARY KEY,
    analysis_run_id   INTEGER NOT NULL REFERENCES analysis_run (analysis_run_id),
    model             TEXT,
    source_type       TEXT CHECK (source_type IN ('aircraft', 'android', 'ios')),
    acquisition       TEXT CHECK (acquisition IN ('both', 'aircraft_only', 'device_only')),
    group_key         TEXT,
    start_utc_s       REAL,
    end_utc_s         REAL,
    start_raw         TEXT,
    end_raw           TEXT,
    duration_s        REAL CHECK (duration_s >= 0),
    boundary          TEXT CHECK (boundary IS NULL OR json_valid(boundary)),
    time_status       TEXT NOT NULL CHECK (time_status IN ('confirmed', 'unconfirmed')),
    track_pos_kind    TEXT CHECK (track_pos_kind IN ('gnss', 'vio')),
    takeoff_record_id INTEGER,
    landing_record_id INTEGER,
    lon_scale         REAL,
    bounds            TEXT CHECK (bounds IS NULL OR json_valid(bounds)),
    UNIQUE (analysis_run_id, session_id),
    FOREIGN KEY (analysis_run_id, takeoff_record_id) REFERENCES norm_record (analysis_run_id, record_id),
    FOREIGN KEY (analysis_run_id, landing_record_id) REFERENCES norm_record (analysis_run_id, record_id)
) STRICT;

INSERT INTO new_flight_session (
    session_id, analysis_run_id, model, source_type, acquisition, group_key, start_utc_s, end_utc_s,
    start_raw, end_raw, duration_s, boundary, time_status, track_pos_kind, takeoff_record_id,
    landing_record_id, lon_scale, bounds)
SELECT
    session_id, analysis_run_id, model, source_type, acquisition, group_key, start_utc_s, end_utc_s,
    start_raw, end_raw, duration_s, boundary, time_status, track_pos_kind, takeoff_record_id,
    landing_record_id, lon_scale, bounds
FROM flight_session;

DROP TABLE flight_session;
ALTER TABLE new_flight_session RENAME TO flight_session;

-- pos_basis_ref and height_basis_ref point to COMMON value_basis.basis_id (TEXT). No FKs across DBs.
CREATE TABLE new_norm_record (
    record_id        INTEGER PRIMARY KEY,
    analysis_run_id  INTEGER NOT NULL REFERENCES analysis_run (analysis_run_id),
    source_record_id TEXT NOT NULL,
    source_type      TEXT CHECK (source_type IN ('aircraft', 'android', 'ios')),
    session_id       INTEGER,
    source_order     INTEGER CHECK (source_order >= 0),
    utc_s            REAL,
    end_utc_s        REAL,
    basis_id         INTEGER,
    time_status      TEXT NOT NULL CHECK (time_status IN ('confirmed', 'unconfirmed')),
    pos_kind         TEXT CHECK (pos_kind IN ('gnss', 'vio')),
    lat              REAL CHECK (lat BETWEEN -90 AND 90),
    lon              REAL CHECK (lon BETWEEN -180 AND 180),
    x_m              REAL,
    y_m              REAL,
    pos_basis_ref    TEXT,
    alt_m            REAL,
    alt_record_id    INTEGER,
    height_ref       TEXT CHECK (height_ref IN ('msl', 'relative', 'local', 'unknown')),
    height_basis_ref TEXT,
    pos_status       TEXT CHECK (pos_status IN ('valid', 'zero_coord', 'out_of_range', 'gps_invalid', 'axis_unknown')),
    segment_no       INTEGER CHECK (segment_no >= 0),
    break_before     TEXT CHECK (break_before IN ('missing', 'time_reverse', 'gap', 'reset')),
    UNIQUE (analysis_run_id, source_record_id),
    UNIQUE (analysis_run_id, record_id),
    FOREIGN KEY (analysis_run_id, session_id) REFERENCES flight_session (analysis_run_id, session_id),
    FOREIGN KEY (analysis_run_id, basis_id) REFERENCES time_basis (analysis_run_id, basis_id),
    FOREIGN KEY (analysis_run_id, alt_record_id) REFERENCES norm_record (analysis_run_id, record_id),
    CHECK ((lat IS NULL) = (lon IS NULL)),
    CHECK (alt_record_id <> record_id),
    CHECK (pos_kind IS NOT NULL OR (lat IS NULL AND x_m IS NULL AND y_m IS NULL))
) STRICT;

INSERT INTO new_norm_record (
    record_id, analysis_run_id, source_record_id, source_type, session_id, source_order, utc_s, end_utc_s,
    basis_id, time_status, pos_kind, lat, lon, x_m, y_m, alt_m, alt_record_id, height_ref,
    pos_status, segment_no, break_before)
SELECT
    record_id, analysis_run_id, source_record_id, source_type, session_id, source_order, utc_s, end_utc_s,
    basis_id, time_status, pos_kind, lat, lon, x_m, y_m, alt_m, alt_record_id, height_ref,
    pos_status, segment_no, break_before
FROM norm_record;

DROP TABLE norm_record;
ALTER TABLE new_norm_record RENAME TO norm_record;

CREATE INDEX ix_norm_record_session ON norm_record (analysis_run_id, session_id);

CREATE TRIGGER trg_flight_session_fixed
BEFORE UPDATE OF analysis_run_id, source_type ON flight_session
WHEN NEW.analysis_run_id IS NOT OLD.analysis_run_id OR NEW.source_type IS NOT OLD.source_type
BEGIN
    SELECT RAISE(ABORT, 'flight_session.analysis_run_id and source_type are not changed');
END;

CREATE TRIGGER trg_norm_record_fixed
BEFORE UPDATE OF analysis_run_id ON norm_record
WHEN NEW.analysis_run_id IS NOT OLD.analysis_run_id
BEGIN
    SELECT RAISE(ABORT, 'norm_record.analysis_run_id is not changed');
END;

-- A session whose source_type is NULL is not linked.
CREATE TRIGGER trg_session_link_sessions
BEFORE INSERT ON session_link
BEGIN
    SELECT RAISE(ABORT, 'aircraft_session_id must be an aircraft session')
    WHERE (SELECT source_type FROM flight_session WHERE session_id = NEW.aircraft_session_id) IS NOT 'aircraft';
    SELECT RAISE(ABORT, 'device_session_id must be an android or ios session')
    WHERE coalesce((SELECT source_type FROM flight_session WHERE session_id = NEW.device_session_id) IN ('android', 'ios'), 0) = 0;
    SELECT RAISE(ABORT, 'linked sessions must belong to the same analysis run')
    WHERE (SELECT analysis_run_id FROM flight_session WHERE session_id = NEW.aircraft_session_id)
       <> (SELECT analysis_run_id FROM flight_session WHERE session_id = NEW.device_session_id);
END;

CREATE TRIGGER trg_action_same_run
BEFORE INSERT ON action
WHEN (SELECT s.analysis_run_id FROM session_link l JOIN flight_session s ON s.session_id = l.aircraft_session_id
      WHERE l.link_id = NEW.link_id)
  <> (SELECT analysis_run_id FROM flight_session WHERE session_id = NEW.session_id)
BEGIN
    SELECT RAISE(ABORT, 'link_id must belong to the same analysis run');
END;

CREATE TRIGGER trg_action_same_run_update
BEFORE UPDATE OF session_id, link_id ON action
BEGIN
    SELECT RAISE(ABORT, 'action.session_id is not changed')
    WHERE NEW.session_id IS NOT OLD.session_id;
    SELECT RAISE(ABORT, 'link_id must belong to the same analysis run')
    WHERE (SELECT s.analysis_run_id FROM session_link l JOIN flight_session s ON s.session_id = l.aircraft_session_id
           WHERE l.link_id = NEW.link_id)
       <> (SELECT analysis_run_id FROM flight_session WHERE session_id = NEW.session_id);
END;

CREATE TRIGGER trg_event_same_run
BEFORE INSERT ON event
BEGIN
    SELECT RAISE(ABORT, 'prev_record_id must belong to the same analysis run')
    WHERE (SELECT analysis_run_id FROM norm_record WHERE record_id = NEW.prev_record_id)
       <> (SELECT analysis_run_id FROM norm_record WHERE record_id = NEW.record_id);
    SELECT RAISE(ABORT, 'action_id must belong to the same analysis run')
    WHERE (SELECT s.analysis_run_id FROM action a JOIN flight_session s ON s.session_id = a.session_id
           WHERE a.action_id = NEW.action_id)
       <> (SELECT analysis_run_id FROM norm_record WHERE record_id = NEW.record_id);
END;

CREATE TRIGGER trg_event_same_run_update
BEFORE UPDATE OF record_id, prev_record_id, action_id ON event
BEGIN
    SELECT RAISE(ABORT, 'prev_record_id must belong to the same analysis run')
    WHERE (SELECT analysis_run_id FROM norm_record WHERE record_id = NEW.prev_record_id)
       <> (SELECT analysis_run_id FROM norm_record WHERE record_id = NEW.record_id);
    SELECT RAISE(ABORT, 'action_id must belong to the same analysis run')
    WHERE (SELECT s.analysis_run_id FROM action a JOIN flight_session s ON s.session_id = a.session_id
           WHERE a.action_id = NEW.action_id)
       <> (SELECT analysis_run_id FROM norm_record WHERE record_id = NEW.record_id);
END;

PRAGMA foreign_key_check;
PRAGMA user_version = 2;
COMMIT;
PRAGMA foreign_keys = ON;
