"""Inspect input metadata and estimate workspace size."""

import gzip
import os
import shutil
import stat
import tarfile
import zipfile
import zlib
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from ..workspaces.workspace import local_path
from .limits import MAX_ARCHIVE_METADATA_BYTES as _MAX_ARCHIVE_METADATA_BYTES
from .limits import MAX_INPUT_ENTRIES as _MAX_LISTED_ENTRIES
from .limits import usable_space
from .readers import (
    _SPECIAL_MODE_TYPES, _SPECIAL_TAR_TYPES, _StrictTarInfo, _gzip_payload_name, _local_kind, _member_parts,
    _open_local, _validate_gzip_header,
)


_MAX_REPORTED_ERRORS = 100
_LINKS = {"link", "hardlink", "symlink", "reparse_point"}
_ZIP_COMPRESSION_METHODS = {
    zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA,
}
if hasattr(zipfile, "ZIP_ZSTANDARD"):
    _ZIP_COMPRESSION_METHODS.update({20, zipfile.ZIP_ZSTANDARD})


@dataclass(frozen=True, slots=True)
class SourcePreflight:
    role: str
    path: Path
    input_format: str
    inventory_status: str
    inventory_scope: str
    file_count: int | None
    directory_count: int | None
    link_count: int | None
    duplicate_name_count: int | None
    partial_name_count: int | None
    zero_byte_count: int | None
    missing_acquisition_source: bool
    estimated_workspace_bytes: int | None
    estimate_complete: bool
    read_issue_count: int
    errors: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class EvidencePreflight:
    free_bytes: int | None
    estimated_workspace_bytes: int | None
    estimate_complete: bool
    insufficient_space: bool | None
    sources: tuple[SourcePreflight, ...]
    workspace_error: str | None = None


@dataclass(frozen=True, slots=True)
class _Entry:
    name: str
    kind: str
    size: int = 0
    error: str | None = None


class _ProbeLimitReached(Exception):
    """The inventory exceeds the preflight scan limit."""


class _BoundedReader:
    def __init__(self, source: BinaryIO):
        self.source = source
        self.bytes_read = 0

    def read(self, size: int = -1) -> bytes:
        remaining = _MAX_ARCHIVE_METADATA_BYTES - self.bytes_read
        data = self.source.read(remaining + 1 if size < 0 else min(size, remaining + 1))
        self.bytes_read += len(data)
        if self.bytes_read > _MAX_ARCHIVE_METADATA_BYTES:
            raise _ProbeLimitReached("Archive metadata read limit reached.")
        return data

    def tell(self) -> int:
        return self.source.tell()

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        return self.source.seek(offset, whence)


def inspect_inputs(
    sources: Iterable[tuple[str, Path, str, str | None]], *, workspace_root: Path
) -> EvidencePreflight:
    """Inspect inputs without creating a case or workspace."""
    reports = tuple(_inspect_source(*source) for source in sources)
    estimates = [report.estimated_workspace_bytes for report in reports if report.estimated_workspace_bytes is not None]
    estimate = sum(estimates) if estimates else None
    complete = bool(reports) and all(report.estimate_complete for report in reports)
    free_bytes, workspace_error = _remaining_space(workspace_root)
    insufficient = None
    if estimate is not None and free_bytes is not None:
        if estimate > usable_space(free_bytes):
            insufficient = True
        elif complete:
            insufficient = False
    return EvidencePreflight(free_bytes, estimate, complete, insufficient, reports, workspace_error)


def _remaining_space(workspace_root: Path) -> tuple[int | None, str | None]:
    try:
        workspace_root = local_path(workspace_root)
        for path in (workspace_root, *workspace_root.parents):
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if not stat.S_ISDIR(info.st_mode):
                raise OSError(f"Workspace location is not a directory: {path}")
            return shutil.disk_usage(path).free, None
    except (OSError, ValueError) as error:
        return None, str(error)
    return None, "No existing parent directory could be inspected for free space."


def _inspect_source(role: str, source: Path, input_format: str, acquisition_source: str | None) -> SourcePreflight:
    files = directories = links = duplicates = partial = empty = issue_count = scanned = 0
    work_bytes = None
    scope = "filesystem tree" if input_format == "fs" else "direct entries"
    errors: list[str] = []
    seen: set[tuple[str, ...]] = set()

    def issue(detail: str) -> None:
        nonlocal issue_count
        issue_count += 1
        if len(errors) < _MAX_REPORTED_ERRORS:
            errors.append(detail)

    def report(status: str, *, counts_available: bool, size_complete: bool) -> SourcePreflight:
        return SourcePreflight(
            role, source, input_format, status, scope,
            files if counts_available else None,
            directories if counts_available else None,
            links if counts_available else None,
            duplicates if counts_available else None,
            partial if counts_available else None,
            empty if counts_available else None,
            not bool(acquisition_source),
            work_bytes, size_complete, issue_count, tuple(errors),
        )

    try:
        source = local_path(source, must_exist=True)
        st = source.lstat()
        expected = "directory" if input_format == "fs" else "file"
        if _local_kind(st) != expected:
            raise ValueError(f"The selected input must be a regular {expected}.")
        if input_format == "img":
            scope = "image contents deferred"
            return report("not_checked", counts_available=False, size_complete=False)
        if input_format in {"xz", "cpio"}:
            work_bytes = st.st_size
            scope = f"{input_format.upper()} payload deferred"
            return report("not_checked", counts_available=False, size_complete=False)
        if input_format not in {"fs", "zip", "tar", "tar.gz", "gzip", "file"}:
            raise ValueError(f"Unsupported input format: {input_format}")

        work_bytes = 0 if input_format == "fs" else st.st_size
        entries = _source_entries(source, input_format, st)
        try:
            for entry in entries:
                if scanned == _MAX_LISTED_ENTRIES:
                    raise _ProbeLimitReached("Input inventory entry limit reached.")
                scanned += 1
                if entry.error:
                    issue(f"{entry.name}: {entry.error}")
                if input_format in {"zip", "tar", "tar.gz", "gzip"} and entry.kind != "staging":
                    try:
                        key = _member_parts(entry.name)
                        if not key and entry.kind != "directory":
                            raise ValueError("Archive member path is empty.")
                    except ValueError as error:
                        issue(f"{entry.name}: {error}")
                    else:
                        duplicates += key in seen
                        seen.add(key)
                if entry.kind == "file":
                    files += 1
                    empty += entry.size == 0
                    partial += entry.name.casefold().endswith(".partial")
                    if input_format != "file":
                        work_bytes += entry.size
                elif entry.kind == "directory":
                    directories += 1
                elif entry.kind in _LINKS:
                    links += 1
                elif entry.kind == "staging":
                    work_bytes += entry.size
        finally:
            entries.close()
    except _ProbeLimitReached as error:
        scope += " (metadata limit reached)"
        issue(str(error))
        return report("partial" if scanned else "not_checked", counts_available=False, size_complete=False)
    except (OSError, ValueError, EOFError, NotImplementedError, tarfile.TarError, zipfile.BadZipFile, zlib.error) as error:
        issue(str(error))
        return report("partial" if scanned else "failed", counts_available=False, size_complete=False)

    nested = input_format != "file" and files > 0
    if nested:
        scope += " (nested archives deferred)"
    return report(
        "partial" if issue_count else "complete",
        counts_available=True, size_complete=not (nested or issue_count),
    )


