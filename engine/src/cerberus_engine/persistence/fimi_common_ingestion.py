"""Load final FIMI JSONL into the case Common database."""

import argparse
from collections import ChainMap
from contextlib import ExitStack, closing
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
import sqlite3
from uuid import UUID, uuid5

from cerberus_engine.cases.session import CaseSession
from cerberus_engine.persistence.common_database import COMMON_SCHEMA_VERSION, open_common_database
from cerberus_engine.workspaces.workspace import local_path, write_json

from plugins.fimi_x8_se.common_projection import LEGACY_NORMALIZATION_VERSION, _confirmed_clock_context, project_results
from plugins.fimi_x8_se.mapping_rules import (
    APP_SAMPLE_TIME_MAPPING_VERSIONS, BOX_TIME_ROWS, FC_LOG_ROWS, MAPPING_VERSIONS, PROFILE_PREFIX,
)
from plugins.fimi_x8_se.normalization import (
    COMPACT_CLOCK_VERSIONS, FC_HEART, MEDIA, PREVIOUS_VERSIONS, RELAY, SETTING, VERSION as NORMALIZATION_VERSION,
    _bad_constant, _compact_clock_proof, _field_entries, _finite_json_number, _number, _object, _validate,
)


_MANIFEST_VERSION = "cerberus.fimi.processing.v1"
_MAPPED_MANIFEST_VERSION = "cerberus.mapped_manifest.v1"
_NORMALIZED_MANIFEST_VERSION = "cerberus.normalized_manifest.v1"
_COMMON_LOAD_VERSION = "cerberus.common_load.v1"
_LOADER_VERSION = "fimi.common.v1"
_SHA256 = re.compile("[0-9a-f]{64}")
_TIMING_VERSION = "fimi.common.timing.v1"
_NORMALIZATION_VERSIONS = PREVIOUS_VERSIONS | {LEGACY_NORMALIZATION_VERSION, NORMALIZATION_VERSION}
_TIMING_COLUMNS = frozenset(("sample_time_utc_s", "boot_elapsed_s", "flight_elapsed_s", "log_elapsed_s",
                             "event_time_utc_s", "media_start_utc_s", "media_end_utc_s"))
_TIMING_OBSERVATIONS = frozenset(("raw_sample_time", "raw_boot_elapsed", "raw_flight_elapsed", "raw_log_elapsed",
                                  "media_starttime", "media_endtime"))
_MEDIA_CLOCK_FIELDS = {
    "IFD0.DateTime": "image_metadata_time",
    "Exif.DateTimeOriginal": "still_capture_time",
    "Exif.DateTimeDigitized": "digitized_time",
    "Exif.OffsetTime": "image_metadata_time_offset",
    "Exif.OffsetTimeOriginal": "still_capture_time_offset",
    "Exif.OffsetTimeDigitized": "digitized_time_offset",
    "mvhd.creation_time": "container_creation_time",
    "mvhd.modification_time": "container_modification_time",
    "mvhd.timescale": "container_timescale",
    "mvhd.duration": "playback_duration",
}
_TIMING_TEXT = re.compile(r"[0-9eE:+. \-]{1,128}")
_TIMING_ISSUE = re.compile(r"(?:TIME|CLOCK|ANCHOR|CACHE|ELAPSED|TIMESTAMP|SEQUENCE)", re.IGNORECASE)
_TIMING_REF_KEYS = ("source_input_ref", "source_file_ref", "run_id", "record_id", "profile_id", "profile_revision",
                    "snapshot_id", "observation_id", "path", "record_locator", "field_locator", "decoded_locator",
                    "record_no", "sequence_space", "field")
_TABLES = ("aircraft", "device", "time_position", "behavior", "control", "media", "app_info")
_LINKS = {
    "time_basis_ref": "time_basis_id", "pos_basis_ref": "pos_basis_id", "height_basis_ref": "height_basis_id",
    "aircraft_result_ref": "aircraft_id", "device_result_ref": "device_id", "session_key": "session_key",
}
_TEXT_FORMS = {"behavior": {"flight_state"}, "control": {"request_result", "command_state"}}
_FIXED_COLUMNS = {"common_run_id", "source_record_id", "occurrence", "observation_role",
                  "evidence_file_id", "source_location", "quality_json", *_LINKS.values()}


class CommonIngestionCancelled(Exception):
    """The Common load was cancelled before commit."""


class _RejectedDependency(Exception):
    """This row depends on an earlier rejected record."""


@dataclass(frozen=True, slots=True)
class CommonIngestionResult:
    database: Path
    source_records: int
    result_rows: int
    common_runs: int
    normalization_failures: int = 0
    rejected_records: int = 0
    log: Path | None = None
    reused: bool = False
    new_source_records: int | None = None
    diagnostics: tuple[dict, ...] = ()


@dataclass(frozen=True, slots=True)
class _Span:
    start: int
    count: int
    parse_run_id: UUID
    target_id: UUID
    input_id: UUID
    members: dict
    profile: str
    revision: str
    plugin: str
    parser_version: str
    parser_config: str | None


@dataclass(slots=True)
class _CommonRun:
    id: UUID
    input_id: UUID
    manifest: dict
    replay: bool
    enrich_timing: bool = False
    attempted_records: int = 0
    source_records: int = 0
    result_rows: int = 0
    normalization_failures: int = 0
    bases: dict = field(default_factory=dict)
    identities: dict = field(default_factory=dict)
    rejections: list = field(default_factory=list)
    rejected_record_ids: set = field(default_factory=set)
    rejected_basis_refs: set = field(default_factory=set)
    rejected_identity_refs: set = field(default_factory=set)


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True)


def _load(value):
    return json.loads(value, object_pairs_hook=_object, parse_constant=_bad_constant,
                      parse_float=_finite_json_number)


def _digest(value):
    return sha256(_json(value).encode("utf-8")).hexdigest()


def _take(value, keys):
    return {key: value[key] for key in keys if key in value}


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
    return {
        "parse_status": row["parsed_snapshot"]["parse_status"], "mapping_status": row["mapping_status"],
        "normalization_status": final["status"], "fields": fields, "observations": observations,
        "results": results, "issues": issues,
    }


def _utc_now():
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _cancel_if_requested(cancel):
    if cancel is not None and cancel.is_set():
        raise CommonIngestionCancelled("Common DB ingestion was cancelled and rolled back.")


