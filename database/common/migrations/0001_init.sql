-- SQLite 3.37+ (STRICT). Enable foreign keys on every connection that opens the common DB.
-- Evidence DB references are 16-byte UUID BLOBs without FKs. Timestamps use UTC ISO 8601 text ending in Z.
PRAGMA foreign_keys = ON;
BEGIN IMMEDIATE;

CREATE TABLE common_run (
    common_run_id         TEXT PRIMARY KEY,
    case_ref              BLOB NOT NULL CHECK (length(case_ref) = 16),
    plugin_id             TEXT NOT NULL,
    manufacturer          TEXT,
    parser_version        TEXT NOT NULL,
    mapping_version       TEXT NOT NULL,
    normalization_version TEXT NOT NULL,
    schema_version        TEXT NOT NULL,
    config_hash           TEXT NOT NULL CHECK (length(config_hash) = 64 AND config_hash NOT GLOB '*[^0-9A-Fa-f]*'),
    run_status            TEXT NOT NULL CHECK (run_status IN ('RUNNING', 'SUCCEEDED', 'PARTIAL', 'FAILED', 'CANCELLED', 'INTERRUPTED')),
    started_at_utc        TEXT NOT NULL
                          CHECK (started_at_utc GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]*Z'
                                 AND NOT started_at_utc GLOB '*[^0-9TZ:.-]*'
                                 AND strftime('%Y-%m-%dT%H:%M:%S', started_at_utc) IS substr(started_at_utc, 1, 19)
                                 AND substr(started_at_utc, 12, 2) <= '23'),
    finished_at_utc       TEXT
                          CHECK (finished_at_utc IS NULL
                                 OR (finished_at_utc GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]*Z'
                                     AND NOT finished_at_utc GLOB '*[^0-9TZ:.-]*'
                                     AND strftime('%Y-%m-%dT%H:%M:%S', finished_at_utc) IS substr(finished_at_utc, 1, 19)
                                     AND substr(finished_at_utc, 12, 2) <= '23')),
    source_manifest_json  TEXT NOT NULL
                          CHECK (CASE WHEN json_valid(source_manifest_json)
                                      THEN json_type(source_manifest_json) = 'object'
                                           AND json_type(source_manifest_json, '$.inputs') IS 'object'
                                           AND json_type(source_manifest_json, '$.files') IS 'object'
                                      ELSE 0 END),
    source_input_ref      BLOB NOT NULL CHECK (length(source_input_ref) = 16),
    source_parse_run_id   BLOB NOT NULL CHECK (length(source_parse_run_id) = 16),
    CHECK (run_status <> 'RUNNING' OR finished_at_utc IS NULL),
    UNIQUE (common_run_id, source_input_ref)
) STRICT;

CREATE INDEX ix_common_run_parse_run ON common_run (source_parse_run_id);

CREATE TABLE source_record (
    source_record_id    TEXT PRIMARY KEY,
    common_run_id       TEXT NOT NULL,
    source_input_ref    BLOB NOT NULL CHECK (length(source_input_ref) = 16),
    source_file_ref     BLOB NOT NULL CHECK (length(source_file_ref) = 16),
    parent_record_id    TEXT,
    platform            TEXT NOT NULL CHECK (platform IN ('aircraft', 'android', 'ios')),
    record_kind         TEXT NOT NULL,
    record_locator      TEXT NOT NULL
                        CHECK (CASE WHEN json_valid(record_locator)
                                    THEN json_type(record_locator) = 'object' AND json(record_locator) <> '{}'
                                    ELSE 0 END),
    source_sequence     INTEGER CHECK (source_sequence >= 0),
    record_identity_key TEXT NOT NULL,
    UNIQUE (common_run_id, record_identity_key),
    UNIQUE (common_run_id, source_record_id),
    UNIQUE (common_run_id, source_record_id, source_file_ref),
    FOREIGN KEY (common_run_id, source_input_ref)
        REFERENCES common_run (common_run_id, source_input_ref),
    FOREIGN KEY (common_run_id, parent_record_id, source_file_ref)
        REFERENCES source_record (common_run_id, source_record_id, source_file_ref),
    CHECK (parent_record_id <> source_record_id)
) STRICT;

