"""Prepare FIMI result rows for Common."""

from plugins.fimi_x8_se.loading.warning_conditions import assess_warning_conditions
from plugins.fimi_x8_se.loading.common_contract import common_code_meaning, common_warning_bits
from plugins.fimi_x8_se.loading.semantics import reference_interpretation
from plugins.fimi_x8_se.loading.reviewed_semantics import source_interpretation, warning_interpretation, tracking_assessment, assess_height, assess_tracking_context

from collections import Counter, defaultdict
from hashlib import sha256
from math import isfinite

from plugins.fimi_x8_se.mapping.mapper import _condition, _layout_evidence_matches
from plugins.fimi_x8_se.mapping.rules import APP_SAMPLE_TIME_MAPPING_VERSIONS, FC_POSITION, LEGACY_MAPPING_VERSION, MAPPING_VERSIONS, PROFILE_PREFIX, RECORD_KINDS, profile_rules
from plugins.fimi_x8_se.normalization.rules import BOX_ATTITUDE, FC_HOME, GEO_FIELDS, HOME_POINT, LINKS, NATIVE_HEIGHT_ROWS, NATIVE_TRACK_ROWS, SCOPED_SPATIAL_VERSIONS, VERSION
from plugins.fimi_x8_se.normalization.validation import BOX_POSITION, _anchor_group, _check_observation, _identity, _number, _within, _original_order_known, _profile_confirmed, _reference, _snapshot_fields, _valid_observation_layout
from plugins.fimi_x8_se.normalization.normalizer import _app_position_time_basis, _basis, _box_file_session_key, _box_ground_speed, _group, _height, _position, _source_location


LEGACY_NORMALIZATION_VERSION = "fimi-x8-se-2022-v2-normalization-4"
_CONFIRMED_STATUSES = frozenset(("valid", "preserved"))
_NORMALIZED_STATUSES = _CONFIRMED_STATUSES | {"unavailable", "not_recorded", "source_null"}
_BASIS_LINKS = ("time_basis_ref", "pos_basis_ref", "height_basis_ref")


_DIRECT = {
    **{column: ("behavior", column) for column in (
        "flight_mode", "flight_state", "flight_substate", "flight_task", "motor_state",
        "tracking_state", "target_detection_state",
    )},
    "target_bbox": ("behavior", "target_bbox_json"),
    "motor_rpm": ("behavior", "motor_rpm_json"),
    "warning_event": ("behavior", "warning_events_json"),
    **{column: ("control", column) for column in (
        "command_state", "flight_action", "control_source", "control_aileron", "control_elevator",
        "control_throttle", "control_rudder",
    )},
    **{column: ("media", column) for column in ("file_name", "file_path", "media_type")},
    "aircraft_sn": ("aircraft", "serial_number"),
    "app_id": ("app_info", "app_id"),
    "account_email": ("app_info", "account_email"),
    "app_version": ("app_info", "app_version"),
    "device_model": ("device", "model"),
    "device_platform": ("device", "platform"),
    "raw_position_status": ("time_position", "position_status"),
    "raw_satellite_count": ("time_position", "satellite_count"),
}
_BOX_PHYSICAL = {
    "roll": ("roll_deg", "deg", None, None),
    "pitch": ("pitch_deg", "deg", None, None),
    "yaw": ("yaw_deg", "deg", "reference", "true_north"),
    "heading": ("heading_deg", "deg", "reference", "magnetic_north"),
    "vertical_speed": ("vertical_speed_m_s", "m/s", "axis", "up"),
    "velocity_x": ("velocity_x_m_s", "m/s", "axis", "north"),
    "velocity_y": ("velocity_y_m_s", "m/s", "axis", "east"),
    "velocity_z": ("velocity_z_m_s", "m/s", "axis", "down"),
}
_RC = frozenset(("control_aileron", "control_elevator", "control_throttle", "control_rudder"))
_GEOMETRY = frozenset((*GEO_FIELDS, "raw_altitude"))
_POSITION_COLUMNS = ("latitude_deg", "longitude_deg")
_HEIGHT_COLUMNS = ("height_m", "height_ref")
_SPATIAL_COLUMNS = frozenset((*_POSITION_COLUMNS, *_HEIGHT_COLUMNS))
_DIAGNOSTIC_CONTEXT = ("datum_status", "coordinate_role", "origin_status", "height_kind")


def _native_value(value):
    if isinstance(value, list):
        return all(_native_value(component) for component in value)
    return type(value) in (str, int, bool) or (type(value) is float and isfinite(value))


def _semantic_values(observation, name):
    for item in (observation, *observation["source_fields"]):
        value = item.get("source_semantics", {}).get(name)
        if value is not None:
            yield value


def _matches_semantics(observation, name, expected):
    return all(value == expected for value in _semantic_values(observation, name))


