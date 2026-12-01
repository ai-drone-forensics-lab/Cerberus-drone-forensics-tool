"""Reviewed Android definitions and explicitly limited BOX interpretations."""

from copy import deepcopy
from functools import lru_cache
import json
from math import isfinite
from pathlib import Path

VERSION = "fimi.semantic.android-box.v4"
APK_SHA256 = "3e8e8af37ca8934a20fa697e58c28eecb3ad226ef45282570eeeca8dd1d36093"
_MODES = {1: "NORMAL", 2: "AUTO_TAKE_OFF", 3: "AUTO_LANDING", 7: "AUTO_RETURN", 11: "FOLLOW"}
_BOX_MODES = {**_MODES, 9: "EMERGENCY_LANDING"}
_ANDROID_EMERGENCY = {
    8: ("EMERGENCY_RETURN", "VCM_EMERGENCY_RTH", "DISCONNECT_RETURN_HOME"),
    9: ("EMERGENCY_LANDING", "VCM_EMERGENCY_LANDING", "LOW_POWER_RETURN_HOME"),
}
_PHASES = {1: "GROUND", 2: "TAKE_OFF", 3: "AIRBORNE", 4: "LANDING"}
_ANDROID_PROFILES = frozenset(
    "fimi.x8_se_2022_v2.android." + p for p in ("playback", "playback_mapped", "playback_encrypted")
)
_BOX_PROFILE = "fimi.x8_se_2022_v2.aircraft.blackbox"
_BOX_NAV = "BOX / 0x0A / 431B"
_HEART = "playback / 0C:01 / FcHeart"


def _scope(row):
    if row["profile_revision"] != "1":
        return None
    profile = row["profile_id"]
    if row["platform"] == "android" and profile in _ANDROID_PROFILES:
        return "android"
    if row["platform"] == "aircraft" and profile == _BOX_PROFILE:
        return "box"
    return None


def _scalar(observation, field):
    values = observation["source_fields"]
    code = observation["raw_value"]
    return (
        type(code) is int
        and observation["raw_value_encoding"] == "native"
        and len(values) == 1
        and values[0]["field_path"] == field
        and values[0].get("value_encoding") == "native"
        and type(values[0].get("value")) is int
        and values[0]["value"] == code
    )


def source_interpretation(row, observation):
    """Return a scoped reference label without inferring a request or action."""
    scope = _scope(row)
    layout = row["record_ref"]["structure"].get("record_structure")
    if scope is None or layout != (_HEART if scope == "android" else _BOX_NAV):
        return None
    common = observation["common_field"]
    modes = (
        _BOX_MODES if scope == "box" else {**_MODES, **{k: v[0] for k, v in _ANDROID_EMERGENCY.items()}}
    )
    field, values = {
        "flight_mode": ("ctrlModel" if scope == "android" else "task_mode", modes),
        "flight_state": ("flightPhase" if scope == "android" else "flight_phase", _PHASES),
    }.get(common, (None, {}))
    if field is None or not _scalar(observation, field) or observation["raw_value"] not in values:
        return None
    # BOX and app phase timings differ; keep their enums and evidence separate.
    emergency = (
        _ANDROID_EMERGENCY.get(observation["raw_value"])
        if scope == "android" and common == "flight_mode"
        else None
    )
    extra = (
        {
            "native_label": emergency[1],
            "ui_wording_candidate": emergency[2],
            "ui_wording_is_protocol_name": False,
        }
        if emergency
        else {}
    )
    paired_reference = {}
    if scope == "box" and common == "flight_mode" and observation["raw_value"] == 9:
        paired_reference = {
            "paired_observation": {
                "box_sha256": "6eca4e2c7f0567297afa4d8e2dd93d162b545357bbc1d4adf3416952e5834ae0",
                "playback_sha256": "58ede720b1f0e2e91e5ece8ec834419f5fefe525585fde0add2b54ea8779f256",
                "method": "same FC boot counter; mode 9 agrees within 250 ms",
                "matched_phone_samples": 76,
                "matched_box_records": 66,
                "transition_mismatches": 1,
                "android_definition": "z5/m.VCM_EMERGENCY_LANDING ordinal 9",
                "limits": "reviewed revision-1 layout; cause, actor and other firmware unconfirmed",
            }
        }
    return {
        "version": VERSION,
        "code": observation["raw_value"],
        "label": values[observation["raw_value"]],
        **extra,
        "status": "reference_app_supported" if scope == "android" else "cross_source_supported",
        "scope": scope + "_reported_state_profile_revision_1",
        "enum": ("AndroidFcHeart" if scope == "android" else "BoxNavigation") + "." + common,
        "assertion": "reported_state_code_meaning",
        "evidence": {
            "apk_sha256": APK_SHA256,
            **paired_reference,
            "methods": [
                "h6/u2.t,toString",
                "d6/b",
                "p6/c.W,f",
                "i1/n.s,x",
                "i1/m.g0",
                "z5/m.<clinit>",
                "i1/f:Enum.ordinal->g6/f.P2",
            ],
            "review": "ANDROID_BOX_SEMANTICS.md",
        },
    }


