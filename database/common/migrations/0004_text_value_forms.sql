-- Forms of a boolean and of a grouped value in the text columns that receive them (integrated spec 9.5):
-- behavior.flight_state, control.request_result and control.command_state.
--   text           stored as it is
--   boolean        '1' for true, '0' for false; the words true and false are rejected
--   grouped value  one JSON object keyed by its source field names; a value that starts with '{' must be valid JSON
-- A grouped value is several source fields mapped to one column, such as a result code with its mode code.

-- Runs only on user_version 3 (after 0003).
CREATE TEMP TABLE migration_guard (user_version INTEGER CHECK (user_version = 3));
INSERT INTO migration_guard SELECT user_version FROM pragma_user_version;
DROP TABLE migration_guard;

-- Stops before any change when a stored row does not follow the forms.
CREATE TEMP TABLE migration_guard (rows_out_of_form INTEGER CHECK (rows_out_of_form = 0));
INSERT INTO migration_guard
SELECT (SELECT count(*) FROM behavior
        WHERE lower(flight_state) IN ('true', 'false')
           OR (substr(flight_state, 1, 1) = '{' AND NOT json_valid(flight_state)))
     + (SELECT count(*) FROM control
        WHERE lower(request_result) IN ('true', 'false')
           OR lower(command_state) IN ('true', 'false')
           OR (substr(request_result, 1, 1) = '{' AND NOT json_valid(request_result))
           OR (substr(command_state, 1, 1) = '{' AND NOT json_valid(command_state)));
DROP TABLE migration_guard;

PRAGMA foreign_keys = ON;
BEGIN IMMEDIATE;

CREATE TRIGGER trg_behavior_text_form
BEFORE INSERT ON behavior
BEGIN
    SELECT RAISE(ABORT, 'a boolean in behavior.flight_state is stored as 1 or 0')
    WHERE lower(NEW.flight_state) IN ('true', 'false');
    SELECT RAISE(ABORT, 'a grouped value in behavior.flight_state is stored as one JSON object')
    WHERE substr(NEW.flight_state, 1, 1) = '{' AND NOT json_valid(NEW.flight_state);
END;

CREATE TRIGGER trg_behavior_text_form_update
BEFORE UPDATE OF flight_state ON behavior
BEGIN
    SELECT RAISE(ABORT, 'a boolean in behavior.flight_state is stored as 1 or 0')
    WHERE lower(NEW.flight_state) IN ('true', 'false');
    SELECT RAISE(ABORT, 'a grouped value in behavior.flight_state is stored as one JSON object')
    WHERE substr(NEW.flight_state, 1, 1) = '{' AND NOT json_valid(NEW.flight_state);
END;

CREATE TRIGGER trg_control_text_form
BEFORE INSERT ON control
BEGIN
    SELECT RAISE(ABORT, 'a boolean in control.request_result or command_state is stored as 1 or 0')
    WHERE lower(NEW.request_result) IN ('true', 'false')
       OR lower(NEW.command_state) IN ('true', 'false');
    SELECT RAISE(ABORT, 'a grouped value in control.request_result or command_state is stored as one JSON object')
    WHERE (substr(NEW.request_result, 1, 1) = '{' AND NOT json_valid(NEW.request_result))
       OR (substr(NEW.command_state, 1, 1) = '{' AND NOT json_valid(NEW.command_state));
END;

CREATE TRIGGER trg_control_text_form_update
BEFORE UPDATE OF request_result, command_state ON control
BEGIN
    SELECT RAISE(ABORT, 'a boolean in control.request_result or command_state is stored as 1 or 0')
    WHERE lower(NEW.request_result) IN ('true', 'false')
       OR lower(NEW.command_state) IN ('true', 'false');
    SELECT RAISE(ABORT, 'a grouped value in control.request_result or command_state is stored as one JSON object')
    WHERE (substr(NEW.request_result, 1, 1) = '{' AND NOT json_valid(NEW.request_result))
       OR (substr(NEW.command_state, 1, 1) = '{' AND NOT json_valid(NEW.command_state));
END;

PRAGMA user_version = 4;
COMMIT;