def _direct_basis(row, kind):
    source, file = _identity(row["record_ref"]["locator"])
    scope = {"profile_id": row["profile_id"], "profile_revision": row["profile_revision"],
             "platform": row["platform"], "source_input_ref": source, "source_file_ref": file}
    evidence = {"source_input_ref": source, "source_file_ref": file}
    if kind == "height":
        return _basis("height", "m", {
            "description": "FIMI BOX relative altitude in metres above the takeoff origin",
            "origin_kind": "takeoff", "axis": "up", "scope": scope, "evidence_refs": [evidence],
        })
    return _basis("position", "deg", {
        "description": "FIMI profile with explicit WGS84 decimal-degree coordinate metadata",
        "crs": "EPSG:4326", "scope": scope, "evidence_refs": [evidence],
    }, coordinate_frame="WGS84")


def _direct_value(row, observation):
    common = observation["common_field"]
    value = observation["raw_value"]
    if (common == 'request_result'
            and row['record_ref']['structure'].get('record_structure') == 'playback / 04:17 / AckGetLowPowerOpt'
            and observation['raw_value_encoding'] == 'native'):
        fields = observation['source_fields']
        names = ['lowPowerValue','seriousLowPowerValue','lowPowerOpt','seriousLowPowerOpt']
        if ([f['field_path'] for f in fields] == names
                and all(f.get('value_encoding') == 'native' and type(f.get('value')) is int
                        and 0 <= f['value'] <= 255 for f in fields)):
            return 'control','request_result',{f['field_path']:f['value'] for f in fields},'preserved',None,None
        return None
    if observation["raw_value_encoding"] != "native" or not _native_value(value):
        return None
    if common in _DIRECT:
        table, column = _DIRECT[common]
        if common == "raw_satellite_count":
            return (table, column, value, "valid", "count", None) if type(value) is int and value >= 0 else None
        if common in _RC:
            if row["platform"] == "aircraft" and not -1 <= value <= 1:
                return None
            return table, column, value, "valid", None, None
        if common == "motor_rpm":
            if not _matches_semantics(observation, "unit", "rpm") or any(part < 0 for part in value):
                return None
            return table, column, value, "valid", "rpm", None
        return table, column, value, "preserved", None, None
    if common in _BOX_PHYSICAL and row["platform"] == "aircraft":
        column, unit, qualifier, expected = _BOX_PHYSICAL[common]
        if (_matches_semantics(observation, "unit", unit)
                and (qualifier is None or _matches_semantics(observation, qualifier, expected))):
            return "behavior", column, value, "valid", unit, None
    if common in GEO_FIELDS:
        if observation["role"] == f"{HOME_POINT}.{common}":
            return None
        layout = row["record_ref"]["structure"]["record_structure"]
        if row["platform"] == "aircraft" and layout != BOX_POSITION:
            return None
        result = _position(row, observation, media=False)
        if result.direct:
            return "time_position", result.column, result.value, "valid", "deg", "position"
    if common == "raw_altitude" and row["platform"] == "aircraft":
        if row["record_ref"]["structure"]["record_structure"] != BOX_ATTITUDE:
            return None
        result = _height(row, observation, relative=True)
        if result.direct and _matches_semantics(observation, "reference", "takeoff"):
            return "time_position", "height_m", result.value, "valid", "m", "height"
    return None


def _quality(row, index, observation, status, unit, basis):
    semantics = {
        item["field_path"]: {key: value for key, value in item.get("source_semantics", {}).items()
                             if key not in ("raw_bytes_base64", "raw_bytes_hex")}
        for item in observation["source_fields"]
    }
    context = {"mapping_condition_id": observation["mapping_condition_id"],
               "source_semantics": semantics}
    interpretation = reference_interpretation(row, observation) or source_interpretation(row, observation)
    if interpretation is not None:
        context["fimi_interpretation"] = interpretation
        common = common_code_meaning(interpretation)
        if common is not None:
            context["code_meaning"] = common
    warnings = warning_interpretation(row, observation)
    if warnings is not None:
        context["fimi_warning_interpretation"] = warnings
        common = common_warning_bits(warnings)
        if common is not None:
            context["warning_bits"] = common
    tracking = tracking_assessment(row, observation)
    if tracking is not None:
        context["fimi_tracking_assessment"] = tracking
    if observation["context_refs"]:
        context["context_refs"] = observation["context_refs"]
    if observation["common_field"] in _RC:
        context["raw_scale"] = "box_stick" if row["platform"] == "aircraft" else "mode1_channel"
    return {
        "status": status, "unit": unit, "time_basis": None,
        "coordinate_frame": basis["coordinate_frame"] if basis else None,
        "basis_refs": [basis["basis_ref"]] if basis else [],
        "rule_id": observation["mapping_rule_id"],
        "source_refs": [_reference(row, pointer=f"/observations/{index}",
                                   observation=observation["observation_id"])],
        "context": context, "reason_code": None,
    }