@lru_cache(maxsize=1)
def _alarm_reference():
    return json.loads(Path(__file__).with_name("alarm_reference.json").read_text(encoding="utf-8"))


def warning_interpretation(row, observation):
    scope = _scope(row)
    layout = row["record_ref"]["structure"].get("record_structure")
    if (
        scope is None
        or observation["common_field"] != "warning_event"
        or layout != (_BOX_NAV if scope == "box" else "playback / 0C:04 / FcErrCode")
    ):
        return None
    values = observation["raw_value"]
    fields = observation["source_fields"]
    expected = [("FCS-" if scope == "box" else "code") + g for g in "ABCD"]
    if (
        observation["raw_value_encoding"] != "native"
        or not isinstance(values, list)
        or len(values) != 4
        or [v["field_path"] for v in fields] != expected
        or any(type(v) is not int or not 0 <= v < 2**32 for v in values)
        or any(
            v.get("value_encoding") != "native"
            or type(v.get("value")) is not int
            or v["value"] != raw
            for v, raw in zip(fields, values)
        )
    ):
        return None
    reference = _alarm_reference()
    active = []
    for group, mask in zip("ABCD", values):
        for bit in range(32):
            if mask & (1 << bit):
                definitions = [
                    deepcopy(v)
                    for v in reference["configs"]
                    if v["definition"]["GroupID"] == "FCS-" + group
                    and v["definition"]["OffsetBit"] == bit
                ]
                active.append(
                    {
                        "code": f"FCS-{group}{bit}",
                        "group": "FCS-" + group,
                        "bit": bit,
                        "status": (
                            "reference_candidates" if definitions else "undefined_in_reference"
                        ),
                        "definitions": definitions,
                    }
                )
    return {
        "version": reference["version"],
        "scope": scope + "_FCS_bitmask_profile_revision_1",
        "status": "reference_app_definitions",
        "raw_masks": values.copy(),
        "active_bits": active,
        "displayed_warning": "unconfirmed",
        "condition_evaluation": "not_performed",
        "evidence": {
            "apk_sha256": reference["apk_sha256"],
            "alarms_sha256": reference["alarms_sha256"],
            "en_sha256": reference["en_sha256"],
            "artifacts": ["assets/Alarms.json", "assets/en.txt"],
        },
    }


def tracking_assessment(row, observation):
    """Preserve tracking hypotheses separately from verified enum meanings."""
    if _scope(row) != "box" or row["record_ref"]["structure"].get("record_structure") != _BOX_NAV:
        return None
    common = observation["common_field"]
    field = {"tracking_state": "ai_vision_on", "target_detection_state": "trk_status"}.get(common)
    if field is None or not _scalar(observation, field):
        return None
    code = observation["raw_value"]
    candidate = (
        {0: "AI_VISION_DISABLED", 1: "AI_VISION_ENABLED"}
        if common == "tracking_state"
        else {1: "TARGET_ACQUIRED", 20: "TARGET_NOT_ACQUIRED"}
    ).get(code)
    return {
        "version": VERSION,
        "code": code,
        "status": "unconfirmed",
        "candidate_label": candidate,
        "assertion": "scenario_hypothesis_only",
        "reason": "BOX internal state enum not recovered; SDK FollowCVErrorCode raw domain 0..12,255 excludes BOX code20",
        "not_proven": [
            "active_follow_mode",
            "target_identity",
            "physical_target_loss",
            "request_actor",
        ],
        "evidence": {
            "document": "fimi.md",
            "sha256": "97363e1ab9a4e1364cd406b12eaca87d1133560ada8152e98115fb154c57459a",
            "source_field": field,
        },
    }


