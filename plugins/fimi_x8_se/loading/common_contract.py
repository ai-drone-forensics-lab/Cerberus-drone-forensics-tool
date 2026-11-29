"""Convert verified plugin references to the common analysis contract."""

from copy import deepcopy

_BASES = frozenset(("reference_sdk_verified", "reference_app_supported", "cross_source_supported"))
_WARNING_BASES = {
    "android_FCS_bitmask_profile_revision_1": "reference_app_supported",
    "box_FCS_bitmask_profile_revision_1": "cross_source_supported",
}
_CONDITION_RESULTS = {
    "matched_reference_predicates": "satisfied",
    "not_matched": "not_satisfied",
    "unconfirmed": "unknown",
}


def common_code_meaning(value):
    if value.get("status") not in _BASES:
        return None
    result = {
        name: deepcopy(value[name])
        for name in ("scope", "code", "label", "enum", "evidence")
        if name in value
    }
    result.update(codebook=value["version"], basis=value["status"])
    extra = {
        k: deepcopy(v)
        for k, v in value.items()
        if k not in ("version", "status", "scope", "code", "label", "enum", "evidence")
    }
    if extra:
        result.setdefault("evidence", {})["plugin_details"] = extra
    return result


def common_warning_bits(value):
    # BOX definitions have cross-source support, not SDK verification.
    basis = _WARNING_BASES.get(value.get("scope"))
    if basis is None or value.get("status") != "reference_app_definitions":
        return None
    evidence = deepcopy(value["evidence"])
    evidence["plugin_details"] = {
        k: deepcopy(value[k])
        for k in ("status", "displayed_warning", "condition_evaluation", "active_bits")
    }
    return {
        "codebook": value["version"],
        "scope": value["scope"],
        "basis": basis,
        "raw": deepcopy(value["raw_masks"]),
        "active": [
            {"code": v["code"], "definitions": deepcopy(v["definitions"])}
            for v in value["active_bits"]
        ],
        "evidence": evidence,
    }


def common_warning_conditions(bits, assessment):
    """Map assessed configs to their positions within each active code."""
    results = []
    for bit in bits["active"]:
        for position, definition in enumerate(bit["definitions"]):
            matches = [
                item for item in assessment["definitions"]
                if item["code"] == bit["code"]
                and item["config_index"] == definition["config_index"]
            ]
            if len(matches) != 1:
                continue
            item = matches[0]
            status = _CONDITION_RESULTS.get(item["status"])
            if status is not None:
                results.append({
                    "code": bit["code"],
                    "definition": position,
                    "result": status,
                    "criteria": deepcopy(item["criteria"]),
                })
    return {
        "method": assessment["version"],
        "scope": "same_record",
        "results": results,
        "source_refs": deepcopy(assessment["source_refs"]),
    }
