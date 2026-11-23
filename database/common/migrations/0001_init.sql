-- COMMON DB initial schema
--
-- Spec: Cerberus integrated specification, sections
--   2.1 design rules, 5.3 state transitions, 5.4 failure and rerun rules, 7.6 common error handling,
--   8.3 value states, 8.4 mapping rules, 8.5 CommonRecord, 8.6 JSONL field to Common DB mapping,
--   8.7 normalization rules, 9.3 Common DB schema, 9.5 cross-DB logical references, 9.6 PK/FK/UNIQUE/NULL policy,
--   10.1 Common DB input conditions
--
-- Target engine: SQLite 3.37 or later (STRICT tables)
-- Run both PRAGMAs below on every connection; otherwise some constraints are not enforced.
--   PRAGMA foreign_keys = ON;      enforces foreign keys
--   PRAGMA recursive_triggers = ON; fires the append-only triggers when INSERT OR REPLACE deletes a row
-- Loaders must not use INSERT OR REPLACE on append-only tables.
--
-- Conventions
-- - IDs are TEXT. UUID is the default; the choice of UUID version or ULID is a TODO in spec 9.6.
-- - Timestamps are UTC ISO 8601 strings ending in Z (7.6.1), e.g. 2026-11-23T03:00:00Z, 2026-11-23T03:00:00.123Z.
--   Offsets (+09:00), nonexistent dates or times, hour 24 and leap seconds (second 60) are rejected.
-- - JSON columns are TEXT and are checked with json_valid().
-- - Columns that point to the Evidence DB are logical references and have no FK (2.1, 9.5, 9.6):
--   input_source_id, source_parse_run_id, source_parse_target_run_id, source_file_ref,
--   evidence_snapshot_ref, source_parse_diagnostic_ref
-- - CHECK constraints fix only the state values that the spec lists in tables (5.3, 8.3, 8.4, 8.7).
--   The spec marks them as proposals pending approval; if contract approval changes them, add a new migration.
--   State columns whose values the spec does not list have no CHECK and are commented as not fixed yet.


-- 1. Key dictionary -------------------------------------------------------------

-- Definitions of common keys and analysis keys (9.3 key_definition)
CREATE TABLE key_definition (
    key_definition_id   TEXT PRIMARY KEY,
    key_type            TEXT NOT NULL
                        CHECK (key_type IN ('common', 'analysis')),
    key_name            TEXT NOT NULL,          -- e.g. raw_latitude
    schema_version      TEXT NOT NULL,          -- key dictionary contract version
    expected_type       TEXT NOT NULL,
    cardinality         TEXT NOT NULL,          -- values not fixed yet
    category            TEXT,
    UNIQUE (key_type, key_name, schema_version)
) STRICT;


-- 2. Mapping rules --------------------------------------------------------------

-- Mapping ruleset (9.3 mapping_ruleset)
CREATE TABLE mapping_ruleset (
    mapping_ruleset_id  TEXT PRIMARY KEY,
    name                TEXT NOT NULL,
    version             TEXT NOT NULL,
    content_hash        TEXT NOT NULL,
    status              TEXT NOT NULL,          -- values not fixed yet
    published_at        TEXT
                        CHECK (published_at IS NULL OR (published_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]*Z'
                                  AND NOT published_at GLOB '*[^0-9TZ:.-]*'
                                  AND strftime('%Y-%m-%dT%H:%M:%S', published_at) IS substr(published_at, 1, 19)
                                  AND substr(published_at, 12, 2) <= '23')),
    UNIQUE (name, version)
) STRICT;

-- One mapping condition (9.3 mapping_rule, 8.4)
-- Candidate rules are looked up by platform + record_kind + exact field_path.
CREATE TABLE mapping_rule (
    mapping_rule_id     TEXT PRIMARY KEY,
    mapping_ruleset_id  TEXT NOT NULL REFERENCES mapping_ruleset (mapping_ruleset_id),
    key_definition_id   TEXT NOT NULL REFERENCES key_definition (key_definition_id),
    rule_code           TEXT NOT NULL,          -- value of CommonRecord mappings[].rule_id (8.5)
    platform            TEXT NOT NULL
                        CHECK (platform IN ('aircraft', 'android', 'ios')),
    record_kind         TEXT NOT NULL,
    field_path          TEXT NOT NULL,
    condition_spec      TEXT
                        CHECK (condition_spec IS NULL OR json_valid(condition_spec)),
    status              TEXT NOT NULL,          -- values not fixed yet
    UNIQUE (mapping_ruleset_id, rule_code),
    UNIQUE (mapping_ruleset_id, mapping_rule_id),   -- target of a mapping_result composite FK
    UNIQUE (mapping_rule_id, key_definition_id)     -- target of a mapping_result composite FK
) STRICT;

CREATE INDEX ix_mapping_rule_lookup
    ON mapping_rule (mapping_ruleset_id, platform, record_kind, field_path);


-- 3. Normalization rules --------------------------------------------------------

-- Normalization ruleset (9.3 normalization_ruleset)
CREATE TABLE normalization_ruleset (
    normalization_ruleset_id TEXT PRIMARY KEY,
    name                     TEXT NOT NULL,
    version                  TEXT NOT NULL,
    content_hash             TEXT NOT NULL,
    status                   TEXT NOT NULL,     -- values not fixed yet
    published_at             TEXT
                             CHECK (published_at IS NULL OR (published_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]*Z'
                                  AND NOT published_at GLOB '*[^0-9TZ:.-]*'
                                  AND strftime('%Y-%m-%dT%H:%M:%S', published_at) IS substr(published_at, 1, 19)
                                  AND substr(published_at, 12, 2) <= '23')),
    UNIQUE (name, version)
) STRICT;

