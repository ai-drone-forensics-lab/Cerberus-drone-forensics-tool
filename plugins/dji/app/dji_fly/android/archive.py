"""Materialize selected FlightRecords from Android ZIP/TAR acquisition bundles."""

from __future__ import annotations

import hashlib
import json
import tarfile
import zipfile
from pathlib import Path, PurePosixPath


def extract_records(archive: Path, destination: Path) -> Path:
    archive = Path(archive).resolve(strict=True)
    destination = Path(destination).resolve()
    destination.mkdir(parents=True, exist_ok=True)
    manifest_path = destination / 'archive_sources.json'
    manifest = json.loads(manifest_path.read_text(encoding='utf-8')) if manifest_path.exists() else []
    with archive.open('rb') as source:
        archive_sha256 = hashlib.file_digest(source, 'sha256').hexdigest()

    def save(name, stream, size, container):
        pure = PurePosixPath(name)
        if (pure.is_absolute() or '..' in pure.parts or '\\' in name
                or any(':' in part for part in pure.parts)):
            raise ValueError('unsafe Android archive member')
        is_record = pure.parent.name == 'FlightRecord' and pure.name.startswith('FlightRecord_') and pure.suffix == '.txt'
        is_artifact = pure.name in {'analytics.db', 'analytics.db-wal', 'analytics.db-shm'}
        if not is_record and not is_artifact:
            return
        if size > 512 * 1024 * 1024:
            raise ValueError('oversized Android artifact')
        data = stream.read(size + 1)
        if len(data) != size:
            raise ValueError('truncated Android archive member')
        output = (destination / 'FlightRecord' / pure.name if is_record else
                  destination / 'artifacts' / hashlib.sha256((str(archive)+str(container)+str(pure.parent)).encode()).hexdigest()[:24] / pure.name)
        output.parent.mkdir(parents=True, exist_ok=True)
        if output.exists() and output.read_bytes() != data:
            raise ValueError('existing Android work copy conflicts')
        output.write_bytes(data)
        entry = {'archive': str(archive), 'container': container,
                         'archive_sha256': archive_sha256,
                         'member': name, 'sha256': hashlib.sha256(data).hexdigest(),
                         'work_relative_path': output.relative_to(destination).as_posix()}
        if entry not in manifest:
            manifest.append(entry)

    if tarfile.is_tarfile(archive):
        with tarfile.open(archive, 'r:*') as bundle:
            for member in bundle:
                if member.isfile() and ((PurePosixPath(member.name).parent.name == 'FlightRecord' and member.name.endswith('.txt')) or PurePosixPath(member.name).name.startswith('analytics.db')):
                    stream = bundle.extractfile(member)
                    if stream is not None:
                        with stream:
                            save(member.name, stream, member.size, None)
        (destination / 'archive_sources.json').write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
        return destination
    with zipfile.ZipFile(archive) as bundle:
        for member in bundle.infolist():
            if member.filename.endswith('.tar'):
                with bundle.open(member) as zipped, tarfile.open(fileobj=zipped, mode='r|') as tar:
                    for item in tar:
                        if item.isfile() and ((PurePosixPath(item.name).parent.name == 'FlightRecord' and item.name.endswith('.txt')) or PurePosixPath(item.name).name.startswith('analytics.db')):
                            stream = tar.extractfile(item)
                            if stream is not None:
                                save(item.name, stream, item.size, member.filename)
            elif ((PurePosixPath(member.filename).parent.name == 'FlightRecord' and member.filename.endswith('.txt')) or PurePosixPath(member.filename).name.startswith('analytics.db')):
                with bundle.open(member) as stream:
                    save(member.filename, stream, member.file_size, None)
    (destination / 'archive_sources.json').write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    return destination
