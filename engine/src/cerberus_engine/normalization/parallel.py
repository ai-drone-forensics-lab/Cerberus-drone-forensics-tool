"""Private, ordered HOVER workers using globally verified evidence and sessions."""
from collections import Counter, defaultdict
from copy import deepcopy
import gc
import hashlib
import json
from types import CodeType
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading

CHUNK_RECORDS = 8192
_FORMAT = 'cerberus.private-normalization-worker.v1'


class Plan:
    def __init__(self):
        self.chunks, self.ids = [], []
        self.hashes = None

    def add(self, row, raw, source_raw, mapped_offset, source_offset):
        seq = len(self.ids)
        if seq % CHUNK_RECORDS == 0:
            self.chunks.append({'index':len(self.chunks), 'first':seq, 'last':seq,
                'mapped_offset':mapped_offset, 'source_offset':source_offset})
            self.hashes = [hashlib.sha256(), hashlib.sha256()]
        self.ids.append(row['record_ref']['record_id'])
        for digest, value in zip(self.hashes, (raw, source_raw)):
            digest.update(value)
        self.chunks[-1].update(last=seq+1, mapped_sha256=self.hashes[0].hexdigest(),
                                source_sha256=self.hashes[1].hexdigest())


def _code_signature():
    from . import bundle, models, routing, runtime, validation
    from plugins.hover_x1_pro.normalization import rules_for
    functions = (bundle._bytes, bundle._line, bundle._json, bundle._unique, bundle._check_pair,
        models.RoutedRecord.__post_init__, routing.CommonRecordRouter.route,
        runtime.Normalizer._convert, validation._validate_routed_record, rules_for)
    def constant(value):
        if isinstance(value, CodeType):
            return stable(value)
        if isinstance(value, tuple):
            return ["tuple", [constant(item) for item in value]]
        if isinstance(value, frozenset):
            return ["frozenset", sorted((constant(item) for item in value), key=repr)]
        return [type(value).__name__, repr(value)]

    def stable(code):
        # Source paths and marshal reference sharing differ across interpreters.
        constants = [constant(value) for value in code.co_consts]
        return [code.co_code.hex(), constants, code.co_names, code.co_varnames,
                code.co_freevars, code.co_cellvars, code.co_argcount,
                code.co_posonlyargcount, code.co_kwonlyargcount, code.co_flags,
                code.co_exceptiontable.hex()]
    payload = json.dumps([stable(fn.__code__) for fn in functions], ensure_ascii=True)
    return hashlib.sha256(payload.encode('ascii')).hexdigest()


def _file_signatures():
    from .bundle import _file_digest
    from plugins.hover_x1_pro import normalization
    paths = list(Path(__file__).parent.glob('*.py')) + list(Path(normalization.__file__).parent.glob('*.py'))
    return {str(path.resolve()):_file_digest(path) for path in paths}


def _chunk_paths(root, index):
    return root/f'chunk-{index:06d}.normalized', root/f'chunk-{index:06d}.projection'


class _DiskSpool:
    """Use the existing spool encoder/digest without a second temporary copy."""
    def __init__(self, path):
        self.stream = path.open('xb')
        self.digest, self.count, self.sealed = hashlib.sha256(), 0, False

    def append(self, value):
        from .bundle import _VerifiedSpool
        _VerifiedSpool.append(self, value)


class _Sessions:
    def __init__(self, definitions):
        self.definitions, self.indices = definitions, {}

    def resolve(self, row):
        index = self.indices[row['record_ref']['record_id']]
        return None if index < 0 else deepcopy(self.definitions[index])


class ChunkSpool:
    def __init__(self, holder, parent):
        self.holder, self.parent = holder, parent.resolve()
        self.receipts, self.count = [], 0

    def replay(self):
        from .bundle import _require, _line, _sibling
        for path, expected_hash, expected_size, expected_count in self.receipts:
            _sibling(path.parent.resolve(), path.name)
            digest, count, size = hashlib.sha256(), 0, 0
            with path.open('rb') as stream:
                for raw in stream:
                    digest.update(raw); count += 1; size += len(raw)
                    yield _line(raw)
            _require(digest.hexdigest() == expected_hash and size == expected_size and count == expected_count,
                     'A verified worker projection changed or lost records')

    def close(self):
        from .bundle import _require
        # Never recursively clean an unverified computed directory on Windows.
        _require(Path(self.holder.name).resolve().parent == self.parent,
                 'Worker cleanup escaped its owned output directory')
        self.holder.cleanup()


