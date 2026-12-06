"""Scoped numeric BOX observations, without hardware or target semantics."""

from collections import Counter
from math import isfinite

VERSION = "fimi.box-raw-observations.v1"
PROFILE = "fimi.x8_se_2022_v2.aircraft.blackbox"
KEY = "fimi_box_raw_observation"
AXES = ("stick_roll", "stick_pitch", "stick_throttle", "stick_yaw")
NAV = "BOX / 0x0A / 431B"
ATTITUDE = "BOX / 0x32 / 519B"


def box_raw_observation(row, source):
    """Keep source-native codes and exact zero comparisons outside shared semantics."""
    if (row.get("platform") != "aircraft" or row.get("profile_id") != PROFILE
            or row.get("profile_revision") != "1"
            or row.get("parsed_snapshot", {}).get("parse_status") != "ok"):
        return None
    ref = row["record_ref"]
    layout = ref["structure"].get("record_structure")
    if layout not in (NAV, ATTITUDE):
        return None
    fields = row["parsed_snapshot"]["fields"]
    counts = Counter(f["field_path"] for f in fields)
    native = {f["field_path"]: f for f in fields
              if counts[f["field_path"]] == 1 and f.get("field_status") == "ok"
              and f.get("presence") == "present" and f.get("value_encoding") == "native"
              and type(f.get("value")) in (int, float) and isfinite(f["value"])
              and f.get("locator")}
    result = {
        "schema_version": VERSION,
        "scope": {"profile_id": PROFILE, "profile_revision": "1", "parser_version": row["parser_version"],
                  "source_input_ref": ref["locator"]["source_input_ref"],
                  "source_file_ref": ref["locator"]["file_entry_id"], "record_structure": layout},
        "semantic_status": "unconfirmed",
    }
    if layout == NAV:
        codes = {name: f for name, f in native.items()
                 if name in ("task_mode", "ai_vision_on", "trk_status")
                 and type(f["value"]) is int and 0 <= f["value"] <= 255}
        if not codes:
            return None
        result.update(kind="tracking_context", raw_codes={k: f["value"] for k, f in codes.items()},
                      source_refs=[source(f) for f in codes.values()],
                      raw_mode11_ai1=(codes["task_mode"]["value"] == 11 and codes["ai_vision_on"]["value"] == 1)
                      if {"task_mode", "ai_vision_on"} <= codes.keys() else None,
                      target_loss=None, same_target_reacquisition=None,
                      limit="Codes and same-record context do not establish target identity, loss or reacquisition.")
    else:
        if not any(name in native for name in AXES):
            return None
        result.update(kind="control_numeric", zero_reference=0, calibration_status="unconfirmed", axes={})
        for name in AXES:
            f = native.get(name)
            result["axes"][name] = {"raw_value": f["value"] if f else None,
                "numeric_state": ("raw_zero" if f["value"] == 0 else "raw_nonzero") if f else "unknown",
                "source_refs": [source(f)] if f else []}
        result["limit"] = "Exact numeric zero is not a hardware neutral band, physical direction or command actor."
    return result