CREATE INDEX ix_source_record_file ON source_record (source_file_ref);
CREATE INDEX ix_source_record_parent ON source_record (common_run_id, parent_record_id, source_file_ref);

CREATE TABLE value_basis (
    basis_id         TEXT PRIMARY KEY,
    common_run_id    TEXT NOT NULL REFERENCES common_run (common_run_id),
    basis_kind       TEXT NOT NULL,
    basis_key        TEXT NOT NULL,
    unit             TEXT NOT NULL CHECK (unit IN ('s', 'deg', 'm', 'deg+m')),
    time_basis       TEXT CHECK (time_basis IN ('UTC', 'relative')),
    coordinate_frame TEXT CHECK (coordinate_frame IN ('WGS84', 'NEU', 'WGS84+NEU')),
    reference_key    TEXT,
    anchor_record_id TEXT,
    definition_json  TEXT NOT NULL
                     CHECK (CASE WHEN json_valid(definition_json) THEN json_type(definition_json) = 'object' ELSE 0 END),
    uncertainty_json TEXT
                     CHECK (uncertainty_json IS NULL
                            OR CASE WHEN json_valid(uncertainty_json) THEN json_type(uncertainty_json) = 'object' ELSE 0 END),
    UNIQUE (common_run_id, basis_kind, basis_key),
    UNIQUE (common_run_id, basis_id),
    FOREIGN KEY (common_run_id, anchor_record_id)
        REFERENCES source_record (common_run_id, source_record_id),
    CHECK ((time_basis IS NOT NULL) = (unit = 's')),
    CHECK (coordinate_frame IS NULL
           OR (coordinate_frame = 'WGS84' AND unit = 'deg')
           OR (coordinate_frame = 'NEU' AND unit = 'm')
           OR (coordinate_frame = 'WGS84+NEU' AND unit = 'deg+m')),
    CHECK (unit NOT IN ('deg', 'deg+m') OR coordinate_frame IS NOT NULL)
) STRICT;

CREATE TABLE aircraft (
    aircraft_id      TEXT PRIMARY KEY,
    common_run_id    TEXT NOT NULL,
    source_record_id TEXT NOT NULL,
    occurrence       INTEGER NOT NULL CHECK (occurrence >= 0),
    observation_role TEXT,
    evidence_file_id BLOB NOT NULL CHECK (length(evidence_file_id) = 16),
    source_location  TEXT NOT NULL
                     CHECK (CASE WHEN json_valid(source_location)
                                 THEN json_type(source_location) = 'object' AND json(source_location) <> '{}'
                                 ELSE 0 END),
    quality_json     TEXT NOT NULL
                     CHECK (CASE WHEN json_valid(quality_json) THEN json_type(quality_json) = 'object' ELSE 0 END),
    serial_number    TEXT,
    manufacturer     TEXT,
    model            TEXT,
    UNIQUE (source_record_id, occurrence),
    UNIQUE (common_run_id, aircraft_id),
    FOREIGN KEY (common_run_id, source_record_id, evidence_file_id)
        REFERENCES source_record (common_run_id, source_record_id, source_file_ref)
) STRICT;