def _result(row, table, role, occurrence):
    links = dict.fromkeys(LINKS)
    links["session_key"] = _box_file_session_key(row, table) or row["record_ref"].get("session_id")
    return {
        "table": table, "occurrence": occurrence, "observation_role": role, "values": {}, "quality": {},
        "links": links, "source_location": _source_location(row), "bases": [],
    }


def _normalized_group(row, result):
    for quality in result["quality"].values():
        for source in quality["source_refs"]:
            pointer = source.get("path", "")
            if isinstance(pointer, str) and pointer.startswith("/observations/"):
                index = pointer.removeprefix("/observations/")
                if (index.isascii() and index.isdecimal() and int(index) < len(row["observations"])
                        and source.get("record_id") == row["record_ref"]["record_id"]):
                    return _group(row["observations"][int(index)])
    return None


def _source_observation(row, refs, common):
    for source in refs:
        pointer = source.get("path")
        if (source.get("record_id") != row["record_ref"]["record_id"] or source.get("run_id") != row["run_id"]
                or not isinstance(pointer, str) or not pointer.startswith("/observations/")):
            continue
        index = pointer.removeprefix("/observations/")
        if not index.isascii() or not index.isdecimal() or len(index) > 12 or int(index) >= len(row["observations"]):
            continue
        item = row["observations"][int(index)]
        if item["common_field"] == common and item["observation_id"] == source.get("observation_id"):
            return item
    return None


def _position_group(row, quality, column):
    item = _source_observation(row, quality[column]["source_refs"], f"raw_{column.removesuffix('_deg')}")
    return _group(item) if item is not None else None


def _confirmed_clock_context(context):
    if not isinstance(context, dict):
        raise ValueError("A FIMI clock quality context must be an object.")
    utc = context.get("app_record_time_utc_s")
    evidence = context.get("app_record_time_evidence")
    basis_key = evidence.get("key") if isinstance(evidence, dict) else None
    confirmed = (context.get("app_record_time_status") == "confirmed"
                 and type(utc) in (int, float) and _native_value(utc)
                 and context.get("app_record_time_basis") == "app_record"
                 and isinstance(basis_key, str) and bool(basis_key)
                 and context.get("app_record_time_reason_code") is None)
    projected = (context.copy() if confirmed else {
        key: value for key, value in context.items() if not key.startswith("app_record_time_")
    })
    fimi = projected.get("fimi")
    if fimi is not None and not isinstance(fimi, dict):
        raise ValueError("A FIMI projected clock context must be an object.")
    if fimi is not None and "sample_time_abs" in fimi:
        sample = fimi["sample_time_abs"]
        if not (confirmed and isinstance(sample, dict) and sample.get("norm_status") == "confirmed"
                and sample.get("value") == utc and sample.get("basis_id") == basis_key
                and sample.get("time_basis") == "app_record"):
            remaining = {key: value for key, value in fimi.items() if key != "sample_time_abs"}
            if remaining:
                projected["fimi"] = remaining
            else:
                projected.pop("fimi")
    return projected


def _project_normalized(item, legacy):
    if legacy:
        return {**item, "values": dict(item["values"]), "quality": dict(item["quality"]),
                "links": dict(item["links"]), "bases": []}
    values, quality = {}, {}
    if (not isinstance(item["values"], dict) or not isinstance(item["quality"], dict)
            or item["values"].keys() != item["quality"].keys()):
        raise ValueError("A FIMI result must provide quality for each value column.")
    for column, value in item["values"].items():
        info = item["quality"][column]
        status = info["status"]
        if status not in _NORMALIZED_STATUSES:
            raise ValueError("A FIMI result has an invalid value status.")
        if (value is None or status not in _CONFIRMED_STATUSES) and column not in _SPATIAL_COLUMNS:
            continue
        values[column] = value
        context = info["context"]
        quality[column] = ({**info, "context": _confirmed_clock_context(context)}
                           if column == "log_elapsed_s" else info)

    if not values:
        return None

    basis_refs = {reference for info in quality.values() for reference in info["basis_refs"]}
    links = dict(item["links"])
    for name in _BASIS_LINKS:
        if links[name] not in basis_refs:
            links[name] = None
    return {**item, "values": values, "quality": quality, "links": links, "bases": []}


def _verified_number(values, quality, column, basis_ref, unit, *, limit=None, frame=None):
    value = _number(values.get(column))
    info = quality.get(column, {})
    return (value is not None and (limit is None or -limit <= value <= limit)
            and info.get("status") in _CONFIRMED_STATUSES and info.get("unit") == unit
            and info.get("coordinate_frame") == frame and basis_ref in info.get("basis_refs", ()))


