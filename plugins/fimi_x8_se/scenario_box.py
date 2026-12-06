"""File-scoped BOX observations and clocks already admitted by Common."""

from collections import Counter
from contextlib import closing
import json
from math import sqrt
from pathlib import Path
import sqlite3

from .scenario_observations import _fields, _intervals, _meaning, _number, _ref, summarize_recording
from .loading.raw_observations import AXES, KEY as RAW_KEY, box_raw_observation


PROFILE = "fimi.x8_se_2022_v2.aircraft.blackbox"
NAV = "BOX / 0x0A / 431B"
ATTITUDE = "BOX / 0x32 / 519B"
IMU = "BOX / 0x64 / 66B"


def common_box_clocks(database):
    """Read admitted ranges; normalized input cannot grant itself a BOX clock."""
    clocks = {}
    if database is None:
        return clocks
    query = """SELECT min(v.basis_id), v.reference_key,
        json_extract(v.definition_json, '$.flight_correspondence.aircraft.identity'),
        json_extract(v.definition_json, '$.flight_correspondence.aircraft.sha256'),
        json_extract(v.definition_json, '$.utc_minus_boot_s'),
        json_extract(v.definition_json, '$.clock_extent.applied_boot_span_s'),
        json_extract(v.definition_json, '$.clock_extent.method'),
        json_extract(v.definition_json, '$.receipt_uncertainty_s')
        FROM value_basis v JOIN common_run r USING(common_run_id)
        WHERE v.time_basis='UTC' AND r.run_status IN ('SUCCEEDED', 'PARTIAL')
        AND json_extract(v.definition_json, '$.clock_role')='app_receipt_alignment'
        GROUP BY 2,3,4,5,6,7,8"""
    with closing(sqlite3.connect(Path(database).resolve().as_uri()+"?mode=ro", uri=True)) as db:
        for basis, key, identity, digest, offset, span, method, uncertainty in db.execute(query):
            if identity is None or span is None or not _number(offset):
                continue
            identity, span = json.loads(identity), json.loads(span)
            if len(identity) != 2 or len(span) != 2 or not all(_number(v) for v in span):
                continue
            clocks.setdefault((*identity, digest), []).append({
                "basis_id": basis, "clock_key": key, "utc_minus_boot_s": offset,
                "applied_boot_span_s": span, "method": method,
                "receipt_uncertainty_s": uncertainty, "clock_role": "app_receipt_alignment",
            })
    return clocks


def _clock(proofs, boot):
    candidates = [p for p in proofs if p["applied_boot_span_s"][0] <= boot <= p["applied_boot_span_s"][1]]
    choices = {(p["clock_key"], p["utc_minus_boot_s"]) for p in candidates}
    if len(choices) != 1:
        reason = ("no_admitted_file_clock" if not proofs else
                  "outside_admitted_ranges" if not candidates else "ambiguous_admitted_clock")
        return None, None, reason
    key, offset = choices.pop()
    return boot+offset, key, "confirmed_receipt_alignment"


def _range(metrics, name, sample, value):
    if not _number(value):
        return
    if name not in metrics:
        metrics[name] = {"min": value, "max": value, "min_ref": sample["ref"], "max_ref": sample["ref"]}
    result = metrics[name]
    if value < result["min"]:
        result.update(min=value, min_ref=sample["ref"])
    if value > result["max"]:
        result.update(max=value, max_ref=sample["ref"])


