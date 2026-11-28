# Builds ParsingTarget objects from an Evidence DB and runs the profile parser for one target.
import json
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .common import FileRejected
from .fat import Fat32
from .profiles import PROFILES
from .record import READ_FAILED, finish

MODULE = 'potensic_atom2.parsing'


@dataclass(frozen=True)
class Member:
    role: str
    file_entry_id: bytes
    logical_path: str
    vfs_path_spec: str
    sha256: str | None
    is_required: int
    hash_snapshot: str | None


@dataclass
class ParsingTarget:
    target_id: bytes
    status: str
    fingerprint: str
    profile: object
    members: list
    input_kind: str
    input_uri: str
    input_sha256: str | None

    @property
    def primary(self):
        return next(m for m in self.members if m.role == 'primary')


class ParseFailed(Exception):
    """A target that cannot be parsed. error() is the common error object of spec 10.1."""

    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code, self.message, self.details = code, message, details
        self.occurred_at = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'

    def error(self):
        return {'code': self.code, 'message': self.message, 'module': MODULE, 'occurred_at': self.occurred_at,
                'details': self.details}


def input_platform(con):
    """(case_id, platform) of the one input of an Evidence DB.

    An input whose platform was not confirmed gives the one the user selected at registration.
    """
    rows = con.execute('select case_id, source_platform, source_metadata from input_source').fetchall()
    if len(rows) != 1:
        raise ValueError(f'expected one input_source row, found {len(rows)}')
    case_id, platform, metadata = rows[0]
    if platform is None and metadata:
        platform = json.loads(metadata).get('user_selected_platform')
    return bytes(case_id), platform


def targets_from_db(con):
    """parsing_target rows with their profile.

    The engine's detection writes the targets; profile_key holds the profile_id (spec 5.5). A target whose
    profile_key is NULL or names no profile of this plugin has no profile and is not parsed.
    """
    by_id = {p.profile_id: p for p in PROFILES.values()}
    src = con.execute('select source_kind, original_uri, source_sha256 from input_source').fetchone()
    out = []
    for tid, fp, status, key in con.execute('select target_id, target_fingerprint, target_status, profile_key '
                                            'from parsing_target order by created_at, target_id'):
        members = [Member(r[0], bytes(r[1]), *r[2:]) for r in con.execute(
            'select tf.file_role, fe.file_entry_id, fe.logical_path, fe.vfs_path_spec, fe.sha256, tf.is_required, '
            'tf.content_hash_snapshot from target_file tf join file_entry fe on fe.file_entry_id = tf.file_entry_id '
            'where tf.target_id = ? order by tf.file_role, fe.logical_path', (tid,))]
        out.append(ParsingTarget(bytes(tid), status, fp, by_id.get(key), members, *src))
    return out


class _Source:
    """What a profile parser can read for one target."""

    def __init__(self, target, reader, fat_cache):
        self.target, self.reader, self._fat_cache = target, reader, fat_cache
        self.primary = target.primary
        self.name = self.primary.logical_path.rsplit('/', 1)[-1].rsplit('!', 1)[-1]
        self.notes = []
        self._data = None

    def data(self):
        if self._data is None:
            self._data = self._sample(None).data or b''
        return self._data

    def read(self, size):
        return self._sample(size).data or b''

    def link(self):
        return self._sample(0).link

    def _sample(self, size):
        try:
            return self.reader.sample(self.primary.vfs_path_spec, size)
        except Exception as ex:
            raise ParseFailed(READ_FAILED, f'cannot read {self.primary.logical_path}: {ex}',
                              file=self.primary.logical_path) from None

    def _member(self, role):
        # Role names are compared without case: the engine writes wal, Evidence DBs built earlier have WAL.
        return next((m for m in self.target.members if m.role.lower() == role.lower()), None)

    def has_role(self, role):
        return self._member(role) is not None

    def snapshot_space(self):
        """Folder for a copy of an app database (common.sqlite_snapshot): the system's temporary folder."""
        return nullcontext()

    def member_data(self, role):
        m = self._member(role)
        if m is None:
            return None
        try:
            return self.reader.sample(m.vfs_path_spec, None).data or b''
        except Exception as ex:
            raise ParseFailed(READ_FAILED, f'cannot read {m.logical_path}: {ex}', file=m.logical_path) from None

    def note(self, text):
        self.notes.append(text)

    def _fat(self):
        key, fobj, location, kind = self.reader.volume(self.primary.vfs_path_spec)
        location = location.replace('\\', '/') if location else location
        if kind not in ('TSK', 'FAT'):
            raise FileRejected('UNSUPPORTED_FORMAT', f'{self.primary.logical_path} is not on a file system volume')
        if not location:
            raise FileRejected('UNSUPPORTED_FORMAT', f'{self.primary.logical_path} has no path inside its volume')
        if key not in self._fat_cache:
            self._fat_cache[key] = Fat32(fobj)
        return self._fat_cache[key], location

    def fat_entry(self):
        fat, location = self._fat()
        return fat.lookup(location)

    def fat_directory(self):
        return self._fat()[1].rsplit('/', 1)[0] or '/'