-- One transform rule (9.3 normalization_rule)
CREATE TABLE normalization_rule (
    normalization_rule_id    TEXT PRIMARY KEY,
    normalization_ruleset_id TEXT NOT NULL REFERENCES normalization_ruleset (normalization_ruleset_id),
    key_definition_id        TEXT NOT NULL REFERENCES key_definition (key_definition_id),
    rule_code                TEXT NOT NULL,
    input_unit               TEXT,
    output_unit              TEXT,
    condition_spec           TEXT
                             CHECK (condition_spec IS NULL OR json_valid(condition_spec)),
    transform_spec           TEXT NOT NULL      -- transform expression and parameters
                             CHECK (json_valid(transform_spec) AND json_type(transform_spec) = 'object'),
    UNIQUE (normalization_ruleset_id, rule_code),
    UNIQUE (normalization_ruleset_id, normalization_rule_id)   -- target of a normalization_result composite FK
) STRICT;


-- 4. Runs -----------------------------------------------------------------------

-- One mapping/normalization/load run (9.3 common_run, 5.1)
-- Status columns are a query projection and may be updated (2.1). Rows may not be deleted (5.4).
CREATE TABLE common_run (
    common_run_id            TEXT PRIMARY KEY,
    input_source_id          TEXT NOT NULL,     -- logical reference to Evidence input_source
    source_parse_run_id      TEXT NOT NULL,     -- logical reference to Evidence parse_run
    mapping_ruleset_id       TEXT NOT NULL REFERENCES mapping_ruleset (mapping_ruleset_id),
    normalization_ruleset_id TEXT NOT NULL REFERENCES normalization_ruleset (normalization_ruleset_id),
    parser_ruleset_version   TEXT NOT NULL,     -- parser_ruleset_version of the input ParsedRecord (8.2)
    common_schema_version    TEXT NOT NULL,     -- Common contract version used by this run
    config_hash              TEXT NOT NULL,
    run_status               TEXT NOT NULL
                             CHECK (run_status IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'PARTIAL',
                                                   'FAILED', 'CANCEL_REQUESTED', 'CANCELLED')),
    idempotency_key          TEXT NOT NULL UNIQUE,   -- blocks duplicate Common loads (5.4); separate from the API Idempotency-Key (11.4)
    created_at               TEXT NOT NULL
                             CHECK ((created_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]*Z'
                                  AND NOT created_at GLOB '*[^0-9TZ:.-]*'
                                  AND strftime('%Y-%m-%dT%H:%M:%S', created_at) IS substr(created_at, 1, 19)
                                  AND substr(created_at, 12, 2) <= '23')),
    started_at               TEXT
                             CHECK (started_at IS NULL OR (started_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]*Z'
                                  AND NOT started_at GLOB '*[^0-9TZ:.-]*'
                                  AND strftime('%Y-%m-%dT%H:%M:%S', started_at) IS substr(started_at, 1, 19)
                                  AND substr(started_at, 12, 2) <= '23')),
    completed_at             TEXT
                             CHECK (completed_at IS NULL OR (completed_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]*Z'
                                  AND NOT completed_at GLOB '*[^0-9TZ:.-]*'
                                  AND strftime('%Y-%m-%dT%H:%M:%S', completed_at) IS substr(completed_at, 1, 19)
                                  AND substr(completed_at, 12, 2) <= '23')),
    -- completed_at is set only in a terminal state.
    CHECK ((run_status IN ('SUCCEEDED', 'PARTIAL', 'FAILED', 'CANCELLED')) = (completed_at IS NOT NULL)),
    UNIQUE (common_run_id, input_source_id)     -- target of a common_snapshot composite FK
) STRICT;

CREATE INDEX ix_common_run_parse_run ON common_run (source_parse_run_id);


-- 5. Source records and fields --------------------------------------------------

-- One source record handed over by the parser (9.3 source_record, 8.6)
CREATE TABLE source_record (
    source_record_id            TEXT PRIMARY KEY,   -- same value as CommonRecord.common_record_id (8.6)
    common_run_id               TEXT NOT NULL REFERENCES common_run (common_run_id),
    parsed_record_ref           TEXT NOT NULL,      -- ParsedRecord.parsed_record_id; parser-issued reference, separate from the PK (8.2)
    source_parse_target_run_id  TEXT NOT NULL,      -- logical reference to Evidence parse_target_run
    source_file_ref             TEXT NOT NULL,      -- logical reference to Evidence file_entry
    parent_record_id            TEXT,               -- parent record in the same run
    element_index               INTEGER
                                CHECK (element_index IS NULL OR element_index >= 0),
    platform                    TEXT NOT NULL
                                CHECK (platform IN ('aircraft', 'android', 'ios')),
    record_kind                 TEXT NOT NULL,
    locator_schema_version      TEXT NOT NULL,
    record_locator              TEXT NOT NULL
                                CHECK (json_valid(record_locator) AND json_type(record_locator) = 'object'),
    record_identity_key         TEXT NOT NULL,
    UNIQUE (common_run_id, record_identity_key),    -- 9.6
    UNIQUE (common_run_id, parsed_record_ref),      -- lookup of the parent parsed_record_ref (8.6 source.parent_ref)
    UNIQUE (common_run_id, source_record_id),       -- target of composite FKs that keep references within one run
    FOREIGN KEY (common_run_id, parent_record_id)
        REFERENCES source_record (common_run_id, source_record_id),
    CHECK (parent_record_id IS NULL OR parent_record_id <> source_record_id)
) STRICT;

CREATE INDEX ix_source_record_file   ON source_record (source_file_ref);
CREATE INDEX ix_source_record_parent ON source_record (parent_record_id);

