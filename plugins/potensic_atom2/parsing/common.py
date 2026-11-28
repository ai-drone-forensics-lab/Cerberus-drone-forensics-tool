# Readers shared by the Atom2 profiles until the common readers of the engine are available.
import os
import re
import shutil
import sqlite3
import struct
import tempfile
from contextlib import contextmanager
from contextvars import ContextVar

from .record import UNSUPPORTED


class FileRejected(Exception):
    """The file cannot be split into records; the whole input stops (spec 6.3, 파싱 단계 8번)."""

    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code, self.details = code, details


def lines(data):
    """LF-only split with (1-based line number, start byte, line bytes). A lone CR stays in the line."""
    pos = 0
    for n, line in enumerate(data.split(b'\n'), 1):
        yield n, pos, line
        pos += len(line) + 1


def blen(text):
    return len(text.encode('utf-8', 'surrogateescape'))


def span(text, base, start, end):
    """File byte range of text[start:end] when text starts at byte offset base."""
    s = base + blen(text[:start])
    return s, s + blen(text[start:end])


def decode(data, what):
    """Strict UTF-8 for structured text (XML, YAML, JSON) whose records cannot be found otherwise."""
    try:
        return data.decode('utf-8')
    except UnicodeDecodeError as ex:
        raise FileRejected(UNSUPPORTED, f'{what} is not UTF-8: {ex}') from None


def text_line(raw):
    """Line text for line-based files: bytes that are not UTF-8 stay as surrogates, so record boundaries and byte
    offsets survive and only the values touching them become read errors (RawRecord.add)."""
    return raw.decode('utf-8', 'surrogateescape')


# Upper bounds for one record (파싱 단계 9번); an input that exceeds them stops instead of being cut.
MAX_RECORD_CHARS = 1 << 20
MAX_DEPTH = 64


# ---- type / length / payload frames (FlightReplay, FlightLogFiles) ----

def frames(data):
    """Yields (frame_index, offset, type or None, payload or None, truncated)."""
    pos = idx = 0
    while pos < len(data):
        if pos + 3 > len(data):
            yield idx, pos, None, data[pos:], True
            return
        t, n = data[pos], struct.unpack_from('<H', data, pos + 1)[0]
        if pos + 3 + n > len(data):
            yield idx, pos, t, data[pos + 3:], True
            return
        yield idx, pos, t, data[pos + 3:pos + 3 + n], False
        pos += 3 + n
        idx += 1


STRUCT = {'uint8': '<B', 'int8': '<b', 'uint16 LE': '<H', 'int16 LE': '<h', 'uint32 LE': '<I', 'int32 LE': '<i',
          'uint64 LE': '<Q', 'int64 LE': '<q'}


# ---- SQLite main file with its WAL ----

# Folder for the copies sqlite_snapshot makes. processing.process_input sets it to a folder the open case owns
# while the engine parses, so a copy a killed process leaves there is removed when the case is opened again
# (issue #122). Unset, as for a decoder called outside a case, the copies go to the system's temporary folder.
SNAPSHOT_FOLDER = ContextVar('atom2_sqlite_snapshot_folder', default=None)


@contextmanager
def snapshots_in(folder):
    token = SNAPSHOT_FOLDER.set(os.fspath(folder))
    try:
        yield
    finally:
        SNAPSHOT_FOLDER.reset(token)


@contextmanager
def sqlite_snapshot(main, wal=None):
    """Opens a private copy of the database. With a WAL member the copy includes it; without one a WAL-mode
    header is switched to rollback mode so only the main file is read."""
    tmp = tempfile.mkdtemp(prefix='atom2db_', dir=SNAPSHOT_FOLDER.get())
    try:
        path = os.path.join(tmp, 'db')
        data = bytearray(main)
        if wal is None and data[18:20] == b'\x02\x02':
            data[18:20] = b'\x01\x01'
        with open(path, 'wb') as f:
            f.write(data)
        if wal is not None:
            with open(path + '-wal', 'wb') as f:
                f.write(wal)
        con = sqlite3.connect(path)
        try:
            con.execute('pragma query_only = 1')
            con.execute('select count(*) from sqlite_master').fetchone()
        except sqlite3.DatabaseError as ex:
            con.close()
            raise FileRejected(UNSUPPORTED, f'not a readable SQLite database: {ex}') from None
        try:
            yield con
        finally:
            con.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def table_rows(con, table, columns):
    """Declared types and rows (rowid first) of the selected columns that exist."""
    declared = {r[1]: r[2] for r in con.execute(f'pragma table_info("{table}")')}
    present = [c for c in columns if c in declared]
    if not declared:
        return declared, present, []
    sql = 'select rowid' + ''.join(f', "{c}"' for c in present) + f' from "{table}" order by rowid'
    return declared, present, con.execute(sql)


