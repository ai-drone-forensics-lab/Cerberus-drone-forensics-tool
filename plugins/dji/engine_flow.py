"""DJI aircraft input registration through model-specific Common DB loading."""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import sqlite3
from typing import TYPE_CHECKING

from .evidence import AircraftRunResult, run_aircraft_evidence_input
from .evidence.registrar import NoAircraftTargetsError

if TYPE_CHECKING:
    from cerberus_engine.cases.session import CaseSession
    from cerberus_engine.evidence.intake import EvidenceInput, EvidenceOpenResult


_MODELS = {
    'neo': 'neo', 'dji neo': 'neo',
    'neo2': 'neo2', 'neo 2': 'neo2', 'dji neo2': 'neo2', 'dji neo 2': 'neo2',
    'mavic_air2': 'mavic_air2', 'mavic air 2': 'mavic_air2',
    'dji mavic air 2': 'mavic_air2', 'dji mavic air2': 'mavic_air2',
}


@dataclass(frozen=True, slots=True)
class DjiAircraftFlowResult:
    model: str
    status: str
    intake: EvidenceOpenResult
    runs: tuple[AircraftRunResult, ...]
    common_db_path: Path
    common_run_statuses: tuple[str, ...]


def process_aircraft_input(
    case: CaseSession, aircraft: EvidenceInput | Path, *,
    model: str | None = None, output_dir: Path | None = None,
) -> DjiAircraftFlowResult:
    """Register one original acquisition and process every selected aircraft session.

    The caller owns the open CaseSession. Model defaults to its selected aircraft;
    an explicit model must agree with that case. Input formats and provenance can
    be supplied through EvidenceInput. This entry point accepts aircraft only.
    """
    from cerberus_engine.evidence.intake import EvidenceInput, open_inputs
    from cerberus_engine.workspaces.workspace import local_path

    case.require_open()
    selected = _MODELS.get(str(case.aircraft_model).strip().lower())
    requested = _MODELS.get(str(model).strip().lower()) if model is not None else selected
    if selected is None or requested is None or requested != selected:
        raise ValueError('A supported DJI aircraft model matching the case is required')
    common = Path(case.case_dir) / 'common.sqlite3'
    source = aircraft if isinstance(aircraft, EvidenceInput) else EvidenceInput(Path(aircraft))
    # Validate before intake creates a workspace or registers any evidence.
    # Use the engine path policy to reject symlink/reparse-point aliases too.
    original = local_path(source.path, must_exist=True)
    output = local_path(output_dir if output_dir is not None else Path(case.case_dir) / 'output/dji')
    if output.is_relative_to(original):
        raise ValueError('Publish DJI results outside the original evidence.')
    if output.is_relative_to(local_path(case.workspace_root)):
        raise ValueError('Publish DJI results outside the temporary case workspace.')
    if output.exists() and not output.is_dir():
        raise ValueError('The DJI output path must be a directory.')
    with case.execution_context():
        batch = open_inputs(case, aircraft=source)
        if len(batch.evidence) != 1 or batch.evidence[0].input_role != 'aircraft':
            raise ValueError('DJI aircraft intake must return exactly one aircraft input')
        opened = batch.evidence[0]
        if opened.status not in {'SUCCEEDED', 'PARTIAL'}:
            return DjiAircraftFlowResult(requested,'registration_failed',opened,(),common,())
        try:
            runs = run_aircraft_evidence_input(
                opened.database_path, opened.input_source_id, model=requested,
                workspace_root=opened.workspace_path, jsonl_dir=output, common_db_path=common,
                case_session=case if requested in {'neo','mavic_air2'} else None)
        except NoAircraftTargetsError:
            return DjiAircraftFlowResult(requested,'no_targets',opened,(),common,())
    states = []
    if runs and common.exists():
        with closing(sqlite3.connect(common.resolve().as_uri()+'?mode=ro',uri=True)) as db:
            for run in runs:
                states.extend(row[0] for row in db.execute(
                    'SELECT run_status FROM common_run WHERE case_ref=? AND source_parse_run_id=?',
                    (case.case_id.bytes,run.parse_run_id.bytes)))
    status = ('no_targets' if not runs else
              'failed' if any(state == 'FAILED' for state in states) else
              'partial' if opened.status == 'PARTIAL' or any(state != 'SUCCEEDED' for state in states)
              else 'completed')
    return DjiAircraftFlowResult(requested,status,opened,runs,common,tuple(states))
