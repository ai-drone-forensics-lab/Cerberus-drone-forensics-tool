# Atom2 detection: reads file_entry from one Evidence DB, selects parsing targets and writes
# parsing_target, target_file and file_relation. It never creates parse_run rows.
import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

from ..profile_ids import REVISIONS, profile_id
from .rules import RULES

HEAD = 65536
# Container formats the input layer can open; one with no listed members was not enumerated.
CONTAINER_MAGIC = ((0, b'UBI#', 'UBI image'), (0, b'PK\x03\x04', 'ZIP'), (257, b'ustar', 'TAR'),
                   (0, b'070701', 'CPIO'), (0, b'070702', 'CPIO'))


@dataclass
class Entry:
    file_entry_id: bytes
    logical_path: str
    vfs_path_spec: str
    sha256: str | None
    parent_file_id: bytes | None = None


@dataclass
class Target:
    rule: object
    primary: Entry
    stages: tuple = ()                               # S1/S2/S3 that selected the candidate
    members: list = field(default_factory=list)      # (file_role, Entry, is_required)
    relations: list = field(default_factory=list)    # (from Entry, to Entry, relation_type)
    status: str = 'READY'
    reasons: list = field(default_factory=list)
    basis: str = ''

    @property
    def fingerprint(self):
        # The spec gives no formula; this matches the test set (tools/test_input_values.json).
        body = sorted([role, e.file_entry_id.hex(), e.sha256 or ''] for role, e, _ in self.members)
        return hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True,
                                         separators=(',', ':')).encode('utf-8')).hexdigest()


@dataclass
class Result:
    case_id: bytes
    platform: str | None
    targets: list = field(default_factory=list)
    rejected: list = field(default_factory=list)            # (detection_id, logical_path, reason)
    search_incomplete: list = field(default_factory=list)   # (logical_path, reason)
    s3_scanned: int = 0


def _platform(con):
    rows = con.execute('select case_id, source_platform, source_metadata from input_source').fetchall()
    if len(rows) != 1:
        raise ValueError(f'expected one input_source row, found {len(rows)}')
    case_id, platform, metadata = rows[0]
    if platform is None and metadata:
        platform = json.loads(metadata).get('user_selected_platform')
    return bytes(case_id), platform


def _container(head):
    for offset, magic, name in CONTAINER_MAGIC:
        if head[offset:offset + len(magic)] == magic:
            return name
    return None


def detect(con, reader, rules=RULES):
    case_id, platform = _platform(con)
    entries = [Entry(bytes(r[0]), r[1], r[2], r[3], bytes(r[4]) if r[4] is not None else None) for r in con.execute(
        'select file_entry_id, logical_path, vfs_path_spec, sha256, parent_file_id from file_entry order by rowid')]
    # Companions sit next to the primary: same logical path prefix and the same parent entry. Archive members
    # registered by the engine carry paths relative to their container, so the parent keeps two containers apart.
    by_path = {(e.parent_file_id, e.logical_path): e for e in entries}
    by_id = {e.file_entry_id: e for e in entries}
    has_children = {e.logical_path.rsplit('!', 1)[0] for e in entries if '!' in e.logical_path}
    for e in entries:
        parent = by_id.get(e.parent_file_id)
        if parent is not None:
            has_children.add(parent.logical_path)
    active = [r for r in rules if platform is None or platform in r.platforms]
    s3_rules = [r for r in active if r.s3 is not None]
    result = Result(case_id, platform)

    for e in entries:
        heads = {}

        def head():
            if 'h' not in heads:
                try:
                    heads['h'] = reader.sample(e.vfs_path_spec, HEAD)
                except Exception:
                    heads['h'] = None
            return heads['h']

        if s3_rules:
            h = head()
            if h is not None and h.is_file:
                result.s3_scanned += 1
                kind = _container(h.data or b'')
                if kind and e.logical_path not in has_children:
                    result.search_incomplete.append((e.logical_path, f'{kind} members not enumerated'))

        for r in active:
            stages = []
            if r.path.search(e.logical_path):
                stages.append('S1')
            if r.name is not None and r.name.search(e.logical_path):
                stages.append('S2')
            if not stages and r.s3 is not None:
                h = head()
                if h is not None and h.is_file and r.s3(h):
                    stages.append('S3')
            if not stages:
                if r.scope is not None and r.scope.search(e.logical_path):
                    result.rejected.append((r.detection_id, e.logical_path, 'in scope but name does not match'))
                continue
            try:
                sample = reader.sample(e.vfs_path_spec, 0 if r.allow_symlink else r.read)
            except Exception as ex:
                result.rejected.append((r.detection_id, e.logical_path, f'read failed: {ex}'))
                continue
            if not (sample.is_file or (r.allow_symlink and sample.is_link)):
                continue
            if r.allow_symlink and sample.is_file:
                sample = reader.sample(e.vfs_path_spec, r.read)
            ok, basis = r.check(sample)
            if not ok:
                result.rejected.append((r.detection_id, e.logical_path, f'{"+".join(stages)} matched; {basis}'))
                continue
            t = Target(rule=r, primary=e, stages=tuple(stages), members=[('primary', e, 1)],
                       basis=f'{"+".join(stages)} ({r.s1}); {basis}')
            if r.external_processing:
                t.status = 'BLOCKED'
                t.reasons.append('external processing pending: original only, no supported plaintext')
            for c in r.companions:
                ce = by_path.get((e.parent_file_id, e.logical_path + c.suffix))
                if ce is not None and reader.is_file(ce.vfs_path_spec):
                    t.members.append((c.role, ce, int(c.required)))
                    t.relations.append((ce, e, c.relation_type))
                elif c.required:
                    t.status = 'BLOCKED'
                    t.reasons.append(f'required companion missing: {c.suffix}')
            result.targets.append(t)
    return result


def write(con, result, now=None):
    """Writes targets in one transaction. Targets whose fingerprint already exists are skipped."""
    now = now or datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'
    existing = {r[0] for r in con.execute('select target_fingerprint from parsing_target where case_id = ?',
                                          (result.case_id,))}
    written = 0
    with con:
        for t in result.targets:
            fp = t.fingerprint
            if fp in existing:
                continue
            tid = uuid.uuid4().bytes
            revision = REVISIONS.get(t.rule.profile)        # a rule without a parsing profile writes NULL
            con.execute(
                'insert into parsing_target (target_id, case_id, manufacturer, device_model, data_format, '
                'format_version, profile_key, profile_version, decision_source, decision_basis, confidence, '
                'target_fingerprint, target_status, created_at) '
                'values (?, ?, null, null, null, null, ?, ?, ?, ?, null, ?, ?, ?)',
                (tid, result.case_id, profile_id(t.rule.profile) if revision else None, revision,
                 'automatic', t.basis, fp, t.status, now))
            for role, m, required in t.members:
                con.execute('insert into target_file (target_file_id, target_id, file_entry_id, file_role, '
                            'is_required, content_hash_snapshot) values (?, ?, ?, ?, ?, ?)',
                            (uuid.uuid4().bytes, tid, m.file_entry_id, role, required, m.sha256))
            for src, dst, rel in t.relations:
                con.execute('insert into file_relation (file_relation_id, from_file_id, to_file_id, relation_type, '
                            'basis, confidence) values (?, ?, ?, ?, ?, null)',
                            (uuid.uuid4().bytes, src.file_entry_id, dst.file_entry_id, rel,
                             f'same directory, primary name + {src.logical_path[len(dst.logical_path):]}'))
            existing.add(fp)
            written += 1
    return written