def _export(router, plan, root, manifest_path):
    from .bundle import _bytes, _require, _file_digest
    from plugins.hover_x1_pro.sessions import HoverSessionResolver
    resolver = router._normalizer._sessions
    _require(resolver is not None and resolver._sealed
             and resolver.resolve.__func__.__code__ == HoverSessionResolver.resolve.__code__,
             'Parallel generation requires complete built-in HOVER session assignments')
    definitions, by_value = [], {}
    index_path = root/'sessions.jsonl'
    chunks = iter(plan.chunks)
    chunk = next(chunks, None)
    with index_path.open('xb') as stream:
        digest = None
        for seq, record_id in enumerate(plan.ids):
            if seq == chunk['first']:
                chunk['session_offset'] = stream.tell()
                digest = hashlib.sha256()
            value = resolver._assignments.get(record_id)
            if value is None:
                index = -1
            else:
                encoded = _bytes(value)
                index = by_value.get(encoded)
                if index is None:
                    index = len(definitions); by_value[encoded] = index; definitions.append(value)
            raw = _bytes({'record_id':record_id, 'definition':index})
            stream.write(raw); digest.update(raw)
            if seq+1 == chunk['last']:
                chunk['session_sha256'] = digest.hexdigest()
                chunk = next(chunks, None)
        stream.flush(); os.fsync(stream.fileno())
    snapshot = {'format':_FORMAT, 'run_id':router.run_id, 'version':router.version,
        'config':router.config, 'config_hash':router.config_hash,
        'evidence':list(router.context.evidence.values()), 'sessions':definitions,
        'mapped_manifest':str(Path(manifest_path).absolute()),
        'code_signature':_code_signature(), 'file_signatures':_file_signatures()}
    path = root/'context.json'
    with path.open('xb') as stream:
        stream.write(_bytes(snapshot)); stream.flush(); os.fsync(stream.fileno())
    digest = _file_digest(path)
    # Workers receive compact immutable source-session definitions, not a copy of
    # the entire mutable resolver graph. The parent will not route rows again.
    resolver._assignments.clear(); resolver._seen.clear()
    router.context.evidence.clear()
    plan.ids.clear()
    del snapshot, definitions, by_value
    gc.collect()
    return path, digest


def _merge_chunk(receipt, task, root, output, written, generation, spool, cancel):
    from .bundle import _require, _cancelled, _sibling
    from cerberus_engine.mapping.records import canonical
    for key in ('index', 'first', 'last', 'mapped_sha256', 'source_sha256', 'session_sha256'):
        _require(receipt[key] == task[key], 'A worker result belongs to another input range')
    expected = task['last']-task['first']
    _require(receipt['count'] == expected, 'A worker changed its assigned record count')
    norm, projection = _chunk_paths(root, task['index'])
    _sibling(root.resolve(), norm.name); _sibling(root.resolve(), projection.name)
    digest, size, count = hashlib.sha256(), 0, 0
    with norm.open('rb') as stream:
        for raw in iter(lambda:stream.read(1024*1024), b''):
            _cancelled(cancel)
            digest.update(raw); written.update(raw); output.write(raw)
            size += len(raw); count += raw.count(b'\n')
    _require(digest.hexdigest() == receipt['normalized_sha256']
             and size == receipt['normalized_size'] and count == expected,
             'A normalized worker chunk changed or lost records')
    _require(projection.stat().st_size == receipt['projection_size'], 'A worker projection changed size')
    for key, value in receipt['common_bases'].items():
        _require(key not in generation.bases or generation.bases[key] == value,
                 'A Common basis has conflicting definitions')
        generation.bases[key] = value
    for key, value in receipt['normalized_bases'].items():
        previous = generation.normalized_bases.get(key)
        _require(previous is None or canonical(previous) == canonical(value),
                 'A basis reference has conflicting definitions')
        generation.normalized_bases[key] = value
    generation.status.update(receipt['status']); generation.issues.update(receipt['issues'])
    generation.observations.update(receipt['observations'])
    for column, counts in receipt['columns'].items():
        generation.columns[column].update(counts)
    spool.receipts.append((projection, receipt['projection_sha256'], receipt['projection_size'], expected))
    spool.count += expected
    norm.unlink()
    return size