# ---- scalar tokens in app log objects ----

INT = re.compile(r'-?\d+')
FLOAT = re.compile(r'-?\d+\.\d+(?:[eE][+-]?\d+)?|-?\d+[eE][+-]?\d+')


def typed(token):
    """(value_type, value) of an unquoted log token."""
    if token == 'null':
        return 'null', None
    if token in ('NaN', 'Infinity', '-Infinity'):
        return 'float', float(token.replace('Infinity', 'inf'))
    if token in ('true', 'false'):
        return 'bool', token == 'true'
    if INT.fullmatch(token):
        return 'int', int(token)
    if FLOAT.fullmatch(token):
        return 'float', float(token)
    return 'str', token


# ---- Kotlin data class toString() output ----

KEY = re.compile(r'([A-Za-z_]\w*)\s*[=:]\s*')
KEY_AHEAD = re.compile(r'\s+[A-Za-z_]\w*\s*[=:]')
OBJ = re.compile(r'([A-Za-z_][\w$]*)([({])')
NULL_CLICK = re.compile(r'click(?:Select|Middle|Delete)Rect[=:]')   # "targetTypeRect:nullclickSelectRect:null"


class Truncated(Exception):
    pass


class TooDeep(Exception):
    pass


def parse_object(s, i, depth=0):
    """Parses the object whose opening bracket is s[i]. Returns (items, end) where s[end - 1] closes it.

    items: list of (key, node); node is ('obj', items) / ('list', [node]) / ('scalar', token, start, end).
    """
    if depth > MAX_DEPTH:
        raise TooDeep(f'objects nested deeper than {MAX_DEPTH}')
    close = ')' if s[i] == '(' else '}'
    items, j = _items(s, i + 1, close, depth)
    return items, j + 1


def _items(s, j, close, depth=0):
    items = []
    while True:
        while j < len(s) and s[j] in ' ,\n':
            j += 1
        if j >= len(s):
            raise Truncated('object not closed')
        if s[j] == close:
            return items, j
        key = None
        if close != ']':
            m = KEY.match(s, j)
            if m:
                key, j = m.group(1), m.end()
        node, j = _value(s, j, close, depth)
        items.append((key, node))


def _value(s, j, close, depth=0):
    m = OBJ.match(s, j)
    if m:
        items, k = parse_object(s, m.end() - 1, depth + 1)
        return ('obj', items), k
    if j < len(s) and s[j] == '[':
        if depth + 1 > MAX_DEPTH:
            raise TooDeep(f'objects nested deeper than {MAX_DEPTH}')
        items, k = _items(s, j + 1, ']', depth + 1)
        return ('list', [n for _, n in items]), k + 1
    start = j
    while j < len(s):
        c = s[j]
        if c == ',' or c == close or c == '\n':
            break
        if c == ' ' and KEY_AHEAD.match(s, j):
            break
        if j == start + 4 and s.startswith('null', start) and NULL_CLICK.match(s, j):
            break
        j += 1
    end = j
    while end > start and s[end - 1] == ' ':
        end -= 1
    return ('scalar', s[start:end], start, end), j


def leaves(items, path):
    """Yields (path, token, start, end, parent_ref, array_index) for every scalar and empty list."""
    for key, node in items:
        p = f'{path}.{key}' if key else path
        yield from _leaves(node, p, None, None)


def _leaves(node, path, parent, index):
    kind = node[0]
    if kind == 'scalar':
        yield path, node[1], node[2], node[3], parent, index
    elif kind == 'obj':
        for key, child in node[1]:
            yield from _leaves(child, f'{path}.{key}' if key else path, parent, index)
    else:
        if not node[1]:
            yield path, None, None, None, parent, index   # empty list
        for i, child in enumerate(node[1]):
            yield from _leaves(child, f'{path}[]', path, i)
