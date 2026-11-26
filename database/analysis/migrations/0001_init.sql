-- SQLite 3.37+ (STRICT). Enable foreign keys on every connection that opens the analysis DB.
-- source_record_id points to the common DB (TEXT), evidence_file_id to the evidence DB (16-byte UUID BLOB). No FKs across DBs.
PRAGMA foreign_keys = ON;
BEGIN IMMEDIATE;

CREATE TABLE analysis_run (
    analysis_run_id          INTEGER PRIMARY KEY,
    previous_analysis_run_id INTEGER REFERENCES analysis_run (analysis_run_id),
    started_utc_s            REAL NOT NULL,
    finished_utc_s           REAL,
    status                   TEXT NOT NULL CHECK (status IN ('running', 'done', 'failed', 'cancelled')),
    scope                    TEXT NOT NULL CHECK (json_valid(scope)),
    acquisition              TEXT CHECK (acquisition IS NULL OR json_valid(acquisition)),
    engine_version           TEXT NOT NULL,
    rule_versions            TEXT CHECK (rule_versions IS NULL OR json_valid(rule_versions)),
    common_db_sha256         TEXT CHECK (length(common_db_sha256) = 64 AND common_db_sha256 NOT GLOB '*[^0-9A-Fa-f]*'),
    CHECK (status <> 'running' OR finished_utc_s IS NULL),
    CHECK (previous_analysis_run_id <> analysis_run_id)
) STRICT;

CREATE TABLE time_basis (
    basis_id         INTEGER PRIMARY KEY,
    analysis_run_id  INTEGER NOT NULL REFERENCES analysis_run (analysis_run_id),
    basis_kind       TEXT NOT NULL CHECK (basis_kind IN ('power_on', 'clock_align')),
    method           TEXT NOT NULL,
    source_type      TEXT NOT NULL CHECK (source_type IN ('aircraft', 'android', 'ios')),
    evidence_file_id BLOB CHECK (length(evidence_file_id) = 16),
    ref_raw          TEXT,
    ref_utc_s        REAL,
    rate             REAL,
    offset_s         REAL,
    basis_records    TEXT CHECK (basis_records IS NULL OR (json_valid(basis_records) AND json_type(basis_records) = 'array')),
    UNIQUE (analysis_run_id, basis_id),
    CHECK (offset_s IS NULL OR basis_kind = 'clock_align')
) STRICT;