def _withhold_spatial(values, quality, columns, reason):
    for column in columns:
        if column not in values:
            continue
        info = quality[column]
        status = info.get("status")
        context = info.get("context", {})
        if values[column] is not None or status not in ("unavailable", "source_null", "not_recorded"):
            status = "unavailable"
        values[column] = None
        quality[column] = {**info, "status": status, "coordinate_frame": None, "basis_refs": [],
                           "context": {key: context[key] for key in _DIAGNOSTIC_CONTEXT if key in context},
                           "reason_code": (info.get("reason_code") or reason) if status == "unavailable" else None}


def _source_only_basis(row, result, definition, layouts):
    scope = definition.get("scope", {})
    ref = row["record_ref"]
    structure = ref["structure"].get("record_structure")
    source = _identity(ref["locator"])
    version = row["normalization"]["version"]
    return (isinstance(scope, dict) and version in SCOPED_SPATIAL_VERSIONS
            and (row["mapping_version"] not in APP_SAMPLE_TIME_MAPPING_VERSIONS or version == VERSION)
            and structure in layouts
            and _original_order_known(row) and definition.get("source_only") is True and source is not None
            and source == (scope.get("source_input_ref"), scope.get("source_file_ref"))
            and (row["profile_id"], row["profile_revision"], structure, result["observation_role"])
            == (scope.get("profile_id"), scope.get("profile_revision"), scope.get("record_structure"),
                scope.get("observation_role")))


def _project_spatial(row, result, definitions):
    values, quality, links = (result[name] for name in ("values", "quality", "links"))
    home = result["observation_role"] == HOME_POINT
    spatial = _SPATIAL_COLUMNS & values.keys()
    if not spatial:
        return None if home else result
    direct = {basis["basis_ref"]: basis for basis in result["bases"]}
    if spatial.intersection(_POSITION_COLUMNS):
        basis_ref = links.get("pos_basis_ref")
        basis = direct.get(basis_ref) or definitions.get(basis_ref, {})
        frame = basis.get("coordinate_frame")
        definition = basis.get("definition", {})
        if frame == "GNSS_NATIVE":
            native_layouts = (BOX_POSITION, FC_HOME) if home else NATIVE_TRACK_ROWS
            eligible = (definition.get("datum_status") == "unconfirmed"
                        and _source_only_basis(row, result, definition, native_layouts)
                        and all(quality.get(column, {}).get("status") == "preserved" for column in _POSITION_COLUMNS))
        else:
            eligible = frame == "WGS84" and definition.get("crs") == "EPSG:4326"
        if (not eligible or basis.get("kind") != "position" or basis.get("unit") != "deg"
                or not all(_verified_number(values, quality, column, basis_ref, "deg", limit=limit, frame=frame)
                           for column, limit in zip(_POSITION_COLUMNS, (90, 180), strict=True))):
            _withhold_spatial(values, quality, _POSITION_COLUMNS, "FIMI_POSITION_DATUM_UNCONFIRMED")
        else:
            latitude, longitude = (_position_group(row, quality, column) for column in _POSITION_COLUMNS)
            if latitude is None or latitude != longitude or latitude[0] != result["observation_role"]:
                _withhold_spatial(values, quality, _POSITION_COLUMNS, "FIMI_PAIRED_COORDINATE_UNAVAILABLE")
    if home and any(values.get(column) is None for column in _POSITION_COLUMNS):
        return None
    if spatial.intersection(_HEIGHT_COLUMNS):
        basis_ref = links.get("height_basis_ref")
        basis = direct.get(basis_ref) or definitions.get(basis_ref, {})
        definition = basis.get("definition", {})
        if values.get("height_ref") == "unknown":
            eligible = (definition.get("origin_status") == "unconfirmed"
                        and _source_only_basis(row, result, definition, NATIVE_HEIGHT_ROWS)
                        and quality.get("height_m", {}).get("status") == "preserved")
        else:
            eligible = (values.get("height_ref") == "takeoff_relative" and definition.get("origin_kind") == "takeoff"
                        and definition.get("axis") == "up")
        if (not eligible or basis.get("kind") != "height" or basis.get("unit") != "m"
                or quality.get("height_ref", {}).get("status") not in _CONFIRMED_STATUSES
                or basis_ref not in quality.get("height_ref", {}).get("basis_refs", ())
                or not _verified_number(values, quality, "height_m", basis_ref, "m")):
            _withhold_spatial(values, quality, _HEIGHT_COLUMNS, "FIMI_HEIGHT_DATUM_UNCONFIRMED")
    if all(value is None for value in values.values()):
        return None
    referenced = {reference for info in quality.values() for reference in info.get("basis_refs", ())}
    for key in ("pos_basis_ref", "height_basis_ref"):
        if links.get(key) is not None and links[key] not in referenced:
            links[key] = None
    result["bases"] = [basis for ref, basis in direct.items() if ref in referenced]
    return result


