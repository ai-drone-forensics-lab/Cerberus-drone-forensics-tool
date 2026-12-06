"""Shared final-value validation and conversion primitives."""

from copy import deepcopy
from datetime import datetime, timezone
import math

from .columns import NATIVE_CONTROL_COLUMNS
from .context import native
from .conversions import (angle_degrees, anchored_seconds, calendar_utc_seconds, elapsed_seconds,
    epoch_seconds, height_relative, local_neu, numeric, speed_m_s, wgs84_pair)
from .response import RESULT_FORMAT, compound_response, typed_parameters, value_limits


def _json_value(value):
    from cerberus_engine.mapping.value_codec import OrderedObject

    if isinstance(value, OrderedObject):
        names = [name for name, _ in value.members]
        if len(names) != len(set(names)):
            raise ValueError("JSON object members would lose duplicate names")
        return {name: _json_value(item) for name, item in value.members}
    if isinstance(value, list):
        return [_json_value(item) for item in value]
    return value


def project_value(processor, row, observation, rule, source, entries):
    from .runtime import _problem, _raw, _source

    params = native(rule.parameters)
    override = processor.context.select(row, observation, source)
    if override:
        params.update(deepcopy(override["parameters"]))
    op = rule.operation
    value = None if op == "compound_result_text" else _raw(observation, limits=value_limits(row))
    context = {**native(rule.context), "source_group": rule.group}
    if override and override.get("source_definition"):
        context["source_definition"] = deepcopy(override["source_definition"])
    if params.get("source_height_kind"):
        context["source_height_kind"] = params["source_height_kind"]
    if params.get("frame") == "FFC_LOCAL":
        context["absolute_north_claimed"] = False
    context.update({name: deepcopy(params[name]) for name in ("source_unit", "origin", "frame", "direction", "axis_definition", "scale", "datum", "takeoff_datum", "neutral", "range") if name in params})
    quality = {"status": "valid", "unit": None, "time_basis": None, "coordinate_frame": None,
        "basis_refs": [], "rule_id": observation["mapping_rule_id"] + "." + rule.column,
        "source_refs": [_source(source, row, observation)], "context": context, "reason_code": None}
    bases = []
    if observation["presence"] == "explicit_null":
        quality["status"] = "source_null"
        quality["reason_code"] = "NORMALIZATION_SOURCE_NULL"
        context["handling"] = "normalized"
        return None, quality, bases
    context["handling"] = "direct" if op in {"text", "code", "identifier", "boolean", "json", "integer", "native_control", "scalar_result_text", "compound_result_text"} else "normalized"
    if (rule.table == 'control' and context.get('event_role') in {'request','response'}
            and params.get('rpc_link_key') is not None):
        if not override or not isinstance(params['rpc_link_key'],str) or not params['rpc_link_key']:
            raise _problem('NORMALIZATION_RULE_MISSING','An RPC link needs a verified scoped definition.')
        context['rpc_link_key']=params['rpc_link_key']
    if op in {"text", "identifier", "code"}:
        if isinstance(value, str):
            result = value
        elif op in {"code", "identifier"} and type(value) is int:
            result = str(value)
        else:
            raise _problem("NORMALIZATION_VALUE_INVALID", "This text column has no approved scalar representation for the raw value.")
        quality["status"] = "preserved"
    elif op == "scalar_result_text":
        if (rule.table != "control" or rule.column != "request_result"
                or observation["common_field"] != "request_result"
                or len(observation["source_fields"]) != 1
                or context.get("event_role") != "response"
                or params.get("representation") != "literal_scalar"):
            raise _problem("NORMALIZATION_RULE_MISSING", "Literal response text requires an explicit response representation rule.")
        if type(value) is bool:
            result, source_type = ("1" if value else "0"), "boolean"
        elif type(value) is int:
            result, source_type = str(value), "integer"
        else:
            raise _problem("NORMALIZATION_VALUE_INVALID", "Only original boolean or integer response literals use this representation.")
        quality["status"] = "preserved"
        context.update(scalar_representation="literal_scalar", source_type=source_type)
    elif op == "compound_result_text":
        if (rule.table != "control" or rule.column != "request_result"
                or observation["common_field"] != "request_result"
                or context.get("event_role") != "response"
                or params.get("representation") != RESULT_FORMAT):
            raise _problem("NORMALIZATION_RULE_MISSING", "Compound response text requires its explicit representation rule.")
        try:
            result, representation = compound_response(observation, limits=value_limits(row))
        except (ValueError, TypeError):
            raise _problem("NORMALIZATION_VALUE_INVALID", "The original compound response cannot be represented completely.") from None
        quality["status"] = "preserved"
        context.update(representation)
    elif op == "state_boolean":
        states = params.get("states", {})
        if (rule.table != "behavior" or rule.column != "on_ground"
                or observation["common_field"] != "flight_state"
                or not isinstance(value, str) or value not in states
                or type(states[value]) is not int or states[value] not in (0, 1)):
            raise _problem("NORMALIZATION_VALUE_INVALID", "A confirmed flight-state ground indicator is required.")
        result = states[value]
        context["source_state"] = value
    elif op == "boolean":
        if type(value) is bool:
            result = int(value)
        elif params.get("allow_integer") is True and type(value) is int and value in (0, 1):
            result = value
        else:
            raise _problem("NORMALIZATION_VALUE_INVALID", "A confirmed boolean representation is required.")
    elif op == "integer":
        if type(value) is not int or not -(2**63) <= value <= 2**63 - 1:
            raise _problem("NORMALIZATION_VALUE_INVALID", "An exact Common INTEGER is required.")
        if value < params.get("minimum", 0):
            raise _problem("NORMALIZATION_VALUE_OUT_OF_RANGE", "The count is outside the permitted range.")
        result, quality["unit"] = value, "count"
    elif op == "json":
        if observation["common_field"] in {"motor_rpm", "target_bbox"} and not params.get("structure_confirmed"):
            raise _problem("NORMALIZATION_UNIT_UNCONFIRMED", "The component order or coordinate definition is not confirmed.")
        from cerberus_engine.mapping.validation import _native
        try:
            value = _json_value(value)
            _native(value)
        except (ValueError, TypeError):
            if (rule.table != "control" or rule.column != "request_parameters_json"
                    or observation["common_field"] != "request_parameters"
                    or context.get("event_role") != "request"):
                raise _problem("NORMALIZATION_VALUE_INVALID", "The compound value is not a valid native final JSON value.") from None
            try:
                value, representation = typed_parameters(observation, limits=value_limits(row))
            except (ValueError, TypeError):
                raise _problem("NORMALIZATION_VALUE_INVALID", "The original request parameters cannot be represented completely.") from None
            _native(value)
            context.update(representation)
        result, quality["status"] = value, "preserved"
        if observation["common_field"] == "motor_rpm":
            if params.get("source_unit") != "rpm" or type(value) not in (int, float) or numeric(value) < 0:
                raise _problem("NORMALIZATION_VALUE_INVALID", "A named motor channel needs a valid nonnegative RPM value.")
            quality.update(status="valid", unit="rpm")
    elif op == "native_control":
        if (rule.table != "control" or rule.column not in NATIVE_CONTROL_COLUMNS
                or observation["common_field"] != rule.column
                or params.get("preservation") != "native_control"
                or context.get("native_scale") != "source"
                or context.get("control_stage") not in {"raw", "converted"}
                or len(observation["source_fields"]) != 1
                or context.get("source_path") != observation["source_fields"][0]["field_path"]
                or context.get("source_channel") != context["source_path"].rsplit(".", 1)[-1]):
            raise _problem("NORMALIZATION_RULE_MISSING", "Native control preservation requires its approved channel and original scale.")
        if any(params.get(key) is not None for key in ("scale", "source_unit", "neutral", "range")):
            raise _problem("NORMALIZATION_RULE_MISSING", "Native control preservation does not apply calibration or physical-unit parameters.")
        source_channel = context["source_channel"]
        expected_stage = ("converted" if source_channel.startswith("convert_") else
                          "raw" if source_channel.startswith("raw_") or ".rc_cmd_raw." in context["source_path"] else None)
        if expected_stage is not None and context["control_stage"] != expected_stage:
            raise _problem("NORMALIZATION_RULE_MISSING", "The control stage differs from its actual source channel.")
        result = numeric(value)
        quality["status"] = "preserved"
        context["preservation"] = "native_control"
    elif op == "number":
        if not params.get("source_unit") or "scale" not in params:
            raise _problem("NORMALIZATION_UNIT_UNCONFIRMED", "The control input scale and unit are not confirmed.")
        result = numeric(value) * numeric(params["scale"])
        quality["unit"] = params["source_unit"]
    elif op == "elapsed":
        if params.get("origin") not in {"boot", "flight", "log", "media"}:
            raise _problem("NORMALIZATION_TIME_BASIS_UNCONFIRMED", "The elapsed clock origin is not confirmed.")
        if params.get('source_unit') == 'calendar':
            from .conversions import calendar_elapsed_seconds
            result=calendar_elapsed_seconds(value,params.get('calendar_origin'))
        else:
            result = elapsed_seconds(value, unit=params.get("source_unit"),
                                     allow_numeric_string=params.get("allow_numeric_string") is True)
        quality.update(unit="s", time_basis="relative")
        bases = [processor._basis(row, source, rule, params, override, kind="time", unit="s", time_basis="relative")]
    elif op in {"time", "gnss_utc", "media_end"}:
        if op=='media_end':
            lexical=params.get('start_calendar')
            if isinstance(lexical,str):lexical=lexical.strip(' \t')
            start=calendar_utc_seconds(lexical,timezone_name=params.get('timezone'))
            result=start+elapsed_seconds(value,unit=params.get('source_unit'))
        elif op == "gnss_utc":
            value = _json_value(value)
            if not isinstance(value, dict) or any(type(value.get(name)) is not int for name in
                    ("year", "month", "day", "hour", "minute", "second", "valid", "nano")):
                raise _problem("NORMALIZATION_TIME_BASIS_UNCONFIRMED", "NAV-PVT needs its original UTC date, validity flags and nano correction.")
            if value["valid"] & 7 != 7 or not -1000000000 <= value["nano"] <= 1000000000 or value["second"] == 60:
                raise _problem("NORMALIZATION_TIME_BASIS_UNCONFIRMED", "NAV-PVT UTC is invalid, unresolved or needs a leap-second definition.")
            stamp = datetime(*(value[name] for name in ("year", "month", "day", "hour", "minute", "second")), tzinfo=timezone.utc)
            result = stamp.timestamp() + value["nano"] / 1000000000
            context["source_clock"] = "NAV-PVT UTC date/time plus signed nano"
        elif params.get("anchor"):
            anchor = params["anchor"]
            result = anchored_seconds(value, anchor_counter=anchor.get("counter"), anchor_utc=anchor.get("utc_s"), rate=anchor.get("rate"))
        elif params.get("source_unit") == "calendar":
            lexical = value
            if params.get("allow_ascii_padding") is True and isinstance(value, str):
                lexical = value.strip(" \t")
                context["lexical_view"] = "ascii_space_tab_padding"
            result = calendar_utc_seconds(lexical, timezone_name=params.get("timezone"), date_text=params.get("date"))
        elif params.get("epoch"):
            result = epoch_seconds(value, unit=params.get("source_unit"), epoch=params["epoch"], gps_utc_offset=params.get("gps_utc_offset"))
        else:
            raise _problem("NORMALIZATION_TIME_BASIS_UNCONFIRMED", "The source epoch and clock relationship are not confirmed.")
        quality.update(unit="s", time_basis="UTC")
        if op=='media_end':
            start_entry=next((entry for entry in entries if entry['rule'].group==rule.group
                              and entry['rule'].column=='media_start_utc_s'),None)
            if start_entry is None:
                raise _problem('NORMALIZATION_TIME_BASIS_UNCONFIRMED','A duration needs its own recording start clock.')
            start_rule=start_entry['rule'];start_params=native(start_rule.parameters)
            start_override=processor.context.select(row,start_entry['observation'],source)
            basis_override=start_override or override
            if basis_override:start_params.update(deepcopy(basis_override['parameters']))
            bases=[processor._basis(row,source,start_rule,start_params,basis_override,kind='time',unit='s',time_basis='UTC')]
        else:
            bases = [processor._basis(row, source, rule, params, override, kind="time", unit="s", time_basis="UTC")]
    elif op == "coordinate":
        if context.get("gps_fix_valid") is False:
            raise _problem("NORMALIZATION_POSITION_UNAVAILABLE", "The source marks its GNSS coordinates as invalid.")
        other_key = "raw_longitude" if observation["common_field"] == "raw_latitude" else "raw_latitude"
        candidates = [entry for entry in entries if entry["rule"].operation == "coordinate" and
            entry["rule"].group == rule.group and entry["observation"]["common_field"] == other_key]
        if len(candidates) != 1 or candidates[0]["observation"]["presence"] != "present":
            raise _problem("NORMALIZATION_PAIR_INCOMPLETE", "The matching coordinate component is missing or ambiguous.")
        other = candidates[0]["observation"]
        other_params = native(candidates[0]["rule"].parameters)
        other_override = processor.context.select(row, other, source)
        if other_override:
            other_params.update(other_override["parameters"])
        if (any(params.get(name) != other_params.get(name) for name in ("source_unit", "crs", "scale"))
                or (params.get("zero_pair_is_not_recorded") is True)
                != (other_params.get("zero_pair_is_not_recorded") is True)):
            raise _problem("NORMALIZATION_PAIR_INCOMPLETE", "The coordinate pair has different source definitions.")
        native_angles = params.get("crs") == "GNSS_NATIVE_UNVERIFIED" and params.get("source_unit") in {"deg", "rad", "scaled_integer"}
        native_degrees = native_angles and params.get("source_unit") == "deg" and params.get("scale") is None
        if params.get("crs") != "EPSG:4326" and not native_angles:
            code = "NORMALIZATION_COORDINATE_BASIS_UNCONFIRMED" if params.get("source_unit") == "deg" else "NORMALIZATION_UNIT_UNCONFIRMED"
            raise _problem(code, "The degree unit is distinct from the receiver datum; WGS84 has not been confirmed.")
        other_value = _raw(other)
        lat, lon = (value, other_value) if observation["common_field"] == "raw_latitude" else (other_value, value)
        lat, lon = wgs84_pair(lat, lon, unit=params.get("source_unit"), scale=params.get("scale"))
        quality["source_refs"].append(_source(source, row, other))
        if lat == lon == 0 and params.get("zero_pair_is_not_recorded") is True:
            context["zero_pair_is_not_recorded"] = True
            quality.update(status="not_recorded", coordinate_frame=None, unit=None,
                           reason_code="NORMALIZATION_NOT_RECORDED")
            return None, quality, []
        result = lat if observation["common_field"] == "raw_latitude" else lon
        frame = "GNSS_NATIVE" if native_angles else "WGS84"
        quality.update(unit="deg", coordinate_frame=frame)
        if native_degrees:
            quality.update(status="preserved", reason_code="NORMALIZATION_COORDINATE_BASIS_UNCONFIRMED")
            context.update(datum_status="unverified", preservation="native_degrees", absolute_accuracy_verified=False)
        elif native_angles:
            quality["reason_code"] = "NORMALIZATION_COORDINATE_BASIS_UNCONFIRMED"
            context.update(datum_status="unverified", angular_conversion="to_degrees", absolute_accuracy_verified=False)
        bases = [processor._basis(row, source, rule, params, override, kind="position", unit="deg", frame=frame)]
    elif op == "source_local":
        if params.get("source_unit") != "m" or params.get("source_frame") not in {"NED", "FFC_LOCAL"}:
            raise _problem("NORMALIZATION_UNIT_UNCONFIRMED", "The source-local metre rule is not defined.")
        result = numeric(value)
        if observation["common_field"] == "raw_position_z":
            if params.get("direction") not in {"up", "down"}:
                raise _problem("NORMALIZATION_UNIT_UNCONFIRMED", "The source vertical direction is not defined.")
            if params["direction"] == "down":
                result = -result
        quality.update(unit="m", coordinate_frame="SOURCE_LOCAL")
        context.update(source_frame=params["source_frame"], reference_kind="source_reference",
                       source_origin_preserved=True, z_direction="up")
        bases = [processor._basis(row, source, rule, params, override, kind="position", unit="m", frame="SOURCE_LOCAL")]
    elif op == "local":
        if not params.get("source_unit") or not params.get("frame"):
            raise _problem("NORMALIZATION_UNIT_UNCONFIRMED", "The local units and coordinate axes are not confirmed.")
        if not isinstance(params.get("origin"), dict):
            raise _problem("NORMALIZATION_UNIT_UNCONFIRMED", "The actual takeoff origin and reset segment are not confirmed.")
        axis = {"raw_position_x": "x", "raw_position_y": "y", "raw_position_z": "z"}[observation["common_field"]]
        if params["frame"] in {"NEU", "NED"} and params.get("rotation") is None:
            direction = "down" if params["frame"] == "NED" and axis == "z" else "up"
            result = height_relative(value, unit=params["source_unit"], direction=direction,
                takeoff_height=params["origin"].get(axis), datum="local", takeoff_datum="local")
            quality.update(unit="m", coordinate_frame="NEU")
            bases = [processor._basis(row, source, rule, params, override, kind="position", unit="m", frame="NEU")]
            quality["basis_refs"] = [basis["basis_ref"] for basis in bases]
            return result, quality, bases
        sibling = {}
        for entry in entries:
            key = entry["observation"]["common_field"]
            if entry["rule"].operation == "local" and entry["rule"].group == rule.group:
                if key in sibling:
                    raise _problem("NORMALIZATION_PAIR_INCOMPLETE", "A local vector component is ambiguous.")
                sibling[key] = entry["observation"]
                component_params = native(entry["rule"].parameters)
                component_override = processor.context.select(row, entry["observation"], source)
                if component_override:
                    component_params.update(component_override["parameters"])
                if any(component_params.get(name) != params.get(name) for name in ("source_unit", "frame", "origin", "rotation")):
                    raise _problem("NORMALIZATION_PAIR_INCOMPLETE", "The local vector components have different source definitions.")
        xyz_keys = ("raw_position_x", "raw_position_y", "raw_position_z")
        if any(key not in sibling or sibling[key]["presence"] != "present" for key in xyz_keys):
            raise _problem("NORMALIZATION_PAIR_INCOMPLETE", "The same sample does not contain a complete local vector.")
        values = tuple(_raw(sibling[key]) for key in xyz_keys)
        origin = tuple(params["origin"].get(key) for key in ("x", "y", "z"))
        vector = local_neu(values, unit=params["source_unit"], frame=params["frame"], origin=origin, rotation=params.get("rotation"))
        result = vector[xyz_keys.index(observation["common_field"])]
        quality["source_refs"] = [_source(source, row, sibling[key]) for key in xyz_keys]
        quality.update(unit="m", coordinate_frame="NEU")
        bases = [processor._basis(row, source, rule, params, override, kind="position", unit="m", frame="NEU")]
    elif op == "height":
        if context.get("gps_fix_valid") is False:
            raise _problem("NORMALIZATION_POSITION_UNAVAILABLE", "The source GPS fix does not support a height sample.")
        if params.get("absolute_height") is True:
            if params.get("source_unit") not in {"m", "mm"} or params.get("reference_kind") not in {"gnss_hmsl", "gnss_ellipsoid"}:
                raise _problem("NORMALIZATION_UNIT_UNCONFIRMED", "The absolute height source is not confirmed.")
            result = numeric(value)
            if params["source_unit"] == "mm":
                result /= 1000
        else:
            result = height_relative(value, unit=params.get("source_unit"), direction=params.get("direction"),
                takeoff_height=params.get("takeoff_height"), datum=params.get("datum"), takeoff_datum=params.get("takeoff_datum"))
        quality["unit"] = "m"
        bases = [processor._basis(row, source, rule, params, override, kind="height", unit="m")]
    elif op == "angle":
        if not params.get("axis_definition"):
            raise _problem("NORMALIZATION_UNIT_UNCONFIRMED", "The attitude axis and positive direction are not confirmed.")
        result = angle_degrees(value, unit=params.get("source_unit"))
        quality["unit"] = "deg"
    elif op == "speed":
        if observation["common_field"].startswith("velocity_") and params.get("frame") not in {"NEU", "NED", "FFC_LOCAL"}:
            raise _problem("NORMALIZATION_UNIT_UNCONFIRMED", "The velocity axes are not confirmed.")
        direction = params.get("direction")
        if observation["common_field"] == "vertical_speed" and direction not in {"up", "down"}:
            raise _problem("NORMALIZATION_UNIT_UNCONFIRMED", "The vertical speed direction is not confirmed.")
        result = speed_m_s(value, unit=params.get("source_unit"), direction=direction or "up")
        if observation["common_field"] == "horizontal_speed" and result < 0:
            raise _problem("NORMALIZATION_VALUE_OUT_OF_RANGE", "Horizontal speed cannot be negative.")
        quality["unit"] = "m/s"
        if params.get("frame") == "FFC_LOCAL":
            context.update(source_frame="FFC_LOCAL", horizontal_axes="original_source_axes",
                           vertical_output="up_positive" if observation["common_field"] == "velocity_z" else None)
    else:
        raise _problem("NORMALIZATION_RULE_MISSING", "The operation is not implemented for this source rule.")
    if isinstance(result, float) and not math.isfinite(result):
        raise _problem("NORMALIZATION_VALUE_OUT_OF_RANGE", "The final result is not finite.")
    quality["basis_refs"] = [basis["basis_ref"] for basis in bases]
    return result, quality, bases
