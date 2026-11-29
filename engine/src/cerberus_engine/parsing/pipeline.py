"""Run detection and the common parser within the caller's open case session."""

from contextlib import nullcontext
from dataclasses import dataclass
import inspect
from pathlib import Path
from uuid import UUID

from .errors import ParserError, fail
from .handoff import TargetOutcome, available_profiles, run_prepared_input, target_skip_reason
from .outcomes import CandidateSkip
from .runner import ParserRunner
from cerberus_engine.persistence.evidence import EvidenceStore


@dataclass(frozen=True)
class InputOutcome:
    input_source_id: UUID
    detection: object
    prepared_target_ids: tuple[UUID, ...]
    targets: tuple[TargetOutcome, ...]
    skipped_candidates: tuple[CandidateSkip, ...] = ()

    def to_dict(self):
        return {"input_source_id": str(self.input_source_id),
                "prepared_target_ids": [str(item) for item in self.prepared_target_ids],
                "targets": [item.to_dict() for item in self.targets],
                "skipped_candidates": [item.to_dict() for item in self.skipped_candidates]}


def _selection_outcomes(case, detection, prepared, outcomes, database_for_input):
    """Summarize only this detection's selections; never execute additional targets."""
    results, skipped = list(outcomes), []
    seen = {item.target_id for item in outcomes}
    store = None
    storage_error = next((item.error for item in outcomes
                          if item.error is not None and item.error.code.startswith("STORE_")), None)
    if storage_error is None:
        storage_error = next((diagnostic for item in outcomes if item.result is not None
                              for diagnostic in item.result.diagnostics if diagnostic.code.startswith("STORE_")), None)
    for candidate in getattr(detection, "candidates", ()):
        target_id = candidate.target_id
        if target_id is None:
            skipped.append(CandidateSkip(candidate.file_entry_id, candidate.original_path,
                                         candidate.reason, candidate.status, candidate.artifact_key))
            continue
        if target_id in seen:
            continue
        seen.add(target_id)
        if storage_error:
            results.append(TargetOutcome(target_id, error=storage_error))
            continue
        try:
            if store is None:
                database = (prepared.database_path if prepared is not None else
                            database_for_input(detection.input_source_id) if database_for_input else
                            Path(case.evidence_dir) / f"{detection.input_source_id}.sqlite3")
                store = EvidenceStore(database)
            snapshot = store.describe_target(target_id, case_id=case.case_id,
                                             input_source_id=detection.input_source_id)
            reason = target_skip_reason(snapshot) or "WORKSPACE_NOT_PREPARED"
            results.append(TargetOutcome(target_id, target=snapshot, skip_reason=reason,
                                         selection_reason=candidate.reason))
        except ParserError as error:
            results.append(TargetOutcome(target_id, error=error.diagnostic))
            if error.diagnostic.code.startswith("STORE_"):
                storage_error = error.diagnostic
    return tuple(results), tuple(skipped)


def detect_and_parse_inputs(case, input_source_ids, registry, consume_record, *,
                            rules=None, parser_profiles=None, runner=None, cancel=None,
                            database_for_input=None, max_file_bytes=None):
    """Keep case ownership active through detection, preparation and parsing."""
    case.require_open()
    if not callable(consume_record) or inspect.iscoroutinefunction(consume_record):
        raise TypeError("A synchronous record consumer is required")
    if runner is not None and max_file_bytes is not None and runner.max_file_bytes != max_file_bytes:
        raise ValueError("Configure the file limit on the supplied runner")
    runner = runner or ParserRunner(registry, max_file_bytes=max_file_bytes)
    if runner.registry is not registry:
        raise ValueError("The runner must use the supplied plugin registry")
    if cancel is not None and cancel.is_set():
        return ()
    context = (case.execution_context() if inspect.getattr_static(case, "execution_context", None) is not None
               else nullcontext())
    with context:
        return _detect_and_parse_inputs(
            case, input_source_ids, registry, consume_record, rules=rules, parser_profiles=parser_profiles,
            runner=runner, cancel=cancel, database_for_input=database_for_input,
        )


def _detect_and_parse_inputs(case, input_source_ids, registry, consume_record, *,
                             rules, parser_profiles, runner, cancel, database_for_input):
    try:
        from cerberus_engine.detection.service import detect_and_prepare_inputs
    except ModuleNotFoundError as error:
        if error.name not in {"cerberus_engine.detection", "cerberus_engine.detection.service"}:
            raise
        raise fail("DETECTION_UNAVAILABLE", "Artifact detection must be installed in the engine.",
                   "parsing.pipeline") from error
    profiles = available_profiles(registry, runner=runner)
    if parser_profiles is None:
        from cerberus_engine.plugin_runtime.detection import parser_profiles as bound_profiles
        parser_profiles = bound_profiles(registry, profiles)
    results = []
    for input_id in input_source_ids:
        if cancel is not None and cancel.is_set():
            break
        try:
            requested_id = UUID(str(input_id))
        except (ValueError, TypeError, AttributeError):
            raise fail("INPUT_TARGET_INVALID", "The submitted input ID must be a UUID.", "parsing.pipeline") from None
        ((detection, prepared),) = detect_and_prepare_inputs(
            case, (input_id,), rules=rules, parser_profiles=parser_profiles,
            available_profiles=profiles,
        )
        if (not isinstance(detection.input_source_id, UUID) or detection.input_source_id != requested_id
                or (prepared is not None and (
                    not isinstance(prepared.input_source_id, UUID) or prepared.input_source_id != requested_id
                    or not isinstance(prepared.case_id, UUID) or prepared.case_id != case.case_id))):
            raise fail("INPUT_TARGET_INVALID", "Detection and prepared input must match the submitted case and input.",
                       "parsing.pipeline")
        outcomes = run_prepared_input(prepared, registry, consume_record, runner=runner, cancel=cancel)
        outcomes, skipped = _selection_outcomes(case, detection, prepared, outcomes, database_for_input)
        results.append(InputOutcome(detection.input_source_id, detection,
                                   tuple(t.target_id for t in prepared.targets) if prepared else (), outcomes, skipped))
        if any((item.result is not None and item.result.status in {"CANCELLED", "INTERRUPTED"})
               or (item.error is not None and (item.error.code.startswith("STORE_")
                                              or item.error.code == "PARSE_CANCELLED"))
               or (item.result is not None and any(d.code.startswith("STORE_") for d in item.result.diagnostics))
               for item in outcomes):
            break
    return tuple(results)