def _projected_results(row, results):
    definitions = {basis["basis_ref"]: basis for basis in row["normalization"]["bases"]}
    projected = []
    for item in results:
        result = _project_spatial(row, item, definitions)
        if result is not None:
            _verify_app_position_time(row, result, definitions)
            _project_box_navigation(row, result)
            assess_height(row, result)
            projected.append(result)
    _project_app_receipt_time(row, projected)
    _project_flight_correspondence(row, projected)
    _project_witnessed_height(row, projected)
    assess_tracking_context(row, projected)
    assess_warning_conditions(row, projected)
    return projected


def _project_witnessed_height(row, results):
    """Publish a nearby, witnessed BOX height, never relabel an app's raw height."""
    receipt = row.get("_verified_fimi_height")
    if receipt is None:
        return
    source = receipt["source_ref"]
    source_id, file_id = receipt["identity"]
    reference = {"source_input_ref": source_id, "source_file_ref": file_id}
    basis = _basis("height", "m", {
        "description": "FIMI BOX relative altitude in metres above the takeoff origin",
        "origin_kind": "takeoff", "axis": "up",
        "scope": {"profile_id": source["profile_id"], "profile_revision": source["profile_revision"],
                  "platform": "aircraft", **reference},
        "evidence_refs": [reference],
    })
    for result in results:
        values = result["values"]
        if (result["table"] != "time_position" or result["observation_role"] != "state_sample"
                or values.get("latitude_deg") is None or values.get("longitude_deg") is None
                or values.get("height_m") is not None and values.get("height_ref") not in (None, "unknown")):
            continue
        reported = None
        if values.get("height_m") is not None:
            reported = {"value_m": values["height_m"], "height_ref": values.get("height_ref"),
                        "source_refs": result["quality"]["height_m"].get("source_refs", [])}
        context = {key: receipt[key] for key in (
            "rule", "source_sha256", "source_boot_ms", "target_boot_ms", "apart_s", "window_s")}
        context.update(height_source="witnessed_box_rel_alt", origin_status="confirmed",
                       reported_mobile_height=reported)
        for key in ("flight_key", "clock_uncertainty_s"):
            if key in receipt:
                context[key] = receipt[key]
        if "flight_key" in receipt:
            context["absolute_sensor_latency"] = "unconfirmed"
        quality = {"status": "valid", "unit": "m", "time_basis": None, "coordinate_frame": None,
                   "basis_refs": [basis["basis_ref"]], "rule_id": receipt["rule"],
                   "source_refs": [source], "context": context, "reason_code": None}
        _append_column(result, "height_m", receipt["value_m"], quality, basis)


def _project_box_navigation(row, result):
    """Keep source status, but do not turn a no-satellite fix into GNSS evidence.

    BOX 0x32 is an attitude/control-frame message, not a failed 0x0A GNSS
    message. Preserve its own height stream rather than inventing coordinates.
    """
    if row['platform'] != 'aircraft' or result['table'] != 'time_position':
        return
    layout = row['record_ref']['structure'].get('record_structure')
    if result['observation_role'] != 'state_sample':
        return
    if layout == BOX_ATTITUDE:
        result['observation_role'] = 'box_attitude'
        result['quality'] = {name: {**info, 'context': {
            **info.get('context', {}), 'source_observation_role': 'state_sample',
            'projected_observation_role': 'box_attitude', 'source_message': BOX_ATTITUDE}}
            for name, info in result['quality'].items()}
    elif layout == BOX_POSITION and result['values'].get('satellite_count') == 0:
        values, quality = result['values'], result['quality']
        reported = {column: values.get(column) for column in _POSITION_COLUMNS}
        satellite_refs = quality.get('satellite_count', {}).get('source_refs', [])
        _withhold_spatial(values, quality, _POSITION_COLUMNS, 'FIMI_GNSS_NO_SATELLITES')
        for column in _POSITION_COLUMNS:
            if column in quality:
                quality[column]['context'].update(reported_coordinates=reported,
                                                  satellite_count=0,
                                                  satellite_source_refs=satellite_refs)
        # Retain the datum link so a no-fix sample still splits the track.


