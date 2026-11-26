-- Optional extension of canonical Common v4. Never changes migrations 0001-0004.
-- GNSS_NATIVE preserves unverified native angular coordinates; SOURCE_LOCAL retains original axes.
CREATE TEMP TABLE migration_guard (user_version INTEGER CHECK(user_version=4));
INSERT INTO migration_guard SELECT user_version FROM pragma_user_version;
DROP TABLE migration_guard;
PRAGMA foreign_keys=OFF;
PRAGMA legacy_alter_table=ON;
BEGIN IMMEDIATE;

CREATE TABLE new_value_basis (
    basis_id         TEXT PRIMARY KEY,
    common_run_id    TEXT NOT NULL REFERENCES common_run (common_run_id),
    basis_kind       TEXT NOT NULL,
    basis_key        TEXT NOT NULL,
    unit             TEXT NOT NULL CHECK (unit IN ('s', 'deg', 'm', 'deg+m')),
    time_basis       TEXT CHECK (time_basis IN ('UTC', 'relative')),
    coordinate_frame TEXT CHECK (coordinate_frame IN ('WGS84', 'GNSS_NATIVE', 'SOURCE_LOCAL', 'NEU', 'WGS84+NEU')),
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
           OR (coordinate_frame IN ('WGS84', 'GNSS_NATIVE') AND unit = 'deg')
           OR (coordinate_frame IN ('NEU', 'SOURCE_LOCAL') AND unit = 'm')
           OR (coordinate_frame = 'WGS84+NEU' AND unit = 'deg+m')),
    CHECK (unit NOT IN ('deg', 'deg+m') OR coordinate_frame IS NOT NULL)
) STRICT;

INSERT INTO new_value_basis SELECT * FROM value_basis;
DROP TABLE value_basis;
ALTER TABLE new_value_basis RENAME TO value_basis;

CREATE TRIGGER trg_value_basis_kind
BEFORE INSERT ON value_basis
BEGIN
    SELECT RAISE(ABORT, 'value_basis.basis_kind must be time, position or height')
    WHERE NEW.basis_kind NOT IN ('time', 'position', 'height');
    SELECT RAISE(ABORT, 'a time basis must use unit s')
    WHERE (NEW.basis_kind = 'time') <> (NEW.unit = 's');
    SELECT RAISE(ABORT, 'a position basis must have a coordinate frame')
    WHERE (NEW.basis_kind = 'position') <> (NEW.coordinate_frame IS NOT NULL);
    SELECT RAISE(ABORT, 'a height basis must use unit m')
    WHERE NEW.basis_kind = 'height' AND NEW.unit <> 'm';
END;

CREATE TRIGGER trg_value_basis_no_update
BEFORE UPDATE ON value_basis
BEGIN
    SELECT RAISE(ABORT, 'value_basis definitions are not overwritten');
END;

PRAGMA user_version=5;
COMMIT;
PRAGMA legacy_alter_table=OFF;
PRAGMA foreign_keys=ON;
