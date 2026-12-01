"""DJI load instrumentation and batch-scoped integrity checks (no DDL changes)."""
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
import json
import logging
import os
from pathlib import Path
import sqlite3
import tempfile
from time import perf_counter


_BATCH = ContextVar('dji_common_load_batch', default=None)
_METRICS = ContextVar('dji_common_load_metrics', default=None)


def _write_report(path, data):
    """Diagnostics must never turn a committed load into a reported failure."""
    temporary = None
    try:
        path = Path(path)
        if path.exists():
            try:
                previous = (json.loads(path.read_text(encoding='utf-8'))
                            if path.stat().st_size <= 1024*1024 else None)
            except (OSError, ValueError):
                previous = None
            if (not isinstance(previous,dict) or
                    previous.get('schema_version') != data.get('schema_version')):
                logging.getLogger(__name__).warning('Refusing to overwrite non-timing file: %s', path)
                return
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix='.'+path.name, dir=path.parent)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
        os.replace(temporary, path)
    except OSError:
        logging.getLogger(__name__).warning('Could not write DJI timing report: %s', path)
    finally:
        try:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)
        except OSError:
            logging.getLogger(__name__).warning('Could not remove DJI timing temporary: %s', temporary)


def load_metrics(function):
    @wraps(function)
    def measured(*args, **kwargs):
        path = Path(args[0] if args else kwargs['jsonl_path'])
        report_path = kwargs.get('timing_path') or path.with_suffix('.load-timing.json')
        database = args[1] if len(args)>1 else kwargs.get('db_path')
        protected = {path.resolve()}
        if database is not None:
            protected.add(Path(database).resolve())
        if Path(report_path).resolve() in protected:
            raise ValueError('Timing output overlaps JSONL or Common database')
        metrics = {'schema_version':'cerberus.dji_load_timing.v1',
                   'seconds':{}, 'calls':{}, 'status':'failed', 'committed':False}
        token = _METRICS.set(metrics)
        started = perf_counter()
        try:
            result = function(*args, **kwargs)
            metrics.update(status='completed', source_records=result)
            return result
        except BaseException as exc:
            metrics['error_type'] = type(exc).__name__
            raise
        finally:
            metrics['elapsed_s'] = perf_counter()-started
            _METRICS.reset(token)
            _write_report(report_path, metrics)
    return measured


@contextmanager
def phase(name):
    metrics = _METRICS.get()
    start = perf_counter()
    try:
        yield
    finally:
        if metrics is not None:
            metrics['seconds'][name] = metrics['seconds'].get(name,0)+perf_counter()-start
            metrics['calls'][name] = metrics['calls'].get(name,0)+1


class LoadConnection(sqlite3.Connection):
    """Bound parameters are never included in timings or logs."""
    def execute(self, sql, parameters=()):
        label = 'sql.' + ' '.join(sql.split())[:100]
        with phase(label):
            return super().execute(sql, parameters)

    def commit(self):
        with phase('commit'):
            result = super().commit()
        if _METRICS.get() is not None:
            _METRICS.get()['committed'] = True
        return result


def check_foreign_keys(connection):
    with phase('foreign_key_check'):
        violations = connection.execute('PRAGMA foreign_key_check').fetchmany(3)
    if violations:
        raise ValueError(f'COMMON DB foreign key violations: {violations}')


@dataclass
class _Batch:
    path: Path
    checks: list = field(default_factory=list)
    loads: int = 0

    def check(self, label):
        if not self.path.exists():
            return
        start = perf_counter()
        with closing(sqlite3.connect(self.path.as_uri()+'?mode=ro',uri=True)) as db:
            db.execute('PRAGMA query_only=ON')
            check_foreign_keys(db)
        self.checks.append({'stage':label,'seconds':perf_counter()-start})


def defer_full_check(path):
    batch = _BATCH.get()
    if batch is None or batch.path != Path(path).resolve():
        return False
    batch.loads += 1
    return True


@contextmanager
def common_load_batch(path, *, report_path):
    """Validate existing data once, retain FK-enforced commits, check the final DB.

    This changes no target's transaction boundary. Direct loaders still perform
    their full check. No batch state survives exceptions or crosses DB paths.
    """
    path = Path(path).resolve()
    if Path(report_path).resolve() == path:
        raise ValueError('Batch timing output overlaps Common database')
    parent = _BATCH.get()
    if parent is not None and parent.path == path:
        yield
        return
    batch = _Batch(path)
    start = perf_counter()
    token = None
    status = 'failed'
    try:
        batch.check('before_batch')
        token = _BATCH.set(batch)
        try:
            yield
        except BaseException:
            # Preserve the original failure; previous committed targets survive.
            # The failed target rolls back through its existing loader contract.
            raise
        else:
            if batch.loads:
                batch.check('after_batch')
            status = 'completed'
    finally:
        if token is not None:
            _BATCH.reset(token)
        _write_report(report_path, {'schema_version':'cerberus.dji_batch_timing.v1',
            'status':status,'loads':batch.loads,'checks':batch.checks,
            'elapsed_s':perf_counter()-start})