-- One source field (9.3 source_field, 8.3, 8.6)
-- raw_payload holds ParsedRecord fields[].value as is, in the value_encoding format.
-- When value_state is null, absent or unreadable, raw_payload is NULL and the state tells them apart (8.3).
CREATE TABLE source_field (
    source_field_id     TEXT PRIMARY KEY,
    source_record_id    TEXT NOT NULL REFERENCES source_record (source_record_id),
    parsed_field_ref    TEXT NOT NULL,          -- ParsedRecord fields[].field_id
    field_path          TEXT NOT NULL,          -- exact source path
    occurrence          INTEGER NOT NULL
                        CHECK (occurrence >= 0),    -- whether this is 0-based must be fixed in the contract (8.6)
    origin              TEXT,
    source_path         TEXT,
    source_context      TEXT                    -- source unit, time basis, frame, direction, role (8.6)
                        CHECK (source_context IS NULL OR (json_valid(source_context) AND json_type(source_context) = 'object')),
    declared_type       TEXT NOT NULL,          -- fields[].data_type as written; no type coercion
    value_state         TEXT NOT NULL
                        CHECK (value_state IN ('present', 'null', 'absent', 'unreadable')),
    value_encoding      TEXT,
    raw_payload         TEXT,
    field_locator       TEXT
                        CHECK (field_locator IS NULL OR (json_valid(field_locator) AND json_type(field_locator) = 'object')),
    field_identity_key  TEXT NOT NULL,
    UNIQUE (source_record_id, field_identity_key),  -- 9.6
    UNIQUE (source_record_id, parsed_field_ref),
    UNIQUE (source_record_id, source_field_id),     -- target of a common_diagnostic composite FK
    CHECK ((value_state = 'present') = (raw_payload IS NOT NULL)),
    CHECK (raw_payload IS NULL OR value_encoding IS NOT NULL)
) STRICT;


-- 6. Diagnostics ----------------------------------------------------------------

-- Diagnostics raised by the mapping, normalization and load stages (9.3 common_diagnostic, 7.6)
-- The record of truth for parser diagnostics is Evidence parse_diagnostic. A copy kept for display
-- must also store source_parse_diagnostic_ref.
CREATE TABLE common_diagnostic (
    diagnostic_id               TEXT PRIMARY KEY,   -- error_id of the common error object (7.6.5)
    common_run_id               TEXT NOT NULL REFERENCES common_run (common_run_id),
    source_record_id            TEXT,
    source_field_id             TEXT,
    processing_stage            TEXT NOT NULL,      -- mapping, normalization, ingest (9.3); other stages only for copied parser diagnostics
    module                      TEXT NOT NULL,
    severity                    TEXT NOT NULL,      -- values not fixed yet (7.6.1)
    diagnostic_code             TEXT NOT NULL       -- AREA_CAUSE format, uppercase letters and underscores (7.6.2)
                                CHECK (diagnostic_code GLOB '[A-Z]*_[A-Z]*'
                                       AND NOT diagnostic_code GLOB '*[^A-Z_]*'
                                       AND NOT diagnostic_code GLOB '*_'
                                       AND NOT diagnostic_code GLOB '*__*'),
    scope                       TEXT
                                CHECK (scope IS NULL OR scope IN ('field', 'record', 'target', 'run', 'system')),
    retryable                   INTEGER
                                CHECK (retryable IS NULL OR retryable IN (0, 1)),
    message                     TEXT NOT NULL,
    detail                      TEXT NOT NULL DEFAULT '{}'   -- {} even when there is no detail (7.6.1)
                                CHECK (json_valid(detail) AND json_type(detail) = 'object'),
    locator                     TEXT
                                CHECK (locator IS NULL OR (json_valid(locator) AND json_type(locator) = 'object')),
    occurred_at                 TEXT NOT NULL
                                CHECK ((occurred_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]*Z'
                                  AND NOT occurred_at GLOB '*[^0-9TZ:.-]*'
                                  AND strftime('%Y-%m-%dT%H:%M:%S', occurred_at) IS substr(occurred_at, 1, 19)
                                  AND substr(occurred_at, 12, 2) <= '23')),
    source_parse_diagnostic_ref TEXT,               -- logical reference to Evidence parse_diagnostic
    FOREIGN KEY (common_run_id, source_record_id)
        REFERENCES source_record (common_run_id, source_record_id),
    FOREIGN KEY (source_record_id, source_field_id)
        REFERENCES source_field (source_record_id, source_field_id),
    CHECK (source_field_id IS NULL OR source_record_id IS NOT NULL),
    CHECK (processing_stage IN ('mapping', 'normalization', 'ingest') OR source_parse_diagnostic_ref IS NOT NULL)
) STRICT;

CREATE INDEX ix_common_diagnostic_run    ON common_diagnostic (common_run_id);
CREATE INDEX ix_common_diagnostic_record ON common_diagnostic (source_record_id);


-- 7. Mapping decisions ----------------------------------------------------------

-- Mapping decision per field (9.3 mapping_result, 8.4, 9.6 NULL policy)
-- mapped: selected_key_id and mapping_rule_id required
-- unmapped, held: selected_key_id NULL, reason_code required
-- error: selected_key_id NULL, diagnostic_id required
CREATE TABLE mapping_result (
    mapping_result_id   TEXT PRIMARY KEY,
    source_field_id     TEXT NOT NULL REFERENCES source_field (source_field_id),
    mapping_ruleset_id  TEXT NOT NULL REFERENCES mapping_ruleset (mapping_ruleset_id),
    mapping_rule_id     TEXT,
    selected_key_id     TEXT REFERENCES key_definition (key_definition_id),
    mapping_status      TEXT NOT NULL
                        CHECK (mapping_status IN ('mapped', 'unmapped', 'held', 'error')),
    reason_code         TEXT,
    diagnostic_id       TEXT REFERENCES common_diagnostic (diagnostic_id),
    evaluated_at        TEXT NOT NULL
                        CHECK ((evaluated_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]*Z'
                                  AND NOT evaluated_at GLOB '*[^0-9TZ:.-]*'
                                  AND strftime('%Y-%m-%dT%H:%M:%S', evaluated_at) IS substr(evaluated_at, 1, 19)
                                  AND substr(evaluated_at, 12, 2) <= '23')),
    UNIQUE (source_field_id, mapping_ruleset_id),   -- 9.6 decision key
    UNIQUE (mapping_result_id, selected_key_id),    -- target of a common_observation composite FK
    -- The rule must belong to the same ruleset.
    FOREIGN KEY (mapping_ruleset_id, mapping_rule_id)
        REFERENCES mapping_rule (mapping_ruleset_id, mapping_rule_id),
    -- The selected key must be the key the rule points to.
    FOREIGN KEY (mapping_rule_id, selected_key_id)
        REFERENCES mapping_rule (mapping_rule_id, key_definition_id),
    CHECK ((mapping_status = 'mapped') = (selected_key_id IS NOT NULL)),
    CHECK (mapping_status <> 'mapped' OR mapping_rule_id IS NOT NULL),
    CHECK (mapping_status NOT IN ('unmapped', 'held') OR reason_code IS NOT NULL),
    CHECK (mapping_status <> 'error' OR diagnostic_id IS NOT NULL)
) STRICT;

