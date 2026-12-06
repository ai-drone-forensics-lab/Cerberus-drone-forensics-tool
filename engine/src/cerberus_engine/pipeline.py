"""Run a registered input through detection and its plugin's complete workflow."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from uuid import UUID

from .parsing.errors import fail
from .parsing.handoff import available_profiles
from .parsing.runner import ParserRunner
from .plugin_runtime.detection import parser_profiles
from .workspaces.workspace import local_path


def registered_platform(case, input_source_id, requested=None):
    """Use the registered acquisition role rather than guessing from filenames."""
    source_id = UUID(str(input_source_id))
    database = local_path(Path(case.evidence_dir) / f"{source_id}.sqlite3", must_exist=True)
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute("SELECT source_metadata FROM input_source WHERE input_source_id=? AND case_id=?",
                         (source_id.bytes, case.case_id.bytes)).fetchone()
    if row is None:
        raise ValueError("The registered input does not belong to this case")
    metadata = json.loads(row[0])
    platform = metadata.get("user_selected_platform")
    supported = {"aircraft", "android", "ios"}
    if requested is not None and requested not in supported:
        raise ValueError("An acquisition platform is required")
    if platform in supported and requested is not None and platform != requested:
        raise ValueError("The requested platform differs from the registered acquisition role")
    result = platform if platform in supported else requested
    if result not in supported:
        raise ValueError("The acquisition platform is not registered; supply it explicitly")
    return result


def run_case_pipeline(case, input_source_id, output_dir, registry, *, platform=None,
                      migration_path=None, proof_directory=None, producer_paths=None,
                      max_file_bytes=None, detection_prefix_budget_bytes=None, rules=None, cancel=None,
                      common_db_path=None):
    """Detect once and dispatch the resulting targets without an earlier parse pass."""
    from .detection.service import detect_and_prepare_inputs, detect_artifacts, prepare_parsing_input

    case.require_open()
    source_id = UUID(str(input_source_id))
    platform = registered_platform(case, source_id, platform)
    if cancel is not None and cancel.is_set():
        return {"status": "CANCELLED", "prepared_targets": 0}
    runner = ParserRunner(registry, max_file_bytes=max_file_bytes)
    available = available_profiles(registry, runner=runner)
    profiles = parser_profiles(registry, available)
    if detection_prefix_budget_bytes is None:
        ((detection, prepared),) = detect_and_prepare_inputs(case, (source_id,), rules=rules,
            parser_profiles=profiles, available_profiles=available)
    else:
        if type(detection_prefix_budget_bytes) is not int or detection_prefix_budget_bytes < 0:
            raise ValueError("The detection prefix budget must be a nonnegative integer")
        detection = detect_artifacts(case, source_id, rules=rules, parser_profiles=profiles,
            available_profiles=available, prefix_budget_bytes=detection_prefix_budget_bytes)
        prepared = prepare_parsing_input(case, source_id) if detection.status == "READY" else None
    if detection.input_source_id != source_id or (prepared is not None and (
            prepared.case_id != case.case_id or prepared.input_source_id != source_id)):
        raise fail("INPUT_TARGET_INVALID", "The prepared input differs from the requested case or input.",
                   "pipeline")
    if prepared is None or not prepared.targets:
        return {"status": "NO_READY_TARGETS", "detection": detection, "prepared_targets": 0}
    providers = [registry.pipeline_for(registry.resolve(target.profile_key, target.profile_version).plugin_id)
                 for target in prepared.targets]
    pipeline = providers[0]
    if any(provider is not pipeline for provider in providers):
        raise fail("PLUGIN_PIPELINE_CONFLICT", "The prepared input needs more than one complete workflow.",
                   "pipeline")
    migrations = migration_path or Path(__file__).resolve().parents[3] / "database/common/migrations"
    result = pipeline(prepared, output_dir, platform=platform, migration_path=migrations,
        registry=registry, proof_directory=proof_directory, producer_paths=producer_paths,
        max_file_bytes=max_file_bytes, cancel=cancel,
        common_db_path=common_db_path if common_db_path is not None else Path(case.case_dir) / "common.sqlite3")
    return {**result, "detection": detection, "prepared_targets": len(prepared.targets)}


def summarize_pipeline(result):
    """Keep command output bounded; detailed records remain in verified handoffs."""
    summary = {key: result[key] for key in ("status", "prepared_targets", "basis", "common_db") if key in result}
    detection = result.get("detection")
    if detection is not None:
        summary["detection"] = {"run_id": str(detection.detection_run_id), "status": detection.status,
            "candidate_count": len(detection.candidates),
            "blocked": [{"path": item.original_path, "reason": item.reason, "artifact": item.artifact_key}
                        for item in detection.candidates if item.reason != "TARGET_READY"]}
    mapped = result.get("mapped")
    if mapped is not None:
        summary["mapped"] = {"manifest_path": mapped["manifest_path"],
            "record_count": mapped["manifest"]["file"]["record_count"],
            "outcomes": [outcome.to_dict() for outcome in mapped["outcomes"]]}
    normalized = result.get("normalized")
    if normalized is not None:
        summary["normalized"] = {"manifest_path": normalized["manifest_path"],
            "status_counts": normalized["manifest"]["normalization_status_counts"],
            "issue_counts": normalized["manifest"]["issue_counts"]}
    if "load" in result:
        summary["load"] = result["load"]
    return summary
