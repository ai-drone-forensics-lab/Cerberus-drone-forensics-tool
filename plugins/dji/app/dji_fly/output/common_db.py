"""Load DJI Fly v14 JSONL into the existing canonical COMMON DB v5."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID
from collections import Counter

from plugins.dji.common_db_schema import migrate_common_db
from plugins.dji.mavic_air2.aircraft.normalization.flight_mode import mode_context

from ..evidence.registrar import AppTarget
from ..flightrecord.binary_v14 import PARSER_VERSION
from ..flightrecord.stages_v14 import MAPPING_VERSION, NORMALIZATION_VERSION
from ..flightrecord.clock import CLOCK_RULES
from .jsonl import SCHEMA_VERSION
from .observations import ensure_observation_schema, record_observations


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def _stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _basis(db: sqlite3.Connection, run_id: str) -> dict[str, str]:
    definitions = {
        "utc": ("time", "s", "UTC", None, {"clock": "Unix epoch milliseconds", "profile": SCHEMA_VERSION}),
        "elapsed": ("time", "s", "relative", None, {"clock": "motor start", "profile": SCHEMA_VERSION}),
        "cycle_utc": ("time", "s", "UTC", None, {
            "clock": "CUSTOM Unix epoch milliseconds", "profile": SCHEMA_VERSION,
            "method": "bounded OSD/CUSTOM update cycle", "scope": "one_source_file",
            "sensor_sampling_offset": "unverified", "extrapolation": False}),
        "position": ("position", "deg", None, "WGS84", {"source": "OSD radian", "method": "degrees", "profile": SCHEMA_VERSION}),
        "height": ("height", "m", None, None, {"source": "OSD decimeter", "reference": "takeoff_relative", "profile": SCHEMA_VERSION}),
    }
    ids = {name: f"{run_id}:{name}" for name in definitions}
    for name, (kind, unit, time_basis, frame, definition) in definitions.items():
        db.execute(
            """INSERT INTO value_basis
               (basis_id,common_run_id,basis_kind,basis_key,unit,time_basis,
                coordinate_frame,definition_json) VALUES (?,?,?,?,?,?,?,?)""",
            (ids[name], run_id, kind, name, unit, time_basis, frame, _json(definition)),
        )
    return ids


def _values(row: dict) -> dict[str, list[dict]]:
    result: dict[str, list[dict]] = {}
    for item in row["normalization"]["observations"]:
        result.setdefault(item["common_field"], []).append(item)
    return result


def _value(grouped: dict[str, list[dict]], name: str):
    items = grouped.get(name, ())
    if len(items) != 1:
        return None
    item = items[0]
    return item["normalized_value"] if item["normalization_status"] in {"converted", "preserved"} else None


def _common(db: sqlite3.Connection, table: str, columns: tuple[str, ...],
            values: tuple[object, ...]) -> None:
    placeholders = ",".join("?" for _ in columns)
    db.execute(f"INSERT INTO {table} ({','.join(columns)}) VALUES ({placeholders})", values)


def _motor_state(value: object) -> str | None:
    """COMMON boolean text; missing or non-boolean source values stay unknown."""
    if value is True:
        return "1"
    if value is False:
        return "0"
    return None


def _control_values(grouped: dict[str, list[dict]]) -> tuple[str | None, str | None, str | None]:
    request = _value(grouped, "request_command")
    action = _value(grouped, "flight_action")
    role = ("mixed" if request is not None and action is not None else
            "request" if request is not None else
            "action" if action is not None else None)
    return role, str(request) if request is not None else None, str(action) if action is not None else None


def _osd_code_state(grouped: dict[str, list[dict]]) -> str | None:
    """Raw OSD state including zero; no request count or execution claim."""
    state = {}
    for item in grouped.get("command_state", ()):
        source = item["source_field"]
        if source not in {"osd.app_command", "osd.flight_action"}:
            continue
        if source in state:
            raise ValueError("duplicate OSD code state observation")
        if item["normalization_status"] in {"converted", "preserved"}:
            state[source] = item["normalized_value"]
    return _json(state) if state else None


def _active_warnings(grouped: dict[str, list[dict]]) -> str | None:
    """Only verified active flags are events; all raw states stay in observations."""
    active = []
    for item in grouped.get("warning_event", ()):
        if item["normalization_status"] not in {"converted", "preserved"}:
            continue
        source, value = item["source_field"], item["normalized_value"]
        if ((source in {"osd.is_compass_error", "osd.is_motor_blocked"} and value is True)
                or (source == "osd.voltage_warning" and type(value) is int and value in (1, 2))):
            active.append(item)
    return _json(active) if active else None


def _warning_transitions(grouped, previous):
    active = json.loads(_active_warnings(grouped) or '[]')
    current = {(item['source_field'],item['normalized_value']) for item in active}
    events = [{**item,'event_boundary':'first_observed_active' if previous is None else 'became_active'}
              for item in active if previous is None or (item['source_field'],item['normalized_value']) not in previous]
    return _json(events) if events else None, current


def _analysis_plugin_id(model: str) -> str:
    """COMMON analysis groups by verified model; platform remains on each record.

    Reuse the existing aircraft analysis group identifiers. Evidence parse
    runs and the manifest keep the actual DJI Fly producer identity. Never
    infer this association from the selected case model or a filename.
    """
    return {'DJI NEO': 'dji.neo.aircraft',
            'DJI NEO 2': 'dji.neo2.aircraft',
            'DJI Mavic Air 2': 'dji.mavic_air2.aircraft'}.get(model, 'dji_fly.app')


def load_common_db(path: Path, jsonl_path: Path, target: AppTarget,
                   parse_run_id: UUID, expected_count: int) -> int:
    """One transaction preserves source records and mapped domain rows together."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    run_id = str(parse_run_id)
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        migrate_common_db(db)
        ensure_observation_schema(db)
        db.execute("BEGIN IMMEDIATE")
        analysis_plugin = _analysis_plugin_id(target.model)
        config = _json({"profile": SCHEMA_VERSION, "source": target.original_sha256,
                        "prepared": target.prepared_sha256,
                        "analysis_group_version": 1, "analysis_plugin_id": analysis_plugin,
                        "normalization_version": NORMALIZATION_VERSION,
                        "osd_clock_rule": CLOCK_RULES.get(target.model)})
        manifest = {"inputs": {str(target.input_id): {"platform": target.platform}},
                    "files": {str(target.original_file_id): target.original_sha256,
                              str(target.prepared_file_id): target.prepared_sha256},
                    "producer": {"plugin_id": "dji_fly.app", "profile": SCHEMA_VERSION,
                                 "verified_model": target.model,
                                 "analysis_plugin_id": analysis_plugin}}
        _common(db, "common_run", (
            "common_run_id", "case_ref", "plugin_id", "manufacturer", "parser_version",
            "mapping_version", "normalization_version", "schema_version", "config_hash",
            "run_status", "started_at_utc", "source_manifest_json", "source_input_ref",
            "source_parse_run_id"), (
            run_id, target.case_id.bytes, analysis_plugin, "DJI", PARSER_VERSION,
            MAPPING_VERSION, NORMALIZATION_VERSION, "common.v5",
            hashlib.sha256(config.encode()).hexdigest(), "RUNNING", _stamp(),
            _json(manifest), target.input_id.bytes, parse_run_id.bytes,
        ))
        basis = _basis(db, run_id)
        count = 0
        structures = Counter()
        conversions = Counter()
        parsed_count = mapped_count = clock_count = rc_clock_count = 0
        clock_assessment = None
        previous_warnings = None
        with Path(jsonl_path).open("r", encoding="utf-8") as stream:
            for line in stream:
                row = json.loads(line)
                source = row["source"]
                if (row["schema_version"] != SCHEMA_VERSION or row["record_seq"] != count
                        or row['normalization_version'] != NORMALIZATION_VERSION
                        or row["run_id"] != run_id
                        or source["sha256"] != target.original_sha256
                        or row["prepared"]["sha256"] != target.prepared_sha256
                        or source["file_id"] != str(target.original_file_id)):
                    raise ValueError(f"invalid DJI Fly JSONL handoff at record {count}")
                record_id = row["record_id"]
                location = {"record_index": count, "source_offset": source["source_offset"],
                            "source_payload_sha256": source["source_payload_sha256"],
                            "prepared_file_id": row["prepared"]["file_id"],
                            "prepared_payload_offset": row["prepared"]["payload_offset"]}
                _common(db, "source_record", (
                    "source_record_id", "common_run_id", "source_input_ref", "source_file_ref",
                    "platform", "record_kind", "record_locator", "source_sequence",
                    "record_identity_key"), (
                    record_id, run_id, target.input_id.bytes, target.original_file_id.bytes,
                    target.platform, row["parsed_snapshot"]["structure"], _json(location),
                    count, f"{target.original_sha256}:{count}",
                ))
                record_observations(db, row, run_id)
                grouped = _values(row)
                if count == 0:
                    clock_assessment = row['normalization'].get('clock_assessment')
                # A validated monotone FlightRecord is a source-local flight log.
                # Keep its UTC and relative observations in that same group;
                # this key asserts no identity across files, devices, or DAT.
                session_key = (f'dji_fly.flightrecord:{target.input_id}:{target.original_sha256}'
                               if target.model == 'DJI Mavic Air 2'
                               and clock_assessment is not None
                               and clock_assessment.get('reason') is None
                               and clock_assessment.get('statistics', {}).get('eligible_cycles', 0) >= 10
                               else None)
                base = (run_id, record_id, 0, target.original_file_id.bytes,
                        _json(location), _json({"parsed_snapshot": row["parsed_snapshot"],
                                                "observations": row["normalization"]["observations"],
                                                "clock_link": row["normalization"].get("clock_link"),
                                                "session_grouping": 'validated_file_local_flightrecord' if session_key else None}))
                common_cols = ("common_run_id", "source_record_id", "occurrence",
                               "evidence_file_id", "source_location", "quality_json")
                structure = row["parsed_snapshot"]["structure"]
                if structure == "osd" and target.model == "DJI Mavic Air 2":
                    quality = json.loads(base[5])
                    quality["flight_mode"] = {"status": "preserved", "context":
                        mode_context(_value(grouped, "flight_mode"), "osd.flight_mode")}
                    base = (*base[:5], _json(quality))
                conversions[str(row['prepared']['conversion_status'])] += 1
                if source['record_type'] == 1 and row['parsed_snapshot']['parse_status'] != 'ok':
                    previous_warnings = None
                structures[structure] += 1
                parsed_count += row['parsed_snapshot']['parse_status'] == 'ok'
                mapped_count += bool(row['normalization']['observations'])
                clock_count += structure == 'custom' and 'clock_link' in row['normalization']
                if count == 0:
                    clock_assessment = row['normalization'].get('clock_assessment')
                if structure == "recover":
                    _common(db, "aircraft", ("aircraft_id",) + common_cols +
                            ("observation_role", "serial_number", "manufacturer", "model"),
                            (f"{record_id}:aircraft",) + base +
                            ("recover", _value(grouped, "aircraft_sn"), "DJI", target.model))
                    _common(db, "app_info", common_cols + ("observation_role", "app_version"),
                            base + ("recover", _value(grouped, "app_version")))
                elif structure == "component_serial" and _value(grouped, "aircraft_sn") is not None:
                    _common(db, "aircraft", ("aircraft_id",) + common_cols +
                            ("observation_role", "serial_number", "manufacturer", "model"),
                            (f"{record_id}:aircraft",) + base +
                            ("component_serial", _value(grouped, "aircraft_sn"), "DJI", target.model))
                elif structure == "custom":
                    timestamp = _value(grouped, "raw_sample_time")
                    seconds = datetime.fromisoformat(timestamp.replace("Z", "+00:00")).timestamp() if timestamp else None
                    _common(db, "time_position", common_cols +
                            ("observation_role", "time_basis_id", "sample_time_utc_s"),
                            base + ("custom_clock", basis["utc"] if seconds is not None else None, seconds))
                    clock_link = row["normalization"].get("clock_link")
                    if target.model in CLOCK_RULES and clock_link is not None:
                        # Relate the original CUSTOM UTC to the OSD clock here.
                        # Do not split OSD track records across UTC/relative axes.
                        elapsed_base = (base[0], base[1], 1, *base[3:])
                        _common(db, "time_position", common_cols +
                                ("observation_role", "time_basis_id", "flight_elapsed_s"),
                                elapsed_base + ("osd_cycle_elapsed", basis["elapsed"],
                                                clock_link["flight_elapsed_s"]))
                elif structure == "osd":
                    warning_events,previous_warnings = _warning_transitions(grouped,previous_warnings)
                    lat = _value(grouped, "raw_latitude")
                    lon = _value(grouped, "raw_longitude")
                    if lat is None or lon is None:
                        lat = lon = None
                    altitude = _value(grouped, "raw_altitude")
                    elapsed = _value(grouped, "raw_flight_elapsed")
                    link = row['normalization'].get('clock_link')
                    cycle_utc = (link['sample_time_utc_s']
                                 if target.model == 'DJI Mavic Air 2' and link is not None
                                 and link.get('association_role') == 'osd_custom_cycle'
                                 and link.get('osd_record_id') == record_id
                                 else None)
                    _common(db, "time_position", common_cols +
                            ("observation_role", "time_basis_id", "pos_basis_id", "height_basis_id",
                             "sample_time_utc_s", "flight_elapsed_s", "latitude_deg", "longitude_deg", "height_m",
                             "height_ref", "satellite_count"),
                            base + ("osd", basis['cycle_utc'] if cycle_utc is not None else basis["elapsed"] if elapsed is not None else None,
                                    basis["position"] if lat is not None else None,
                                    basis["height"] if altitude is not None else None,
                                    cycle_utc, elapsed, lat, lon, altitude,
                                    "takeoff_relative" if altitude is not None else None,
                                    _value(grouped, "raw_satellite_count")))
                    _common(db, "behavior", common_cols +
                            ("observation_role", "flight_mode", "motor_state", "roll_deg",
                             "pitch_deg", "yaw_deg", "velocity_x_m_s", "velocity_y_m_s",
                             "velocity_z_m_s", "warning_events_json"),
                            base + ("osd", str(_value(grouped, "flight_mode")),
                                    _motor_state(_value(grouped, "motor_state")),
                                    _value(grouped, "roll"), _value(grouped, "pitch"),
                                    _value(grouped, "yaw"), _value(grouped, "velocity_x"),
                                    _value(grouped, "velocity_y"), _value(grouped, "velocity_z"),
                                    warning_events))
                    state = _osd_code_state(grouped)
                    if state is not None:
                        _common(db, "control", common_cols +
                                ("observation_role", "event_role", "command_state"),
                                base + ("osd_code_state", "command_state", state))
                elif structure in {"rc", "rc_display"}:
                    clock_link = row['normalization'].get('clock_link')
                    if clock_link is not None:
                        rc_clock_count += 1
                        _common(db,'time_position',common_cols+
                                ('observation_role','time_basis_id','flight_elapsed_s'),
                                base+('rc_cycle_elapsed',basis['elapsed'],clock_link['flight_elapsed_s']))
                    _common(db, "control", common_cols +
                            ("observation_role", "event_role", "control_aileron", "control_elevator",
                             "control_throttle", "control_rudder"),
                            base + (structure, "control_input", *(_value(grouped, field) for field in
                                             ("control_aileron", "control_elevator",
                                              "control_throttle", "control_rudder"))))
                count += 1
        if count != expected_count:
            raise ValueError("COMMON DB input record count differs from parse output")
        coverage = dict(db.execute("SELECT reason_code,COUNT(*) FROM dji_fly_diagnostic WHERE common_run_id=? AND stage='parse' GROUP BY reason_code", (run_id,)))
        if count and session_key is not None:
            for table in ('time_position', 'behavior', 'control'):
                db.execute(f'UPDATE {table} SET session_key=? WHERE common_run_id=?',
                           (session_key, run_id))
        coverage['ok'] = parsed_count
        db.execute("INSERT INTO dji_fly_diagnostic(common_run_id,stage,reason_code,detail_json) VALUES (?,?,?,?)",
                   (run_id, 'summary', 'RECORD_COVERAGE', _json({
                       'source_records': count, 'parse_status_counts': coverage,
                       'conversion_status_counts': dict(conversions),
                       'structures': dict(structures), 'field_parsed_records': parsed_count,
                       'mapped_records': mapped_count, 'osd_cycle_anchor_records': clock_count,
                       'rc_cycle_timed_records': rc_clock_count,
                       'scope': 'processing completion does not imply full field coverage'})))
        if structures.get('osd',0) > clock_count:
            db.execute("INSERT INTO dji_fly_diagnostic(common_run_id,stage,reason_code,detail_json) VALUES (?,?,?,?)",
                       (run_id,'clock','OSD_CLOCK_UNASSOCIATED',_json({
                           'model':target.model, 'unassociated_records':structures['osd']-clock_count,
                           'assessment':clock_assessment,
                           'reason':(clock_assessment or {}).get('reason') or 'ambiguous_cycles_not_associated'})))
        partial = any(coverage.get(reason, 0) for reason in ('missing_key', 'unsupported_type', 'unsupported_layout', 'invalid_value'))
        db.execute("UPDATE common_run SET run_status=?,finished_at_utc=? WHERE common_run_id=?",
                   ('PARTIAL' if partial else 'SUCCEEDED', _stamp(), run_id))
        db.commit()
    return count