def assess_tracking_context(row, results):
    """Attach the enable code from the same validated BOX record."""
    if _scope(row) != "box" or row["record_ref"]["structure"].get("record_structure") != _BOX_NAV:
        return
    for result in results:
        if result["table"] != "behavior":
            continue
        quality = result["quality"]
        enable = quality.get("tracking_state", {})
        target = quality.get("target_detection_state", {})
        enable_assessment = enable.get("context", {}).get("fimi_tracking_assessment")
        target_assessment = target.get("context", {}).get("fimi_tracking_assessment")
        code = result["values"].get("tracking_state")
        if (
            type(code) is not int
            or code not in (0, 1)
            or not enable_assessment
            or enable_assessment.get("code") != code
            or not target_assessment
        ):
            continue
        updated = deepcopy(target)
        assessment = updated["context"]["fimi_tracking_assessment"]
        assessment["same_record_context"] = {
            "ai_vision_on": code,
            "source_refs": deepcopy(enable["source_refs"]),
        }
        if code == 0:
            assessment.setdefault("scenario_candidate_label", assessment["candidate_label"])
            assessment["candidate_label"] = None
            assessment["reason"] = "target hypothesis withheld: same-record ai_vision_on is zero; internal enum unconfirmed"
        quality["target_detection_state"] = updated


def _reported_metres(row, name):
    matches = [f for f in row["parsed_snapshot"]["fields"] if f.get("field_path") == name]
    if len(matches) != 1:
        return None
    field = matches[0]
    value = field.get("value")
    if (field.get("field_status") != "ok" or field.get("presence") != "present"
            or field.get("value_encoding") != "native" or type(value) not in (int, float)
            or not isfinite(value) or field.get("source_semantics", {}).get("unit") != "m"
            or not field.get("locator")):
        return None
    return {"value_m": value, "field": name, "record_id": row["record_ref"]["record_id"],
            "field_locator": deepcopy(field["locator"]),
            "record_locator": deepcopy(row["record_ref"]["locator"]),
            "locator_space": row["record_ref"]["locator_space"]}


def assess_height(row, result):
    """Record the reported height field without inferring its origin."""
    platform = row["platform"]
    profiles = {
        "fimi.x8_se_2022_v2." + p + "." + kind
        for p in ("android", "ios")
        for kind in (
            "playback",
            "playback_mapped",
            "playback_encrypted",
            "additional_log",
            "additional_log_encrypted",
        )
    }
    fields = {
        "playback / 0C:02 / FcSportState": ("height", "reported_aircraft_height"),
        "fc / 0A:31 / 64B": ("baro_alt", "barometric_height"),
        "fc / 0A:32 / 104B": ("gnss_alt", "gnss_height"),
    }
    source = fields.get(row["record_ref"]["structure"].get("record_structure"))
    if (
        platform not in ("android", "ios")
        or row["profile_revision"] != "1"
        or row["profile_id"] not in profiles
        or source is None
        or result["table"] != "time_position"
        or "height_m" not in result["quality"]
    ):
        return
    field, kind = source
    q = result["quality"]["height_m"]
    evidence = (
        {"apk_sha256": APK_SHA256, "methods": ["h6/x2.s,n,toString"]}
        if platform == "android"
        else {
            "sdk_sha256": "6e37eeda400ee565f9c5adaf41970b97b225dc30fbb14e7e9c6b9ea09caa458d",
            "field_descriptor": "FCStatusMessage0x02.height@0x12d18c",
        }
    )
    if field != "height":
        evidence = {"source": "reviewed_native_field_layout", "source_field": field}
    # Copy rather than mutate a context shared with another projected column.
    result["quality"]["height_m"] = {
        **q,
        "context": {
            **q.get("context", {}),
            "fimi_height_assessment": {
                "version": VERSION,
                "reported_field": field,
                "height_kind": kind,
                "unit": "m",
                "reported_value": _reported_metres(row, field),
                "origin_status": (
                    "as_explicit_physical_evidence"
                    if result["values"].get("height_ref") == "takeoff_relative"
                    else "unconfirmed"
                ),
                "assessment": "field kind, float decoding and metre-scale agreement do not establish takeoff or MSL origin",
                "evidence": evidence,
            },
        },
    }
    if field == "height":
        distance = _reported_metres(row, "homeDistance")
        if distance is not None and distance["value_m"] >= 0:
            result["quality"]["height_m"]["context"]["fimi_reported_home_distance"] = {
                **distance, "quantity": "reported_home_distance", "computed_from_coordinates": False,
            }