def _project_flight_correspondence(row, results):
    """Use only a loader-recomputed cross-source correspondence.

    The private receipt is added by the FIMI adapter after independently checking
    the sealed mapped artifact. Normalized JSON cannot grant itself this receipt.
    """
    proof = row.get('_verified_fimi_flight')
    if proof is None:
        return
    aircraft = row['platform'] == 'aircraft'
    for result in results:
        if result['table'] in ('time_position', 'behavior', 'control', 'media'):
            result['links']['session_key'] = proof['key']
        if result['table'] != 'time_position':
            continue
        values, quality = result['values'], result['quality']
        if proof['navigation_unusable']:
            _withhold_spatial(values, quality, _POSITION_COLUMNS, 'FIMI_NAVIGATION_DISCONTINUOUS')
        boot = values.get('boot_elapsed_s')
        if not aircraft or boot is None:
            continue
        anchor_span = proof['clock_valid_boot_span_s']
        continuation = row.get('_verified_fimi_box_boot')
        extended = not anchor_span[0] <= boot <= anchor_span[1]
        if extended and (continuation is None
                         or continuation['identity'] != proof['aircraft']['identity']
                         or continuation['sha256'] != proof['aircraft']['sha256']
                         or not continuation['boot_span_s'][0] <= boot <= continuation['boot_span_s'][1]):
            continue
        clock_extent = {
            'method': 'same_file_monotonic_boot' if extended else 'within_observed_heartbeat_span',
            'anchor_boot_span_s': anchor_span,
            'applied_boot_span_s': continuation['boot_span_s'] if extended else anchor_span,
            'extrapolation_s': max(anchor_span[0]-boot, boot-anchor_span[1], 0),
            'clock_drift_bound_s': None,
            'continuity_evidence': continuation if extended else None,
        }
        basis = _basis('time', 's', {
            'description': 'FIMI FC boot aligned to verified app receipt UTC',
            'formula': 'boot_elapsed_s + utc_minus_boot_s',
            'utc_minus_boot_s': proof['utc_minus_boot_s'],
            'clock_role': 'app_receipt_alignment',
            'clock_id': proof['key'],
            'clock_extent': clock_extent,
            'receipt_uncertainty_s': proof['receipt_uncertainty_s'],
            'flight_correspondence': {
                'key': proof['key'], 'rule': proof['rule'],
                'aircraft': proof['aircraft'], 'device': proof['device'],
                'heartbeat_count': proof['heartbeat_count'],
                'heartbeat_spread_s': proof['heartbeat_spread_s'],
                'position_count': proof['position_count'], 'coverage': proof['coverage'],
                'median_m': proof['median_m'],
                'manifest_path': '/fimi_flights/' + proof['key'],
            },
        }, time_basis='UTC', reference_key=proof['key'])
        basis['uncertainty'] = {'seconds': proof['receipt_uncertainty_s'],
                                'clock': {'id': proof['key']},
                                'kind': 'receipt_alignment_residual',
                                'absolute_sensor_latency': 'unconfirmed',
                                'extrapolated_clock_drift': 'unconfirmed' if extended else 'not_extrapolated'}
        values['sample_time_utc_s'] = boot + proof['utc_minus_boot_s']
        quality['sample_time_utc_s'] = {
            'status': 'valid', 'unit': 's', 'time_basis': 'UTC', 'coordinate_frame': None,
            'basis_refs': [basis['basis_ref']],
            'rule_id': 'fimi.normalize.verified_boot_receipt_alignment',
            'source_refs': quality['boot_elapsed_s']['source_refs'],
            'context': {'clock_role': 'app_receipt_alignment',
                        'clock_extent': clock_extent,
                        'receipt_uncertainty_s': proof['receipt_uncertainty_s'],
                        'flight_correspondence_key': proof['key']},
            'reason_code': None,
        }
        result['links']['time_basis_ref'] = basis['basis_ref']
        result['bases'].append(basis)


def _project_app_receipt_time(row, results):
    receipt = row.get('_verified_fimi_app_clock')
    if receipt is None:
        return
    proof = receipt['proof']
    definition = dict(_app_position_time_basis(proof)['definition'])
    definition.update(clock_role='app_record', clock_id=proof['key'])
    basis = _basis('time', 's', definition, time_basis='UTC', reference_key=proof['key'])
    basis['uncertainty'] = {
        'clock': {'id': proof['key']}, 'kind': 'app_record_alignment_residual',
        'seconds': proof['definition']['max_residual_ms']/1000,
        'absolute_sensor_latency': 'unconfirmed',
    }
    existing = {r['result_id']: r for r in results if r['table'] == 'time_position'}
    for target in receipt['targets']:
        template = target['template']
        result = existing.get(template['result_id'])
        if result is None:
            # A verified negative app offset can have UTC without a valid elapsed column.
            result = {**template, 'values': {}, 'quality': {}, 'links': dict(template['links']), 'bases': []}
            results.append(result)
            existing[template['result_id']] = result
        value = receipt['utc_s']
        previous = result['values'].get('sample_time_utc_s')
        if previous is not None and previous != value:
            raise ValueError('A playback sample conflicts with its verified receipt time.')
        result['values']['sample_time_utc_s'] = value
        result['quality']['sample_time_utc_s'] = {
            'status': 'valid', 'unit': 's', 'time_basis': 'UTC', 'coordinate_frame': None,
            'basis_refs': [basis['basis_ref']], 'source_refs': target['source_refs'],
            'rule_id': 'fimi.load.verified_app_receipt_time', 'reason_code': None,
            'context': {'clock_role': 'app_record', 'app_anchor_key': proof['key'],
                        'absolute_sensor_latency': 'unconfirmed'},
        }
        result['links']['time_basis_ref'] = basis['basis_ref']
        result['bases'].append(basis)


