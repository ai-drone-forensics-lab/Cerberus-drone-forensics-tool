"""Register originals before conversion, including unsuccessful attempts."""
from contextlib import closing
import hashlib
import sqlite3
from pathlib import Path
from uuid import uuid4, uuid5

from .registrar import _SCHEMA, _file, _json, _stamp, case_identity


def begin_conversion(db_path: Path, case_dir: Path, root: Path, source: Path,
                     platform: str):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    fresh = not db_path.exists()
    with closing(sqlite3.connect(db_path)) as db:
        db.execute('PRAGMA foreign_keys=ON')
        if fresh:
            db.executescript(_SCHEMA.read_text(encoding='utf-8'))
        case_id = case_identity(case_dir)
        input_id = uuid5(case_id, f'{platform}:original:{root.as_uri()}')
        db.execute('INSERT OR IGNORE INTO investigation_case (case_id,case_name,case_number,case_status,workspace_uri,opened_at) VALUES (?,?,?,?,?,?)',
                   (case_id.bytes,case_dir.name,str(case_id),'OPEN',case_dir.as_uri(),_stamp()))
        db.execute('INSERT OR IGNORE INTO input_source (input_source_id,case_id,source_kind,original_uri,source_metadata,source_platform) VALUES (?,?,?,?,?,?)',
                   (input_id.bytes,case_id.bytes,'FS_FOLDER',root.as_uri(),_json({'role':'original'}),platform))
        digest=hashlib.sha256(source.read_bytes()).hexdigest()
        file_id=_file(db,input_id,root,source,digest)
        db.execute('''CREATE TABLE IF NOT EXISTS dji_fly_conversion_attempt (
            attempt_id TEXT PRIMARY KEY, file_entry_id BLOB NOT NULL REFERENCES file_entry(file_entry_id),
            status TEXT NOT NULL, reason_code TEXT, started_at TEXT NOT NULL, finished_at TEXT) STRICT''')
        attempt=uuid4()
        db.execute('INSERT INTO dji_fly_conversion_attempt VALUES (?,?,?,?,?,NULL)',
                   (str(attempt),file_id.bytes,'RUNNING',None,_stamp()))
        db.commit()
        return attempt


def conversion_failure_code(error):
    text=str(error).lower()
    if 'padding' in text: return 'KEY_IV_OR_CIPHERTEXT_VALIDATION_FAILED'
    if 'source sha-256' in text: return 'SOURCE_HASH_MISMATCH'
    if 'missing feature-group' in text: return 'MISSING_FEATURE_KEYS'
    if 'unsupported flightrecord version' in text: return 'UNSUPPORTED_SOURCE_VERSION'
    if 'unsupported flightrecord type' in text: return 'UNSUPPORTED_RECORD_TYPE'
    if 'ciphertext length' in text: return 'INVALID_CIPHERTEXT_LENGTH'
    if 'product identity' in text: return 'MODEL_IDENTITY_UNAVAILABLE_OR_CONFLICTING'
    if type(error).__name__=='FramingError': return 'INVALID_SOURCE_FRAMING'
    return type(error).__name__


def finish_conversion(db_path: Path, attempt, error=None):
    with closing(sqlite3.connect(db_path)) as db:
        reason = conversion_failure_code(error) if error is not None else None
        db.execute('UPDATE dji_fly_conversion_attempt SET status=?,reason_code=?,finished_at=? WHERE attempt_id=?',
                   ('SUCCEEDED' if error is None else 'FAILED',reason,_stamp(),str(attempt)))
        db.commit()
        return reason


def register_archive_origins(db_path: Path, case_dir: Path, work_root: Path,
                             acquisition: Path, platform: str):
    """Bind working members to hashed acquired archives, including nested paths."""
    import json
    manifest=work_root/'archive_sources.json'
    if not manifest.is_file(): return
    entries=json.loads(manifest.read_text(encoding='utf-8'))
    root=acquisition if acquisition.is_dir() else acquisition.parent
    case_id=case_identity(case_dir)
    original_input=uuid5(case_id,f'{platform}:acquisition:{root.as_uri()}')
    work_input=uuid5(case_id,f'{platform}:original:{work_root.as_uri()}')
    with closing(sqlite3.connect(db_path)) as db:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('INSERT OR IGNORE INTO input_source (input_source_id,case_id,source_kind,original_uri,source_metadata,source_platform) VALUES (?,?,?,?,?,?)',
                   (original_input.bytes,case_id.bytes,'FS_FOLDER',root.as_uri(),_json({'role':'acquired_archives'}),platform))
        archives={}
        for entry in entries:
            if not entry.get('archive'): continue
            archive=Path(entry['archive']).resolve(strict=True)
            if not archive.is_relative_to(root): raise ValueError('archive origin escapes acquisition')
            if archive not in archives:
                digest=hashlib.sha256()
                with archive.open('rb') as stream:
                    for block in iter(lambda:stream.read(1024*1024),b''):digest.update(block)
                archives[archive]=_file(db,original_input,root,archive,digest.hexdigest())
            work=(work_root/entry['work_relative_path']).resolve(strict=True)
            if not work.is_relative_to(work_root):raise ValueError('archive work path escapes extraction')
            if hashlib.sha256(work.read_bytes()).hexdigest()!=entry['sha256']:
                raise ValueError('archive working member changed')
            member_id=_file(db,work_input,work_root,work,entry['sha256'])
            archive_id=archives[archive]
            relation_id=uuid5(member_id,f'extracted_from:{archive_id}:{entry["member"]}')
            db.execute('INSERT OR IGNORE INTO file_relation (file_relation_id,from_file_id,to_file_id,relation_type,basis,confidence) VALUES (?,?,?,?,?,?)',
                       (relation_id.bytes,member_id.bytes,archive_id.bytes,'extracted_from',
                        _json({'container':entry.get('container'),'member':entry['member'],'member_sha256':entry['sha256']}),1.0))
        db.commit()
