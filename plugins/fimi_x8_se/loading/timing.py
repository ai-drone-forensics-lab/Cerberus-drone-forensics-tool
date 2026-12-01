"""Preserve and verify FIMI clock provenance."""

from dataclasses import field
from plugins.fimi_x8_se.loading.projection import _confirmed_clock_context
from plugins.fimi_x8_se.mapping.rules import BOX_TIME_ROWS, FC_LOG_ROWS
from plugins.fimi_x8_se.normalization.validation import FC_HEART, RELAY, _field_entries
from plugins.fimi_x8_se.normalization.rules import MEDIA, SETTING
from plugins.fimi_x8_se.normalization.normalizer import _compact_clock_proof
from plugins.fimi_x8_se.loading.rules import _MEDIA_CLOCK_FIELDS, _TIMING_COLUMNS, _TIMING_ISSUE, _TIMING_OBSERVATIONS, _TIMING_REF_KEYS, _TIMING_TEXT
from plugins.fimi_x8_se.loading.serialization import _take


def _timing_field_names(row):
    layout = row["record_ref"]["structure"].get("record_structure")
    if not isinstance(layout, str):
        return ()
    platform = row["platform"]
    if platform == "aircraft":
        if layout in BOX_TIME_ROWS:
            return ("ts",)
        return _MEDIA_CLOCK_FIELDS if layout == MEDIA else ()
    if layout == FC_HEART:
        return ("경과시간", "flightTime", "startUpTime" if platform == "android" else "startupTime")
    if layout.startswith("playback / "):
        return ("경과시간",)
    if layout == RELAY:
        return ("app_record_time_ms",)
    if layout == SETTING:
        return ("startupTime", "data.gpsTimestamp" if platform == "android" else "gpsTimestamp")
    if layout in FC_LOG_ROWS:
        return ("fc_flight_time",)
    return ()


def _timing_field(item, path):
    field = _take(item, ("field_path", "value_type", "field_status", "presence", "value_encoding", "locator",
                         "parent_ref", "array_index", "error_refs"))
    field["path"] = path
    if field["field_path"] in _MEDIA_CLOCK_FIELDS:
        field["role"] = _MEDIA_CLOCK_FIELDS[field["field_path"]]
    field["source_semantics"] = _take(item.get("source_semantics", {}),
                                      ("unit", "time_basis", "origin", "reference", "byte_order", "epoch"))
    value = item.get("value")
    if ("value" in item and (value is None or type(value) in (float, int)
                             or (isinstance(value, str) and _TIMING_TEXT.fullmatch(value)))):
        field["value"] = value
    return field


def _timing_issues(row, field_names, observations):
    final = row["normalization"]
    snapshot = row["parsed_snapshot"]
    record_failed = bool(field_names) and (final["status"] == "failed" or snapshot["parse_status"] in ("error", "unsupported"))
    issues = []
    for section, entries in (
        ("/parsed_snapshot/errors", snapshot["errors"]), ("/issues", row["issues"]),
        ("/normalization/issues", final.get("issues", ())),
    ):
        for index, issue in enumerate(entries):
            code = issue.get("code")
            if isinstance(code, str) and (record_failed or issue.get("field_path") in field_names
                                          or issue.get("observation_id") in observations or _TIMING_ISSUE.search(code)):
                saved = _take(issue, ("issue_id", "stage", "code", "severity", "record_id", "field_path", "locator",
                                      "rule_id", "cause_issue_ids", "observation_id", "result_id"))
                issues.append({**saved, "path": f"{section}/{index}"})
    return issues


def _resolve_clock_proof(row, proof, published):
    key = proof["key"]
    original = published.get(key)
    if "artifact_ref" in proof:
        if original is None or proof != original[1]:
            raise ValueError("The app clock proof reference does not match a previous JSONL record.")
        return original[0]
    if original is not None:
        if original[0] != proof:
            raise ValueError("The same FIMI app clock proof has conflicting definitions.")
        return original[0]
    definition = proof.get("definition")
    pairs = definition.get("evidence_refs") if isinstance(definition, dict) else None
    if not isinstance(pairs, list) or len(pairs) < 2 or definition.get("pair_count") != len(pairs):
        raise ValueError("The first FIMI app clock proof must contain its referenced anchor pairs.")
    published[key] = proof, _compact_clock_proof(row, proof)
    return proof


