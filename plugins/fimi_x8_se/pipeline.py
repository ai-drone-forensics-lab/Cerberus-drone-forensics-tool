"""Process prepared FIMI targets through the Common database handoff."""

from dataclasses import asdict, dataclass, replace
import json
import sqlite3
from pathlib import Path
from types import MappingProxyType
from time import perf_counter
from uuid import uuid4

from cerberus_engine.cases.session import CaseSession
from plugins.fimi_x8_se.loading import CommonIngestionResult, ingest_fimi_results
from cerberus_engine.plugin_runtime import PluginRegistry

from plugins.fimi_x8_se.mapping.jsonl import FimiMappingResult, map_prepared_inputs
from plugins.fimi_x8_se.normalization.runner import FimiNormalizationResult, normalize_mapped_handoff
from plugins.fimi_x8_se.normalization.normalizer import _anchor_tolerances


DEFAULT_APP_ANCHOR_TOLERANCES_MS = MappingProxyType({"android": 32, "ios": 5})
_DEFAULT_ANCHOR_TOLERANCE = object()


@dataclass(frozen=True, slots=True)
class FimiEngineFlowResult:
    mapping: FimiMappingResult
    normalization: FimiNormalizationResult | None = None
    common: CommonIngestionResult | None = None
    clock_settings: dict | None = None
    diagnostics: tuple[dict, ...] = ()
    reused: bool = False
    job_key: str | None = None
    timings: dict[str, float] | None = None
    scenario_observations: Path | None = None


def _reused(value, job, settings, diagnostics):
    from plugins.fimi_x8_se.processing import result_from
    root = Path(value['publication']['root'])
    manifest = value['publication']['manifest']
    mapped, final = manifest['artifacts']['mapped'], manifest['artifacts']['normalized']
    partial = manifest['artifacts'].get('partial')
    mapping_root = Path(value['publication']['mapping_root']) if value['publication'].get('mapping_root') else root
    if not (mapping_root/'manifest.json').is_file():
        mapping_root = root
    mapping = FimiMappingResult(manifest['status'], mapping_root/'manifest.json', mapping_root/mapped['path'],
                               mapping_root/partial['path'] if partial else None,
                               mapped['record_count'], mapping_root/mapped['manifest_path'])
    normalization = FimiNormalizationResult(manifest['status'], root/'manifest.json', root/mapped['path'],
        root/mapped['manifest_path'], root/partial['path'] if partial else None,
        root/final['path'], root/final['manifest_path'], mapped['record_count'], final['record_count'])
    if not normalization.normalized.is_file():
        diagnostics = (*diagnostics, {'code':'FIMI_REUSED_ARTIFACT_MISSING',
                                     'detail':'The Common result is committed; its published JSONL is unavailable.'})
    common = result_from(value)
    return _publish_result(root.parent, FimiEngineFlowResult(mapping, normalization, common, settings,
                                tuple(diagnostics) + common.diagnostics, True, job['job_key']))


def _write_flow_report(output_dir, result):
    path = output_dir / "flow.json"
    temporary = output_dir / "flow.json.partial"
    temporary.write_text(json.dumps(asdict(result), ensure_ascii=False, indent=2, default=str) + "\n",
                         encoding="utf-8")
    temporary.replace(path)


def _publish_result(output_dir, result):
    if result.common is not None and result.normalization is not None:
        try:
            from .scenario_observations import write_observations
            manifest = json.loads(result.normalization.manifest.read_text(encoding="utf-8"))
            expected = manifest["artifacts"]["normalized"]["sha256"]
            report = write_observations(result.normalization.normalized,
                output_dir / "scenario-observations.json", expected_sha256=expected,
                common_database=result.common.database)
            result = replace(result, scenario_observations=report)
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
            result = replace(result, diagnostics=(*result.diagnostics, {
                "code": "FIMI_SCENARIO_OBSERVATIONS_FAILED", "detail": str(error),
            }))
    try:
        _write_flow_report(output_dir, result)
    except OSError as error:
        # A report failure must not turn an already committed Common load into a retry.
        return replace(result, diagnostics=(*result.diagnostics, {
            "code": "FIMI_FLOW_REPORT_WRITE_FAILED", "detail": str(error),
        }))
    return result