def _verify_app_position_time(row, result, definitions):
    values, quality = result["values"], result["quality"]
    utc = values.get("sample_time_utc_s")
    if result["table"] != "time_position" or utc is None:
        return
    sample = quality["sample_time_utc_s"]
    context = sample["context"]
    normal_version = row["normalization"]["version"]
    if normal_version != VERSION and sample["rule_id"] != "fimi.normalize.app_position_sample_time":
        return

    error = "A FIMI app sample UTC must match its position and verified recording clock."
    if (normal_version != VERSION or row["mapping_version"] not in APP_SAMPLE_TIME_MAPPING_VERSIONS
            or row["platform"] not in ("android", "ios") or not _profile_confirmed(row)
            or row["record_ref"]["structure"].get("record_structure") != FC_POSITION
            or result["observation_role"] != "state_sample"
            or any(values.get(column) is None for column in _POSITION_COLUMNS)
            or sample["status"] != "valid" or sample["time_basis"] != "UTC"
            or sample["unit"] != "s" or _number(utc) is None):
        raise ValueError(error)

    log_quality = quality.get("log_elapsed_s", {})
    log = log_quality.get("context", {})
    proof = log.get("app_record_time_evidence")
    basis_ref = result["links"]["time_basis_ref"]
    if (log.get("app_record_time_status") != "confirmed" or log.get("app_record_time_utc_s") != utc
            or context.get("clock_role") != "app_record"
            or context.get("app_anchor_key") != proof["key"] or sample["basis_refs"] != [basis_ref]
            or basis_ref is None or definitions.get(basis_ref) != _app_position_time_basis(proof)):
        raise ValueError(error)

    mapped_clock = _source_observation(row, sample["source_refs"], "raw_sample_time")
    log_clock = _source_observation(row, log_quality["source_refs"], "raw_log_elapsed")
    clock_group = _anchor_group(row)
    if (mapped_clock is None or log_clock is None or mapped_clock["role"] != "state_sample.raw_sample_time"
            or log_clock["role"] != "state_sample.raw_log_elapsed"
            or mapped_clock["source_fields"] != log_clock["source_fields"]
            or tuple(item["field_path"] for item in mapped_clock["source_fields"]) != ("경과시간",)
            or clock_group is None):
        raise ValueError(error)

    source, = mapped_clock["source_fields"]
    raw_ms = source.get("value")
    definition = proof["definition"]
    scope = dict(zip(("app_evidence_scope", "platform", "recording_label"), clock_group, strict=True))
    origin_ms = _number(definition.get("A_ms"))
    if (source.get("value_encoding") != "native" or type(raw_ms) is not int or not 0 <= raw_ms < 2**31
            or not _within(row, source) or definition.get("scope") != scope or origin_ms is None
            or values.get("log_elapsed_s") != raw_ms / 1000 or utc != (origin_ms + raw_ms) / 1000):
        raise ValueError(error)


def _append_column(result, column, value, quality, basis):
    result["values"][column] = value
    result["quality"][column] = quality
    if basis:
        link = {"position": "pos_basis_ref", "height": "height_basis_ref"}[basis["kind"]]
        if basis not in result["bases"]:
            result["bases"].append(basis)
        result["links"][link] = basis["basis_ref"]
    if column == "height_m" and basis:
        result["values"]["height_ref"] = "takeoff_relative"
        result["quality"]["height_ref"] = {**quality, "unit": None}


def _control_role(result):
    values = result["values"]
    if "event_role" in values:
        return
    quality = result["quality"]
    channels = [quality[column] for column in values if column in _RC]
    if 'request_result' in values:
        role, evidence = 'response', [quality['request_result']]
    elif channels:
        role, evidence = "control_input", channels
    elif "command_state" in values:
        role, evidence = "command_state", [quality["command_state"]]
    else:
        return
    values["event_role"] = role
    quality["event_role"] = {
        **evidence[0], "status": "valid", "unit": None,
        "source_refs": [source for item in evidence for source in item["source_refs"]],
        "context": {"role": role},
    }