CREATE INDEX ix_mapping_result_key ON mapping_result (selected_key_id);

-- Candidate keys of a held decision (9.3 mapping_candidate)
CREATE TABLE mapping_candidate (
    mapping_result_id   TEXT NOT NULL REFERENCES mapping_result (mapping_result_id),
    key_definition_id   TEXT NOT NULL REFERENCES key_definition (key_definition_id),
    rank                INTEGER NOT NULL,
    reason              TEXT,
    PRIMARY KEY (mapping_result_id, key_definition_id),
    UNIQUE (mapping_result_id, rank)
) STRICT;


-- 8. Common observations and normalization results ------------------------------

-- Analyzable observation created from a mapped decision (9.3 common_observation, 8.6)
-- The composite FK allows only mapped decisions and forces key_definition_id to equal the selected key.
CREATE TABLE common_observation (
    observation_id      TEXT PRIMARY KEY,
    mapping_result_id   TEXT NOT NULL UNIQUE,
    key_definition_id   TEXT NOT NULL,
    observation_role    TEXT,                   -- measured, setting, request, response, etc.; values not fixed yet
    observation_context TEXT                    -- values from source_field.source_context needed for analysis
                        CHECK (observation_context IS NULL OR (json_valid(observation_context) AND json_type(observation_context) = 'object')),
    source_unit         TEXT,
    time_basis          TEXT,
    coordinate_frame    TEXT,
    FOREIGN KEY (mapping_result_id, key_definition_id)
        REFERENCES mapping_result (mapping_result_id, selected_key_id)
) STRICT;

CREATE INDEX ix_common_observation_key ON common_observation (key_definition_id);

-- Normalization result per ruleset version (9.3 normalization_result, 8.7)
-- not_eligible creates no row, so it is not in the status list (8.7).
-- normalized_payload is set only when succeeded.
CREATE TABLE normalization_result (
    normalization_result_id   TEXT PRIMARY KEY,
    observation_id            TEXT NOT NULL REFERENCES common_observation (observation_id),
    normalization_ruleset_id  TEXT NOT NULL REFERENCES normalization_ruleset (normalization_ruleset_id),
    normalization_rule_id     TEXT,
    normalization_status      TEXT NOT NULL
                              CHECK (normalization_status IN ('pending', 'succeeded', 'skipped_null',
                                                              'not_required', 'held', 'error')),
    value_encoding            TEXT,
    normalized_payload        TEXT,
    normalized_unit           TEXT,
    time_basis                TEXT,
    coordinate_frame          TEXT,
    reason_code               TEXT,             -- reason for held (9.6 NULL policy)
    diagnostic_id             TEXT REFERENCES common_diagnostic (diagnostic_id),
    evaluated_at              TEXT                -- may be NULL while pending
                              CHECK (evaluated_at IS NULL OR (evaluated_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]*Z'
                                  AND NOT evaluated_at GLOB '*[^0-9TZ:.-]*'
                                  AND strftime('%Y-%m-%dT%H:%M:%S', evaluated_at) IS substr(evaluated_at, 1, 19)
                                  AND substr(evaluated_at, 12, 2) <= '23')),
    UNIQUE (observation_id, normalization_ruleset_id),  -- 9.6 result key
    UNIQUE (observation_id, normalization_result_id),   -- target of a snapshot_observation composite FK
    FOREIGN KEY (normalization_ruleset_id, normalization_rule_id)
        REFERENCES normalization_rule (normalization_ruleset_id, normalization_rule_id),
    CHECK ((normalization_status = 'succeeded') = (normalized_payload IS NOT NULL)),
    CHECK (normalized_payload IS NULL OR value_encoding IS NOT NULL),
    CHECK (normalization_status <> 'succeeded' OR normalization_rule_id IS NOT NULL),
    CHECK (normalization_status <> 'held' OR reason_code IS NOT NULL),
    CHECK (normalization_status <> 'error' OR diagnostic_id IS NOT NULL),
    CHECK (normalization_status = 'pending' OR evaluated_at IS NOT NULL)
) STRICT;


-- 9. Analysis input snapshots ---------------------------------------------------

-- Frozen analysis input of one Common run (9.3 common_snapshot, 10.1)
-- input_source_id must equal the common_run value (9.4 lineage rule); enforced by a composite FK.
CREATE TABLE common_snapshot (
    common_snapshot_id      TEXT PRIMARY KEY,
    common_run_id           TEXT NOT NULL,
    input_source_id         TEXT NOT NULL,      -- logical reference to Evidence input_source
    evidence_snapshot_ref   TEXT,               -- logical reference to Evidence evidence_snapshot
    schema_version          TEXT NOT NULL,
    manifest_hash           TEXT,
    snapshot_status         TEXT NOT NULL,      -- values other than SEALED not fixed yet (10.1)
    created_at              TEXT NOT NULL
                            CHECK ((created_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]*Z'
                                  AND NOT created_at GLOB '*[^0-9TZ:.-]*'
                                  AND strftime('%Y-%m-%dT%H:%M:%S', created_at) IS substr(created_at, 1, 19)
                                  AND substr(created_at, 12, 2) <= '23')),
    sealed_at               TEXT
                            CHECK (sealed_at IS NULL OR (sealed_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]*Z'
                                  AND NOT sealed_at GLOB '*[^0-9TZ:.-]*'
                                  AND strftime('%Y-%m-%dT%H:%M:%S', sealed_at) IS substr(sealed_at, 1, 19)
                                  AND substr(sealed_at, 12, 2) <= '23')),
    FOREIGN KEY (common_run_id, input_source_id)
        REFERENCES common_run (common_run_id, input_source_id),
    CHECK ((snapshot_status = 'SEALED') = (sealed_at IS NOT NULL)),
    CHECK (snapshot_status <> 'SEALED'
           OR (manifest_hash IS NOT NULL AND evidence_snapshot_ref IS NOT NULL))
) STRICT;

