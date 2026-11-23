-- Enforce basis kinds and control event roles (Notion "normalization rules" 3-6).
-- Basis kinds are time, position and height only. A time basis uses unit s, a position basis has a
-- coordinate frame, a height basis uses unit m. Result columns must point to a basis of the matching kind.
-- Basis definitions are not overwritten; a different definition needs a new basis row.
-- control.event_role is one of request, response, command_state, control_input, action, mixed.
PRAGMA foreign_keys = ON;
BEGIN IMMEDIATE;

-- value_basis ------------------------------------------------------------------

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

-- Result tables: each basis reference must point to a basis of the matching kind --

CREATE TRIGGER trg_time_position_basis_kind
BEFORE INSERT ON time_position
BEGIN
    SELECT RAISE(ABORT, 'time_basis_id must point to a time basis')
    WHERE NEW.time_basis_id IS NOT NULL
      AND (SELECT basis_kind FROM value_basis WHERE basis_id = NEW.time_basis_id) IS NOT 'time';
    SELECT RAISE(ABORT, 'pos_basis_id must point to a position basis')
    WHERE NEW.pos_basis_id IS NOT NULL
      AND (SELECT basis_kind FROM value_basis WHERE basis_id = NEW.pos_basis_id) IS NOT 'position';
    SELECT RAISE(ABORT, 'height_basis_id must point to a height basis')
    WHERE NEW.height_basis_id IS NOT NULL
      AND (SELECT basis_kind FROM value_basis WHERE basis_id = NEW.height_basis_id) IS NOT 'height';
END;

CREATE TRIGGER trg_time_position_basis_kind_update
BEFORE UPDATE OF time_basis_id, pos_basis_id, height_basis_id ON time_position
BEGIN
    SELECT RAISE(ABORT, 'time_basis_id must point to a time basis')
    WHERE NEW.time_basis_id IS NOT NULL
      AND (SELECT basis_kind FROM value_basis WHERE basis_id = NEW.time_basis_id) IS NOT 'time';
    SELECT RAISE(ABORT, 'pos_basis_id must point to a position basis')
    WHERE NEW.pos_basis_id IS NOT NULL
      AND (SELECT basis_kind FROM value_basis WHERE basis_id = NEW.pos_basis_id) IS NOT 'position';
    SELECT RAISE(ABORT, 'height_basis_id must point to a height basis')
    WHERE NEW.height_basis_id IS NOT NULL
      AND (SELECT basis_kind FROM value_basis WHERE basis_id = NEW.height_basis_id) IS NOT 'height';
END;

CREATE TRIGGER trg_behavior_basis_kind
BEFORE INSERT ON behavior
WHEN NEW.time_basis_id IS NOT NULL
 AND (SELECT basis_kind FROM value_basis WHERE basis_id = NEW.time_basis_id) IS NOT 'time'
BEGIN
    SELECT RAISE(ABORT, 'time_basis_id must point to a time basis');
END;

CREATE TRIGGER trg_behavior_basis_kind_update
BEFORE UPDATE OF time_basis_id ON behavior
WHEN NEW.time_basis_id IS NOT NULL
 AND (SELECT basis_kind FROM value_basis WHERE basis_id = NEW.time_basis_id) IS NOT 'time'
BEGIN
    SELECT RAISE(ABORT, 'time_basis_id must point to a time basis');
END;

CREATE TRIGGER trg_control_basis_kind
BEFORE INSERT ON control
WHEN NEW.time_basis_id IS NOT NULL
 AND (SELECT basis_kind FROM value_basis WHERE basis_id = NEW.time_basis_id) IS NOT 'time'
BEGIN
    SELECT RAISE(ABORT, 'time_basis_id must point to a time basis');
END;

CREATE TRIGGER trg_control_basis_kind_update
BEFORE UPDATE OF time_basis_id ON control
WHEN NEW.time_basis_id IS NOT NULL
 AND (SELECT basis_kind FROM value_basis WHERE basis_id = NEW.time_basis_id) IS NOT 'time'
BEGIN
    SELECT RAISE(ABORT, 'time_basis_id must point to a time basis');
END;

CREATE TRIGGER trg_media_basis_kind
BEFORE INSERT ON media
WHEN NEW.time_basis_id IS NOT NULL
 AND (SELECT basis_kind FROM value_basis WHERE basis_id = NEW.time_basis_id) IS NOT 'time'
BEGIN
    SELECT RAISE(ABORT, 'time_basis_id must point to a time basis');
END;

CREATE TRIGGER trg_media_basis_kind_update
BEFORE UPDATE OF time_basis_id ON media
WHEN NEW.time_basis_id IS NOT NULL
 AND (SELECT basis_kind FROM value_basis WHERE basis_id = NEW.time_basis_id) IS NOT 'time'
BEGIN
    SELECT RAISE(ABORT, 'time_basis_id must point to a time basis');
END;

CREATE TRIGGER trg_analysis_input_basis_kind
BEFORE INSERT ON analysis_input
BEGIN
    SELECT RAISE(ABORT, 'time_basis_id must point to a time basis')
    WHERE NEW.time_basis_id IS NOT NULL
      AND (SELECT basis_kind FROM value_basis WHERE basis_id = NEW.time_basis_id) IS NOT 'time';
    SELECT RAISE(ABORT, 'pos_basis_id must point to a position basis')
    WHERE NEW.pos_basis_id IS NOT NULL
      AND (SELECT basis_kind FROM value_basis WHERE basis_id = NEW.pos_basis_id) IS NOT 'position';
    SELECT RAISE(ABORT, 'height_basis_id must point to a height basis')
    WHERE NEW.height_basis_id IS NOT NULL
      AND (SELECT basis_kind FROM value_basis WHERE basis_id = NEW.height_basis_id) IS NOT 'height';
END;

CREATE TRIGGER trg_analysis_input_basis_kind_update
BEFORE UPDATE OF time_basis_id, pos_basis_id, height_basis_id ON analysis_input
BEGIN
    SELECT RAISE(ABORT, 'time_basis_id must point to a time basis')
    WHERE NEW.time_basis_id IS NOT NULL
      AND (SELECT basis_kind FROM value_basis WHERE basis_id = NEW.time_basis_id) IS NOT 'time';
    SELECT RAISE(ABORT, 'pos_basis_id must point to a position basis')
    WHERE NEW.pos_basis_id IS NOT NULL
      AND (SELECT basis_kind FROM value_basis WHERE basis_id = NEW.pos_basis_id) IS NOT 'position';
    SELECT RAISE(ABORT, 'height_basis_id must point to a height basis')
    WHERE NEW.height_basis_id IS NOT NULL
      AND (SELECT basis_kind FROM value_basis WHERE basis_id = NEW.height_basis_id) IS NOT 'height';
END;

-- control.event_role -----------------------------------------------------------

CREATE TRIGGER trg_control_event_role
BEFORE INSERT ON control
WHEN NEW.event_role IS NOT NULL
 AND NEW.event_role NOT IN ('request', 'response', 'command_state', 'control_input', 'action', 'mixed')
BEGIN
    SELECT RAISE(ABORT, 'control.event_role must be request, response, command_state, control_input, action or mixed');
END;

CREATE TRIGGER trg_control_event_role_update
BEFORE UPDATE OF event_role ON control
WHEN NEW.event_role IS NOT NULL
 AND NEW.event_role NOT IN ('request', 'response', 'command_state', 'control_input', 'action', 'mixed')
BEGIN
    SELECT RAISE(ABORT, 'control.event_role must be request, response, command_state, control_input, action or mixed');
END;

PRAGMA user_version = 2;
COMMIT;