def _box_horizontal_speed(row, result, columns):
    structure = row["record_ref"]["structure"]
    column = "horizontal_speed_m_s"
    if (row["platform"] != "aircraft" or structure.get("record_structure") not in (BOX_POSITION, BOX_ATTITUDE)
            or structure.get("checksum_status") != "verified" or column in result["values"]
            or not {"velocity_x_m_s", "velocity_y_m_s"} <= columns.keys()):
        return
    observations = {columns[name][2]["common_field"]: [columns[name][1:]]
                    for name in ("velocity_x_m_s", "velocity_y_m_s")}
    measured = _box_ground_speed(row, observations, _snapshot_fields(row))
    if measured is not None:
        speed, references, context = measured
        _append_column(result, column, speed, {
            "status": "valid", "unit": "m/s", "time_basis": None, "coordinate_frame": None, "basis_refs": [],
            "rule_id": "fimi.normalize.box_horizontal_speed", "source_refs": references,
            "context": context, "reason_code": None,
        }, None)


def _project_direct(row):
    profile_id = row["profile_id"].removeprefix(f"{PROFILE_PREFIX}.")
    ref = row["record_ref"]
    layout = ref["structure"].get("record_structure")
    mapping_version = row["mapping_version"]
    rules = profile_rules(profile_id, mapping_version).get(layout, ())
    if not rules or ref["record_kind"] != RECORD_KINDS[layout]:
        return {}
    inputs = _snapshot_fields(row)
    if not _layout_evidence_matches(ref["structure"], profile_id, row["platform"], inputs):
        return {}
    row_revision = sha256(layout.encode("utf-8")).hexdigest()[:12]
    counts = Counter(observation["observation_id"] for observation in row["observations"])
    relevant = defaultdict(list)
    for rule in rules:
        relevant[rule.common_field, rule.role or f"{ref['record_kind']}.{rule.common_field}"].append(rule)
    grouped = defaultdict(list)
    for index, observation in enumerate(row["observations"]):
        common = observation["common_field"]
        if common not in _DIRECT and common not in _BOX_PHYSICAL and common not in _GEOMETRY and common != 'request_result':
            continue
        candidates = relevant.get((common, observation["role"]), ())
        if not candidates or observation["presence"] != "present" or counts[observation["observation_id"]] != 1:
            continue
        rule_id = f"{mapping_version}.{profile_id}.{row_revision}.{common}"
        if (observation["mapping_rule_id"] != rule_id or _check_observation(observation, inputs)
                or not any(observation["mapping_condition_id"] == f"{rule_id}.{rule.condition or 'verified_structure'}"
                           and _valid_observation_layout((rule,), observation)
                           and _condition(rule, ref, row["platform"], inputs) for rule in candidates)):
            continue
        direct = _direct_value(row, observation)
        if direct is None:
            continue
        table, column, *value = direct
        siblings = grouped[table, _group(observation)]
        if not siblings or column in siblings[-1]:
            siblings.append({})
        siblings[-1][column] = value, index, observation
    return grouped


def project_results(row: dict) -> list[dict]:
    """Combine verified source observations with normalized results."""
    normalization = row["normalization"]
    records = normalization["records"] if normalization["status"] != "failed" else ()
    legacy = (normalization["version"] == LEGACY_NORMALIZATION_VERSION
              and row["mapping_version"] == LEGACY_MAPPING_VERSION)
    results = []
    for item in records:
        result = _project_normalized(item, legacy)
        if result is not None:
            box_key = _box_file_session_key(row, result["table"])
            if box_key is not None:
                result["links"]["session_key"] = box_key
            results.append(result)
    if (not row["observations"] or row["mapping_version"] not in MAPPING_VERSIONS
            or row["mapping_status"] not in ("mapped", "partial")
            or row["parsed_snapshot"]["parse_status"] not in ("ok", "partial")
            or not _profile_confirmed(row) or not _original_order_known(row)
            or _identity(row["record_ref"]["locator"]) is None):
        return _projected_results(row, results)
    direct = _project_direct(row)
    normalized = defaultdict(list)
    occurrences = defaultdict(int)
    for result in results:
        table = result["table"]
        normalized[table, _normalized_group(row, result)].append(result)
        occurrences[table] = max(occurrences[table], result["occurrence"] + 1)

    for (table, group), siblings in direct.items():
        for sibling_index, columns in enumerate(siblings):
            if "latitude_deg" not in columns or "longitude_deg" not in columns:
                columns.pop("latitude_deg", None)
                columns.pop("longitude_deg", None)
            if not columns:
                continue
            candidates = normalized[table, group]
            result = candidates[sibling_index] if sibling_index < len(candidates) else None
            if result is None:
                result = _result(row, table, group[0], occurrences[table])
                occurrences[table] += 1
                results.append(result)
            for column, ((value, status, unit, kind), index, observation) in columns.items():
                if result["values"].get(column) is not None:
                    continue
                basis = _direct_basis(row, kind) if kind else None
                quality = _quality(row, index, observation, status, unit, basis)
                _append_column(result, column, value, quality, basis)
            if table == "behavior" and normalization["version"] not in SCOPED_SPATIAL_VERSIONS:
                _box_horizontal_speed(row, result, columns)
            if table == "control":
                _control_role(result)
    return _projected_results(row, results)