def _container_entry(con, file_entry_id):
    """Nearest ancestor that is a file (an archive or image registered as a file entry), via parent_file_id."""
    row = con.execute('select parent_file_id from file_entry where file_entry_id = ?', (file_entry_id,)).fetchone()
    seen = set()
    while row and row[0] is not None and row[0] not in seen:
        seen.add(row[0])
        parent = con.execute('select logical_path, sha256, entry_type, parent_file_id from file_entry '
                             'where file_entry_id = ?', (row[0],)).fetchone()
        if parent is None:
            return None
        if parent[2].lower() == 'file':
            return parent[0], parent[1]
        row = (parent[3],)
    return None


def source_ref(con, target):
    """record_ref.source: the parsed file, its innermost container and the path inside it."""
    p = target.primary
    src = {'source_file': p.logical_path, 'source_sha256': p.sha256, 'container_path': None,
           'container_sha256': None, 'member_path': None, 'member_sha256': None}
    container = _container_entry(con, p.file_entry_id) if '!' not in p.logical_path else None
    if '!' in p.logical_path:
        container, member = p.logical_path.rsplit('!', 1)
        row = con.execute('select sha256 from file_entry where logical_path = ?', (container,)).fetchone()
        src.update(container_path=container, container_sha256=row[0] if row else None,
                   member_path=member, member_sha256=p.sha256)
    elif container is not None:
        src.update(container_path=container[0], container_sha256=container[1],
                   member_path=p.logical_path, member_sha256=p.sha256)
    elif target.input_kind.upper() in ('ZIP', 'TAR'):
        src.update(container_path=target.input_uri, container_sha256=target.input_sha256,
                   member_path=p.logical_path, member_sha256=p.sha256)
    return src


def session_id(source):
    """Identifier of a source file that is one session: its path inside the input, with the container it lies in."""
    if source['container_path'] is not None:
        return f"{source['container_path']}!{source['member_path']}"
    return source['source_file']


def finisher(con, target):
    """complete(sequence, raw) -> ParsedRecord for the records of one READY target: identity, order and source.

    Raises ParseFailed when the target cannot be read at all.
    """
    if target.status != 'READY':
        raise ParseFailed('UNSUPPORTED_FORMAT', f'target is {target.status}', target_fingerprint=target.fingerprint)
    if target.profile is None:
        raise ParseFailed('UNSUPPORTED_FORMAT', 'no parsing profile for this target',
                          target_fingerprint=target.fingerprint, file=target.primary.logical_path)
    for m in target.members:
        if m.is_required and m.hash_snapshot != m.sha256:
            raise ParseFailed(READ_FAILED, 'content hash changed since detection', file=m.logical_path)
    multi = len(target.members) > 1
    # Members the SQLite read actually used: the main file and, when selected, its WAL (the -shm index is rebuilt).
    snapshot = {'members': [{'role': m.role, 'file_entry_id': m.file_entry_id.hex(), 'sha256': m.sha256}
                            for m in target.members],
                'read_roles': [m.role for m in sorted(target.members, key=lambda m: m.role != 'primary')
                               if m.role.lower() in ('primary', 'wal')]}
    is_db = target.profile.db
    source = source_ref(con, target)
    prof = target.profile
    session = session_id(source) if prof.session else None

    def complete(sequence, raw):
        return finish(raw, profile_id=prof.profile_id, profile_revision=prof.revision, sequence=sequence, source=source,
                      file_entry_id=target.primary.file_entry_id.hex(),
                      content_id=target.fingerprint if (multi or is_db) else target.primary.sha256,
                      snapshot_id=target.fingerprint if is_db else None, snapshot=snapshot if is_db else None,
                      session_id=session)
    return complete


def raw_records(target, reader, fat_cache=None, notes=None):
    """The RawRecord objects of one target as its profile parser yields them."""
    src = _Source(target, reader, {} if fat_cache is None else fat_cache)
    try:
        yield from target.profile.parse(src)
    except FileRejected as ex:
        raise ParseFailed(ex.code, str(ex), file=target.primary.logical_path, **ex.details) from None
    finally:
        if notes is not None:
            notes.extend(src.notes)


def parse_target(con, target, reader, fat_cache=None, notes=None):
    """Yields ParsedRecord objects of one READY target. Raises ParseFailed when the input must stop."""
    complete = finisher(con, target)
    for seq, raw in enumerate(raw_records(target, reader, fat_cache, notes)):
        yield complete(seq, raw)
