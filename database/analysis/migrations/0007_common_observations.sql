-- What a plugin hands over under the common contract common.observations.v1 and what the engine reads of it (spec
-- 11, steps 4 and 9, issue #171): reported measurements, the definitions of the control axes and the meaning of a
-- state code in the common vocabulary. The contract is docs/contracts/common-observations-v1.md; what the engine
-- makes of it is in docs/contracts/analysis-observations.md. Nothing here is a request, an execution, an action or
-- a compound event, and the tables of the earlier steps are made as before.
--   measurement_series       the values of one reported or derived quantity that may stand in one row: one source,
--                            session, unit, reference, source field, kind of time, timeline and clock. Values of two
--                            references, two fields or two clocks are two series and are never merged, and none of
--                            them is a height or a distance the engine computes
--   measurement_value        one value of a series, with the COMMON row that holds it
--   control_axis_definition  one definition of a control axis a plugin gives with its grounds: unit, range, neutral
--                            band, direction and the scope it holds in
--   control_input_part       the samples in a row of a control input stretch that require the same axes and stand
--                            under one definition of each, read as neutral, non_neutral or unknown. The three add
--                            up to the samples
--   control_input_part_axis  the same for one axis of a part, with the definition applied
--   observation_diagnostic   what was not read and why (engine), and what the plugin says it could not give (producer)
-- control_input_axis keeps the raw values of an axis over a stretch and now says how many of them a valid definition
-- reads as neutral or non_neutral; without one activity stays undetermined. state_interval names the common meaning
-- of the value (semantic_key) when the codebook entry of the event gives a valid one.

-- Runs only on user_version 6.
CREATE TEMP TABLE migration_guard (user_version INTEGER CHECK (user_version = 6));
INSERT INTO migration_guard SELECT user_version FROM pragma_user_version;
DROP TABLE migration_guard;

BEGIN IMMEDIATE;

ALTER TABLE state_interval ADD COLUMN semantic_key TEXT;

-- control_input_axis: the counts under a definition, and activity no longer fixed to undetermined
CREATE TABLE new_control_input_axis (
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
    neutral         INTEGER NOT NULL CHECK (neutral >= 0),
    non_neutral     INTEGER NOT NULL CHECK (non_neutral >= 0),
    unknown         INTEGER NOT NULL CHECK (unknown >= 0),
    activity        TEXT NOT NULL CHECK (activity IN ('undetermined', 'neutral', 'non_neutral')),
    PRIMARY KEY (event_id, axis),
    CHECK (neutral + non_neutral + unknown = records),
    CHECK (activity = CASE WHEN non_neutral > 0 THEN 'non_neutral' WHEN neutral = records THEN 'neutral'
                           ELSE 'undetermined' END)
) STRICT;

INSERT INTO new_control_input_axis
SELECT event_id, axis, records, repeated_times, min_value, max_value, first_value, last_value, distinct_values,
       changes, 0, 0, records, 'undetermined'
FROM control_input_axis;

DROP TABLE control_input_axis;
ALTER TABLE new_control_input_axis RENAME TO control_input_axis;

CREATE TRIGGER trg_control_input_axis_event
BEFORE INSERT ON control_input_axis
BEGIN
    SELECT RAISE(ABORT, 'a control axis belongs to a control_input event')
    WHERE (SELECT event_type FROM event WHERE event_id = NEW.event_id) IS NOT 'control_input';
END;

CREATE TABLE control_axis_definition (
    definition_ref  INTEGER PRIMARY KEY,
    analysis_run_id INTEGER NOT NULL REFERENCES analysis_run (analysis_run_id),
    axis            TEXT NOT NULL CHECK (axis IN ('aileron', 'elevator', 'throttle', 'rudder')),
    definition_id   TEXT NOT NULL,
    unit            TEXT,
    minimum         REAL,
    maximum         REAL,
    neutral_low     REAL,
    neutral_high    REAL,
    direction       TEXT,
    basis           TEXT NOT NULL CHECK (json_valid(basis) AND json_type(basis) = 'object'),
    scope           TEXT NOT NULL CHECK (json_valid(scope) AND json_type(scope) = 'object'),
    records         INTEGER NOT NULL CHECK (records >= 1),
    first_record_id INTEGER NOT NULL REFERENCES norm_record (record_id),
    last_record_id  INTEGER NOT NULL REFERENCES norm_record (record_id),
    CHECK ((minimum IS NULL) = (maximum IS NULL)),
    CHECK (minimum IS NULL OR minimum < maximum),
    CHECK ((neutral_low IS NULL) = (neutral_high IS NULL)),
    CHECK (neutral_low IS NULL OR (minimum IS NOT NULL AND minimum <= neutral_low AND neutral_low <= neutral_high
                                   AND neutral_high <= maximum))
) STRICT;

CREATE TABLE control_input_part (
    part_id         INTEGER PRIMARY KEY,
    event_id        INTEGER NOT NULL REFERENCES event (event_id),
    part_no         INTEGER NOT NULL CHECK (part_no >= 0),
    record_id       INTEGER NOT NULL REFERENCES norm_record (record_id),
    until_record_id INTEGER NOT NULL REFERENCES norm_record (record_id),
    records         INTEGER NOT NULL CHECK (records >= 1),
    neutral         INTEGER NOT NULL CHECK (neutral >= 0),
    non_neutral     INTEGER NOT NULL CHECK (non_neutral >= 0),
    unknown         INTEGER NOT NULL CHECK (unknown >= 0),
    unknown_reasons TEXT NOT NULL CHECK (json_valid(unknown_reasons) AND json_type(unknown_reasons) = 'object'),
    UNIQUE (event_id, part_no),
    CHECK (neutral + non_neutral + unknown = records)
) STRICT;

CREATE TRIGGER trg_control_input_part_event
BEFORE INSERT ON control_input_part
BEGIN
    SELECT RAISE(ABORT, 'a part belongs to a control_input event')
    WHERE (SELECT event_type FROM event WHERE event_id = NEW.event_id) IS NOT 'control_input';
END;

CREATE TABLE control_input_part_axis (
    part_id         INTEGER NOT NULL REFERENCES control_input_part (part_id),
    axis            TEXT NOT NULL CHECK (axis IN ('aileron', 'elevator', 'throttle', 'rudder')),
    definition_ref  INTEGER REFERENCES control_axis_definition (definition_ref),
    neutral         INTEGER NOT NULL CHECK (neutral >= 0),
    non_neutral     INTEGER NOT NULL CHECK (non_neutral >= 0),
    unknown         INTEGER NOT NULL CHECK (unknown >= 0),
    unknown_reasons TEXT NOT NULL CHECK (json_valid(unknown_reasons) AND json_type(unknown_reasons) = 'object'),
    PRIMARY KEY (part_id, axis),
    CHECK (definition_ref IS NOT NULL OR neutral + non_neutral = 0)
) STRICT;

CREATE TRIGGER trg_control_input_part_axis_counts
BEFORE INSERT ON control_input_part_axis
BEGIN
    SELECT RAISE(ABORT, 'the readings of an axis add up to the samples of its part')
    WHERE NEW.neutral + NEW.non_neutral + NEW.unknown
       IS NOT (SELECT records FROM control_input_part WHERE part_id = NEW.part_id);
    SELECT RAISE(ABORT, 'a definition applies to its own axis')
    WHERE NEW.definition_ref IS NOT NULL
      AND (SELECT axis FROM control_axis_definition WHERE definition_ref = NEW.definition_ref) IS NOT NEW.axis;
END;

CREATE TABLE measurement_series (
    series_id           INTEGER PRIMARY KEY,
    analysis_run_id     INTEGER NOT NULL REFERENCES analysis_run (analysis_run_id),
    session_id          INTEGER REFERENCES flight_session (session_id),
    quantity            TEXT NOT NULL CHECK (quantity IN ('distance_from_home', 'travelled_distance', 'height',
                                                          'acceleration_norm')),
    unit                TEXT NOT NULL CHECK (unit IN ('m', 'g', 'm/s2')),
    value_kind          TEXT NOT NULL CHECK (value_kind IN ('reported', 'derived')),
    reference_kind      TEXT NOT NULL CHECK (reference_kind IN ('home', 'takeoff', 'msl', 'local', 'sensor', 'unknown')),
    reference_key       TEXT,
    reference_status    TEXT NOT NULL CHECK (reference_status IN ('supported', 'unconfirmed')),
    source_fields       TEXT NOT NULL CHECK (json_valid(source_fields) AND json_type(source_fields) = 'array'),
    time_kind           TEXT NOT NULL CHECK (time_kind IN ('sensor_sample', 'app_record', 'app_receipt_alignment',
                                                           'unknown')),
    time_status         TEXT NOT NULL CHECK (time_status IN ('available', 'unavailable', 'ambiguous')),
    timeline            TEXT,
    clock               TEXT,
    basis               TEXT NOT NULL CHECK (json_valid(basis) AND json_type(basis) = 'object'),
    derivation          TEXT CHECK (derivation IS NULL OR (json_valid(derivation) AND json_type(derivation) = 'object')),
    samples             INTEGER NOT NULL CHECK (samples >= 1),
    repeated_times      INTEGER NOT NULL CHECK (repeated_times >= 0 AND repeated_times < samples),
    first_record_id     INTEGER NOT NULL REFERENCES norm_record (record_id),
    last_record_id      INTEGER NOT NULL REFERENCES norm_record (record_id),
    from_at             REAL,
    to_at               REAL CHECK (to_at IS NULL OR to_at >= from_at),
    first_value         REAL NOT NULL,
    last_value          REAL NOT NULL,
    min_value           REAL NOT NULL,
    max_value           REAL NOT NULL CHECK (max_value >= min_value),
    min_record_id       INTEGER NOT NULL REFERENCES norm_record (record_id),
    max_record_id       INTEGER NOT NULL REFERENCES norm_record (record_id),
    CHECK ((value_kind = 'derived') = (derivation IS NOT NULL)),
    CHECK ((timeline IS NULL) = (from_at IS NULL) AND (timeline IS NULL) = (to_at IS NULL)),
    CHECK (time_status = 'available' OR timeline IS NULL),
    CHECK (reference_status = 'unconfirmed' OR (reference_key IS NOT NULL AND reference_kind <> 'unknown'))
) STRICT;

CREATE INDEX ix_measurement_series_session ON measurement_series (session_id, quantity);

CREATE TABLE measurement_value (
    series_id    INTEGER NOT NULL REFERENCES measurement_series (series_id),
    record_id    INTEGER NOT NULL REFERENCES norm_record (record_id),
    source_table TEXT NOT NULL CHECK (source_table IN ('time_position', 'behavior', 'control')),
    occurrence   INTEGER NOT NULL CHECK (occurrence >= 0),
    item         TEXT NOT NULL,
    value        REAL NOT NULL,
    at           REAL,
    PRIMARY KEY (record_id, source_table, occurrence, item)
) STRICT, WITHOUT ROWID;

CREATE INDEX ix_measurement_value_series ON measurement_value (series_id, at);

CREATE TRIGGER trg_measurement_value_same_run
BEFORE INSERT ON measurement_value
BEGIN
    SELECT RAISE(ABORT, 'a measurement value must lie in the analysis run of its series')
    WHERE (SELECT analysis_run_id FROM norm_record WHERE record_id = NEW.record_id)
       IS NOT (SELECT analysis_run_id FROM measurement_series WHERE series_id = NEW.series_id);
END;

CREATE TABLE observation_diagnostic (
    diagnostic_id   INTEGER PRIMARY KEY,
    analysis_run_id INTEGER NOT NULL REFERENCES analysis_run (analysis_run_id),
    origin          TEXT NOT NULL CHECK (origin IN ('producer', 'engine')),
    part            TEXT NOT NULL CHECK (part IN ('envelope', 'measurement', 'control_axis', 'state_semantic')),
    source_table    TEXT NOT NULL CHECK (source_table IN ('time_position', 'behavior', 'control')),
    subject         TEXT,
    code            TEXT NOT NULL,
    reason          TEXT,
    records         INTEGER NOT NULL CHECK (records >= 1),
    first_record_id INTEGER NOT NULL REFERENCES norm_record (record_id),
    last_record_id  INTEGER NOT NULL REFERENCES norm_record (record_id)
) STRICT;

PRAGMA user_version = 7;
COMMIT;
