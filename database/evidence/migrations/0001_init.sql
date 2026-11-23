-- SQLite. Enable foreign keys on every connection that opens the evidence DB.
-- IDs use the 16 bytes of a UUID. Timestamps use ISO 8601 text.
PRAGMA foreign_keys = ON;
BEGIN IMMEDIATE;

CREATE TABLE investigation_case (
    case_id                 BLOB PRIMARY KEY CHECK (length(case_id) = 16),
    case_name               TEXT NOT NULL,
    case_number             TEXT NOT NULL UNIQUE,
    case_status             TEXT NOT NULL,
    evidence_revision       INTEGER NOT NULL DEFAULT 0 CHECK (evidence_revision >= 0),
    inventory_manifest_hash TEXT,
    workspace_uri           TEXT NOT NULL,
    opened_at               TEXT NOT NULL,
    closed_at               TEXT
) STRICT;

CREATE TABLE input_source (
    input_source_id    BLOB PRIMARY KEY CHECK (length(input_source_id) = 16),
    case_id            BLOB NOT NULL REFERENCES investigation_case(case_id),
    source_kind        TEXT NOT NULL,
    original_uri       TEXT NOT NULL,
    acquisition_source TEXT,
    acquired_at        TEXT,
    source_metadata    TEXT CHECK (json_valid(source_metadata)),
    source_sha256      TEXT CHECK (length(source_sha256) = 64 AND source_sha256 NOT GLOB '*[^0-9A-Fa-f]*'),
    source_platform    TEXT,
    CHECK (upper(source_kind) <> 'FS_FOLDER' OR source_sha256 IS NULL)
) STRICT;

CREATE INDEX ix_input_source_case ON input_source(case_id);

CREATE TABLE file_entry (
    file_entry_id   BLOB PRIMARY KEY CHECK (length(file_entry_id) = 16),
    input_source_id BLOB NOT NULL REFERENCES input_source(input_source_id),
    parent_file_id  BLOB,
    entry_type      TEXT NOT NULL,
    logical_path    TEXT NOT NULL,
    vfs_path_spec   TEXT CHECK (json_valid(vfs_path_spec)),
    size_bytes      INTEGER CHECK (size_bytes >= 0),
    sha256          TEXT CHECK (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9A-Fa-f]*'),
    hash_status     TEXT NOT NULL,
    access_state    TEXT NOT NULL,
    discovered_at   TEXT NOT NULL,
    UNIQUE (input_source_id, file_entry_id),
    FOREIGN KEY (input_source_id, parent_file_id)
        REFERENCES file_entry(input_source_id, file_entry_id),
    CHECK (parent_file_id <> file_entry_id)
) STRICT;

CREATE INDEX ix_file_entry_parent ON file_entry(input_source_id, parent_file_id);

CREATE TRIGGER file_entry_added AFTER INSERT ON file_entry
BEGIN
    UPDATE investigation_case
    SET evidence_revision = evidence_revision + 1, inventory_manifest_hash = NULL
    WHERE case_id = (SELECT case_id FROM input_source WHERE input_source_id = NEW.input_source_id);
END;

CREATE TABLE file_relation (
    file_relation_id BLOB PRIMARY KEY CHECK (length(file_relation_id) = 16),
    from_file_id     BLOB NOT NULL REFERENCES file_entry(file_entry_id),
    to_file_id       BLOB NOT NULL REFERENCES file_entry(file_entry_id),
    relation_type    TEXT NOT NULL,
    basis            TEXT,
    confidence       REAL
) STRICT;

CREATE INDEX ix_file_relation_from ON file_relation(from_file_id);
CREATE INDEX ix_file_relation_to ON file_relation(to_file_id);

CREATE TABLE parsing_target (
    target_id          BLOB PRIMARY KEY CHECK (length(target_id) = 16),
    case_id            BLOB NOT NULL REFERENCES investigation_case(case_id),
    manufacturer       TEXT,
    device_model       TEXT,
    data_format        TEXT,
    format_version     TEXT,
    profile_key        TEXT,
    profile_version    TEXT,
    decision_source    TEXT,
    decision_basis     TEXT,
    confidence         REAL,
    target_fingerprint TEXT NOT NULL,
    target_status      TEXT NOT NULL CHECK (target_status IN ('READY', 'BLOCKED', 'INVALID', 'EXCLUDED')),
    created_at         TEXT NOT NULL,
    UNIQUE (case_id, target_fingerprint)
) STRICT;