CREATE INDEX ix_common_snapshot_run ON common_snapshot (common_run_id);

-- Observations and normalization results selected into a snapshot (9.3 snapshot_observation)
-- normalization_result_id is NULL when normalization is unnecessary or impossible (9.6).
CREATE TABLE snapshot_observation (
    common_snapshot_id      TEXT NOT NULL REFERENCES common_snapshot (common_snapshot_id),
    observation_id          TEXT NOT NULL REFERENCES common_observation (observation_id),
    normalization_result_id TEXT,
    selection_status        TEXT NOT NULL,      -- values not fixed yet
    PRIMARY KEY (common_snapshot_id, observation_id),
    -- The normalization result must belong to the same observation.
    FOREIGN KEY (observation_id, normalization_result_id)
        REFERENCES normalization_result (observation_id, normalization_result_id)
) STRICT;

CREATE INDEX ix_snapshot_observation_observation ON snapshot_observation (observation_id);


-- 10. Triggers ------------------------------------------------------------------

-- 10.1 append-only (5.4: successful source, mapping and normalization results are kept append-only)

-- Only the status projection columns of common_run (run_status, started_at, completed_at) may be updated (2.1).
CREATE TRIGGER trg_common_run_identity_no_update
BEFORE UPDATE OF common_run_id, input_source_id, source_parse_run_id, mapping_ruleset_id,
                 normalization_ruleset_id, parser_ruleset_version, common_schema_version,
                 config_hash, idempotency_key, created_at
ON common_run
BEGIN
    SELECT RAISE(ABORT, 'common_run identity columns cannot be changed');
END;

-- A run in a terminal state (SUCCEEDED, PARTIAL, FAILED, CANCELLED) cannot change (5.4: failed or cancelled runs are not overwritten as successful).
CREATE TRIGGER trg_common_run_terminal_no_update
BEFORE UPDATE ON common_run
WHEN OLD.run_status IN ('SUCCEEDED', 'PARTIAL', 'FAILED', 'CANCELLED')
BEGIN
    SELECT RAISE(ABORT, 'common_run in a terminal state cannot be changed');
END;

CREATE TRIGGER trg_common_run_no_delete
BEFORE DELETE ON common_run
BEGIN
    SELECT RAISE(ABORT, 'common_run is append-only');
END;

CREATE TRIGGER trg_source_record_no_update
BEFORE UPDATE ON source_record
BEGIN
    SELECT RAISE(ABORT, 'source_record is append-only');
END;

CREATE TRIGGER trg_source_record_no_delete
BEFORE DELETE ON source_record
BEGIN
    SELECT RAISE(ABORT, 'source_record is append-only');
END;

CREATE TRIGGER trg_source_field_no_update
BEFORE UPDATE ON source_field
BEGIN
    SELECT RAISE(ABORT, 'source_field is append-only');
END;

CREATE TRIGGER trg_source_field_no_delete
BEFORE DELETE ON source_field
BEGIN
    SELECT RAISE(ABORT, 'source_field is append-only');
END;

CREATE TRIGGER trg_common_diagnostic_no_update
BEFORE UPDATE ON common_diagnostic
BEGIN
    SELECT RAISE(ABORT, 'common_diagnostic is append-only');
END;

CREATE TRIGGER trg_common_diagnostic_no_delete
BEFORE DELETE ON common_diagnostic
BEGIN
    SELECT RAISE(ABORT, 'common_diagnostic is append-only');
END;

CREATE TRIGGER trg_mapping_result_no_update
BEFORE UPDATE ON mapping_result
BEGIN
    SELECT RAISE(ABORT, 'mapping_result is append-only');
END;

CREATE TRIGGER trg_mapping_result_no_delete
BEFORE DELETE ON mapping_result
BEGIN
    SELECT RAISE(ABORT, 'mapping_result is append-only');
END;

CREATE TRIGGER trg_mapping_candidate_no_update
BEFORE UPDATE ON mapping_candidate
BEGIN
    SELECT RAISE(ABORT, 'mapping_candidate is append-only');
END;

CREATE TRIGGER trg_mapping_candidate_no_delete
BEFORE DELETE ON mapping_candidate
BEGIN
    SELECT RAISE(ABORT, 'mapping_candidate is append-only');
END;

CREATE TRIGGER trg_common_observation_no_update
BEFORE UPDATE ON common_observation
BEGIN
    SELECT RAISE(ABORT, 'common_observation is append-only');
END;

CREATE TRIGGER trg_common_observation_no_delete
BEFORE DELETE ON common_observation
BEGIN
    SELECT RAISE(ABORT, 'common_observation is append-only');
END;

-- Only pending normalization results may be updated, and their observation and ruleset cannot change (8.7 pending: not run yet).
CREATE TRIGGER trg_normalization_result_update_pending_only
BEFORE UPDATE ON normalization_result
WHEN OLD.normalization_status <> 'pending'
  OR NEW.normalization_result_id  IS NOT OLD.normalization_result_id
  OR NEW.observation_id           IS NOT OLD.observation_id
  OR NEW.normalization_ruleset_id IS NOT OLD.normalization_ruleset_id
BEGIN
    SELECT RAISE(ABORT, 'normalization_result can be updated only from pending');
END;

CREATE TRIGGER trg_normalization_result_no_delete
BEFORE DELETE ON normalization_result
BEGIN
    SELECT RAISE(ABORT, 'normalization_result is append-only');
END;

