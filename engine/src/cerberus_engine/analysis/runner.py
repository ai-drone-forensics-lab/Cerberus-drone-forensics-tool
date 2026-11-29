"""One analysis run: read the COMMON DB, write the analysis result DB.

Steps so far: the run row and the base record rows, step 0 (acquisition condition), step 1 (record time) and
step 2 (position check). Every step reads COMMON columns whose meaning is the same for all aircraft and applies
one rule to all of them; nothing is decided per manufacturer or per plugin.
The rows of a run are written in one transaction. A run that fails keeps its analysis_run row with the status
failed and none of its other rows.
"""

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from . import acquisition as step_acquisition
from . import position as step_position
from . import record_time as step_time
from .common_db import CommonDb, RecordSamples
from .store import add_record, begin_run, finish_run, open_analysis_db, set_acquisition

ENGINE_VERSION = "0.2.0"
RULE_VERSIONS = {
    "acquisition": step_acquisition.RULE_VERSION, "record_time": step_time.RULE_VERSION,
    "position": step_position.RULE_VERSION,
}
NO_SAMPLES = RecordSamples()


@dataclass(frozen=True, slots=True)
class RunSummary:
    analysis_run_id: int
    status: str
    common_runs: int
    records: int
    time_confirmed: int
    time_ambiguous: int
    acquisition: dict
    positions: dict = field(default_factory=dict)       # records by pos_status
    position_ambiguous: int = 0


def run_analysis(
    common_db: Path,
    analysis_db: Path,
    *,
    common_run_ids: list[str] | None = None,
    previous_run_id: int | None = None,
) -> RunSummary:
    """Analyse the COMMON DB at common_db into the analysis DB at analysis_db (created when missing)."""
    with CommonDb(common_db) as common:
        runs = common.select_runs(common_run_ids)
        scope = {
            "inputs": sorted({run.source_input_ref for run in runs}),
            "common_runs": [run.common_run_id for run in runs],
        }
        db = open_analysis_db(Path(analysis_db))
        try:
            run_id = begin_run(
                db, scope=scope, engine_version=ENGINE_VERSION, rule_versions=RULE_VERSIONS,
                common_db_sha256=common.sha256(), previous_run_id=previous_run_id,
            )
            db.execute("BEGIN IMMEDIATE")
            try:
                acquired = step_acquisition.acquisition(common, runs)
                set_acquisition(db, run_id, acquired)

                records = confirmed = ambiguous = position_ambiguous = 0
                statuses: Counter[str] = Counter()
                for run in runs:
                    times, samples = common.record_times(run), common.record_samples(run)
                    frames = common.position_frames(run)
                    for record in common.records(run):
                        source_id = record.source_record_id
                        when = step_time.record_time(times.get(source_id))
                        sample = samples.get(source_id, NO_SAMPLES)
                        position, differs = step_position.check(sample.positions, frames)
                        add_record(
                            db, run_id, source_record_id=source_id, source_type=record.platform,
                            source_order=record.source_sequence, utc_s=when.utc_s, end_utc_s=when.end_utc_s,
                            time_status=when.time_status, position=position,
                        )
                        records += 1
                        confirmed += when.time_status == step_time.CONFIRMED
                        ambiguous += when.ambiguous
                        position_ambiguous += differs
                        if position is not None and position.pos_status is not None:
                            statuses[position.pos_status] += 1

                finish_run(db, run_id, "done")
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                finish_run(db, run_id, "failed")
                raise
            return RunSummary(
                run_id, "done", len(runs), records, confirmed, ambiguous, acquired,
                positions=dict(statuses), position_ambiguous=position_ambiguous,
            )
        finally:
            db.close()
