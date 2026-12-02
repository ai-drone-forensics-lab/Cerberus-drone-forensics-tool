"""Selected Android/iOS Analytics with original archive provenance."""
from contextlib import closing
from pathlib import Path
from uuid import uuid5
import hashlib,json,sqlite3,tarfile

from .evidence.registrar import (_SCHEMA,_stamp,_json,_file,case_identity,
    register_media_target,begin_parse_run,finish_parse_run)
from .output.analytics import publish_analytics


def run_analytics_artifact(original_root, artifact, case_dir, *, platform,
                           common_db_path=None, model_filter=None, utc_window=None,
                           source_archives=()):
    """Publish selected observations; model/time candidates never establish identity.

    Archive-derived inputs require a manifest and are checked against the TAR
    member again. Only the selected DB and its SQLite companions are targeted.
    """
    root=Path(original_root).resolve(strict=True);artifact=Path(artifact).resolve(strict=True)
    case=Path(case_dir).resolve();artifact.relative_to(root)
    if platform not in {'android','ios'}:raise ValueError('unsupported analytics platform')
    if case.is_relative_to(root):raise ValueError('case storage overlaps original input')
    evidence=case/'evidence/dji_fly.sqlite3';evidence.parent.mkdir(parents=True,exist_ok=True)
    cid=case_identity(case);input_id=uuid5(cid,f'{platform}:original:{root.as_uri()}')
    manifest=root/'archive_sources.json';provenance=[]
    if manifest.exists():
        manifest.resolve(strict=True).relative_to(root)
        allowed={}
        for item in source_archives:
            selected_archive=Path(item).resolve(strict=True)
            allowed[Path(item).absolute()]=selected_archive
            allowed[selected_archive]=selected_archive
        entries=json.loads(manifest.read_text(encoding='utf8'))
        selected={p for p in (artifact,Path(str(artifact)+'-wal'),Path(str(artifact)+'-shm')) if p.is_file()}
        for path in selected:
            path.resolve(strict=True).relative_to(root)
            matches=[e for e in entries if e.get('work_relative_path')==path.relative_to(root).as_posix()]
            if len(matches)!=1:raise ValueError('archive artifact provenance is missing or ambiguous')
            entry=matches[0]
            archive=allowed.get(Path(entry['archive']).absolute())
            if archive is None:raise ValueError('source archive must be explicitly selected by the caller')
            if entry.get('container') is not None or not tarfile.is_tarfile(archive):
                raise ValueError('standalone analytics archive verification currently requires a direct TAR')
            with archive.open('rb') as stream:archive_sha=hashlib.file_digest(stream,'sha256').hexdigest()
            if entry.get('archive_sha256') and archive_sha!=entry['archive_sha256']:
                raise ValueError('analytics source archive changed')
            with tarfile.open(archive,'r:*') as tar:
                found=[m for m in tar.getmembers() if m.name==entry['member']]
                if len(found)!=1 or not found[0].isfile():raise ValueError('ambiguous analytics archive member')
                with tar.extractfile(found[0]) as stream:member_sha=hashlib.file_digest(stream,'sha256').hexdigest()
            with path.open('rb') as stream:digest=hashlib.file_digest(stream,'sha256').hexdigest()
            if member_sha!=entry['sha256'] or digest!=member_sha:
                raise ValueError('analytics work copy differs from original TAR member')
            provenance.append((path,archive,archive_sha,entry))
    with closing(sqlite3.connect(evidence)) as db,db:
        db.execute('PRAGMA foreign_keys=ON')
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='input_source'").fetchone():
            db.executescript(_SCHEMA.read_text(encoding='utf8'))
        db.execute('INSERT OR IGNORE INTO investigation_case (case_id,case_name,case_number,case_status,workspace_uri,opened_at) VALUES (?,?,?,?,?,?)',
            (cid.bytes,case.name,str(cid),'OPEN',case.as_uri(),_stamp()))
        db.execute('INSERT OR IGNORE INTO input_source (input_source_id,case_id,source_kind,original_uri,source_metadata,source_platform) VALUES (?,?,?,?,?,?)',
            (input_id.bytes,cid.bytes,'FS_FOLDER',root.as_uri(),_json({'scope':'selected_analytics','materialized_from_archive':bool(provenance)}),platform))
        for path,archive,archive_sha,entry in provenance:
            aid=uuid5(cid,f'archive:{archive.as_uri()}:{archive_sha}')
            db.execute('INSERT OR IGNORE INTO input_source (input_source_id,case_id,source_kind,original_uri,source_sha256,source_platform) VALUES (?,?,?,?,?,?)',
                (aid.bytes,cid.bytes,'ARCHIVE',archive.as_uri(),archive_sha,platform))
            archive_file=_file(db,aid,archive.parent,archive,archive_sha)
            child=_file(db,input_id,root,path,entry['sha256'])
            db.execute('INSERT OR IGNORE INTO file_relation (file_relation_id,from_file_id,to_file_id,relation_type,basis,confidence) VALUES (?,?,?,?,?,?)',
                (uuid5(child,f'extracted_from:{archive_file}').bytes,child.bytes,archive_file.bytes,'extracted_from',
                 _json({'archive_sha256':archive_sha,'member':entry['member'],'member_sha256':entry['sha256']}),1.0))
    target=register_media_target(evidence,case_dir=case,original_root=root,media_path=artifact,platform=platform,artifact_kind='analytics')
    run=begin_parse_run(evidence,target);output=case/'jsonl'/f'analytics.{run}.jsonl'
    common=Path(common_db_path) if common_db_path else case/'common.db'
    try:
        count=publish_analytics(common,output,target,run,evidence,model_filter=model_filter,utc_window=utc_window)
    except BaseException as error:
        finish_parse_run(evidence,run,count=None,error=error);raise
    finish_parse_run(evidence,run,count=count)
    return {'records':count,'evidence_db':str(evidence),'common_db':str(common),'jsonl':str(output),
            'parse_run_id':str(run),'target_id':str(target.target_id),'archive_relations':len(provenance)}