class _Evidence:
    def __init__(self, case, stack):
        self.case = case
        self.stack = stack
        self.databases = {}
        self.files = {}
        self.external_links = {}

    def input(self, input_id):
        if input_id not in self.databases:
            path = self.case.evidence_dir / f"{input_id}.sqlite3"
            db = self.stack.enter_context(closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)))
            db.row_factory = sqlite3.Row
            source = db.execute(
                """SELECT * FROM input_source WHERE input_source_id = ? AND case_id = ?""",
                (input_id.bytes, self.case.case_id.bytes),
            ).fetchone()
            if source is None:
                raise ValueError("The Common input is missing from this case's Evidence DB.")
            self.databases[input_id] = db, source
        return self.databases[input_id]

    def file(self, input_id, file_id):
        key = input_id, file_id
        if key not in self.files:
            db, _ = self.input(input_id)
            row = db.execute(
                """SELECT logical_path, size_bytes, sha256, vfs_path_spec FROM file_entry
                   WHERE input_source_id = ? AND file_entry_id = ?""",
                (input_id.bytes, file_id.bytes),
            ).fetchone()
            if row is None or row["sha256"] is None:
                raise ValueError("The Common source file is missing its Evidence registration or hash.")
            spec = _load(row["vfs_path_spec"] or "{}")
            self.files[key] = {**dict(row), "vfs_path_spec": spec,
                               "original_path": spec.get("original_path") or row["logical_path"]}
        return self.files[key]

    def original_links(self, span):
        if span.target_id not in self.external_links:
            db, _ = self.input(span.input_id)
            event = db.execute(
                """SELECT event_detail FROM audit_event WHERE target_id = ? AND case_id = ?
                   AND event_type = 'artifact_detection_decision'
                   ORDER BY occurred_at DESC, audit_event_id DESC LIMIT 1""",
                (span.target_id.bytes, self.case.case_id.bytes),
            ).fetchone()
            decision = _load(event[0]) if event is not None else {}
            self.external_links[span.target_id] = {
                (link["original_input_source_id"], link["original_file_entry_id"], link["original_sha256"],
                 link["processed_sha256"])
                for probe in decision.get("probes", ())
                if probe.get("rule") == decision.get("artifact_key") and probe.get("status") == "identified"
                for link in probe.get("details", {}).get("verified_original_links", ())
            }
        return self.external_links[span.target_id]


def _parse_spans(manifest, evidence, count):
    spans = []
    ranges = manifest["record_ranges_by_parse_run"]
    confirmed = set(manifest["confirmed_parse_runs"])
    for source in manifest["inputs"]:
        input_id = UUID(source["input_source_id"])
        db, _ = evidence.input(input_id)
        for target in source["targets"]:
            run = target["parse_run_id"]
            location = ranges.get(run)
            if location is None or location["artifact"] != "mapped":
                continue
            if (run not in confirmed or target["parse_status"] != "SUCCEEDED"
                    or target["persistence_confirmed"] is not True
                    or target["records"] != location["count"]):
                raise ValueError("The final artifact refers to an unconfirmed parser attempt.")
            run_id = UUID(run)
            target_id = UUID(target["target_id"])
            attempt = db.execute(
                """SELECT r.plugin_id, r.parser_version, r.config_hash, r.parse_status,
                          r.parsed_record_count, t.profile_key, t.profile_version
                   FROM parse_run AS r JOIN parsing_target AS t ON r.target_id = t.target_id
                   WHERE r.parse_run_id = ? AND r.target_id = ? AND t.case_id = ?""",
                (run_id.bytes, target_id.bytes, evidence.case.case_id.bytes),
            ).fetchone()
            if (attempt is None or attempt["parse_status"] != "SUCCEEDED" or not attempt["profile_key"]
                    or attempt["parsed_record_count"] != location["count"]):
                raise ValueError("The persisted parser attempt does not confirm the final records.")
            members = dict(db.execute(
                """SELECT f.file_entry_id, f.content_hash_snapshot
                   FROM target_file AS f JOIN file_entry AS e ON f.file_entry_id = e.file_entry_id
                   WHERE f.target_id = ? AND e.input_source_id = ?""",
                (target_id.bytes, input_id.bytes),
            ))
            spans.append(_Span(location["first_record_seq"], location["count"], run_id, target_id, input_id,
                               members, attempt["profile_key"], attempt["profile_version"], attempt["plugin_id"],
                               attempt["parser_version"], attempt["config_hash"]))
    spans.sort(key=lambda span: span.start)
    next_index = 0
    for span in spans:
        if type(span.start) is not int or span.start != next_index or type(span.count) is not int or span.count <= 0:
            raise ValueError("Final artifact parser ranges are incomplete or overlap.")
        next_index += span.count
    if next_index != count:
        raise ValueError("Final artifact count does not match its confirmed parser ranges.")
    return spans


def _source_location(row, span, evidence):
    ref = row["record_ref"]
    locator = ref["locator"]
    if ref["locator_space"] != "source" or ref["structure"].get("source_sequence_space") == "decoded":
        raise ValueError("A Common source row must have a verified original location and sequence.")
    input_id = UUID(locator["source_input_ref"])
    file_id = UUID(locator["file_entry_id"])
    original = evidence.file(input_id, file_id)
    source = ref["source"]
    if source["source_sha256"] != original["sha256"] or source["source_file"] != original["original_path"]:
        raise ValueError("Final artifact original file does not match its Evidence path and hash.")
    offset, length = locator.get("offset"), locator.get("length")
    if offset is not None or length is not None:
        if (type(offset) is not int or type(length) is not int or offset < 0 or length <= 0
                or offset + length > original["size_bytes"]):
            raise ValueError("A Common source record range is outside its original file.")

    if input_id == span.input_id and span.members.get(file_id.bytes) == original["sha256"]:
        return input_id, file_id

    # The decoder output can be a separate Evidence input. Keep the original file and parser attempt references.
    decoded = ref["decoded"]
    _, parsed_input = evidence.input(span.input_id)
    processing = _load(parsed_input["source_metadata"] or "{}")
    if (not decoded or not processing.get("external_processing")
            or processing.get("original_evidence_id") != str(input_id)):
        raise ValueError("Final artifact source is outside the confirmed parser attempt.")
    decoded_file = UUID(decoded["locator"]["file_entry_id"])
    if span.members.get(decoded_file.bytes) != decoded["output_sha256"]:
        raise ValueError("Final artifact decoded file is outside the confirmed parser attempt.")
    link = (str(input_id), str(file_id), original["sha256"], decoded["output_sha256"])
    if link not in evidence.original_links(span):
        raise ValueError("The verified processing provenance points to a different original file.")
    return input_id, file_id


