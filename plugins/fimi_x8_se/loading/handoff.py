"""Read the sealed FIMI handoff and verify manifest compatibility."""

from pathlib import Path
from uuid import UUID
from cerberus_engine.workspaces.workspace import local_path
from plugins.fimi_x8_se.loading.rules import _MANIFEST_VERSION, _MAPPED_MANIFEST_VERSION, _NORMALIZED_MANIFEST_VERSION, _SHA256
from plugins.fimi_x8_se.loading.serialization import _json, _load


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