def observe_box(recordings, row, clocks):
    ref = row["record_ref"]
    locator, source = ref["locator"], ref["source"]
    key = locator.get("source_input_ref"), locator.get("file_entry_id")
    proofs = clocks.get((*key, source.get("source_sha256")), [])
    recording = recordings.setdefault(key, {
        "platform": "aircraft", "source": source, "source_input_ref": key[0], "source_file_ref": key[1],
        "profile_id": PROFILE, "parser_version": row["parser_version"], "record_counts": Counter(),
        "recording_label": None, "clock_details": proofs, "_samples": {}, "metrics": {},
        "clock_status_counts": Counter(),
        "imu": {"samples": 0, "complete_dual_samples": 0, "dual_norm_over_5g_samples": 0},
        "raw_control_samples": [],
    })
    layout = ref["structure"].get("record_structure")
    recording["record_counts"][layout] += 1
    fields = _fields(row)
    tick = fields.get("ts")
    if type(tick) is not int or not 0 <= tick < 2**32:
        return
    boot = tick/1000
    utc, clock, clock_status = _clock(proofs, boot)
    recording["clock_status_counts"][clock_status] += 1
    sample = {"elapsed_s": boot, "utc_s": utc, "clock_basis": clock,
              "clock_status": clock_status, "ref": _ref(row), "values": {}}
    raw = box_raw_observation(row, lambda f: {**_ref(row), "field_path": f["field_path"],
                                             "field_locator": f["locator"]})
    if layout == NAV:
        sample["values"] = {"latitude": fields.get("lat"), "longitude": fields.get("lon"),
                            "homeDistance": fields.get("home_dist"), "mode": fields.get("task_mode"),
                            "phase": fields.get("flight_phase"), "ai_vision_on": fields.get("ai_vision_on"),
                            "trk_status": fields.get("trk_status"), "in_air": fields.get("in_air"),
                            "numsv": fields.get("numsv"), "batt_pct": fields.get("batt_pct")}
        if raw is not None:
            sample[RAW_KEY] = raw
        for field, common in (("mode", "flight_mode"), ("phase", "flight_state")):
            meaning = _meaning(row, common)
            sample[field+"_label"] = meaning.get("label") if meaning else None
        recording["_samples"].setdefault("sport", []).append(sample)
        recording["_samples"].setdefault("heart", []).append(sample)
        for name in ("home_dist", "batt_pct", "numsv"):
            _range(recording["metrics"], name, sample, fields.get(name))
    elif layout == ATTITUDE:
        if raw is not None:
            recording["raw_control_samples"].append({
                **{k: sample[k] for k in ("elapsed_s", "utc_s", "clock_basis", "clock_status", "ref")},
                RAW_KEY: raw,
            })
        for name in ("roll", "pitch", "rel_alt", "rc_signal"):
            _range(recording["metrics"], name, sample, fields.get(name))
    elif layout == IMU:
        imu = recording["imu"]
        imu["samples"] += 1
        norms = []
        for sensor in (1, 2):
            vector = [fields.get(f"acc{sensor}_{axis}") for axis in "xyz"]
            norm = sqrt(sum(v*v for v in vector)) if all(_number(v) for v in vector) else None
            norms.append(norm)
            _range(recording["metrics"], f"imu{sensor}_norm_g", sample, norm)
        if all(_number(v) for v in norms):
            imu["complete_dual_samples"] += 1
            if all(v > 5 for v in norms):
                imu["dual_norm_over_5g_samples"] += 1


def finish_box(recording):
    nav = recording["_samples"].get("heart", [])
    recording["tracking_samples"] = [
        {"elapsed_s": s["elapsed_s"], "utc_s": s["utc_s"], "clock_basis": s["clock_basis"],
         "clock_status": s["clock_status"], "ref": s["ref"],
         "ai_vision_on": s["values"].get("ai_vision_on"), "trk_status": s["values"].get("trk_status")}
        for s in nav
    ]
    for tracking, sample in zip(recording["tracking_samples"], nav):
        if RAW_KEY in sample:
            tracking[RAW_KEY] = sample.pop(RAW_KEY)
    recording["raw_control_summary"] = {
        "scope": "file", "classification": "exact_numeric_zero_only", "calibration_status": "unconfirmed",
        "axes": {axis: dict(Counter(s[RAW_KEY]["axes"][axis]["numeric_state"]
                                    for s in recording["raw_control_samples"])) for axis in AXES},
        "limit": "No NAV/RC nearest-time join, hardware neutral band, physical direction or actor inference.",
    }
    recording["raw_tracking_intervals"] = {
        field: _intervals(nav, field) for field in ("ai_vision_on", "trk_status", "in_air")
    }
    recording = summarize_recording(recording)
    recording["height_reference"] = "not_in_navigation_message"
    recording["attitude_height_reference"] = "takeoff_relative"
    recording["tracking_interpretation"] = {
        "status": "unconfirmed", "same_record_context": "ai_vision_on accompanies every navigation sample",
        "reason": "BOX internal tracking enum not recovered; raw codes are not proof of physical target loss",
    }
    recording["imu"]["rule"] = "Euclidean norm of three source axes in g; both norms strictly greater than 5g"
    recording["imu"]["impact_classification"] = "not_performed"
    recording["limits"] = [
        "Navigation and attitude measurements remain separate; no nearest-time height join is performed.",
        "Coordinates are reported native navigation values; invalid fixes are not independently classified.",
        "Tracking codes are unconfirmed and do not establish target identity, loss or reacquisition.",
        "IMU norm thresholds are observations, not a collision or cause determination.",
        "UTC uses Common-admitted file/hash/range proofs; files without a unique proof remain relative.",
    ]
    return recording