-- 10.2 Candidate keys exist only for held decisions (9.3 mapping_candidate: held candidates).
CREATE TRIGGER trg_mapping_candidate_held_only
BEFORE INSERT ON mapping_candidate
WHEN (SELECT mapping_status FROM mapping_result
      WHERE mapping_result_id = NEW.mapping_result_id) IS NOT 'held'
BEGIN
    SELECT RAISE(ABORT, 'mapping_candidate requires a held mapping_result');
END;

-- 10.3 A SEALED snapshot cannot change (10.1).
CREATE TRIGGER trg_common_snapshot_sealed_no_update
BEFORE UPDATE ON common_snapshot
WHEN OLD.snapshot_status = 'SEALED'
BEGIN
    SELECT RAISE(ABORT, 'sealed common_snapshot cannot be changed');
END;

CREATE TRIGGER trg_common_snapshot_no_delete
BEFORE DELETE ON common_snapshot
BEGIN
    SELECT RAISE(ABORT, 'common_snapshot is append-only');
END;

CREATE TRIGGER trg_snapshot_observation_sealed_no_insert
BEFORE INSERT ON snapshot_observation
WHEN (SELECT snapshot_status FROM common_snapshot
      WHERE common_snapshot_id = NEW.common_snapshot_id) = 'SEALED'
BEGIN
    SELECT RAISE(ABORT, 'sealed common_snapshot cannot be changed');
END;

CREATE TRIGGER trg_snapshot_observation_sealed_no_update
BEFORE UPDATE ON snapshot_observation
WHEN (SELECT snapshot_status FROM common_snapshot
      WHERE common_snapshot_id = OLD.common_snapshot_id) = 'SEALED'
BEGIN
    SELECT RAISE(ABORT, 'sealed common_snapshot cannot be changed');
END;

CREATE TRIGGER trg_snapshot_observation_sealed_no_delete
BEFORE DELETE ON snapshot_observation
WHEN (SELECT snapshot_status FROM common_snapshot
      WHERE common_snapshot_id = OLD.common_snapshot_id) = 'SEALED'
BEGIN
    SELECT RAISE(ABORT, 'sealed common_snapshot cannot be changed');
END;

-- 10.4 Observations added to a snapshot must come from the snapshot's common_run.
-- Path: common_observation → mapping_result → source_field → source_record → common_run
CREATE TRIGGER trg_snapshot_observation_same_run
BEFORE INSERT ON snapshot_observation
WHEN (SELECT r.common_run_id
      FROM common_observation o
      JOIN mapping_result m ON m.mapping_result_id = o.mapping_result_id
      JOIN source_field   f ON f.source_field_id   = m.source_field_id
      JOIN source_record  r ON r.source_record_id  = f.source_record_id
      WHERE o.observation_id = NEW.observation_id)
     IS NOT
     (SELECT common_run_id FROM common_snapshot
      WHERE common_snapshot_id = NEW.common_snapshot_id)
BEGIN
    SELECT RAISE(ABORT, 'observation does not belong to the snapshot common_run');
END;

-- 10.5 Run status transitions (5.3)
-- QUEUED → RUNNING → SUCCEEDED / PARTIAL / FAILED / CANCEL_REQUESTED → CANCELLED
-- QUEUED may also go to CANCEL_REQUESTED, CANCELLED or FAILED to cover cancellation or failure before start (to be confirmed at contract approval).
CREATE TRIGGER trg_common_run_transition
BEFORE UPDATE OF run_status ON common_run
WHEN NEW.run_status IS NOT OLD.run_status AND NOT (
       (OLD.run_status = 'QUEUED'           AND NEW.run_status IN ('RUNNING', 'CANCEL_REQUESTED', 'CANCELLED', 'FAILED'))
    OR (OLD.run_status = 'RUNNING'          AND NEW.run_status IN ('SUCCEEDED', 'PARTIAL', 'FAILED', 'CANCEL_REQUESTED'))
    OR (OLD.run_status = 'CANCEL_REQUESTED' AND NEW.run_status IN ('CANCELLED')))
BEGIN
    SELECT RAISE(ABORT, 'illegal run_status transition');
END;

-- 10.6 Nothing is added to a run in a terminal state (5.4)
CREATE TRIGGER trg_source_record_run_open
BEFORE INSERT ON source_record
WHEN (SELECT run_status FROM common_run WHERE common_run_id = NEW.common_run_id)
     IN ('SUCCEEDED', 'PARTIAL', 'FAILED', 'CANCELLED')
BEGIN
    SELECT RAISE(ABORT, 'common_run is in a terminal state');
END;

CREATE TRIGGER trg_common_diagnostic_run_open
BEFORE INSERT ON common_diagnostic
WHEN (SELECT run_status FROM common_run WHERE common_run_id = NEW.common_run_id)
     IN ('SUCCEEDED', 'PARTIAL', 'FAILED', 'CANCELLED')
BEGIN
    SELECT RAISE(ABORT, 'common_run is in a terminal state');
END;

CREATE TRIGGER trg_source_field_run_open
BEFORE INSERT ON source_field
WHEN (SELECT r.run_status FROM source_record sr
      JOIN common_run r ON r.common_run_id = sr.common_run_id
      WHERE sr.source_record_id = NEW.source_record_id)
     IN ('SUCCEEDED', 'PARTIAL', 'FAILED', 'CANCELLED')
BEGIN
    SELECT RAISE(ABORT, 'common_run is in a terminal state');
END;

CREATE TRIGGER trg_mapping_candidate_run_open
BEFORE INSERT ON mapping_candidate
WHEN (SELECT r.run_status FROM mapping_result m
      JOIN source_field f ON f.source_field_id = m.source_field_id
      JOIN source_record sr ON sr.source_record_id = f.source_record_id
      JOIN common_run r ON r.common_run_id = sr.common_run_id
      WHERE m.mapping_result_id = NEW.mapping_result_id)
     IN ('SUCCEEDED', 'PARTIAL', 'FAILED', 'CANCELLED')