-- Registration must commit a target together with at least one member, and check
-- that each member's input source belongs to the target's case.
CREATE TABLE target_file (
    target_file_id        BLOB PRIMARY KEY CHECK (length(target_file_id) = 16),
    target_id             BLOB NOT NULL REFERENCES parsing_target(target_id),
    file_entry_id         BLOB NOT NULL REFERENCES file_entry(file_entry_id),
    file_role             TEXT NOT NULL,
    is_required           INTEGER NOT NULL CHECK (is_required IN (0, 1)),
    content_hash_snapshot TEXT CHECK (length(content_hash_snapshot) = 64 AND content_hash_snapshot NOT GLOB '*[^0-9A-Fa-f]*')
) STRICT;

CREATE INDEX ix_target_file_target ON target_file(target_id);
CREATE INDEX ix_target_file_entry ON target_file(file_entry_id);

CREATE TABLE parse_run (
    parse_run_id        BLOB PRIMARY KEY CHECK (length(parse_run_id) = 16),
    target_id           BLOB NOT NULL REFERENCES parsing_target(target_id),
    attempt_number      INTEGER NOT NULL CHECK (attempt_number >= 1),
    plugin_id           TEXT NOT NULL,
    plugin_version      TEXT NOT NULL,
    parser_version      TEXT,
    config_hash         TEXT,
    parse_status        TEXT NOT NULL CHECK (parse_status IN ('RUNNING', 'SUCCEEDED', 'FAILED', 'CANCELLED', 'INTERRUPTED')),
    error_code          TEXT,
    parsed_record_count INTEGER CHECK (parsed_record_count >= 0),
    started_at          TEXT NOT NULL,
    finished_at         TEXT,
    UNIQUE (target_id, attempt_number),
    CHECK (parse_status = 'FAILED' OR error_code IS NULL),
    CHECK (parse_status <> 'RUNNING' OR finished_at IS NULL)
) STRICT;

-- WITHOUT ROWID ensures the only key a REPLACE can collide with is audit_event_id.
CREATE TABLE audit_event (
    audit_event_id BLOB PRIMARY KEY CHECK (length(audit_event_id) = 16),
    case_id        BLOB NOT NULL REFERENCES investigation_case(case_id),
    file_entry_id  BLOB REFERENCES file_entry(file_entry_id),
    target_id      BLOB REFERENCES parsing_target(target_id),
    parse_run_id   BLOB REFERENCES parse_run(parse_run_id),
    event_type     TEXT NOT NULL,
    actor_ref      TEXT,
    reason_code    TEXT,
    event_detail   TEXT CHECK (json_valid(event_detail)),
    occurred_at    TEXT NOT NULL
) STRICT, WITHOUT ROWID;

CREATE INDEX ix_audit_event_timeline ON audit_event(case_id, occurred_at);
CREATE INDEX ix_audit_event_file ON audit_event(file_entry_id) WHERE file_entry_id IS NOT NULL;
CREATE INDEX ix_audit_event_target ON audit_event(target_id) WHERE target_id IS NOT NULL;
CREATE INDEX ix_audit_event_run ON audit_event(parse_run_id) WHERE parse_run_id IS NOT NULL;

CREATE TRIGGER audit_event_no_update BEFORE UPDATE ON audit_event
BEGIN
    SELECT RAISE(ABORT, 'audit_event is append-only');
END;

CREATE TRIGGER audit_event_no_delete BEFORE DELETE ON audit_event
BEGIN
    SELECT RAISE(ABORT, 'audit_event is append-only');
END;

CREATE TRIGGER audit_event_no_replace BEFORE INSERT ON audit_event
WHEN EXISTS (SELECT 1 FROM audit_event WHERE audit_event_id = NEW.audit_event_id)
BEGIN
    SELECT RAISE(ABORT, 'audit_event is append-only');
END;

PRAGMA user_version = 1;
COMMIT;
