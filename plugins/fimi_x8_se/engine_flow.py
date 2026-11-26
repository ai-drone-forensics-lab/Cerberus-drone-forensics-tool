"""Process prepared FIMI targets through the Common database handoff."""

from dataclasses import dataclass
from pathlib import Path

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


def process_prepared_inputs(case: CaseSession, prepared_inputs, output_dir: Path, *,
                            registry: PluginRegistry, app_evidence_scopes=None, physical_evidence=(),
                            session_tolerance_ms=0, anchor_tolerance_ms=None,
                            cancel=None) -> FimiEngineFlowResult:
    """Map prepared targets, normalize confirmed records, and load the final handoff."""
    output_dir = Path(output_dir)
    if output_dir.exists() or output_dir.is_symlink():
        raise FileExistsError(output_dir)
    mapping = map_prepared_inputs(case, prepared_inputs, output_dir / "mapped",
                                  registry=registry, app_evidence_scopes=app_evidence_scopes,
                                  cancel=cancel)
    if mapping.status not in {"completed", "partial"} or not mapping.mapped_count:
        return FimiEngineFlowResult(mapping)
    normalization = normalize_mapped_handoff(
        mapping.mapped_manifest, output_dir / "final", physical_evidence=physical_evidence,
        session_tolerance_ms=session_tolerance_ms, anchor_tolerance_ms=anchor_tolerance_ms,
        cancel=cancel,
    )
    common = ingest_fimi_results(case, normalization.normalized_manifest, cancel=cancel)
    return FimiEngineFlowResult(mapping, normalization, common)