def _save_app_clock(result, context, anchors, row, published):
    confirmed = _confirmed_clock_context(context)
    anchor = confirmed.get("app_record_time_evidence")
    if anchor is None:
        result.update(_take(context, ("app_record_time_status", "app_record_time_reason_code",
                                     "app_record_time_cache_exclusion")))
        if result.get("app_record_time_status") == "confirmed":
            result.update(app_record_time_status="unconfirmed",
                          app_record_time_reason_code="FIMI_APP_CLOCK_EVIDENCE_UNCONFIRMED")
        return
    if published is not None:
        anchor = _resolve_clock_proof(row, anchor, published)
    key = anchor["key"]
    if key not in anchors:
        proof = anchor.get("definition", {})
        definition = _take(proof, (
            "scope", "time_basis", "formula", "A_ms", "pair_count", "anchor_tolerance_ms",
            "max_residual_ms", "p95_residual_ms", "excluded_leading_relay_count", "first_matched_elapsed_ms",
            "first_matched_playback_sequence", "original_order_confirmed", "ios_leading_negative_cache_conflict",
            "excluded_cache_count",
        ))
        definition["evidence_refs"] = [
            {name: _take(pair[name], _TIMING_REF_KEYS)
             for name in ("playback_clock", "playback_body", "relay_clock", "relay_body") if name in pair}
            for pair in proof.get("evidence_refs", ())
        ]
        anchors[key] = {**_take(anchor, ("key", "time_basis", "unit")), "definition": definition,
                        "anchor_record_ref": _take(anchor.get("anchor_record_ref", {}), _TIMING_REF_KEYS)}
    result.update(_take(confirmed, ("app_record_time_status", "app_record_time_utc_s", "app_record_time_basis")))
    result["app_record_time_anchor_key"] = key


def _timing_metadata(row, anchors, published):
    final = row["normalization"]
    field_names = _timing_field_names(row)
    fields = [_timing_field(item, path) for item, path in _field_entries(row)
              if item.get("field_path") in field_names]
    observations = [
        {**_take(item, ("observation_id", "common_field", "mapping_rule_id", "mapping_condition_id", "mapping_status",
                       "presence")), "path": f"/observations/{index}",
         "source_fields": [_take(source, ("field_path", "locator")) for source in item.get("source_fields", ())]}
        for index, item in enumerate(row["observations"]) if item.get("common_field") in _TIMING_OBSERVATIONS
    ]
    results = []
    for index, result in enumerate(final["records"]):
        for column, quality in result["quality"].items():
            if column not in _TIMING_COLUMNS:
                continue
            source_context = quality["context"]
            context = _take(source_context, ("origin", "source_divisor", "elapsed_seconds",
                                             "clock_role", "app_anchor_key"))
            if column == "log_elapsed_s":
                _save_app_clock(context, source_context, anchors, row, published)
            fimi = source_context.get("fimi")
            sample = fimi.get("sample_time_abs") if isinstance(fimi, dict) else None
            if isinstance(sample, dict):
                context["fimi"] = {"sample_time_abs": _take(
                    sample, ("value", "norm_status", "basis_id", "time_basis", "source_ref"))}
            results.append({
                **_take(quality, ("status", "unit", "time_basis", "basis_refs", "rule_id", "reason_code")),
                "column": column, "value": result["values"][column], "context": context,
                "source_refs": [_take(source, _TIMING_REF_KEYS) for source in quality.get("source_refs", ())],
                "path": f"/normalization/records/{index}/quality/{column}",
            })
    issues = _timing_issues(row, field_names, {item["observation_id"] for item in observations})
    if not (fields or observations or results or issues):
        return None
    metadata = {
        "parse_status": row["parsed_snapshot"]["parse_status"], "mapping_status": row["mapping_status"],
        "normalization_status": final["status"], "fields": fields, "observations": observations,
        "results": results, "issues": issues,
    }
    receipt = row.get('_verified_fimi_app_clock')
    if receipt is not None:
        metadata['loading_projection'] = {
            'column': 'sample_time_utc_s', 'value': receipt['utc_s'], 'time_basis': 'UTC',
            'clock_role': 'app_record', 'clock_id': receipt['proof']['key'],
            'rule_id': 'fimi.load.verified_app_receipt_time',
        }
    return metadata


def _compact_app_clock_anchor(proof):
    return {
        **_take(proof, ("key", "time_basis", "unit", "anchor_record_ref")),
        "manifest_path": f"/fimi_timing/app_record_anchors/{proof['key']}",
        "definition": _take(proof["definition"], ("A_ms", "formula", "time_basis", "pair_count",
                                                   "anchor_tolerance_ms", "max_residual_ms", "p95_residual_ms")),
    }


def _compact_app_clock_quality(quality, timing_manifest):
    log = quality.get("log_elapsed_s")
    if not log:
        return quality
    context = log["context"]
    anchor = context.get("app_record_time_evidence")
    if not isinstance(anchor, dict) or anchor.get("key") not in timing_manifest["app_record_anchors"]:
        return quality
    compact = _compact_app_clock_anchor(timing_manifest["app_record_anchors"][anchor["key"]])
    return {**quality, "log_elapsed_s": {**log, "context": {**context, "app_record_time_evidence": compact}}}
