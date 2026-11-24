-- Align with the Evidence DB. A common run copies its Evidence input and parse run:
-- source_platform is NULL when the platform is unconfirmed, parser_version is NULL when parse rules are not versioned separately.
-- Rebuilds common_run and source_record, so foreign keys stay off until the rebuild is checked.
PRAGMA foreign_keys = OFF;
BEGIN IMMEDIATE;

CREATE TABLE new_common_run (
    common_run_id         TEXT PRIMARY KEY,
    case_ref              BLOB NOT NULL CHECK (length(case_ref) = 16),
    plugin_id             TEXT NOT NULL,
    manufacturer          TEXT,
    parser_version        TEXT,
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

INSERT INTO new_common_run (
    common_run_id, case_ref, plugin_id, manufacturer, parser_version, mapping_version, normalization_version,
    schema_version, config_hash, run_status, started_at_utc, finished_at_utc, source_manifest_json,
    source_input_ref, source_parse_run_id)
SELECT
    common_run_id, case_ref, plugin_id, manufacturer, parser_version, mapping_version, normalization_version,
    schema_version, config_hash, run_status, started_at_utc, finished_at_utc, source_manifest_json,
    source_input_ref, source_parse_run_id
FROM common_run;

DROP TABLE common_run;
ALTER TABLE new_common_run RENAME TO common_run;

CREATE INDEX ix_common_run_parse_run ON common_run (source_parse_run_id);

-- platform holds the source_platform of the Evidence input named by source_input_ref.
CREATE TABLE new_source_record (
    source_record_id    TEXT PRIMARY KEY,
    common_run_id       TEXT NOT NULL,
    source_input_ref    BLOB NOT NULL CHECK (length(source_input_ref) = 16),
    source_file_ref     BLOB NOT NULL CHECK (length(source_file_ref) = 16),
    parent_record_id    TEXT,
    platform            TEXT CHECK (platform IN ('aircraft', 'android', 'ios')),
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

INSERT INTO new_source_record (
    source_record_id, common_run_id, source_input_ref, source_file_ref, parent_record_id, platform,
    record_kind, record_locator, source_sequence, record_identity_key)
SELECT
    source_record_id, common_run_id, source_input_ref, source_file_ref, parent_record_id, platform,
    record_kind, record_locator, source_sequence, record_identity_key
FROM source_record;

DROP TABLE source_record;
ALTER TABLE new_source_record RENAME TO source_record;

CREATE INDEX ix_source_record_file ON source_record (source_file_ref);
CREATE INDEX ix_source_record_parent ON source_record (common_run_id, parent_record_id, source_file_ref);

-- A common run reads one Evidence input, so all of its records share one platform.
CREATE TRIGGER trg_source_record_platform
BEFORE INSERT ON source_record
WHEN EXISTS (SELECT 1
             FROM (SELECT platform FROM source_record WHERE common_run_id = NEW.common_run_id LIMIT 1)
             WHERE platform IS NOT NEW.platform)
BEGIN
    SELECT RAISE(ABORT, 'source records of one common run share the platform of its Evidence input');
END;

CREATE TRIGGER trg_source_record_platform_fixed
BEFORE UPDATE OF common_run_id, platform ON source_record
WHEN NEW.common_run_id IS NOT OLD.common_run_id OR NEW.platform IS NOT OLD.platform
BEGIN
    SELECT RAISE(ABORT, 'source_record.common_run_id and platform are not changed');
END;

PRAGMA foreign_key_check;
PRAGMA user_version = 3;
COMMIT;
PRAGMA foreign_keys = ON;