CREATE TABLE device (
    device_id        TEXT PRIMARY KEY,
    common_run_id    TEXT NOT NULL,
    source_record_id TEXT NOT NULL,
    occurrence       INTEGER NOT NULL CHECK (occurrence >= 0),
    observation_role TEXT,
    evidence_file_id BLOB NOT NULL CHECK (length(evidence_file_id) = 16),
    source_location  TEXT NOT NULL
                     CHECK (CASE WHEN json_valid(source_location)
                                 THEN json_type(source_location) = 'object' AND json(source_location) <> '{}'
                                 ELSE 0 END),
    quality_json     TEXT NOT NULL
                     CHECK (CASE WHEN json_valid(quality_json) THEN json_type(quality_json) = 'object' ELSE 0 END),
    platform         TEXT,
    model            TEXT,
    UNIQUE (source_record_id, occurrence),
    UNIQUE (common_run_id, device_id),
    FOREIGN KEY (common_run_id, source_record_id, evidence_file_id)
        REFERENCES source_record (common_run_id, source_record_id, source_file_ref)
) STRICT;

CREATE TABLE time_position (
    position_id       INTEGER PRIMARY KEY,
    common_run_id     TEXT NOT NULL,
    source_record_id  TEXT NOT NULL,
    occurrence        INTEGER NOT NULL CHECK (occurrence >= 0),
    observation_role  TEXT,
    evidence_file_id  BLOB NOT NULL CHECK (length(evidence_file_id) = 16),
    source_location   TEXT NOT NULL
                      CHECK (CASE WHEN json_valid(source_location)
                                  THEN json_type(source_location) = 'object' AND json(source_location) <> '{}'
                                  ELSE 0 END),
    quality_json      TEXT NOT NULL
                      CHECK (CASE WHEN json_valid(quality_json) THEN json_type(quality_json) = 'object' ELSE 0 END),
    aircraft_id       TEXT,
    device_id         TEXT,
    session_key       TEXT,
    time_basis_id     TEXT,
    pos_basis_id      TEXT,
    height_basis_id   TEXT,
    sample_time_utc_s REAL,
    boot_elapsed_s    REAL CHECK (boot_elapsed_s >= 0),
    flight_elapsed_s  REAL CHECK (flight_elapsed_s >= 0),
    log_elapsed_s     REAL CHECK (log_elapsed_s >= 0),
    latitude_deg      REAL CHECK (latitude_deg BETWEEN -90 AND 90),
    longitude_deg     REAL CHECK (longitude_deg BETWEEN -180 AND 180),
    height_m          REAL,
    height_ref        TEXT,
    position_x_m      REAL,
    position_y_m      REAL,
    position_z_m      REAL,
    local_origin_key  TEXT,
    position_status   TEXT,
    satellite_count   INTEGER CHECK (satellite_count >= 0),
    UNIQUE (source_record_id, occurrence),
    FOREIGN KEY (common_run_id, source_record_id, evidence_file_id)
        REFERENCES source_record (common_run_id, source_record_id, source_file_ref),
    FOREIGN KEY (common_run_id, aircraft_id) REFERENCES aircraft (common_run_id, aircraft_id),
    FOREIGN KEY (common_run_id, device_id) REFERENCES device (common_run_id, device_id),
    FOREIGN KEY (common_run_id, time_basis_id) REFERENCES value_basis (common_run_id, basis_id),
    FOREIGN KEY (common_run_id, pos_basis_id) REFERENCES value_basis (common_run_id, basis_id),
    FOREIGN KEY (common_run_id, height_basis_id) REFERENCES value_basis (common_run_id, basis_id),
    CHECK ((latitude_deg IS NULL) = (longitude_deg IS NULL)),
    CHECK ((sample_time_utc_s IS NULL AND boot_elapsed_s IS NULL AND flight_elapsed_s IS NULL AND log_elapsed_s IS NULL)
           OR time_basis_id IS NOT NULL),
    CHECK ((latitude_deg IS NULL AND position_x_m IS NULL AND position_y_m IS NULL AND position_z_m IS NULL)
           OR pos_basis_id IS NOT NULL),
    CHECK (height_m IS NULL OR height_basis_id IS NOT NULL)
) STRICT;

CREATE INDEX ix_time_position_aircraft ON time_position (common_run_id, aircraft_id);
CREATE INDEX ix_time_position_device ON time_position (common_run_id, device_id);

