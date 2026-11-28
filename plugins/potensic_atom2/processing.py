# One registered input of an engine case, processed once with the engine's processing jobs (issue #106).
#
# The engine owns the job identity, the committed completion, the attempts, the replacement of an earlier result
# and the recovery of interrupted executions (cerberus_engine.jobs.processing). This module connects the Atom2
# stages to it, in the order #106 gives:
#
#   1. detection and preparation of the input's READY targets (engine)
#   2. jobs.plan with the settings that change Atom2's results; a completion jobs.lookup finds is given back
#      without parsing, mapping or loading again
#   3. jobs.begin_attempt, then parsing (engine; the records go to pipeline.EngineRecords) and normalization, in
#      a folder of its own when the output folder is already there. The decoders copy the app databases into
#      case.temporary_directory, which the case removes when it is opened again after a killed process
#   4. one transaction on jobs.connection(case), the COMMON DB of the case: jobs.prepare (a completion committed
#      meanwhile is reused, and the runs of an earlier result of the same targets are removed), the load
#      (loading.load_into) and jobs.record; then the commit
#   5. jobs.finish_attempt. The load report is written after the commit; a failure there does not undo it.
#
# COMPLETE when the mapping completed and every run of the input is SUCCEEDED, else PARTIAL, which is not reused.
# Runs the Atom2 loader wrote before this flow carry no processing metadata: they are neither adopted nor removed,
# and an input that has them is refused (ATOM2_LEGACY_RUNS) instead of being loaded a second time; so is an input
# whose earlier result covers other targets (ATOM2_SCOPE_CHANGED). Process it into a new case instead.
import importlib
import inspect
import json
import uuid
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path

from .loading import LoadFailed, load_into, parse_runs_from_evidence, write_report
from .loading.rules import COMMON_SCHEMA, LOAD_VERSION
from .mapping.rules import MAPPING_VERSION
from .normalization.normalizer import Run as NormalizationRun
from .normalization.rules import NORMALIZATION_VERSION
from .normalization.runner import normalize_file
from .parsing import PARSER_VERSION, PLUGIN_ID
from .pipeline import EngineRecords


class ProcessingRefused(Exception):
    """An input this flow does not process, with the reason as a code."""

    def __init__(self, code, message, **detail):
        super().__init__(message)
        self.code, self.detail = code, detail


class ProcessingCancelled(Exception):
    pass


def settings():
    """What changes the results of this plugin for the same targets: the versions and the rules of its stages.
    Output folders, run ids and attempts are left out (the parser configuration is part of jobs.plan)."""
    return {'plugin': PLUGIN_ID, 'parser_version': PARSER_VERSION, 'mapping_version': MAPPING_VERSION,
            'normalization_version': NORMALIZATION_VERSION,
            'normalization_config_hash': NormalizationRun(None, None).config_hash,
            'load_version': LOAD_VERSION, 'common_schema': COMMON_SCHEMA}


def _earlier_runs(db, job, input_source_id):
    """Refuse an input whose Atom2 runs in the COMMON DB jobs.prepare would neither reuse nor replace."""
    rows = db.execute('select common_run_id, source_manifest_json from common_run '
                      'where plugin_id = ? and source_input_ref = ?', (PLUGIN_ID, input_source_id.bytes)).fetchall()
    legacy, other = [], []
    for run_id, text in rows:
        metadata = json.loads(text).get('processing_job')
        if metadata is None:
            legacy.append(run_id)
        elif metadata.get('scope_key') != job['scope_key']:
            other.append(run_id)
    if legacy:
        raise ProcessingRefused('ATOM2_LEGACY_RUNS', 'the COMMON DB holds runs of this input loaded before the '
                                'processing jobs; they are neither adopted nor removed, process the input into a '
                                'new case', common_runs=len(legacy))
    if other:
        raise ProcessingRefused('ATOM2_SCOPE_CHANGED', 'an earlier result of this input covers other targets; '
                                'loading these would hold some records twice', common_runs=len(other))


def _prepare(case, input_source_id, registry):
    from cerberus_engine.detection.service import detect_and_prepare_inputs
    from cerberus_engine.parsing.handoff import available_profiles
    from cerberus_engine.parsing.runner import ParserRunner
    from cerberus_engine.plugin_runtime.detection import parser_profiles

    runner = ParserRunner(registry)
    profiles = available_profiles(registry, runner=runner)
    ((detection, prepared),) = detect_and_prepare_inputs(
        case, (input_source_id,), parser_profiles=parser_profiles(registry, profiles), available_profiles=profiles)
    return runner, detection, prepared


@contextmanager
def _snapshots_in(registry, folder):
    """The decoders of the registry copy the app databases into folder. The engine loads plugin.py as a package of
    its own, so the parsing.common its decoders use is another module than the one of this package."""
    modules = {importlib.import_module('.parsing.common', inspect.getmodule(extraction.file_decoder).__package__)
               for spec in registry.available() if spec.plugin_id == PLUGIN_ID for extraction in spec.extractions}
    with ExitStack() as stack:
        for module in modules:
            stack.enter_context(module.snapshots_in(folder))
        yield


def _result(detection, prepared, job, **more):
    return {'detection': detection, 'prepared_targets': len(prepared.targets) if prepared else 0,
            'job_key': job['job_key'] if job else None, 'reused': False, **more}


