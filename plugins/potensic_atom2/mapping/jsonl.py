# JSONL files of stages 2 and 3: UTF-8 without BOM, one object per physical line, LF after every line. Records are
# written to <name>.partial, checked on disk and then published under the final name.
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 'cerberus.mapped.v4'


class JsonlWriter:
    def __init__(self, path):
        self.path = Path(path)
        self.partial = self.path.with_name(self.path.name + '.partial')
        self._f = open(self.partial, 'wb')
        self._hash = hashlib.sha256()
        self.count = self.size = 0

    def write(self, obj):
        data = json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8') + b'\n'
        self._f.write(data)
        self._hash.update(data)
        self.count += 1
        self.size += len(data)

    def publish(self):
        """Closes the file, re-reads it and renames it. Returns name, hash, size and record count."""
        self._f.flush()
        os.fsync(self._f.fileno())
        self._f.close()
        digest, count, size = hashlib.sha256(), 0, 0
        with open(self.partial, 'rb') as f:
            for line in f:
                digest.update(line)
                count += 1
                size += len(line)
        if (digest.hexdigest(), count, size) != (self._hash.hexdigest(), self.count, self.size):
            raise OSError(f'{self.partial.name} on disk differs from the records that were written')
        os.replace(self.partial, self.path)
        return {'name': self.path.name, 'sha256': digest.hexdigest(), 'size_bytes': size, 'record_count': count}

    def abandon(self):
        """Closes without publishing; the .partial file stays and is not a valid input."""
        if not self._f.closed:
            self._f.close()


class StageFailed(Exception):
    """An input a stage cannot process as a whole. error() is the common error object of spec 10.1."""
    MODULE = None

    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code, self.message, self.details = code, message, details
        self.occurred_at = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'

    def error(self):
        return {'code': self.code, 'message': self.message, 'module': self.MODULE, 'occurred_at': self.occurred_at,
                'details': self.details}


def _no_duplicates(pairs):
    d = dict(pairs)
    if len(d) != len(pairs):
        raise ValueError('duplicate key in JSON object')
    return d


def _reject(name):
    raise ValueError(f'{name} is not valid JSON')


def read_json(path, name, failed):
    """A manifest. failed: the StageFailed class of the stage that reads it."""
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f, object_pairs_hook=_no_duplicates)
    except FileNotFoundError:
        raise failed('INPUT_NOT_FOUND', f'{name} not found', path=str(path)) from None
    except (OSError, ValueError) as ex:
        raise failed('INPUT_READ_FAILED', f'{name} cannot be read: {ex}', path=str(path)) from None


def read_lines(path, name, failed):
    """(line number, raw bytes, object) for each physical line; stops the run on a line that is not one object."""
    try:
        f = open(path, 'rb')
    except FileNotFoundError:
        raise failed('INPUT_NOT_FOUND', f'{name} not found', path=str(path)) from None
    with f:
        for number, raw in enumerate(f, 1):
            try:
                if not raw.endswith(b'\n') or raw.endswith(b'\r\n') or not raw.strip():
                    raise ValueError('line is empty, cut short or does not end with LF')
                d = json.loads(raw.decode('utf-8'), object_pairs_hook=_no_duplicates, parse_constant=_reject)
                if not isinstance(d, dict):
                    raise ValueError('line is not a JSON object')
            except ValueError as ex:
                raise failed('UNSUPPORTED_FORMAT', f'{name} line {number}: {ex}', path=str(path),
                             line=number) from None
            yield number, raw, d


def target_ranges(manifest):
    """[(first record_seq, last record_seq, target entry)] of a mapped manifest, in file order."""
    return sorted(((t['record_seq_first'], t['record_seq_last'], t) for t in manifest['targets'] if t.get('records')),
                  key=lambda r: r[0])


def write_json_atomic(path, obj):
    path = Path(path)
    tmp = path.with_name(path.name + '.partial')
    with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
        f.write('\n')
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