def _apply_session_link(row, evidence, input_id, file_id):
    """Apply a validated companion-file session only to the Common representation."""
    final = row["normalization"]
    link = final.get("session_link")
    if link is None:
        return row
    if (not isinstance(link, dict) or not isinstance(link.get("evidence"), dict)
            or not isinstance(link.get("session_id"), str)):
        raise ValueError("The normalized FIMI session link must include its ID and evidence.")
    ref = row["record_ref"]
    proof = link["evidence"]
    session_id = link["session_id"]
    platform = row["platform"]
    session_uuid = UUID(session_id)
    path = PurePosixPath(ref["source"]["source_file"].replace("\\", "/"))
    kind = path.suffix.casefold().removeprefix(".")
    tolerance = _number(proof.get("tolerance_ms"))
    residual = _number(proof.get("max_clock_residual_ms"))
    matched = proof.get("matched_record_count")
    excluded = proof.get("excluded_leading_cache_count")
    scope = ref["structure"].get("app_evidence_scope")
    if (str(session_uuid) != session_id.lower() or platform not in ("android", "ios")
            or kind not in ("fc", "relay", "setting") or not isinstance(scope, str) or not scope.strip()
            or proof.get("rule") != "fimi.playback_relay_ordered_0E05"
            or proof.get("source_input_ref") != str(input_id)
            or "native_session_id" not in proof or proof["native_session_id"] != ref["session_id"]
            or type(matched) is not int or matched < 2 or type(excluded) is not int
            or excluded not in ((0, 1) if platform == "ios" else (0,))
            or tolerance is None or residual is None or not 0 <= residual <= tolerance):
        raise ValueError("The normalized FIMI session link has invalid source scope or evidence.")
    playback_ref, relay_ref = (UUID(proof[key]) for key in ("playback_file_ref", "relay_file_ref"))
    playback = PurePosixPath(evidence.file(input_id, playback_ref)["original_path"].replace("\\", "/"))
    relay = PurePosixPath(evidence.file(input_id, relay_ref)["original_path"].replace("\\", "/"))
    if (playback.suffix.casefold() != ".playback" or playback.parent.name != session_id
            or relay.suffix.casefold() != ".relay" or (kind == "relay" and file_id != relay_ref)
            or path.parent != relay.parent):
        raise ValueError("The normalized FIMI session link does not match its registered files.")
    if platform == "android" and kind != "relay" and (
        proof.get("sdk_sibling_rule"), proof.get("sdk_sibling_kind"), proof.get("sdk_sibling_file_ref"),
        proof.get("sdk_sibling_directory"),
    ) != ("fimi.android_sdk_same_recording_directory", kind, str(file_id), path.parent.as_posix()):
        raise ValueError("The normalized Android session link does not identify its SDK companion.")
    structure = {**ref["structure"], "session_link": proof}
    records = [
        {**item, "links": {**item["links"], "session_key": session_id}}
        if item["table"] in ("time_position", "behavior", "control", "media") else item
        for item in final["records"]
    ]
    return {**row, "record_ref": {**ref, "session_id": session_id, "structure": structure},
            "normalization": {**final, "records": records}}


def _run_manifest(manifest, path, artifact, span, input_id, evidence, row):
    def describe(source_id):
        _, source = evidence.input(source_id)
        return {key: source[key] for key in ("original_uri", "source_kind", "source_platform", "source_sha256")}

    normalization = row["normalization"]
    return {
        "inputs": {str(source_id): describe(source_id) for source_id in {input_id, span.input_id}},
        "files": {},
        "fimi_timing": {"version": _TIMING_VERSION, "app_record_anchors": {}},
        "handoff": {
            "path": str(path), "sha256": artifact["sha256"], "record_count": artifact["record_count"],
            "first_record_seq": span.start, "parse_record_count": span.count,
            "jsonl_schema_version": row["schema_version"], "mapping_run_id": manifest["mapping_run_id"],
            "normalization_run_id": normalization["run_id"], "normalization_config_hash": normalization["config_hash"],
            "parser_input_ref": str(span.input_id), "profile_id": span.profile, "profile_revision": span.revision,
            "loader_version": _LOADER_VERSION,
        },
    }


def _start_run(db, manifest, final_path, artifact, span, input_id, evidence, row):
    run_id = uuid5(evidence.case.case_id, f"{_LOADER_VERSION}/{manifest['normalization_run_id']}/"
                                       f"{span.parse_run_id}/{input_id}")
    metadata = _run_manifest(manifest, final_path, artifact, span, input_id, evidence, row)
    existing = db.execute("SELECT run_status, source_manifest_json FROM common_run WHERE common_run_id = ?",
                          (str(run_id),)).fetchone()
    if existing is not None:
        stored = _load(existing["source_manifest_json"])
        if existing["run_status"] not in {"SUCCEEDED", "PARTIAL"} or stored["handoff"]["sha256"] != artifact["sha256"]:
            raise ValueError("A different or incomplete artifact already uses this Common run identity.")
        enrich_timing = "fimi_timing" not in stored
        if enrich_timing:
            stored["fimi_timing"] = metadata["fimi_timing"]
        return _CommonRun(run_id, input_id, stored, True, enrich_timing=enrich_timing)
    config_hash = _digest({"parser": span.parser_config, "mapping": row["mapping_version"],
                           "normalization": row["normalization"]["config_hash"], "loader": _LOADER_VERSION})
    db.execute(
        """INSERT INTO common_run
           (common_run_id, case_ref, plugin_id, manufacturer, parser_version, mapping_version,
            normalization_version, schema_version, config_hash, run_status, started_at_utc,
            source_manifest_json, source_input_ref, source_parse_run_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'RUNNING', ?, ?, ?, ?)""",
        (str(run_id), evidence.case.case_id.bytes, span.plugin, row["manufacturer"], span.parser_version,
         row["mapping_version"], row["normalization"]["version"], str(COMMON_SCHEMA_VERSION), config_hash,
         _utc_now(), _json(metadata), input_id.bytes, span.parse_run_id.bytes),
    )
    return _CommonRun(run_id, input_id, metadata, False)