def _stop(process):
    if process.poll() is not None:
        return
    if os.name == 'nt':
        # The Windows venv launcher has a child interpreter; stop only this
        # owned process tree, never unrelated engine or user processes.
        subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill(); process.wait()


def generate(router, plan, manifest_path, manifest_bytes, mapped, source_path,
             directory, output, written, generation, workers, cancel):
    from .bundle import _require, _cancelled, _bytes, _file_digest
    holder = tempfile.TemporaryDirectory(prefix='.normalization-workers-', dir=directory)
    root = Path(holder.name).resolve()
    spool = ChunkSpool(holder, Path(directory))
    processes, threads, logs = [], [], []
    success = False
    try:
        snapshot, snapshot_hash = _export(router, plan, root, manifest_path)
        messages = queue.Queue()
        workers = min(workers, len(plan.chunks))
        env = dict(os.environ, PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
        env['PYTHONPATH'] = os.pathsep.join((str(Path(__file__).resolve().parents[2]),
            str(Path(__file__).resolve().parents[4]), env.get('PYTHONPATH', '')))
        def reader(index, process):
            try:
                for raw in process.stdout:
                    messages.put((index, json.loads(raw)))
                messages.put((index, {'exit':process.wait()}))
            except BaseException as error:
                messages.put((index, {'error':str(error)}))
        for index in range(workers):
            task_path = root/f'tasks-{index}.json'
            task_path.write_bytes(_bytes({'format':_FORMAT, 'tasks':plan.chunks[index::workers],
                'snapshot_sha256':snapshot_hash, 'mapped':str(mapped), 'sources':str(source_path)}))
            stderr = (root/f'worker-{index}.stderr').open('wb'); logs.append(stderr)
            process = subprocess.Popen([sys.executable, '-B', '-m',
                'cerberus_engine.normalization.parallel', str(task_path), str(snapshot), snapshot_hash],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr, text=True,
                encoding='utf8', env=env, creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
            processes.append(process)
            thread = threading.Thread(target=reader, args=(index,process), daemon=True)
            thread.start(); threads.append(thread)
        pending, next_index, size = {}, 0, 0
        generation.spool = spool
        while next_index < len(plan.chunks):
            _cancelled(cancel)
            try:
                owner, message = messages.get(timeout=.2)
            except queue.Empty:
                continue
            _require('error' not in message, 'Normalization worker failed: '+str(message.get('error', '')))
            if 'exit' in message:
                _require(message['exit'] == 0, 'Normalization worker exited unsuccessfully')
                _require(all(task['index'] < next_index or task['index'] in pending
                             for task in plan.chunks[owner::workers]), 'Normalization worker lost a result')
                continue
            index = message.get('index')
            _require(type(index) is int and index % workers == owner and index >= next_index
                     and index not in pending, 'A worker returned a duplicate or foreign chunk')
            pending[index] = (owner, message)
            while next_index in pending:
                owner, receipt = pending.pop(next_index)
                size += _merge_chunk(receipt, plan.chunks[next_index], root, output,
                                      written, generation, spool, cancel)
                processes[owner].stdin.write('next\n'); processes[owner].stdin.flush()
                next_index += 1
        for process in processes:
            _require(process.wait(timeout=30) == 0, 'Normalization worker exited unsuccessfully')
        _require(Path(manifest_path).read_bytes() == manifest_bytes, 'The mapped manifest changed during workers')
        _require(_file_digest(snapshot) == snapshot_hash, 'Worker context changed during generation')
        sealed = json.loads(snapshot.read_bytes())
        _require(_code_signature() == sealed['code_signature'] and _file_signatures() == sealed['file_signatures'],
                 'Normalization code changed during workers')
        success = True
        return size, spool.count
    finally:
        for process in processes:
            _stop(process)
        for thread in threads:
            thread.join(timeout=5)
        for process in processes:
            process.stdin.close(); process.stdout.close()
        for log in logs:
            log.close()
        if not success:
            spool.close()


def worker(task_path, snapshot_path, expected_hash):
    from . import bundle
    from .routing import CommonRecordRouter
    from .handoff import _Generation
    from cerberus_engine.mapping.records import canonical
    from plugins.hover_x1_pro.normalization import rules_for
    root = snapshot_path.parent.resolve()
    bundle._require(bundle._file_digest(snapshot_path) == expected_hash, 'Worker context changed')
    snapshot = bundle._json(snapshot_path.read_bytes())
    bundle._require(snapshot['format'] == _FORMAT and snapshot['code_signature'] == _code_signature(),
                    'Worker code differs from its verified parent')
    bundle._require(snapshot['file_signatures'] == _file_signatures(), 'Worker source files changed')
    tasks = bundle._json(task_path.read_bytes())
    bundle._require(tasks['format'] == _FORMAT and tasks['snapshot_sha256'] == expected_hash,
                    'Worker tasks refer to another context')
    manifest_path = Path(snapshot['mapped_manifest'])
    manifest = bundle._json(manifest_path.read_bytes())
    targets = bundle._targets(manifest)
    router = CommonRecordRouter(rules_for, run_id=snapshot['run_id'],
        version=snapshot['version'], config=snapshot['config'])
    for row, source in snapshot['evidence']:
        router.context.register_evidence(row, source)
    router.context.seal_evidence()
    sessions = _Sessions(snapshot['sessions'])
    router._normalizer._sessions = sessions
    for task in tasks['tasks']:
        norm, projection = _chunk_paths(root, task['index'])
        spool = _DiskSpool(projection)
        state = _Generation(spool)
        digest, size = hashlib.sha256(), 0
        inputs = [hashlib.sha256(), hashlib.sha256(), hashlib.sha256()]
        count = task['last']-task['first']
        try:
            with Path(tasks['mapped']).open('rb') as data, Path(tasks['sources']).open('rb') as sources, \
                    (root/'sessions.jsonl').open('rb') as assignments, norm.open('xb') as output:
                data.seek(task['mapped_offset']); sources.seek(task['source_offset'])
                assignments.seek(task['session_offset'])
                session_lines = [assignments.readline() for _ in range(count)]
                sessions.indices = {}
                for raw in session_lines:
                    inputs[2].update(raw)
                    assignment = bundle._line(raw)
                    sessions.indices[assignment['record_id']] = assignment['definition']
                bundle._require(len(sessions.indices) == count, 'Worker sessions lost or duplicated records')
                for seq in range(task['first'], task['last']):
                    raw, source_raw = data.readline(), sources.readline()
                    inputs[0].update(raw); inputs[1].update(source_raw)
                    row, source = bundle._line(raw), bundle._line(source_raw)
                    target = bundle._check_pair(row, source, manifest, targets, seq)
                    original = canonical(row)
                    routed = router.route(row, source_ref=bundle._source_ref(row,source),
                                          target_status=bundle._target_status(target))
                    result = routed.row
                    bundle._require(canonical({**result,'normalization':None}) == original,
                                    'A worker changed the original mapped record')
                    payload = bundle._bytes(result)
                    state.append(result,source,routed,payload)
                    output.write(payload); digest.update(payload); size += len(payload)
                output.flush(); os.fsync(output.fileno())
            for key, actual in zip(('mapped_sha256','source_sha256','session_sha256'), inputs):
                bundle._require(task[key] == actual.hexdigest(), 'Worker input changed from its verified range')
            spool.stream.flush(); os.fsync(spool.stream.fileno())
            receipt = {**{key:task[key] for key in ('index','first','last','mapped_sha256','source_sha256','session_sha256')},
                'count':count, 'normalized_sha256':digest.hexdigest(), 'normalized_size':size,
                'projection_sha256':spool.digest.hexdigest(), 'projection_size':spool.stream.tell(),
                'common_bases':state.bases, 'normalized_bases':state.normalized_bases,
                'status':dict(state.status), 'issues':dict(state.issues), 'observations':dict(state.observations),
                'columns':{key:dict(value) for key,value in state.columns.items()}}
        finally:
            spool.stream.close()
        print(json.dumps(receipt,ensure_ascii=True,separators=(',',':')),flush=True)
        bundle._require(sys.stdin.readline() == 'next\n', 'Worker cancelled before its next range')


if __name__ == '__main__':
    try:
        worker(Path(sys.argv[1]),Path(sys.argv[2]),sys.argv[3])
    except BaseException as error:
        print(json.dumps({'error':type(error).__name__+': '+str(error)},ensure_ascii=True),flush=True)
        raise