def process_input(case, input_source_id, registry, out_dir, *, run_id=None, cancel=None):
    """Runs one registered input of the open case through the engine's parser and this plugin's stages once.

    input_source_id: the input in the case's Evidence. registry: the engine's PluginRegistry with this plugin loaded.
    out_dir: where the mapped and the final JSONL and the load report go; a folder that is already there gets the
    attempt in attempts/<uuid> under it. Returns the detection, the job key, whether a committed result was reused,
    the mapped and the final manifest and the load report (or, when reused, the committed result).
    """
    case.require_open()
    with case.execution_context():
        return _process(case, uuid.UUID(str(input_source_id)), registry, Path(out_dir), run_id, cancel)


def _process(case, input_source_id, registry, out_dir, run_id, cancel):
    from cerberus_engine.jobs import processing as jobs

    runner, detection, prepared = _prepare(case, input_source_id, registry)
    if prepared is None:
        return _result(detection, None, None, state=None)
    job = jobs.plan(case, (prepared,), registry, settings())
    prior = jobs.lookup(case, job)
    if prior is not None:
        return _result(detection, prepared, job, state='COMPLETE', reused=True, committed=prior)
    with closing(jobs.connection(case)) as db:
        _earlier_runs(db, job, input_source_id)
    if out_dir.exists():
        out_dir = out_dir / 'attempts' / str(uuid.uuid4())
    job['execution_id'] = jobs.begin_attempt(case, job)
    try:
        return _execute(case, prepared, registry, runner, out_dir, run_id or str(input_source_id), cancel, job,
                        detection)
    except BaseException as error:
        jobs.finish_attempt(case, job, 'CANCELLED' if cancel is not None and cancel.is_set() else 'FAILED',
                            {'error_type': type(error).__name__})
        raise


def _execute(case, prepared, registry, runner, out_dir, run_id, cancel, job, detection):
    import sqlite3

    from cerberus_engine.jobs import processing as jobs
    from cerberus_engine.parsing.handoff import run_prepared_input

    evidence = sqlite3.connect(f'file:{Path(prepared.database_path).as_posix()}?mode=ro', uri=True)
    try:
        sink = EngineRecords(evidence, out_dir, run_id)
        # The copies of the app databases go to a folder of the case's workspace recovery (issue #122).
        with case.temporary_directory(case.workspace_root) as scratch, _snapshots_in(registry, scratch):
            targets = run_prepared_input(prepared, registry, sink.consume, runner=runner, cancel=cancel)
        mapped = sink.close()
        if cancel is not None and cancel.is_set():
            raise ProcessingCancelled('processing was cancelled during parsing')
        final = normalize_file(out_dir / f'{run_id}.mapped.manifest.json', out_dir, f'{run_id}.norm')
        parse_runs = parse_runs_from_evidence(evidence)
    finally:
        evidence.close()
    manifest = out_dir / f'{run_id}.norm.normalized.manifest.json'
    with closing(jobs.connection(case)) as db:
        db.row_factory, db.isolation_level = None, None
        db.execute('BEGIN IMMEDIATE')
        try:
            prior = jobs.prepare(db, job)
            if prior is not None:           # committed by another execution meanwhile
                db.execute('COMMIT')
                jobs.finish_attempt(case, job, 'REUSED')
                return _result(detection, prepared, job, state='COMPLETE', reused=True, committed=prior)
            _earlier_runs(db, job, prepared.input_source_id)
            report = load_into(db, manifest, parse_runs)
            run_ids = [entry['common_run_id'] for entry in report['runs']]
            if not run_ids:
                raise LoadFailed('STORE_WRITE_FAILED', 'no target of the input was parsed; nothing to load')
            complete = mapped['status'] == 'completed' and all(e['run_status'] == 'SUCCEEDED' for e in report['runs'])
            state = 'COMPLETE' if complete else 'PARTIAL'
            records = sum(db.execute('select count(*) from source_record where common_run_id = ?',
                                     (run,)).fetchone()[0] for run in run_ids)
            payload = {'common_runs': len(run_ids), 'source_records': records, 'publication_id': job['execution_id'],
                       'input_source_id': str(prepared.input_source_id),
                       'run_status_counts': report['run_status_counts'],
                       'artifacts': {'root': str(out_dir), 'mapped_manifest': f'{run_id}.mapped.manifest.json',
                                     'final_manifest': manifest.name,
                                     'load_report': f'{report["normalization"]["run_id"]}.common_load.json'}}
            jobs.record(db, job, state, payload, run_ids, execution_id=job['execution_id'])
            db.execute('COMMIT')
        except BaseException as error:
            if db.in_transaction:
                db.execute('ROLLBACK')
            if isinstance(error, sqlite3.Error):
                raise LoadFailed('STORE_WRITE_FAILED', f'COMMON DB: {type(error).__name__}: {error}') from error
            raise
    jobs.finish_attempt(case, job, state)
    diagnostics = []
    try:
        write_report(report, manifest, out_dir)
    except OSError as error:            # the load is committed; the report is not part of it
        diagnostics.append({'code': 'ATOM2_LOAD_REPORT_WRITE_FAILED', 'detail': str(error)})
    return _result(detection, prepared, job, state=state, targets=targets, mapped=mapped, final=final,
                   load=report, out_dir=str(out_dir), diagnostics=diagnostics)
