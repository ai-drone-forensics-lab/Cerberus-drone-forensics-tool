"""Input helpers adapted from iLEAPP FileSeeker."""

# FileSeekerDir, FileSeekerFile, FileSeekerZip, and FileSeekerTar
# https://github.com/abrignoni/iLEAPP/blob/27ce39ae388bd1d6c26229bd5cb6a6f5aa275277/scripts/search_files.py
# MIT notice in LICENSE.iLEAPP.

import errno
import gzip
import hashlib
import os
import tarfile
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from functools import partial
from pathlib import Path
from shutil import copyfileobj
from typing import BinaryIO
from zipfile import ZipFile, ZipInfo

from .limits import MAX_ARCHIVE_METADATA_BYTES, ResourceLimitError, WorkspaceBudget, check_entry_limit


Opener = Callable[[], AbstractContextManager[BinaryIO]]
_COPY_BUFFER_SIZE = 1 << 20


def directory_entries(directory: Path) -> list[os.DirEntry[str]]:
    listed = []
    with os.scandir(directory) as entries:
        for entry in entries:
            check_entry_limit(len(listed) + 1)
            listed.append(entry)
    return listed


def single_file_path(path: Path) -> Path:
    return Path(os.path.abspath(path))


class _ArchiveReader:
    def __init__(self, source: BinaryIO, *, cumulative: bool):
        self.source = source
        self.cumulative = cumulative
        self.bytes_read = 0
        self.limit: int | None = MAX_ARCHIVE_METADATA_BYTES

    def read(self, size: int = -1) -> bytes:
        if self.limit is None:
            return self.source.read(size)
        limit = self.limit - self.bytes_read if self.cumulative else self.limit
        data = self.source.read(limit + 1 if size < 0 else min(size, limit + 1))
        if len(data) > limit:
            raise ResourceLimitError("INPUT_LIMIT_EXCEEDED", "Archive metadata exceeds the read limit.")
        if self.cumulative:
            self.bytes_read += len(data)
        return data

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        return self.source.seek(offset, whence)

    def tell(self) -> int:
        return self.source.tell()

    def seekable(self) -> bool:
        return self.source.seekable()


@contextmanager
def open_zip(path: Path) -> Iterator[ZipFile]:
    with path.open("rb") as source:
        reader = _ArchiveReader(source, cumulative=True)
        with ZipFile(reader) as archive:
            check_entry_limit(len(archive.filelist))
            # The constructor reads the central directory. Member bodies are streamed.
            reader.limit = None
            yield archive


@contextmanager
def zip_members(path: Path) -> Iterator[Iterator[tuple[int, ZipInfo, Opener]]]:
    # ZipInfo keeps same-name members distinct.
    with open_zip(path) as archive:
        yield (
            (index, member, partial(archive.open, member))
            for index, member in enumerate(archive.infolist())
        )


@contextmanager
def tar_members(
    path: Path, tarinfo: type[tarfile.TarInfo],
) -> Iterator[Iterator[tuple[int, tarfile.TarInfo, Opener]]]:
    with path.open("rb") as source:
        reader = _ArchiveReader(source, cumulative=False)
        with tarfile.open(path, "r:", fileobj=reader, tarinfo=tarinfo) as archive:
            yield _tar_members(archive)


def _tar_members(archive: tarfile.TarFile) -> Iterator[tuple[int, tarfile.TarInfo, Opener]]:
    archive.members.clear()
    for index, member in enumerate(archive):
        yield index, member, partial(tarfile.ExFileObject, archive, member)
        # Recording links as metadata lets us discard old headers.
        archive.members.clear()


class _CheckedWriter:
    def __init__(
        self, target: BinaryIO | None, expected_size: int | None, sample: bytearray | None, sample_limit: int,
        budget: WorkspaceBudget,
    ):
        self.target = target
        self.budget = budget
        self.expected_size = expected_size
        self.sample = sample
        self.sample_limit = sample_limit
        self.size = 0
        self.sha256 = hashlib.sha256()

    def write(self, chunk: bytes) -> None:
        self.size += len(chunk)
        if self.expected_size is not None and self.size > self.expected_size:
            raise OSError(f"Entry content exceeds its recorded {self.expected_size} bytes.")
        self.sha256.update(chunk)
        if self.sample is not None and len(self.sample) < self.sample_limit:
            self.sample.extend(chunk[:self.sample_limit - len(self.sample)])
        if self.target is not None:
            self.budget.write(self.target, chunk)


def stage_stream(
    opener: Opener, destination: Path | None, expected_size: int | None,
    *, budget: WorkspaceBudget, sample: bytearray | None = None, sample_limit: int = 0,
) -> tuple[int, str]:
    created = False
    try:
        if destination is not None and not destination.parent.is_dir():
            destination.parent.mkdir(parents=True, exist_ok=True)
        with opener() as source, (destination.open("xb") if destination is not None else nullcontext()) as target:
            created = target is not None
            writer = _CheckedWriter(target, expected_size, sample, sample_limit, budget)
            copyfileobj(source, writer, _COPY_BUFFER_SIZE)
            if expected_size is not None and writer.size != expected_size:
                raise OSError(f"Entry is {writer.size} bytes, metadata records {expected_size} bytes.")
    except BaseException as error:
        if created and destination is not None:
            destination.unlink(missing_ok=True)
        if isinstance(error, OSError) and error.errno == errno.ENOSPC:
            raise ResourceLimitError("INSUFFICIENT_SPACE", str(error)) from error
        raise
    return writer.size, writer.sha256.hexdigest()


def stage_tar_gz(source: Path, destination: Path, budget: WorkspaceBudget) -> tuple[int, str]:
    """Keep one uncompressed TAR for repeated reads."""
    return stage_stream(partial(gzip.open, source, "rb"), destination, None, budget=budget)