CREATE TABLE behavior (
    behavior_id            INTEGER PRIMARY KEY,
    common_run_id          TEXT NOT NULL,
    source_record_id       TEXT NOT NULL,
    occurrence             INTEGER NOT NULL CHECK (occurrence >= 0),
    observation_role       TEXT,
    evidence_file_id       BLOB NOT NULL CHECK (length(evidence_file_id) = 16),
    source_location        TEXT NOT NULL
                           CHECK (CASE WHEN json_valid(source_location)
                                       THEN json_type(source_location) = 'object' AND json(source_location) <> '{}'
                                       ELSE 0 END),
    quality_json           TEXT NOT NULL
                           CHECK (CASE WHEN json_valid(quality_json) THEN json_type(quality_json) = 'object' ELSE 0 END),
    aircraft_id            TEXT,
    device_id              TEXT,
    session_key            TEXT,
    time_basis_id          TEXT,
    sample_time_utc_s      REAL,
    flight_mode            TEXT,
    flight_state           TEXT,
    flight_substate        TEXT,
    flight_task            TEXT,
    motor_state            TEXT,
    on_ground              INTEGER CHECK (on_ground IN (0, 1)),
    roll_deg               REAL,
    pitch_deg              REAL,
    yaw_deg                REAL,
    heading_deg            REAL,
    horizontal_speed_m_s   REAL CHECK (horizontal_speed_m_s >= 0),
    vertical_speed_m_s     REAL,
    velocity_x_m_s         REAL,
    velocity_y_m_s         REAL,
    velocity_z_m_s         REAL,
    motor_rpm_json         TEXT
                           CHECK (motor_rpm_json IS NULL
                                  OR json_valid(motor_rpm_json)),
    tracking_state         TEXT,
    target_detection_state TEXT,
    target_bbox_json       TEXT
                           CHECK (target_bbox_json IS NULL
                                  OR json_valid(target_bbox_json)),
    warning_events_json    TEXT
                           CHECK (warning_events_json IS NULL
                                  OR json_valid(warning_events_json)),
    UNIQUE (source_record_id, occurrence),
    FOREIGN KEY (common_run_id, source_record_id, evidence_file_id)
        REFERENCES source_record (common_run_id, source_record_id, source_file_ref),
    FOREIGN KEY (common_run_id, aircraft_id) REFERENCES aircraft (common_run_id, aircraft_id),
    FOREIGN KEY (common_run_id, device_id) REFERENCES device (common_run_id, device_id),
    FOREIGN KEY (common_run_id, time_basis_id) REFERENCES value_basis (common_run_id, basis_id),
    CHECK (sample_time_utc_s IS NULL OR time_basis_id IS NOT NULL)
) STRICT;

CREATE INDEX ix_behavior_aircraft ON behavior (common_run_id, aircraft_id);
CREATE INDEX ix_behavior_device ON behavior (common_run_id, device_id);