def _process_prepared_inputs(case: CaseSession, prepared_inputs, output_dir: Path, *,
                            registry: PluginRegistry, app_evidence_scopes=None, physical_evidence=(),
                            session_tolerance_ms=32, anchor_tolerance_ms=_DEFAULT_ANCHOR_TOLERANCE,
                            cancel=None) -> FimiEngineFlowResult:
    """Map prepared targets, normalize confirmed records, and load the final handoff."""
    output_dir = Path(output_dir)
    from cerberus_engine.jobs import processing as jobs
    from plugins.fimi_x8_se import processing as policy
    from cerberus_engine.workspaces.workspace import local_path
    from plugins.fimi_x8_se.loading import CommonIngestionCancelled
    output_dir = local_path(output_dir)
    if cancel is not None and cancel.is_set():
        raise CommonIngestionCancelled('Processing was cancelled before execution.')
    prepared_inputs = tuple(prepared_inputs)
    physical_evidence = tuple(physical_evidence)
    tolerance = _anchor_tolerances(dict(DEFAULT_APP_ANCHOR_TOLERANCES_MS)
                                  if anchor_tolerance_ms is _DEFAULT_ANCHOR_TOLERANCE else anchor_tolerance_ms)
    job = policy.plan(case, prepared_inputs, registry, output_dir, app_evidence_scopes, physical_evidence,
                      session_tolerance_ms, tolerance)
    scopes = job['request']['app_scopes']
    diagnostics = list(job.get("scope_diagnostics", ()))
    for prepared in prepared_inputs:
        platforms = {target.source_platform for target in prepared.targets} & {"android", "ios"}
        for platform in sorted(platforms):
            if str(prepared.input_source_id) not in scopes:
                diagnostics.append({"code": "FIMI_APP_SCOPE_REQUIRED", "platform": platform,
                                    "input_source_id": str(prepared.input_source_id),
                                    "detail": "App UTC requires an independently verified acquisition scope."})
            if (tolerance.get(platform) if isinstance(tolerance, dict) else tolerance) is None:
                diagnostics.append({"code": "FIMI_APP_CLOCK_DISABLED", "platform": platform,
                                    "input_source_id": str(prepared.input_source_id),
                                    "detail": "No app anchor tolerance was enabled; UTC is withheld."})
    settings = {"anchor_tolerance_ms": tolerance, "session_tolerance_ms": session_tolerance_ms,
                "app_evidence_scopes": scopes}
    prior = policy.lookup(case, job)
    if prior is not None:
        return _reused(prior, job, settings, diagnostics)
    if output_dir.exists():
        if not output_dir.is_dir():
            raise FileExistsError(output_dir)
        output_dir = output_dir / 'attempts' / str(uuid4())
    job['execution_id'] = jobs.begin_attempt(case, job)
    try:
        return _execute(case, prepared_inputs, output_dir, registry, app_evidence_scopes,
                        physical_evidence, session_tolerance_ms, tolerance, cancel,
                        job, settings, diagnostics)
    except BaseException as error:
        jobs.finish_attempt(case, job, policy.attempt_failure_state(cancel, error=error),
                            {'error_type':type(error).__name__})
        raise


def _execute(case, prepared_inputs, output_dir, registry, app_evidence_scopes, physical_evidence,
             session_tolerance_ms, tolerance, cancel, job, settings, diagnostics):
    from cerberus_engine.jobs import processing as jobs
    from .processing import attempt_failure_state
    started = perf_counter()
    mapping = map_prepared_inputs(case, prepared_inputs, output_dir / 'mapped', registry=registry,
                                  app_evidence_scopes=app_evidence_scopes, cancel=cancel)
    timings = {"parsing_mapping_seconds": perf_counter() - started}
    if mapping.status not in {"completed", "partial"} or not mapping.mapped_count:
        jobs.finish_attempt(case, job, attempt_failure_state(cancel, mapping_status=mapping.status))
        return _publish_result(output_dir, FimiEngineFlowResult(mapping, clock_settings=settings,
                                                               diagnostics=tuple(diagnostics), job_key=job['job_key'],
                                                               timings=timings))
    started = perf_counter()
    normalization = normalize_mapped_handoff(
        mapping.mapped_manifest, output_dir / "final", physical_evidence=physical_evidence,
        session_tolerance_ms=session_tolerance_ms, anchor_tolerance_ms=tolerance,
        cancel=cancel, case=case,
    )
    timings["normalization_seconds"] = perf_counter() - started
    started = perf_counter()
    common = ingest_fimi_results(case, normalization.normalized_manifest, cancel=cancel, job=job)
    timings["common_loading_seconds"] = perf_counter() - started
    jobs.finish_attempt(case, job, 'REUSED' if common.reused else 'COMPLETE')
    if common.reused:
        from plugins.fimi_x8_se.processing import lookup
        prior = lookup(case, job)
        if prior is None:
            raise ValueError('The reused completion no longer exists.')
        return replace(_reused(prior, job, settings, diagnostics), timings=timings)
    return _publish_result(output_dir, FimiEngineFlowResult(mapping, normalization, common,
        settings, tuple(diagnostics) + common.diagnostics, common.reused, job['job_key'], timings))


def process_prepared_inputs(case: CaseSession, prepared_inputs, output_dir: Path, *,
                            registry: PluginRegistry, app_evidence_scopes=None, physical_evidence=(),
                            session_tolerance_ms=32, anchor_tolerance_ms=_DEFAULT_ANCHOR_TOLERANCE,
                            cancel=None) -> FimiEngineFlowResult:
    """Process a registered bundle once, with explicit case ownership for recovery."""
    case.require_open()
    with case.execution_context():
        return _process_prepared_inputs(case, prepared_inputs, output_dir, registry=registry,
            app_evidence_scopes=app_evidence_scopes, physical_evidence=physical_evidence,
            session_tolerance_ms=session_tolerance_ms, anchor_tolerance_ms=anchor_tolerance_ms, cancel=cancel)