def _record_id(run, record_id):
    return str(uuid5(run.id, record_id))


def _store_source(db, run, row, file_id, timing):
    ref = row["record_ref"]
    record_id = _record_id(run, ref["record_id"])
    parent_id = _record_id(run, ref["parent_record_id"]) if ref["parent_record_id"] else None
    locator = {
        "locator": ref["locator"], "locator_space": ref["locator_space"], "snapshot": ref["snapshot"],
        "snapshot_id": ref["snapshot_id"], "schema_hash": ref["schema_hash"], "source": ref["source"],
        "decoded": ref["decoded"], "decoder": ref["decoder"], "structure": ref["structure"],
        "session_id": ref["session_id"], "boot_id": ref["boot_id"],
        "handoff": {"record_id": ref["record_id"], "run_id": row["run_id"], "record_seq": row["record_seq"],
                    "profile_id": row["profile_id"], "profile_revision": row["profile_revision"]},
    }
    if ref["decoded"] is not None:
        locator["decoded_locator"] = ref["decoded"]["locator"]
    if timing is not None:
        locator["fimi_timing"] = timing
    db.execute(
        """INSERT INTO source_record
           (source_record_id, common_run_id, source_input_ref, source_file_ref, parent_record_id, platform,
            record_kind, record_locator, source_sequence, record_identity_key)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (record_id, str(run.id), run.input_id.bytes, file_id.bytes, parent_id, row["platform"],
         ref["record_kind"], _json(locator), ref["source_sequence"], ref["record_id"]),
    )
    return record_id


def _record_file(run, row, file_id):
    ref = row["record_ref"]
    files = run.manifest["files"]
    file_metadata = files.setdefault(str(file_id), {"source_input_ref": str(run.input_id), **ref["source"],
                                                   "derived_outputs": {}})
    if ref["decoded"]:
        decoded = {key: ref["decoded"][key] for key in ("output_file", "output_sha256")}
        file_metadata["derived_outputs"][decoded["output_sha256"]] = {"decoded": decoded, "decoder": ref["decoder"]}


def _store_basis(db, run, row, basis, bases):
    ref = basis["basis_ref"]
    signature = _digest(basis)
    known = bases.get(ref)
    if known is not None:
        if known[1] != signature:
            raise ValueError("A Common basis reference has conflicting definitions.")
        return
    basis_id = str(uuid5(run.id, f"basis/{ref}"))
    anchor = basis["anchor_record_ref"]
    anchor_id = None
    if anchor is not None:
        if anchor["run_id"] != row["run_id"] or anchor["source_input_ref"] != str(run.input_id):
            raise ValueError("A Common basis anchor is outside the current run.")
        anchor_id = _record_id(run, anchor["record_id"])
        found = db.execute("SELECT source_file_ref FROM source_record WHERE source_record_id = ?",
                           (anchor_id,)).fetchone()
        if found is None and anchor["record_id"] in run.rejected_record_ids:
            raise _RejectedDependency("The Common basis anchor was rejected by the database.")
        if found is None or found[0] != UUID(anchor["source_file_ref"]).bytes:
            raise ValueError("A Common basis anchor is missing its original source record.")
    db.execute(
        """INSERT INTO value_basis
           (basis_id, common_run_id, basis_kind, basis_key, unit, time_basis, coordinate_frame, reference_key,
            anchor_record_id, definition_json, uncertainty_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (basis_id, str(run.id), basis["kind"], basis["key"], basis["unit"], basis["time_basis"],
         basis["coordinate_frame"], basis["reference_key"], anchor_id, _json(basis["definition"]),
         _json(basis["uncertainty"])),
    )
    bases[ref] = basis_id, signature, basis["kind"]


def _sql_value(table, column, declared_type, value):
    if value is None:
        return value
    if column.endswith("_json"):
        if not isinstance(value, (list, dict)):
            raise ValueError(f"Expected a group value for {table}.{column}.")
        return _json(value)
    if column in _TEXT_FORMS.get(table, ()):
        if isinstance(value, dict):
            return _json(value)
        if isinstance(value, list):
            raise ValueError(f"Expected a named group for {table}.{column}.")
    if declared_type == "TEXT":
        if isinstance(value, str):
            return value
        if type(value) in (int, bool):
            return str(int(value))
    elif declared_type == "INTEGER" and type(value) in (int, bool):
        return int(value)
    elif declared_type == "REAL" and type(value) in (int, float):
        return value
    raise ValueError(f"Invalid value type for {table}.{column}.")


def _required_reference(values, reference, rejected):
    try:
        return values[reference]
    except KeyError as error:
        if reference in rejected:
            raise _RejectedDependency("A result refers to a previously rejected Common row.") from error
        raise


def _check_result_columns(columns, result):
    data_columns = columns[result["table"]]
    values = result["values"]
    quality = result["quality"]
    if (not isinstance(values, dict) or not values or not isinstance(quality, dict)
            or values.keys() != quality.keys() or not values.keys() <= data_columns.keys()):
        raise ValueError("A Common result contains unexpected value or quality columns.")
    return data_columns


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


def _store_result(db, columns, run, row, file_id, record_id, result, bases, identities):
    table = result["table"]
    data_columns = _check_result_columns(columns, result)
    values = result["values"]
    quality = _compact_app_clock_quality(result["quality"], run.manifest["fimi_timing"])
    occurrence = result["occurrence"]
    if type(occurrence) is not int or occurrence < 0:
        raise ValueError("A Common result has an invalid occurrence.")
    location = result["source_location"]
    if location.get("file_entry_id") not in (None, str(file_id)):
        raise ValueError("A Common result location points to a different original file.")
    handoff_ref = result.get("result_id")
    attrs = {
        "common_run_id": str(run.id), "source_record_id": record_id, "occurrence": occurrence,
        "evidence_file_id": file_id.bytes, "observation_role": result["observation_role"],
        "source_location": _json({**location, "file_entry_id": str(file_id),
                                  "handoff": {"result_id": handoff_ref, "record_id": row["record_ref"]["record_id"]}}),
        "quality_json": _json(quality),
    }
    if table in ("aircraft", "device"):
        identity = str(uuid5(run.id, f"{table}/{record_id}/{occurrence}"))
        attrs[f"{table}_id"] = identity
        if handoff_ref:
            identities[table, handoff_ref] = identity
    for key, value in result["links"].items():
        if value is None:
            continue
        column = _LINKS[key]
        if key.endswith("_basis_ref"):
            basis_id, _, kind = _required_reference(bases, value, run.rejected_basis_refs)
            if {"time_basis_ref": "time", "pos_basis_ref": "position", "height_basis_ref": "height"}[key] != kind:
                raise ValueError("A Common result uses a basis of the wrong kind.")
            value = basis_id
        elif key.endswith("_result_ref"):
            reference = key.split("_", 1)[0], value
            value = _required_reference(identities, reference, run.rejected_identity_refs)
        attrs[column] = value
    for column, value in values.items():
        attrs[column] = _sql_value(table, column, data_columns[column], value)
    names = ", ".join(attrs)
    parameters = ", ".join("?" for _ in attrs)
    db.execute(f"INSERT INTO {table} ({names}) VALUES ({parameters})", tuple(attrs.values()))


def _value_columns(db):
    columns = {}
    for table in _TABLES:
        columns[table] = {row["name"]: row["type"] for row in db.execute(f"PRAGMA table_info({table})")
                          if not row["pk"] and row["name"] not in _FIXED_COLUMNS}
    return columns


def _rejection_source(row, timing):
    ref = row["record_ref"]
    source = {**_take(ref, ("locator_space", "locator", "source_sequence", "source")),
              "profile_id": row["profile_id"]}
    if timing is not None:
        source["fimi_timing"] = timing
    return source


def _enrich_replayed_timing(db, run, row, timing):
    record_id = row["record_ref"]["record_id"]
    for rejection in run.manifest.get("rejections", ()):
        if (rejection["record_seq"], rejection["record_id"]) == (row["record_seq"], record_id):
            rejection["source"] = _rejection_source(row, timing)
            return
    if timing is not None:
        common_record_id = _record_id(run, record_id)
        updated = db.execute("""
            UPDATE source_record
            SET record_locator = json_set(record_locator, '$.fimi_timing', json(?))
            WHERE common_run_id = ? AND source_record_id = ?
        """, (_json(timing), str(run.id), common_record_id)).rowcount
        if updated != 1:
            raise ValueError("The original Common source record for FIMI timing is missing.")
        for result in timing["results"]:
            key = result["context"].get("app_record_time_anchor_key")
            if key is not None:
                proof = _compact_app_clock_anchor(run.manifest["fimi_timing"]["app_record_anchors"][key])
                db.execute("""
                    UPDATE time_position
                    SET quality_json = json_set(quality_json, '$.log_elapsed_s.context.app_record_time_evidence', json(?))
                    WHERE common_run_id = ? AND source_record_id = ?
                      AND json_extract(quality_json, '$.log_elapsed_s.context.app_record_time_evidence.key') = ?
                      AND json_type(quality_json, '$.log_elapsed_s.context.app_record_time_evidence.definition.evidence_refs')
                          = 'array'
                """, (_json(proof), str(run.id), common_record_id, key))


def _store_row(db, columns, run, row, file_id, published):
    final = row["normalization"]
    if final["analysis_results"]:
        raise ValueError("The FIMI loader does not have a registered analysis result definition.")
    run.attempted_records += 1
    if run.replay and not run.enrich_timing:
        if published is not None:
            for record in final["records"]:
                quality = record["quality"].get("log_elapsed_s")
                if quality is not None:
                    proof = _confirmed_clock_context(quality["context"]).get("app_record_time_evidence")
                    if proof is not None:
                        _resolve_clock_proof(row, proof, published)
        return
    timing = _timing_metadata(row, run.manifest["fimi_timing"]["app_record_anchors"], published)
    if run.replay:
        _enrich_replayed_timing(db, run, row, timing)
        return
    normalized = final["status"] != "failed"
    confirmed_only = final["version"] != LEGACY_NORMALIZATION_VERSION
    if normalized and confirmed_only:
        for result in final["records"]:
            _check_result_columns(columns, result)
    results = project_results(row)
    definitions = list(final["bases"]) if normalized else []
    if definitions:
        applied_bases = {result["links"].get(link) for result in results
                         for link in _LINKS if link.endswith("_basis_ref")}
        applied_bases.update(reference for result in results for info in result["quality"].values()
                             for reference in info["basis_refs"])
        definitions = [basis for basis in definitions if basis["basis_ref"] in applied_bases]
    for result in results:
        definitions.extend(result.get("bases", ()))
    bases = ChainMap({}, run.bases)
    identities = ChainMap({}, run.identities)
    db.execute("SAVEPOINT fimi_record")
    try:
        record_id = _store_source(db, run, row, file_id, timing)
        for basis in definitions:
            _store_basis(db, run, row, basis, bases)
        for result in sorted(results, key=lambda item: item["table"] not in ("aircraft", "device")):
            _store_result(db, columns, run, row, file_id, record_id, result, bases, identities)
    except (sqlite3.IntegrityError, _RejectedDependency) as error:
        if not db.in_transaction:
            raise
        db.execute("ROLLBACK TO fimi_record")
        db.execute("RELEASE fimi_record")
        record_ref = row["record_ref"]["record_id"]
        code = ("REJECTED_COMMON_DEPENDENCY" if isinstance(error, _RejectedDependency)
                else getattr(error, "sqlite_errorname", "SQLITE_CONSTRAINT"))
        run.rejections.append({"record_seq": row["record_seq"], "record_id": record_ref,
                               "code": code, "message": str(error), "source": _rejection_source(row, timing)})
        run.rejected_record_ids.add(record_ref)
        run.rejected_basis_refs.update(basis["basis_ref"] for basis in definitions)
        run.rejected_identity_refs.update((result["table"], result["result_id"]) for result in results
                                          if result["table"] in ("aircraft", "device") and result.get("result_id"))
        return
    db.execute("RELEASE fimi_record")
    run.bases.update(bases.maps[0])
    run.identities.update(identities.maps[0])
    _record_file(run, row, file_id)
    run.source_records += 1
    run.result_rows += len(results)
    run.normalization_failures += not normalized


def _finish_runs(db, runs):
    for run in runs.values():
        if run.replay:
            stored = run.manifest["counts"]
            rejected = stored.get("rejected_records", 0)
            run.rejections = run.manifest.get("rejections", [])
            current_records = db.execute("SELECT count(*) FROM source_record WHERE common_run_id = ?",
                                         (str(run.id),)).fetchone()[0]
            if (run.attempted_records != stored["source_records"] + rejected
                    or current_records != stored["source_records"] or len(run.rejections) != rejected):
                raise ValueError("Repeated ingestion has a different source record count.")
            run.source_records = current_records
            run.result_rows = stored["result_rows"]
            run.normalization_failures = stored.get("normalization_failures", 0)
            if run.enrich_timing:
                db.execute("UPDATE common_run SET source_manifest_json = ? WHERE common_run_id = ?",
                           (_json(run.manifest), str(run.id)))
            continue
        run.manifest["counts"] = {"source_records": run.source_records, "result_rows": run.result_rows,
                                  "normalization_failures": run.normalization_failures,
                                  "rejected_records": len(run.rejections)}
        if run.rejections:
            run.manifest["rejections"] = run.rejections
        status = "PARTIAL" if run.normalization_failures or run.rejections else "SUCCEEDED"
        db.execute("""UPDATE common_run SET run_status = ?, finished_at_utc = ?, source_manifest_json = ?
                      WHERE common_run_id = ?""", (status, _utc_now(), _json(run.manifest), str(run.id)))


def _read_final(db, final_path, artifact, manifest, spans, evidence, cancel):
    columns = _value_columns(db)
    runs = {}
    span_iter = iter(spans)
    span = next(span_iter, None)
    digest = sha256()
    count = 0
    rule_versions = None
    clock_proofs = {}
    flight_claims = {}
    flight_verifier = None
    with final_path.open("rb") as stream:
        for index, line in enumerate(stream):
            _cancel_if_requested(cancel)
            digest.update(line)
            if span is not None and index == span.start + span.count:
                span = next(span_iter, None)
            if span is None or not line.endswith(b"\n"):
                raise ValueError("Final JSONL has an unconfirmed or incomplete record.")
            try:
                row = _validate(_load(line.decode("utf-8")))
                final = row["normalization"]
                if (row["record_seq"] != index or row["run_id"] != manifest["mapping_run_id"]
                        or row["profile_id"] != span.profile or row["profile_revision"] != span.revision
                        or not span.profile.startswith(f"{PROFILE_PREFIX}.{row['platform']}.")
                        or row["parser_version"] != span.parser_version or not final
                        or final["run_id"] != manifest["normalization_run_id"]
                        or final["status"] not in {"completed", "partial", "failed"}):
                    raise ValueError("Final JSONL does not match its confirmed execution.")
                if (row["mapping_version"] not in MAPPING_VERSIONS or final["version"] not in _NORMALIZATION_VERSIONS
                        or row["mapping_version"] in APP_SAMPLE_TIME_MAPPING_VERSIONS
                        and final["version"] != NORMALIZATION_VERSION):
                    raise ValueError("Final JSONL uses an unsupported FIMI mapping or normalization version.")
                versions = (row["mapping_version"], final["version"], final["config_hash"])
                if rule_versions is None:
                    rule_versions = versions
                elif rule_versions != versions:
                    raise ValueError("Rules or normalization settings changed within the same final artifact.")
                input_id, file_id = _source_location(row, span, evidence)
                if '_verified_fimi_flight' in row:
                    raise ValueError('A normalized artifact cannot grant a private verification receipt.')
                claim = final.get('flight_correspondence')
                if claim is not None:
                    if flight_verifier is None:
                        flight_verifier = _flight_verifier(final_path.parent, manifest, evidence, cancel)
                    proof = _verify_flight_claim(row, claim, flight_claims, flight_verifier, evidence)
                else:
                    proof = None
                row = _apply_session_link(row, evidence, input_id, file_id)
                if proof is not None:
                    row = {**row, '_verified_fimi_flight': proof}
                key = span.parse_run_id, input_id
                if key not in runs:
                    runs[key] = _start_run(db, manifest, final_path, artifact, span, input_id, evidence, row)
                run = runs[key]
                if proof is not None:
                    run.manifest.setdefault('fimi_flights', {}).setdefault(proof['key'], proof)
                published = clock_proofs if final["version"] in COMPACT_CLOCK_VERSIONS else None
                _store_row(db, columns, run, row, file_id, published)
            except (KeyError, TypeError, ValueError, OverflowError) as error:
                raise ValueError(f"Invalid final JSONL at record {index}: {error}") from error
            count += 1
    if count != artifact["record_count"] or digest.hexdigest() != artifact["sha256"]:
        raise ValueError("Final JSONL size or SHA-256 does not match the processing manifest.")
    return runs


def _flight_verifier(root, manifest, evidence, cancel):
    """Recompute claims from the sealed mapped source, never from final claims."""
    from plugins.fimi_x8_se.flight_correspondence import FlightCorrespondence
    from plugins.fimi_x8_se.normalization import _Anchors
    collector = FlightCorrespondence()
    anchors = _Anchors({'android': 32, 'ios': 5})
    mapped = manifest['artifacts']['mapped']
    path = _published_path(root, mapped['path'])
    digest, count = sha256(), 0
    with path.open('rb') as stream:
        for line in stream:
            _cancel_if_requested(cancel)
            digest.update(line)
            row = _validate(_load(line.decode('utf-8')))
            if row['normalization'] is not None or row['record_seq'] != count:
                raise ValueError('Flight correspondence needs an unchanged mapped source.')
            collector.observe(row)
            anchors.observe(row)
            count += 1
    if digest.hexdigest() != mapped['sha256'] or count != mapped['record_count']:
        raise ValueError('Flight correspondence mapped hash or count changed.')
    return collector, anchors, {}


def _verify_flight_claim(row, claim, published, verifier, evidence):
    if not isinstance(claim, dict):
        raise ValueError('A FIMI flight claim must be an object.')
    identity = tuple(claim['device_identity'])
    key = claim['key'], identity
    supplied = claim.get('proof')
    if supplied is not None:
        collector, anchors, confirmed = verifier
        from plugins.fimi_x8_se.normalization import _anchor_tolerances
        tolerance = _anchor_tolerances(supplied['anchor_tolerances_ms'])
        if tolerance != supplied['anchor_tolerances_ms']:
            raise ValueError('A FIMI flight clock configuration is invalid.')
        setting = _json(tolerance)
        if setting not in confirmed:
            anchors.tolerance = tolerance
            anchors.results.clear()
            collector.confirm(anchors)
            confirmed[setting] = dict(collector.matches)
        expected = confirmed[setting].get(identity)
        if expected is None or _json(expected) != _json(supplied) or expected['key'] != claim['key']:
            raise ValueError('FIMI flight correspondence differs from the sealed source evidence.')
        for member in ('aircraft', 'device'):
            source = expected[member]
            original = evidence.file(*(UUID(part) for part in source['identity']))
            if original['sha256'] != source['sha256']:
                raise ValueError('A FIMI flight counterpart has a different registered hash.')
        if key in published and _json(published[key]) != _json(expected):
            raise ValueError('A FIMI flight proof changed within its artifact.')
        published[key] = expected
    if key not in published:
        raise ValueError('A FIMI flight claim refers to an unpublished proof.')
    proof = published[key]
    locator = row['record_ref']['locator']
    original = [locator['source_input_ref'], locator['file_entry_id']]
    if original not in (proof['aircraft']['identity'], proof['device']['identity']):
        companion = row['normalization'].get('session_link')
        if (companion is None or companion['session_id'] != proof['native_device_session']
                or row['record_ref']['structure'].get('app_evidence_scope') != proof['app_scope']
                or companion['evidence']['playback_file_ref'] != proof['device']['identity'][1]):
            raise ValueError('A FIMI flight proof is outside its verified source scope.')
    return proof


def _published_path(results_root, name):
    if not isinstance(name, str) or Path(name).name != name:
        raise ValueError("FIMI artifact names must identify a file in their published directory.")
    path = local_path(results_root / name, must_exist=True)
    if not path.is_file():
        raise ValueError("FIMI artifact files must be inside their published artifact directory.")
    return path


def _load_handoff(case, results_path):
    requested = local_path(results_path, must_exist=True)
    selected = None if requested.is_dir() else requested.name
    results_root = (requested if selected is None else requested.parent).resolve(strict=True)
    manifest_path = _published_path(results_root, "manifest.json")
    manifest = _load(manifest_path.read_text(encoding="utf-8"))
    if (not isinstance(manifest, dict) or manifest.get("schema_version") != _MANIFEST_VERSION
            or manifest.get("case_id") != str(case.case_id)
            or manifest.get("status") not in {"completed", "partial"}):
        raise ValueError("This case has no confirmed FIMI final artifact at the requested location.")
    artifacts = manifest.get("artifacts")
    artifact = artifacts.get("normalized") if isinstance(artifacts, dict) else None
    if (not isinstance(artifact, dict)
            or type(artifact.get("record_count")) is not int or artifact["record_count"] < 0
            or not isinstance(artifact.get("sha256"), str) or not _SHA256.fullmatch(artifact["sha256"])):
        raise ValueError("FIMI final JSONL has no valid artifact entry.")
    mapping_run = manifest.get("mapping_run_id")
    normalization_run = manifest.get("normalization_run_id")
    if any(not isinstance(run, str) or str(UUID(run)) != run for run in (mapping_run, normalization_run)):
        raise ValueError("The FIMI normalized manifest has an invalid run ID.")
    stage_name = f"{normalization_run}.normalized.manifest.json"
    if (artifact.get("path") != f"{normalization_run}.normalized.jsonl"
            or artifact.get("manifest_path") != stage_name or selected not in (None, stage_name)):
        raise ValueError("The FIMI normalized artifact does not match its stage manifest path.")
    stage_path = _published_path(results_root, stage_name)
    stage = _load(stage_path.read_text(encoding="utf-8"))
    mapped = artifacts.get("mapped")
    ranges = manifest.get("record_ranges_by_parse_run")
    if (not isinstance(stage, dict) or not isinstance(mapped, dict) or not isinstance(ranges, dict)
            or any(not isinstance(value, dict) for value in ranges.values())):
        raise ValueError("The FIMI normalized manifest has an invalid handoff.")
    expected_artifact = {key: artifact[key] for key in ("path", "record_count", "sha256")}
    confirmed_ranges = {key: value for key, value in ranges.items() if value.get("artifact") == "mapped"}
    if (stage.get("schema_version") != _NORMALIZED_MANIFEST_VERSION
            or stage.get("case_id") != manifest["case_id"]
            or stage.get("mapping_run_id") != mapping_run
            or stage.get("normalization_run_id") != normalization_run
            or stage.get("status") != manifest["status"]
            or mapped.get("path") != f"{mapping_run}.mapped.jsonl"
            or mapped.get("manifest_path") != f"{mapping_run}.mapped.manifest.json"
            or stage.get("mapped_manifest_path") != mapped["manifest_path"]
            or _json(stage.get("artifact")) != _json(expected_artifact)
            or _json(stage.get("record_ranges_by_parse_run")) != _json(confirmed_ranges)):
        raise ValueError("The FIMI normalized manifest differs from the processing handoff.")
    mapped_stage_path = _published_path(results_root, mapped["manifest_path"])
    mapped_stage = _load(mapped_stage_path.read_text(encoding="utf-8"))
    if (not isinstance(mapped_stage, dict)
            or mapped_stage.get("schema_version") != _MAPPED_MANIFEST_VERSION
            or mapped_stage.get("case_id") != manifest["case_id"]
            or mapped_stage.get("mapping_run_id") != mapping_run
            or mapped_stage.get("status") not in {"completed", "partial"}
            or mapped_stage.get("artifact") != {key: mapped.get(key) for key in ("path", "record_count", "sha256")}
            or mapped_stage.get("record_ranges_by_parse_run") != confirmed_ranges
            or mapped_stage.get("inputs") != manifest.get("inputs")
            or mapped_stage.get("confirmed_parse_runs") != manifest.get("confirmed_parse_runs")):
        raise ValueError("The FIMI mapped manifest differs from the normalized handoff.")
    final_path = _published_path(results_root, expected_artifact["path"])
    log_path = results_root / f"{normalization_run}.common_load.json"
    return manifest, final_path, stage["artifact"], log_path


def _job_result(value):
    fields = {k:v for k,v in value.items() if k not in ('publication', 'publication_id')}
    for key in ('database', 'log'):
        if fields.get(key) is not None:
            fields[key] = Path(fields[key])
    fields.update(reused=True, new_source_records=0)
    fields['diagnostics'] = tuple(fields.get('diagnostics', ()))
    report = fields.get('log')
    if report is not None:
        try:
            report = local_path(report)
            if report.parent.is_dir() and not report.exists():
                manifest = value['publication']['manifest']
                write_json(report, {
                    'schema_version':_COMMON_LOAD_VERSION, 'case_id':manifest['case_id'],
                    'mapping_run_id':manifest['mapping_run_id'], 'normalization_run_id':manifest['normalization_run_id'],
                    'artifact':{k:manifest['artifacts']['normalized'][k] for k in ('path','sha256','record_count')},
                    'database':str(fields['database']), 'common_schema_version':COMMON_SCHEMA_VERSION,
                    'status':'completed', 'reused':True, 'new_source_records':0,
                    **{k:fields[k] for k in ('source_records','result_rows','common_runs','normalization_failures','rejected_records')},
                    'rejections':[],
                })
        except (OSError, ValueError) as error:
            fields['diagnostics'] += ({'code':'COMMON_LOAD_REPORT_WRITE_FAILED', 'detail':str(error)},)
    return CommonIngestionResult(**fields)


def _job_payload(result, manifest, final_path):
    mapping_root = final_path.parent.parent / 'mapped'
    candidate = mapping_root / 'manifest.json'
    if not candidate.is_file() or json.loads(candidate.read_text(encoding='utf-8')).get('mapping_run_id') != manifest['mapping_run_id']:
        mapping_root = None
    return {**{k:str(v) if isinstance(v,Path) else v for k,v in asdict(result).items()},
            'publication_id':manifest['normalization_run_id'],
            'publication':{'root':str(final_path.parent), 'mapping_root':str(mapping_root) if mapping_root else None,
                           'manifest':manifest}}


def ingest_fimi_results(case: CaseSession, results_root: Path, *, cancel=None, job=None) -> CommonIngestionResult:
    """Load a published FIMI result directory or normalization manifest in one transaction."""
    case.require_open()
    _cancel_if_requested(cancel)
    manifest, final_path, artifact, log_path = _load_handoff(case, results_root)
    from cerberus_engine.jobs import processing as jobs
    if job is not None and job['request']['case_id'] != str(case.case_id):
        raise ValueError('The processing job belongs to another case.')
    case.activate()
    database = case.case_dir / "common.sqlite3"
    if database.is_symlink():
        raise ValueError("The case's Common database cannot be a symbolic link.")
    with ExitStack() as stack:
        evidence = _Evidence(case, stack)
        spans = _parse_spans(manifest, evidence, artifact["record_count"])
        db = stack.enter_context(closing(open_common_database(
            database, case_ref=case.case_id.bytes, schema_version=COMMON_SCHEMA_VERSION,
        )))
        with db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM common_run WHERE case_ref <> ? LIMIT 1", (case.case_id.bytes,)).fetchone():
                raise ValueError("The Common database belongs to another case.")
            if job is None:
                prior = jobs.published_completion(db, manifest['normalization_run_id'])
            else:
                expected = {t['target_id']:t for t in job['request']['targets']}
                for span in spans:
                    target = expected.get(str(span.target_id))
                    if target is None or (span.parser_config,span.parser_version,span.profile,span.revision) != (
                            target['parser_config'],target['parser_version'],target['profile'],target['revision']):
                        raise ValueError('The handoff differs from the processing request.')
                prior = jobs.prepare(db, job)
            if prior is not None:
                if job is not None:
                    jobs.end_attempt(db, job, job.get('execution_id'), 'REUSED')
                return _job_result(prior)
            runs = _read_final(db, final_path, artifact, manifest, spans, evidence, cancel)
            _cancel_if_requested(cancel)
            _finish_runs(db, runs)
            _cancel_if_requested(cancel)
            if job is not None:
                result = CommonIngestionResult(database, sum(r.source_records for r in runs.values()),
                    sum(r.result_rows for r in runs.values()), len(runs),
                    sum(r.normalization_failures for r in runs.values()), sum(len(r.rejections) for r in runs.values()),
                    log_path, new_source_records=sum(r.source_records for r in runs.values()))
                complete = (manifest['status'] == 'completed' and not result.normalization_failures
                            and not result.rejected_records and
                            all(t.get('parse_status') == 'SUCCEEDED' and t.get('persistence_confirmed')
                                for i in manifest['inputs'] for t in i['targets']))
                jobs.record(db, job, 'COMPLETE' if complete else 'PARTIAL',
                            _job_payload(result, manifest, final_path), (r.id for r in runs.values()),
                            execution_id=job.get('execution_id'))
    rejections = sorted((item for run in runs.values() for item in run.rejections),
                        key=lambda item: item["record_seq"])
    result = CommonIngestionResult(database, sum(run.source_records for run in runs.values()),
                                   sum(run.result_rows for run in runs.values()), len(runs),
                                   sum(run.normalization_failures for run in runs.values()), len(rejections), log_path,
                                   new_source_records=sum(r.source_records for r in runs.values()) if job else None)
    report = {
        "schema_version": _COMMON_LOAD_VERSION, "case_id": manifest["case_id"],
        "mapping_run_id": manifest["mapping_run_id"], "normalization_run_id": manifest["normalization_run_id"],
        "artifact": artifact, "database": str(result.database), "common_schema_version": COMMON_SCHEMA_VERSION,
        "status": "partial" if result.normalization_failures or rejections else "completed",
        "source_records": result.source_records, "result_rows": result.result_rows, "common_runs": result.common_runs,
        "normalization_failures": result.normalization_failures, "rejected_records": result.rejected_records,
        "rejections": rejections,
    }
    try:
        write_json(log_path, report)
    except OSError as error:
        if job is None:
            raise
        from dataclasses import replace
        result = replace(result, diagnostics=({'code':'COMMON_LOAD_REPORT_WRITE_FAILED', 'detail':str(error)},))
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case-dir", required=True, type=Path)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--results-dir", type=Path, help="Published FIMI results containing manifest.json")
    source.add_argument("--normalized-manifest", type=Path, help="Published FIMI normalized stage manifest")
    args = parser.parse_args(argv)
    with CaseSession(args.case_dir) as case:
        result = ingest_fimi_results(case, args.results_dir or args.normalized_manifest)
    print(result.database)
    return 1 if result.normalization_failures or result.rejected_records else 0


if __name__ == "__main__":
    raise SystemExit(main())