CREATE TABLE control (
    control_id                INTEGER PRIMARY KEY,
    common_run_id             TEXT NOT NULL,
    source_record_id          TEXT NOT NULL,
    occurrence                INTEGER NOT NULL CHECK (occurrence >= 0),
    observation_role          TEXT,
    evidence_file_id          BLOB NOT NULL CHECK (length(evidence_file_id) = 16),
    source_location           TEXT NOT NULL
                              CHECK (CASE WHEN json_valid(source_location)
                                          THEN json_type(source_location) = 'object' AND json(source_location) <> '{}'
                                          ELSE 0 END),
    quality_json              TEXT NOT NULL
                              CHECK (CASE WHEN json_valid(quality_json) THEN json_type(quality_json) = 'object' ELSE 0 END),
    aircraft_id               TEXT,
    device_id                 TEXT,
    session_key               TEXT,
    time_basis_id             TEXT,
    event_time_utc_s          REAL,
    link_key                  TEXT,
    event_role                TEXT,
    request_command           TEXT,
    request_parameters_json   TEXT
                              CHECK (request_parameters_json IS NULL
                                     OR json_valid(request_parameters_json)),
    request_result            TEXT,
    command_state             TEXT,
    flight_action             TEXT,
    control_source            TEXT,
    control_aileron           REAL,
    control_elevator          REAL,
    control_throttle          REAL,
    control_rudder            REAL,
    manual_control_enabled    INTEGER CHECK (manual_control_enabled IN (0, 1)),
    gesture_control_available INTEGER CHECK (gesture_control_available IN (0, 1)),
    UNIQUE (source_record_id, occurrence),
    FOREIGN KEY (common_run_id, source_record_id, evidence_file_id)
        REFERENCES source_record (common_run_id, source_record_id, source_file_ref),
    FOREIGN KEY (common_run_id, aircraft_id) REFERENCES aircraft (common_run_id, aircraft_id),
    FOREIGN KEY (common_run_id, device_id) REFERENCES device (common_run_id, device_id),
    FOREIGN KEY (common_run_id, time_basis_id) REFERENCES value_basis (common_run_id, basis_id),
    CHECK (event_time_utc_s IS NULL OR time_basis_id IS NOT NULL)
) STRICT;

CREATE INDEX ix_control_aircraft ON control (common_run_id, aircraft_id);
CREATE INDEX ix_control_device ON control (common_run_id, device_id);

CREATE TABLE media (
    media_record_id   INTEGER PRIMARY KEY,
    common_run_id     TEXT NOT NULL,
    source_record_id  TEXT NOT NULL,
    occurrence        INTEGER NOT NULL CHECK (occurrence >= 0),
    observation_role  TEXT,
    evidence_file_id  BLOB NOT NULL CHECK (length(evidence_file_id) = 16),
    source_location   TEXT NOT NULL
                      CHECK (CASE WHEN json_valid(source_location)
                                  THEN json_type(source_location) = 'object' AND json(source_location) <> '{}'
                                  ELSE 0 END),
    quality_json      TEXT NOT NULL
                      CHECK (CASE WHEN json_valid(quality_json) THEN json_type(quality_json) = 'object' ELSE 0 END),
    aircraft_id       TEXT,
    device_id         TEXT,
    session_key       TEXT,
    time_basis_id     TEXT,
    media_id          TEXT,
    file_name         TEXT,
    file_path         TEXT,
    media_type        TEXT,
    media_start_utc_s REAL,
    media_end_utc_s   REAL,
    UNIQUE (source_record_id, occurrence),
    FOREIGN KEY (common_run_id, source_record_id, evidence_file_id)
        REFERENCES source_record (common_run_id, source_record_id, source_file_ref),
    FOREIGN KEY (common_run_id, aircraft_id) REFERENCES aircraft (common_run_id, aircraft_id),
    FOREIGN KEY (common_run_id, device_id) REFERENCES device (common_run_id, device_id),
    FOREIGN KEY (common_run_id, time_basis_id) REFERENCES value_basis (common_run_id, basis_id),
    CHECK ((media_start_utc_s IS NULL AND media_end_utc_s IS NULL) OR time_basis_id IS NOT NULL)
) STRICT;

CREATE INDEX ix_media_aircraft ON media (common_run_id, aircraft_id);
CREATE INDEX ix_media_device ON media (common_run_id, device_id);