BEGIN
    SELECT RAISE(ABORT, 'common_run is in a terminal state');
END;

CREATE TRIGGER trg_common_observation_run_open
BEFORE INSERT ON common_observation
WHEN (SELECT r.run_status FROM mapping_result m
      JOIN source_field f ON f.source_field_id = m.source_field_id
      JOIN source_record sr ON sr.source_record_id = f.source_record_id
      JOIN common_run r ON r.common_run_id = sr.common_run_id
      WHERE m.mapping_result_id = NEW.mapping_result_id)
     IN ('SUCCEEDED', 'PARTIAL', 'FAILED', 'CANCELLED')
BEGIN
    SELECT RAISE(ABORT, 'common_run is in a terminal state');
END;

-- 10.7 A record's parent must already be loaded (8.6 source.parent_ref)
-- This blocks cycles created by one multi-row INSERT. Records are append-only, so no cycle can appear later.
CREATE TRIGGER trg_source_record_parent_first
BEFORE INSERT ON source_record
WHEN NEW.parent_record_id IS NOT NULL
 AND NOT EXISTS (SELECT 1 FROM source_record
                 WHERE source_record_id = NEW.parent_record_id AND common_run_id = NEW.common_run_id)
BEGIN
    SELECT RAISE(ABORT, 'parent source_record must be inserted before its child in the same common_run');
END;

-- 10.8 Cross-table consistency of mapping decisions (8.4, 5.4)
CREATE TRIGGER trg_mapping_result_consistency
BEFORE INSERT ON mapping_result
BEGIN
    -- Only the run's mapping ruleset may be used (5.4: a new ruleset version means a new common_run).
    SELECT RAISE(ABORT, 'mapping_ruleset_id differs from common_run.mapping_ruleset_id')
    WHERE NEW.mapping_ruleset_id IS NOT
          (SELECT r.mapping_ruleset_id FROM source_field f
           JOIN source_record sr ON sr.source_record_id = f.source_record_id
           JOIN common_run r ON r.common_run_id = sr.common_run_id
           WHERE f.source_field_id = NEW.source_field_id);
    -- No decisions are added to a run in a terminal state (5.4).
    SELECT RAISE(ABORT, 'common_run is in a terminal state')
    WHERE (SELECT r.run_status FROM source_field f
           JOIN source_record sr ON sr.source_record_id = f.source_record_id
           JOIN common_run r ON r.common_run_id = sr.common_run_id
           WHERE f.source_field_id = NEW.source_field_id) IN ('SUCCEEDED', 'PARTIAL', 'FAILED', 'CANCELLED');
    -- An unreadable field cannot be mapped (8.4 step 7: a read failure is error).
    SELECT RAISE(ABORT, 'unreadable field cannot be mapped')
    WHERE NEW.mapping_status = 'mapped'
      AND (SELECT value_state FROM source_field WHERE source_field_id = NEW.source_field_id) = 'unreadable';
    -- The rule's platform, record_kind and field_path must match the field (8.4 step 1).
    SELECT RAISE(ABORT, 'mapping_rule does not match platform/record_kind/field_path')
    WHERE NEW.mapping_rule_id IS NOT NULL
      AND NOT EXISTS (SELECT 1 FROM mapping_rule mr, source_field f, source_record sr
                      WHERE mr.mapping_rule_id = NEW.mapping_rule_id
                        AND f.source_field_id = NEW.source_field_id
                        AND sr.source_record_id = f.source_record_id
                        AND mr.platform = sr.platform AND mr.record_kind = sr.record_kind
                        AND mr.field_path = f.field_path);
    -- Mapping selects a common key (8.4 step 4).
    SELECT RAISE(ABORT, 'selected key must be a common key')
    WHERE NEW.selected_key_id IS NOT NULL
      AND (SELECT key_type FROM key_definition WHERE key_definition_id = NEW.selected_key_id) IS NOT 'common';
    -- The diagnostic of an error decision must describe the same field and carry scope and locator (8.4 error).
    SELECT RAISE(ABORT, 'diagnostic must describe this field and carry scope and locator')
    WHERE NEW.diagnostic_id IS NOT NULL
      AND NOT EXISTS (SELECT 1 FROM common_diagnostic d
                      WHERE d.diagnostic_id = NEW.diagnostic_id
                        AND d.source_field_id = NEW.source_field_id
                        AND d.scope IS NOT NULL AND d.locator IS NOT NULL);
END;

CREATE TRIGGER trg_mapping_rule_common_key
BEFORE INSERT ON mapping_rule
WHEN (SELECT key_type FROM key_definition WHERE key_definition_id = NEW.key_definition_id) IS NOT 'common'
BEGIN
    SELECT RAISE(ABORT, 'mapping_rule must target a common key');
END;

