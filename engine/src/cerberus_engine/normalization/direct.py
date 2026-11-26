"""Select source-confirmed identity values without invoking the normalizer."""

from .columns import NATIVE_CONTROL_COLUMNS
from .context import native
from .values import project_value


def direct_candidate(processor, row, observation, rule, source):
    if observation["presence"] == "explicit_null":
        return True
    operation = rule.operation
    params = native(rule.parameters)
    override = processor.context.select(row, observation, source)
    if override:
        params.update(native(override["parameters"]))
    if operation in {"text", "code", "identifier", "boolean", "integer", "native_control", "scalar_result_text", "compound_result_text"}:
        return True
    if operation == "json":
        return observation["common_field"] not in {"motor_rpm", "target_bbox"} or params.get("structure_confirmed") is True
    if operation == "time":
        return params.get("source_unit") == "s" and params.get("epoch") == "unix" and not params.get("anchor")
    if operation == "elapsed":
        return params.get("source_unit") == "s" and params.get("origin") in {"boot", "flight", "log", "media"}
    if operation == "coordinate":
        return (params.get("source_unit") == "deg" and params.get("crs") in {"EPSG:4326", "GNSS_NATIVE_UNVERIFIED"}
                and params.get("scale") is None)
    if operation == "angle":
        return params.get("source_unit") == "deg" and bool(params.get("axis_definition"))
    if operation == "speed":
        if params.get("source_unit") != "m_s":
            return False
        key = observation["common_field"]
        if key == "vertical_speed":
            return params.get("direction") == "up"
        if key.startswith("velocity_") and params.get("frame") != "NEU":
            return False
        if key == "velocity_z":
            return params.get("direction") == "up"
        return params.get("direction") in (None, "up")
    if operation == "number":
        return (rule.table == "control" and rule.column in NATIVE_CONTROL_COLUMNS
                and isinstance(params.get("source_unit"), str) and bool(params["source_unit"])
                and type(params.get("scale")) in (int, float) and params["scale"] == 1)
    if operation == "height":
        return (params.get("source_unit") == "m" and params.get("direction") == "up"
                and params.get("datum") is not None and params.get("datum") == params.get("takeoff_datum")
                and type(params.get("takeoff_height")) in (int, float) and params["takeoff_height"] == 0)
    if operation == "local":
        origin = params.get("origin")
        return (params.get("source_unit") == "m" and params.get("frame") == "NEU" and not params.get("rotation")
                and isinstance(origin, dict) and set(origin) == {"x", "y", "z"}
                and all(type(value) in (int, float) and value == 0 for value in origin.values()))
    if operation == "source_local":
        return params.get("source_unit") == "m" and (observation["common_field"] != "raw_position_z"
                                                       or params.get("direction") == "up")
    return False


def project_direct(processor, row, observation, rule, source, entries):
    value, quality, bases = project_value(processor, row, observation, rule, source, entries)
    quality["context"]["handling"] = "direct"
    return value, quality, bases