CREATE TABLE app_info (
    app_info_id      INTEGER PRIMARY KEY,
    common_run_id    TEXT NOT NULL,
    source_record_id TEXT NOT NULL,
    occurrence       INTEGER NOT NULL CHECK (occurrence >= 0),
    observation_role TEXT,
    evidence_file_id BLOB NOT NULL CHECK (length(evidence_file_id) = 16),
    source_location  TEXT NOT NULL
                     CHECK (CASE WHEN json_valid(source_location)
                                 THEN json_type(source_location) = 'object' AND json(source_location) <> '{}'
                                 ELSE 0 END),
    quality_json     TEXT NOT NULL
                     CHECK (CASE WHEN json_valid(quality_json) THEN json_type(quality_json) = 'object' ELSE 0 END),
    device_id        TEXT,
    app_id           TEXT,
    app_version      TEXT,
    account_email    TEXT,
    UNIQUE (source_record_id, occurrence),
    FOREIGN KEY (common_run_id, source_record_id, evidence_file_id)
        REFERENCES source_record (common_run_id, source_record_id, source_file_ref),
    FOREIGN KEY (common_run_id, device_id) REFERENCES device (common_run_id, device_id)
) STRICT;

CREATE INDEX ix_app_info_device ON app_info (common_run_id, device_id);

CREATE TABLE analysis_input (
    analysis_input_id     INTEGER PRIMARY KEY,
    common_run_id         TEXT NOT NULL,
    source_record_id      TEXT NOT NULL,
    occurrence            INTEGER NOT NULL CHECK (occurrence >= 0),
    observation_role      TEXT,
    evidence_file_id      BLOB NOT NULL CHECK (length(evidence_file_id) = 16),
    source_location       TEXT NOT NULL
                          CHECK (CASE WHEN json_valid(source_location)
                                      THEN json_type(source_location) = 'object' AND json(source_location) <> '{}'
                                      ELSE 0 END),
    key_namespace         TEXT NOT NULL,
    key_name              TEXT NOT NULL,
    definition_version    TEXT NOT NULL,
    key_description       TEXT,
    value_type            TEXT NOT NULL CHECK (value_type IN ('string', 'integer', 'number', 'boolean', 'object', 'array')),
    normalized_unit       TEXT,
    normalized_value_json TEXT NOT NULL
                          CHECK (CASE WHEN json_valid(normalized_value_json)
                                      THEN CASE value_type
                                               WHEN 'string'  THEN json_type(normalized_value_json) = 'text'
                                               WHEN 'integer' THEN json_type(normalized_value_json) = 'integer'
                                               WHEN 'number'  THEN json_type(normalized_value_json) IN ('integer', 'real')
                                               WHEN 'boolean' THEN json_type(normalized_value_json) IN ('true', 'false')
                                               WHEN 'object'  THEN json_type(normalized_value_json) = 'object'
                                               WHEN 'array'   THEN json_type(normalized_value_json) = 'array'
                                               ELSE 0 END
                                      ELSE 0 END),
    aircraft_id           TEXT,
    device_id             TEXT,
    session_key           TEXT,
    time_basis_id         TEXT,
    pos_basis_id          TEXT,
    height_basis_id       TEXT,
    context_json          TEXT
                          CHECK (context_json IS NULL
                                 OR CASE WHEN json_valid(context_json) THEN json_type(context_json) = 'object' ELSE 0 END),
    UNIQUE (source_record_id, key_namespace, key_name, occurrence),
    FOREIGN KEY (common_run_id, source_record_id, evidence_file_id)
        REFERENCES source_record (common_run_id, source_record_id, source_file_ref),
    FOREIGN KEY (common_run_id, aircraft_id) REFERENCES aircraft (common_run_id, aircraft_id),
    FOREIGN KEY (common_run_id, device_id) REFERENCES device (common_run_id, device_id),
    FOREIGN KEY (common_run_id, time_basis_id) REFERENCES value_basis (common_run_id, basis_id),
    FOREIGN KEY (common_run_id, pos_basis_id) REFERENCES value_basis (common_run_id, basis_id),
    FOREIGN KEY (common_run_id, height_basis_id) REFERENCES value_basis (common_run_id, basis_id)
) STRICT;

CREATE INDEX ix_analysis_input_key ON analysis_input (common_run_id, key_namespace, key_name);

PRAGMA user_version = 1;
COMMIT;