-- 10.9 Cross-table consistency of normalization results (8.3, 8.7)
CREATE TRIGGER trg_normalization_result_consistency_ins
BEFORE INSERT ON normalization_result
BEGIN
    -- The normalization rule's key must equal the observation's key.
    SELECT RAISE(ABORT, 'normalization_rule key differs from observation key')
    WHERE NEW.normalization_rule_id IS NOT NULL
      AND (SELECT key_definition_id FROM normalization_rule WHERE normalization_rule_id = NEW.normalization_rule_id)
          IS NOT (SELECT key_definition_id FROM common_observation WHERE observation_id = NEW.observation_id);
    -- skipped_null only for an explicit NULL, succeeded only for a present value (8.3, 8.7).
    SELECT RAISE(ABORT, 'normalization_status inconsistent with source value_state')
    FROM (SELECT f.value_state FROM common_observation o
          JOIN mapping_result m ON m.mapping_result_id = o.mapping_result_id
          JOIN source_field f ON f.source_field_id = m.source_field_id
          WHERE o.observation_id = NEW.observation_id) AS v
    WHERE (NEW.normalization_status = 'skipped_null' AND v.value_state IS NOT 'null')
       OR (NEW.normalization_status = 'succeeded' AND v.value_state IS NOT 'present');
    -- The diagnostic must belong to the same run.
    SELECT RAISE(ABORT, 'diagnostic must belong to the observation common_run')
    WHERE NEW.diagnostic_id IS NOT NULL
      AND (SELECT common_run_id FROM common_diagnostic WHERE diagnostic_id = NEW.diagnostic_id) IS NOT
          (SELECT sr.common_run_id FROM common_observation o
           JOIN mapping_result m ON m.mapping_result_id = o.mapping_result_id
           JOIN source_field f ON f.source_field_id = m.source_field_id
           JOIN source_record sr ON sr.source_record_id = f.source_record_id
           WHERE o.observation_id = NEW.observation_id);
    -- No results are added to a run in a terminal state (5.4).
    SELECT RAISE(ABORT, 'common_run is in a terminal state')
    WHERE (SELECT r.run_status FROM common_observation o
           JOIN mapping_result m ON m.mapping_result_id = o.mapping_result_id
           JOIN source_field f ON f.source_field_id = m.source_field_id
           JOIN source_record sr ON sr.source_record_id = f.source_record_id
           JOIN common_run r ON r.common_run_id = sr.common_run_id
           WHERE o.observation_id = NEW.observation_id) IN ('SUCCEEDED', 'PARTIAL', 'FAILED', 'CANCELLED');
END;

CREATE TRIGGER trg_normalization_result_consistency_upd
BEFORE UPDATE ON normalization_result
BEGIN
    SELECT RAISE(ABORT, 'normalization_rule key differs from observation key')
    WHERE NEW.normalization_rule_id IS NOT NULL
      AND (SELECT key_definition_id FROM normalization_rule WHERE normalization_rule_id = NEW.normalization_rule_id)
          IS NOT (SELECT key_definition_id FROM common_observation WHERE observation_id = NEW.observation_id);
    SELECT RAISE(ABORT, 'normalization_status inconsistent with source value_state')
    FROM (SELECT f.value_state FROM common_observation o
          JOIN mapping_result m ON m.mapping_result_id = o.mapping_result_id
          JOIN source_field f ON f.source_field_id = m.source_field_id
          WHERE o.observation_id = NEW.observation_id) AS v
    WHERE (NEW.normalization_status = 'skipped_null' AND v.value_state IS NOT 'null')
       OR (NEW.normalization_status = 'succeeded' AND v.value_state IS NOT 'present');
END;

-- 10.10 Additional snapshot freezing rules (9.4, 10.1)
-- Keys of a snapshot observation cannot change. Moving one means delete then insert, and the insert is checked by the 10.3 and 10.4 triggers.
CREATE TRIGGER trg_snapshot_observation_keys_no_update
BEFORE UPDATE OF common_snapshot_id, observation_id ON snapshot_observation
WHEN NEW.common_snapshot_id IS NOT OLD.common_snapshot_id OR NEW.observation_id IS NOT OLD.observation_id
BEGIN
    SELECT RAISE(ABORT, 'snapshot_observation keys cannot be changed');
END;

-- A snapshot's run and input are fixed at creation.
CREATE TRIGGER trg_common_snapshot_lineage_no_update
BEFORE UPDATE OF common_run_id, input_source_id ON common_snapshot
WHEN NEW.common_run_id IS NOT OLD.common_run_id OR NEW.input_source_id IS NOT OLD.input_source_id
BEGIN
    SELECT RAISE(ABORT, 'common_snapshot lineage cannot be changed');
END;

-- A snapshot that selects a pending normalization result cannot be sealed.
CREATE TRIGGER trg_common_snapshot_seal_no_pending
BEFORE UPDATE OF snapshot_status ON common_snapshot
WHEN NEW.snapshot_status = 'SEALED'
 AND EXISTS (SELECT 1 FROM snapshot_observation so
             JOIN normalization_result n ON n.normalization_result_id = so.normalization_result_id
             WHERE so.common_snapshot_id = NEW.common_snapshot_id AND n.normalization_status = 'pending')
BEGIN
    SELECT RAISE(ABORT, 'cannot seal a snapshot that selects a pending normalization_result');
END;

-- 10.11 Rules and the key dictionary are immutable once written (8.7: transform rules and versions are stored)
-- A ruleset's status may change; identity columns of a published ruleset (published_at set) cannot.
CREATE TRIGGER trg_mapping_rule_no_update
BEFORE UPDATE ON mapping_rule
BEGIN
    SELECT RAISE(ABORT, 'mapping_rule is immutable');
END;

CREATE TRIGGER trg_mapping_rule_no_delete
BEFORE DELETE ON mapping_rule
BEGIN
    SELECT RAISE(ABORT, 'mapping_rule is immutable');
END;

CREATE TRIGGER trg_normalization_rule_no_update
BEFORE UPDATE ON normalization_rule
BEGIN
    SELECT RAISE(ABORT, 'normalization_rule is immutable');
END;

CREATE TRIGGER trg_normalization_rule_no_delete
BEFORE DELETE ON normalization_rule
BEGIN
    SELECT RAISE(ABORT, 'normalization_rule is immutable');
END;

CREATE TRIGGER trg_key_definition_no_update
BEFORE UPDATE ON key_definition
BEGIN
    SELECT RAISE(ABORT, 'key_definition is immutable');
END;

CREATE TRIGGER trg_key_definition_no_delete
BEFORE DELETE ON key_definition
BEGIN
    SELECT RAISE(ABORT, 'key_definition is immutable');
END;

CREATE TRIGGER trg_mapping_ruleset_published_no_update
BEFORE UPDATE OF mapping_ruleset_id, name, version, content_hash, published_at ON mapping_ruleset
WHEN OLD.published_at IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'published mapping_ruleset cannot be changed');
END;

CREATE TRIGGER trg_normalization_ruleset_published_no_update
BEFORE UPDATE OF normalization_ruleset_id, name, version, content_hash, published_at ON normalization_ruleset
WHEN OLD.published_at IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'published normalization_ruleset cannot be changed');
END;
