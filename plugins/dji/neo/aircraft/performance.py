"""Pipeline wall times; output is diagnostic, never a second data handoff."""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from pathlib import Path
from time import perf_counter
from plugins.dji.common_loading import _write_report

_CURRENT = ContextVar('neo_pipeline_timing', default=None)


def record_pipeline_timing(function):
    @wraps(function)
    def measured(*args, **kwargs):
        path=Path(kwargs['jsonl_path']).with_suffix('.pipeline-timing.json')
        if path.resolve()==Path(kwargs['common_db_path']).resolve():
            raise ValueError('Pipeline timing output overlaps Common database')
        report={'schema_version':'cerberus.dji_pipeline_timing.v1','status':'failed','seconds':{}}
        token=_CURRENT.set(report)
        start=perf_counter()
        try:
            result=function(*args,**kwargs)
            report.update(status='completed',source_records=result)
            return result
        finally:
            report['elapsed_s']=perf_counter()-start
            _CURRENT.reset(token)
            _write_report(path,report)
    return measured


@contextmanager
def stage(name):
    start=perf_counter()
    try:
        yield
    finally:
        current=_CURRENT.get()
        if current is not None:
            current['seconds'][name]=current['seconds'].get(name,0)+perf_counter()-start
