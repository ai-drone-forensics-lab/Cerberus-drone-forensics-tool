"""Process prepared FIMI targets through the Common database handoff."""

from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4
import json

from cerberus_engine.cases.session import CaseSession
from cerberus_engine.persistence.fimi_common_ingestion import CommonIngestionResult, ingest_fimi_results
from cerberus_engine.plugin_runtime import PluginRegistry

from .mapping_handoff import FimiMappingResult, map_prepared_inputs
from .normalization_handoff import FimiNormalizationResult, normalize_mapped_handoff


@dataclass(frozen=True, slots=True)
class FimiEngineFlowResult:
    mapping: FimiMappingResult
    normalization: FimiNormalizationResult | None = None
    common: CommonIngestionResult | None = None
    reused: bool = False
    job_key: str | None = None


def _reused(value, key):
    from .processing_jobs import result_from
    root = Path(value["publication"]["root"])
    manifest = value["publication"]["manifest"]
    mapped = manifest["artifacts"]["mapped"]
    final = manifest["artifacts"]["normalized"]
    partial = manifest["artifacts"].get("partial")
    mapping_root = Path(value["publication"]["mapping_root"]) if value["publication"].get("mapping_root") else root.parent / "mapped"
    source_manifest = mapping_root / "manifest.json"
    if not source_manifest.is_file() or json.loads(source_manifest.read_text(encoding="utf8")).get("mapping_run_id") != manifest["mapping_run_id"]:
        mapping_root = root
    mapping = FimiMappingResult(manifest["status"], mapping_root / "manifest.json", mapping_root / mapped["path"],
        mapping_root / partial["path"] if partial else None, mapped["record_count"], mapping_root / mapped["manifest_path"])
    normalized = FimiNormalizationResult(manifest["status"], root / "manifest.json", root / mapped["path"],
        root / mapped["manifest_path"], root / partial["path"] if partial else None,
        root / final["path"], root / final["manifest_path"], mapped["record_count"], final["record_count"])
    return FimiEngineFlowResult(mapping, normalized, result_from(value), True, key)


def _process_prepared_inputs(case: CaseSession, prepared_inputs, output_dir: Path, *,
                            registry: PluginRegistry, app_evidence_scopes=None, physical_evidence=(),
                            session_tolerance_ms=0, anchor_tolerance_ms=None,
                            cancel=None) -> FimiEngineFlowResult:
    """Map prepared targets, normalize confirmed records, and load the final handoff."""
    output_dir = Path(output_dir)
    case.require_open()
    case.activate()
    prepared_inputs = tuple(prepared_inputs)
    physical_evidence = tuple(physical_evidence)
    from . import processing_jobs as jobs
    job = jobs.plan(case, prepared_inputs, registry, output_dir, app_evidence_scopes, physical_evidence,
                    session_tolerance_ms, anchor_tolerance_ms)
    prior = jobs.lookup(case, job)
    if prior is not None:
        return _reused(prior, job["job_key"])
    if output_dir.is_symlink():
        raise ValueError("The result directory cannot be a symbolic link.")
    if output_dir.exists():
        output_dir = output_dir / "attempts" / str(uuid4())
    mapping = map_prepared_inputs(case, prepared_inputs, output_dir / "mapped",
                                  registry=registry, app_evidence_scopes=app_evidence_scopes,
                                  cancel=cancel)
    if mapping.status not in {"completed", "partial"} or not mapping.mapped_count:
        return FimiEngineFlowResult(mapping)
    normalization = normalize_mapped_handoff(
        mapping.mapped_manifest, output_dir / "final", physical_evidence=physical_evidence,
        session_tolerance_ms=session_tolerance_ms, anchor_tolerance_ms=anchor_tolerance_ms,
        cancel=cancel, case=case,
    )
    common = ingest_fimi_results(case, normalization.normalized_manifest, cancel=cancel, job=job)
    if common.reused:
        prior = jobs.lookup(case, job)
        if prior is None:
            raise ValueError("The completed job was superseded while returning its publication.")
        return _reused(prior, job["job_key"])
    return FimiEngineFlowResult(mapping, normalization, common, common.reused, job["job_key"])


def process_prepared_inputs(case: CaseSession, prepared_inputs, output_dir: Path, *,
                            registry: PluginRegistry, app_evidence_scopes=None, physical_evidence=(),
                            session_tolerance_ms=0, anchor_tolerance_ms=None, cancel=None) -> FimiEngineFlowResult:
    """Process one normalization bundle with this case as its owner."""
    case.require_open()
    with case.execution_context():
        return _process_prepared_inputs(case, prepared_inputs, output_dir, registry=registry,
            app_evidence_scopes=app_evidence_scopes, physical_evidence=physical_evidence,
            session_tolerance_ms=session_tolerance_ms, anchor_tolerance_ms=anchor_tolerance_ms, cancel=cancel)
