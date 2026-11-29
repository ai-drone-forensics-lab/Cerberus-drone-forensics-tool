"""Assess warning predicates using same-record state; retain all definitions."""

from copy import deepcopy

from plugins.fimi_x8_se.loading.common_contract import common_warning_conditions

_VERSION = "fimi.warning.same-record-conditions.v1"
_METADATA = {"GroupID", "OffsetBit", "Severity", "Text", "Speak", "Vibrate", "Label", "Inhibition"}


def _compare(conditions, value):
    if value is None or not isinstance(conditions, list) or not conditions:
        return None
    if any(
        not isinstance(v, dict)
        or type(v.get("IsEqual")) is not bool
        or type(v.get("Value")) is not int
        for v in conditions
    ):
        return None
    # APK h1/c.f0 uses the first positive equality, or excludes every value
    # through c0/d0 for an all-negative list. Other shapes stay unresolved.
    if conditions[0]["IsEqual"]:
        return value == conditions[0]["Value"] if len(conditions) == 1 else None
    if all(not v["IsEqual"] for v in conditions):
        return all(value != v["Value"] for v in conditions)
    return None


def _assess(definition, phase, mode):
    criteria = {}
    for key, value in definition.items():
        if key in _METADATA:
            continue
        if key == "IsInFlight":
            criteria[key] = (
                (phase in (2, 3, 4)) == value
                if phase in (1, 2, 3, 4) and type(value) is bool
                else None
            )
        elif key == "FlightPhase":
            criteria[key] = _compare(value, phase)
        elif key == "CtrlMode":
            criteria[key] = _compare(value, mode)
        else:
            criteria[key] = (
                None  # ConditionBits/ConstraintBits alias and future keys are not assumed.
            )
    status = (
        "not_matched"
        if False in criteria.values()
        else (
            "unconfirmed"
            if not criteria or None in criteria.values()
            else "matched_reference_predicates"
        )
    )
    return {"status": status, "criteria": criteria}


def assess_warning_conditions(row, results):
    values = {}
    references = []
    # Only already validated projected values of this exact source record.
    for column in ("flight_state", "flight_mode"):
        candidates = []
        for result in results:
            q = result["quality"].get(column, {})
            v = result["values"].get(column)
            if (
                result["table"] == "behavior"
                and type(v) is int
                and q.get("context", {}).get("mapping_condition_id")
            ):
                candidates.append(v)
                references.extend(deepcopy(q.get("source_refs", [])))
        unique = set(candidates)
        values[column] = next(iter(unique)) if len(unique) == 1 else None
    for result in results:
        q = result["quality"].get("warning_events_json")
        if q is None:
            continue
        legacy = q.get("context", {}).get("fimi_warning_interpretation")
        if legacy is None:
            continue
        assessments = []
        for bit in legacy["active_bits"]:
            for candidate in bit["definitions"]:
                assessments.append(
                    {
                        "code": bit["code"],
                        "config_index": candidate["config_index"],
                        **_assess(
                            candidate["definition"], values["flight_state"], values["flight_mode"]
                        ),
                    }
                )
        assessment = {
            "version": _VERSION,
            "scope": "same_source_record_reference_predicates",
            "source_platform": row["platform"],
            "source_record_id": row["record_ref"]["record_id"],
            "observed_fields": values.copy(),
            "source_refs": references,
            "definitions": assessments,
            "displayed_warning": "unconfirmed",
            "limits": [
                "no_cross_record_state_join",
                "BOX_phase_is_not_Android_phase",
                "ConditionBits_ConstraintBits_alias_not_verified",
                "not_app_display_replay",
                "not_interval_wide",
            ],
        }
        updated = deepcopy(q)
        ctx = updated["context"]
        ctx["fimi_warning_condition_assessment"] = assessment
        ctx["fimi_warning_interpretation"]["reference_predicate_evaluation"] = "same_record_partial"
        if "warning_bits" in ctx:
            ctx["warning_bits"]["conditions"] = common_warning_conditions(
                ctx["warning_bits"], assessment
            )
            ctx["warning_bits"]["evidence"]["plugin_details"]["condition_assessment"] = deepcopy(
                assessment
            )
            ctx["warning_bits"]["evidence"]["plugin_details"][
                "reference_predicate_evaluation"
            ] = "same_record_partial"
        result["quality"]["warning_events_json"] = updated