def _source_entries(source: Path, input_format: str, st: os.stat_result) -> Iterator[_Entry]:
    if input_format == "fs":
        yield from _folder_entries(source)
        return

    with _open_local(source, st) as raw:
        if input_format == "file":
            yield _Entry(source.name, "file", st.st_size)
        elif input_format == "zip":
            yield from _zip_entries(_BoundedReader(raw))
        elif input_format == "tar":
            yield from _tar_entries(_BoundedReader(raw), "r:")
        elif input_format == "tar.gz":
            with gzip.GzipFile(fileobj=_BoundedReader(raw), mode="rb") as gzip_stream:
                expanded = _BoundedReader(gzip_stream)
                yield from _tar_entries(expanded, "r|")
                for _ in iter(lambda: expanded.read(65536), b""):
                    pass
                yield _Entry("", "staging", expanded.bytes_read)
        elif input_format == "gzip":
            _validate_gzip_header(raw.read(4))
            raw.seek(0)
            with gzip.GzipFile(fileobj=_BoundedReader(raw), mode="rb") as gzip_stream:
                expanded = _BoundedReader(gzip_stream)
                for _ in iter(lambda: expanded.read(65536), b""):
                    pass
                yield _Entry(_gzip_payload_name(source.name), "file", expanded.bytes_read)


def _folder_entries(root: Path) -> Iterator[_Entry]:
    pending = [root]
    while pending:
        folder = pending.pop()
        try:
            if _local_kind(local_path(folder, must_exist=True).lstat()) != "directory":
                raise OSError("Directory is now a link or is no longer a directory.")
            with os.scandir(folder) as directory:
                for child in directory:
                    path = Path(child.path)
                    name = path.relative_to(root).as_posix()
                    try:
                        st = child.stat(follow_symlinks=False)
                    except OSError as error:
                        yield _Entry(name, "other", error=str(error))
                        continue
                    kind = _local_kind(st)
                    if kind == "directory":
                        pending.append(path)
                    error = None
                    if kind == "other" and stat.S_IFMT(st.st_mode) not in _SPECIAL_MODE_TYPES:
                        error = "Unsupported filesystem entry type."
                    yield _Entry(name, kind, st.st_size if kind == "file" else 0, error)
        except (OSError, ValueError) as error:
            yield _Entry(folder.relative_to(root).as_posix(), "other", error=str(error))


def _zip_entries(raw: _BoundedReader) -> Iterator[_Entry]:
    with zipfile.ZipFile(raw) as archive:
        for member in archive.infolist():
            mode = member.external_attr >> 16 if member.create_system == 3 else 0
            error = None
            if member.is_dir():
                kind = "directory"
            elif stat.S_ISLNK(mode):
                kind = "symlink"
            elif stat.S_IFMT(mode) in (0, stat.S_IFREG):
                kind = "file"
            else:
                kind = "other"
                if member.file_size != 0 or stat.S_IFMT(mode) not in _SPECIAL_MODE_TYPES:
                    error = "Unsupported ZIP entry type."
            if member.flag_bits & 1:
                error = "ZIP member is encrypted."
            elif kind == "file" and member.compress_type not in _ZIP_COMPRESSION_METHODS:
                error = "Unsupported ZIP compression method."
            yield _Entry(member.orig_filename, kind, member.file_size, error)


def _tar_entries(raw: _BoundedReader, mode: str) -> Iterator[_Entry]:
    with tarfile.open(fileobj=raw, mode=mode, tarinfo=_StrictTarInfo) as archive:
        for member in archive:
            if member.isreg():
                kind = "file"
            elif member.isdir():
                kind = "directory"
            elif member.issym() or member.islnk():
                kind = "link"
            else:
                kind = "other"
            error = None
            if kind == "other" and (member.size != 0 or member.type not in _SPECIAL_TAR_TYPES):
                error = "Unsupported TAR member type."
            yield _Entry(member.name, kind, member.size, error)
            archive.members.clear()