CREATE TABLE flight_session (
    session_id        INTEGER PRIMARY KEY,
    analysis_run_id   INTEGER NOT NULL REFERENCES analysis_run (analysis_run_id),
    model             TEXT,
    source_type       TEXT NOT NULL CHECK (source_type IN ('aircraft', 'android', 'ios')),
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

CREATE TABLE norm_record (
    record_id        INTEGER PRIMARY KEY,
    analysis_run_id  INTEGER NOT NULL REFERENCES analysis_run (analysis_run_id),
    source_record_id TEXT NOT NULL,
    source_type      TEXT NOT NULL CHECK (source_type IN ('aircraft', 'android', 'ios')),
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
    alt_m            REAL,
    alt_record_id    INTEGER,
    height_ref       TEXT CHECK (height_ref IN ('msl', 'relative', 'local', 'unknown')),
    height_origin    TEXT,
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

CREATE INDEX ix_norm_record_session ON norm_record (analysis_run_id, session_id);

CREATE TABLE session_link (
    link_id             INTEGER PRIMARY KEY,
    aircraft_session_id INTEGER NOT NULL REFERENCES flight_session (session_id),
    device_session_id   INTEGER NOT NULL REFERENCES flight_session (session_id),
    state               TEXT NOT NULL CHECK (state IN ('linked', 'pending', 'unlinked')),
    matched             TEXT CHECK (matched IS NULL OR json_valid(matched)),
    mismatched          TEXT CHECK (mismatched IS NULL OR json_valid(mismatched)),
    candidate_count     INTEGER CHECK (candidate_count >= 0),
    offset_s            REAL,
    offset_records      TEXT CHECK (offset_records IS NULL OR (json_valid(offset_records) AND json_type(offset_records) = 'array')),
    UNIQUE (aircraft_session_id, device_session_id),
    CHECK (offset_s IS NULL OR state = 'linked')
) STRICT;

CREATE INDEX ix_session_link_device ON session_link (device_session_id);

CREATE TABLE action (
    action_id       INTEGER PRIMARY KEY,
    session_id      INTEGER NOT NULL REFERENCES flight_session (session_id),
    link_id         INTEGER REFERENCES session_link (link_id),
    function_name   TEXT,
    link_state      TEXT NOT NULL CHECK (link_state IN ('linked', 'pending', 'unlinked')),
    link_keys       TEXT CHECK (link_keys IS NULL OR json_valid(link_keys)),
    candidates      TEXT CHECK (candidates IS NULL OR (json_valid(candidates) AND json_type(candidates) = 'array')),
    request_verdict TEXT CHECK (request_verdict IN ('user_request', 'aircraft_internal', 'undetermined')),
    execute_verdict TEXT CHECK (execute_verdict IN ('user_request', 'aircraft_internal', 'undetermined')),
    reason          TEXT,
    confirmed_facts TEXT CHECK (confirmed_facts IS NULL OR json_valid(confirmed_facts)),
    missing_links   TEXT CHECK (missing_links IS NULL OR json_valid(missing_links)),
    acquisition     TEXT CHECK (acquisition IN ('both', 'aircraft_only', 'device_only')),
    rule_id         TEXT,
    exec_from_utc_s REAL,
    exec_to_utc_s   REAL,
    movement        TEXT CHECK (movement IS NULL OR json_valid(movement)),
    end_kind        TEXT CHECK (end_kind IN ('capture_end', 'function_end', 'flight_end', 'position_end', 'last_record')),
    position_gap    INTEGER CHECK (position_gap IN (0, 1)),
    CHECK (candidates IS NULL OR link_state = 'pending')
) STRICT;

CREATE INDEX ix_action_session ON action (session_id);
CREATE INDEX ix_action_link ON action (link_id);

CREATE TABLE event (
    event_id       INTEGER PRIMARY KEY,
    record_id      INTEGER NOT NULL REFERENCES norm_record (record_id),
    prev_record_id INTEGER REFERENCES norm_record (record_id),
    action_id      INTEGER REFERENCES action (action_id),
    step           TEXT CHECK (step IN ('request', 'receive', 'state_change', 'execute', 'internal_reason', 'status_report')),
    step_no        INTEGER CHECK (step_no >= 0),
    matched_by     TEXT CHECK (matched_by IN ('request_id', 'function', 'order', 'time')),
    event_type     TEXT NOT NULL CHECK (event_type IN ('request', 'response', 'approve', 'reject', 'start', 'end',
                                                         'state_change', 'warning', 'capture', 'control_input', 'internal_reason')),
    state_item     TEXT,
    function_name  TEXT,
    value          TEXT,
    meaning        TEXT NOT NULL CHECK (meaning IN ('confirmed', 'unknown')),
    UNIQUE (action_id, step_no),
    CHECK (event_type = 'state_change' OR (state_item IS NULL AND prev_record_id IS NULL)),
    CHECK (prev_record_id <> record_id),
    CHECK (action_id IS NOT NULL OR (step IS NULL AND step_no IS NULL AND matched_by IS NULL))
) STRICT;

CREATE INDEX ix_event_record ON event (record_id);
CREATE INDEX ix_event_action ON event (action_id);

CREATE TABLE identity (
    identity_id INTEGER PRIMARY KEY,
    record_id   INTEGER NOT NULL REFERENCES norm_record (record_id),
    id_kind     TEXT NOT NULL CHECK (id_kind IN ('account', 'device', 'app', 'aircraft', 'controller', 'battery', 'part')),
    id_hash     TEXT NOT NULL CHECK (length(id_hash) = 64 AND id_hash NOT GLOB '*[^0-9A-Fa-f]*'),
    id_masked   TEXT
) STRICT;

CREATE INDEX ix_identity_record ON identity (record_id);
CREATE INDEX ix_identity_hash ON identity (id_kind, id_hash);

-- Rows of one analysis run only reference rows of the same run.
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

CREATE TRIGGER trg_session_link_sessions
BEFORE INSERT ON session_link
BEGIN
    SELECT RAISE(ABORT, 'aircraft_session_id must be an aircraft session')
    WHERE (SELECT source_type FROM flight_session WHERE session_id = NEW.aircraft_session_id) <> 'aircraft';
    SELECT RAISE(ABORT, 'device_session_id must be an android or ios session')
    WHERE (SELECT source_type FROM flight_session WHERE session_id = NEW.device_session_id) NOT IN ('android', 'ios');
    SELECT RAISE(ABORT, 'linked sessions must belong to the same analysis run')
    WHERE (SELECT analysis_run_id FROM flight_session WHERE session_id = NEW.aircraft_session_id)
       <> (SELECT analysis_run_id FROM flight_session WHERE session_id = NEW.device_session_id);
END;

CREATE TRIGGER trg_session_link_fixed
BEFORE UPDATE OF aircraft_session_id, device_session_id ON session_link
WHEN NEW.aircraft_session_id IS NOT OLD.aircraft_session_id OR NEW.device_session_id IS NOT OLD.device_session_id
BEGIN
    SELECT RAISE(ABORT, 'session_link sessions are not changed');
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

PRAGMA user_version = 1;
COMMIT;
