"""Build evidence inventories and manage working copies."""

from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from functools import partial
import gzip
import hashlib
from itertools import count
import lzma
import logging
from pathlib import Path, PureWindowsPath
import os
import re
import stat
import tarfile
from typing import Any, BinaryIO
import zipfile
import zlib

from ..workspaces.workspace import local_path
from . import ileapp_file_seeker
from .archive_stream_recovery import ZipRecovery, open_recovered_zip_member, open_xz, scan_zip_recovery
from .cpio_reader import CpioFormatError, CpioMember, cpio_identification, open_cpio_member, scan_cpio
from .entry_identity import image_child_index
from .format_probe import (
    ARTIFACT_PREFIX_BYTES, EXTENDED_ARTIFACT_PREFIX_BYTES, _PROBE_BYTES, ZIP_END_SIGNATURE, ZIP_RECORD_SIGNATURES,
    plausible_zip_header, probe_file_format, secondary_archive_header,
)
from .limits import WorkspaceBudget, check_entry_limit


_BUFFER_SIZE = 1024 * 1024
_MAX_ARCHIVE_DEPTH = 32
_FILE_ERRORS = (OSError, ValueError, RuntimeError, EOFError, tarfile.TarError, zipfile.BadZipFile, zlib.error, lzma.LZMAError)
_UNSAFE_NAME_CHARS = frozenset('<>:"/\\|?*')
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
    *(f"{prefix}{suffix}" for prefix in ("COM", "LPT") for suffix in "123456789쨔짼쨀"),
}
_GZIP_MAGIC = b"\x1f\x8b"
ZIP_PACKAGE_POLICY = "structure_v2"
_ZIP_FIXED_FOOTER_POLICY = "structure"
_OPAQUE_ZIP_SUFFIXES = (
    ".docx", ".docm", ".dotx", ".dotm", ".xlsx", ".xlsm", ".xlsb", ".xltx", ".xltm",
    ".pptx", ".pptm", ".ppsx", ".ppsm", ".potx", ".potm",
    ".odt", ".ods", ".odp", ".odg", ".ott", ".ots", ".otp", ".epub",
    ".apk", ".aab", ".ipa", ".jar", ".war", ".ear", ".whl", ".vsix", ".kmz",
)


_SPECIAL_MODE_TYPES = {
    stat.S_IFIFO: "fifo",
    stat.S_IFCHR: "character_device",
    stat.S_IFBLK: "block_device",
    stat.S_IFSOCK: "socket",
}
_SPECIAL_TAR_TYPES = {
    tarfile.FIFOTYPE: "fifo",
    tarfile.CHRTYPE: "character_device",
    tarfile.BLKTYPE: "block_device",
}


@dataclass(frozen=True, slots=True)
class EvidenceEntry:
    sequence: int
    parent_sequence: int | None
    original_path: str
    kind: str
    status: str
    size: int | None = None
    sha256: str | None = None
    work_relative_path: str | None = None
    archive_member_index: int | None = None
    modified_at: str | None = None
    link_target: str | None = None
    error: str | None = None
    original_metadata: dict[str, Any] = field(default_factory=dict)
    archive_header: bytes = field(default=b"", repr=False, compare=False)
    zip_end_possible: bool = field(default=True, repr=False, compare=False)
    format_check: dict[str, Any] | None = field(default=None, repr=False, compare=False)
    path_collision: str | None = field(default=None, repr=False, compare=False)
    read_error: Exception | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class RecoveryTar:
    path: Path
    size_bytes: int
    sha256: str


@dataclass(frozen=True, slots=True)
class StageSelection:
    size_bytes: int | None
    sha256: str | None
    expand_archive: bool
    cached_tar: RecoveryTar | None = None


StageEntry = Callable[[int, EvidenceEntry | None, str, str, int | None, int | None], StageSelection | None]


@dataclass(frozen=True, slots=True)
class _LocalItem:
    path: Path
    kind: str
    information: os.stat_result | None = None
    link_target: str | None = None
    error: OSError | None = None


_FolderListings = dict[str, tuple[list[_LocalItem], OSError | None]]


@dataclass(frozen=True, slots=True)
class _ArchiveNotice:
    reason: str
    detail: str
    error_code: str


@dataclass(frozen=True, slots=True)
class _ArchiveCandidate:
    format: str | None = None
    notice: _ArchiveNotice | None = None
    error: Exception | None = None


@dataclass(frozen=True, slots=True)
class _Archive:
    entry: EvidenceEntry
    source: Path
    format: str | None
    contents: Path | None = None
    tar_copy: Path | None = None
    error: Exception | None = None
    notice: _ArchiveNotice | None = None
    zip_recovery: ZipRecovery | None = None
    cpio_members: tuple[CpioMember, ...] | None = None


class EvidenceReadError(OSError):
    """An inventory issue or an informational finding from the reader."""

    def __init__(
        self, sequence: int | None, operation: str, original_path: str, detail: str | Exception,
        *, affects_inventory: bool = True, reason: str | None = None, error_code: str | None = None,
        details: dict[str, Any] | None = None,
    ):
        super().__init__(str(detail))
        self.sequence = sequence
        self.operation = operation
        self.original_path = original_path
        self.detail = str(detail)
        self.read_error = detail if isinstance(detail, Exception) else None
        self.affects_inventory = affects_inventory
        self.reason = reason
        self.error_code = error_code
        self.details = details or {}


def iter_entries(
    source: Path,
    workspace: Path,
    input_format: str,
    *,
    report_issue: Callable[[EvidenceReadError], None] | None = None,
    preserve_unreadable_partitions: bool = False,
    retry_fat_by_path: bool = True,
    expand_standalone_gzip: bool = True,
    inspect_opaque_input: bool = False,
    recover_archives: bool = False,
    expand_cpio: bool = False,
    retained_windows_failures: frozenset[str] = frozenset(),
    budget: WorkspaceBudget | None = None,
    stage_entry: StageEntry | None = None,
    zip_package_policy: object = ZIP_PACKAGE_POLICY,
    prefer_archive_headers: bool = True,
) -> Iterator[EvidenceEntry]:
    """List evidence and copy regular files into the workspace."""
    reader = _Reader(
        workspace, report_issue, budget or WorkspaceBudget(workspace), stage_entry,
        zip_package_policy=zip_package_policy, expand_standalone_gzip=expand_standalone_gzip,
        retained_windows_failures=retained_windows_failures, recover_archives=recover_archives,
        prefer_archive_headers=prefer_archive_headers, expand_cpio=expand_cpio,
    )
    if input_format == "fs":
        if workspace.resolve().is_relative_to(source.resolve()):
            raise ValueError("The working directory must be outside the evidence folder.")
        root = _list_local(source)
        reader.source_root = source
        if stage_entry is None:
            with ThreadPoolExecutor(max_workers=4, thread_name_prefix='evidence-copy') as pool:
                listings = _list_folder_tree(root, pool)
                jobs = list(reader.plan_files(root, workspace, listings))
                reader.staged_keys = {os.fspath(item.path) for item, _, _ in jobs}
                reader.staged_copies = pool.map(reader.stage_planned, jobs, buffersize=4)
                yield from reader.walk_folder(root, source, workspace, None, listings)
        else:
            yield from reader.walk_folder(root, source, workspace, None, _list_folder_tree(root))
        return
    if input_format not in {"file", "img", "zip", "tar", "tar.gz", "gzip", "xz", "cpio"}:
        raise ValueError(f"Unsupported input format: {input_format}")

    if input_format == "file":
        source = ileapp_file_seeker.single_file_path(source)
    destination = reader.claim(workspace, source.name) if input_format != "img" else None
    root = reader.local_entry(_list_local(source), source.name, destination, None)
    archive = None
    if input_format not in {"file", "img"}:
        root, archive = reader.prepare_archive(root, depth=1, archive_format=input_format)
    elif input_format == "file" and inspect_opaque_input:
        root, archive = reader.prepare_archive(root, depth=1, notice_only=True)
    yield root
    if root.status != "ready":
        reader.issue(root, "read_input", root.read_error or root.error or "Unable to read input.")
    elif input_format == "img":
        yield from reader.walk_image(
            source, root, preserve_unreadable_partitions=preserve_unreadable_partitions,
            retry_fat_by_path=retry_fat_by_path,
        )
    elif archive is not None:
        yield from reader.expand_archive(archive, depth=1)


class _Reader:
    def __init__(
        self, workspace: Path, report_issue: Callable[[EvidenceReadError], None] | None, budget: WorkspaceBudget,
        stage_entry: StageEntry | None, *, zip_package_policy: object, expand_standalone_gzip: bool,
        retained_windows_failures: frozenset[str], recover_archives: bool, prefer_archive_headers: bool,
        expand_cpio: bool,
    ):
        self.workspace = workspace
        self.budget = budget
        self.report_issue = report_issue
        self.stage_entry = stage_entry
        self.zip_package_policy = zip_package_policy
        self.expand_for_recovery: dict[int, StageSelection] = {}
        self.expand_standalone_gzip = expand_standalone_gzip
        self.retained_windows_failures = retained_windows_failures
        self.recover_archives = recover_archives
        self.prefer_archive_headers = prefer_archive_headers
        self.expand_cpio = expand_cpio
        self.sequence = count()
        self.claimed: set[tuple[str, ...]] = set()
        self.collision_suffix: dict[tuple[str, ...], int] = {}
        self.path_collisions: dict[Path, str] = {}
        self.planned_paths = {}
        self.staged_keys = set()
        self.staged_copies = None

    def issue(
        self, entry: EvidenceEntry | None, operation: str, detail: str | Exception, *,
        path: str = ".", affects_inventory: bool = True, reason: str | None = None, error_code: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        issue = EvidenceReadError(
            entry.sequence if entry else None,
            operation,
            entry.original_path if entry else path,
            detail,
            affects_inventory=affects_inventory, reason=reason, error_code=error_code,
            details=details,
        )
        if self.report_issue is not None:
            self.report_issue(issue)
        elif affects_inventory:
            raise issue

    def claim(self, parent: Path, name: str) -> Path:
        check_entry_limit(len(self.claimed) + 1)
        safe_name = _safe_component(name)
        parent_key = tuple(part.casefold() for part in parent.relative_to(self.workspace).parts)
        name_key = (*parent_key, safe_name.casefold())
        if name_key not in self.claimed:
            self.claimed.add(name_key)
            return parent / safe_name

        base, suffix = os.path.splitext(safe_name)
        for number in count(self.collision_suffix.get(name_key, 2)):
            candidate = f"{base}~{number}{suffix}"
            candidate_key = (*parent_key, candidate.casefold())
            if candidate_key not in self.claimed:
                self.claimed.add(candidate_key)
                self.collision_suffix[name_key] = number + 1
                path = parent / candidate
                self.path_collisions[path] = (parent / safe_name).relative_to(self.workspace).as_posix()
                return path
        raise AssertionError("Path allocation did not terminate.")

    def entry(
        self,
        original_path: str,
        parent: EvidenceEntry | None,
        kind: str,
        destination: Path | None,
        *,
        opener: ileapp_file_seeker.Opener | None = None,
        size: int | None = None,
        error: str | Exception | None = None,
        format_path: Path | None = None,
        staged_future=None,
        staged_check=None,
        **metadata: Any,
    ) -> EvidenceEntry:
        sequence = next(self.sequence)
        check_entry_limit(sequence + 1)
        work_path = None
        digest = None
        read_error = error if isinstance(error, Exception) else None
        sample: tuple[bytes, int] | None = None
        expected = None
        if self.stage_entry is not None:
            expected = self.stage_entry(
                sequence, parent, original_path, kind, metadata.get("archive_member_index"),
                image_child_index(metadata.get("original_metadata")),
            )
        if error is not None:
            status = "failed"
        elif kind in {"link", "symlink", "hardlink", "reparse_point"}:
            status = "not_followed"
        elif kind == "other" and metadata.get("original_metadata", {}).get("special_file_type"):
            status = "metadata_only"
        elif kind not in {"file", "directory"}:
            status = "unsupported"
            error = "This entry is neither a regular file nor a directory."
        elif kind == "file" and self.stage_entry is not None and expected is None:
            status = "not_staged"
        else:
            status = "ready"
            try:
                if kind == "directory":
                    if destination is not None and (self.stage_entry is None or expected is not None):
                        destination.mkdir(parents=True, exist_ok=True)
                elif opener is None:
                    raise OSError("No binary stream is available for this regular file.")
                else:
                    if expected is not None and size is not None and size != expected.size_bytes:
                        raise OSError("The original file size differs from its registration.")
                    staged_size = expected.size_bytes if expected is not None else size
                    prefix = bytearray() if expected is None or expected.expand_archive else None
                    if staged_future is None:
                        size, digest = ileapp_file_seeker.stage_stream(
                            opener, destination, staged_size, budget=self.budget, sample=prefix, sample_limit=_PROBE_BYTES,
                        )
                    else:
                        staged_size, staged_digest, prefetched_prefix = staged_future.result()
                        staged_check()
                        size, digest = staged_size, staged_digest
                        prefix = bytearray(prefetched_prefix)
                    if expected is not None:
                        if (size, digest) != (expected.size_bytes, expected.sha256):
                            raise OSError("The original file does not match its registered SHA-256 and size.")
                        if expected.expand_archive:
                            self.expand_for_recovery[sequence] = expected
                    if prefix is not None:
                        sample = (bytes(prefix), size)
                if destination is not None and (self.stage_entry is None or expected is not None):
                    work_path = destination.relative_to(self.workspace).as_posix()
            except _FILE_ERRORS as exc:
                status = "failed"
                error = read_error = exc
        format_check = None
        archive_header = b""
        zip_end_possible = True
        if sample is not None and status == "ready":
            format_check = probe_file_format(
                destination or format_path, entry_type=kind, access_state=status, sha256=digest, sample=sample,
            )
            format_check["scope"]["secondary_archive_header"] = (
                "cpio" if format_check["format"] == "cpio" else secondary_archive_header(sample[0])
            )
            format_check["artifact_prefix_sha256"] = hashlib.sha256(sample[0][:ARTIFACT_PREFIX_BYTES]).hexdigest()
            if len(sample[0]) > ARTIFACT_PREFIX_BYTES:
                format_check["artifact_extended_prefix_sha256"] = hashlib.sha256(
                    sample[0][:EXTENDED_ARTIFACT_PREFIX_BYTES],
                ).hexdigest()
            archive_header = sample[0][:tarfile.BLOCKSIZE]
            # A complete sample can rule out a ZIP footer without reopening the file.
            zip_end_possible = len(sample[0]) != sample[1] or ZIP_END_SIGNATURE in sample[0]
        path_collision = None
        if destination is not None and self.path_collisions:
            path = destination
            while path != self.workspace:
                if path in self.path_collisions:
                    path_collision = self.path_collisions[path]
                    break
                path = path.parent
        return EvidenceEntry(
            sequence, parent.sequence if parent else None, original_path, kind, status,
            size=size, sha256=digest, work_relative_path=work_path, error=str(error) if error is not None else None,
            archive_header=archive_header, zip_end_possible=zip_end_possible, format_check=format_check,
            path_collision=path_collision,
            read_error=read_error, **metadata,
        )

    def local_entry(
        self, item: _LocalItem, name: str, destination: Path | None, parent: EvidenceEntry | None,
        *, staged_future=None,
    ) -> EvidenceEntry:
        information = item.information
        if information is None:
            return self.entry(name, parent, item.kind, destination, error=item.error)
        original_metadata = {
            "mode": information.st_mode, "mtime_ns": information.st_mtime_ns,
            "modified_at_source": "local_filesystem",
        }
        if item.kind == "other" and (special_type := _SPECIAL_MODE_TYPES.get(stat.S_IFMT(information.st_mode))):
            original_metadata["special_file_type"] = special_type
        error = None
        if item.kind == "file" and name in self.retained_windows_failures:
            # These older entries have no registered hash for replay.
            error = OSError("Source changed before it could be read.")
        return self.entry(
            name, parent, item.kind, destination,
            opener=lambda: _open_local(item.path, information),
            error=error,
            format_path=item.path,
            size=information.st_size if item.kind == "file" else None,
            link_target=item.link_target, modified_at=_timestamp(information.st_mtime, timezone.utc),
            original_metadata=original_metadata,
            staged_future=staged_future,
            staged_check=lambda: _check_local_snapshot(item),
        )

    def _stage_local(self, item, destination):
        prefix = bytearray()
        size, digest = ileapp_file_seeker.stage_stream(
            lambda: _open_local(item.path, item.information), destination, item.information.st_size,
            budget=self.budget, sample=prefix, sample_limit=_PROBE_BYTES,
        )
        return size, digest, bytes(prefix)

    def _folder_children(self, children, root, work_folder):
        for child in children:
            name = child.path.relative_to(root).as_posix()
            key = os.fspath(child.path)
            destination = self.planned_paths[key] if self.staged_copies is not None else self.claim(work_folder, child.path.name)
            future = None
            if key in self.staged_keys:
                for copied_key, value, error in self.staged_copies:
                    if copied_key == key:
                        future = Future()
                        if error is None:
                            future.set_result(value)
                        else:
                            future.set_exception(error)
                        break
                    if error is not None and not isinstance(error, _FILE_ERRORS):
                        raise error
                else:
                    raise RuntimeError('The ordered filesystem copy plan ended before its entry.')
            yield child, name, destination, future

    def plan_files(self, folder, work_folder, listings):
        children, error = listings[os.fspath(folder.path)]
        if error is not None:
            return
        for child in children:
            destination = self.claim(work_folder, child.path.name)
            self.planned_paths[os.fspath(child.path)] = destination
            if child.kind == 'directory':
                yield from self.plan_files(child, destination, listings)
            elif (child.kind == 'file' and child.error is None and child.information is not None
                  and child.path.relative_to(self.source_root).as_posix() not in self.retained_windows_failures):
                yield child, destination, folder

    def stage_planned(self, job):
        item, destination, folder = job
        try:
            _check_folder(folder)
            return os.fspath(item.path), self._stage_local(item, destination), None
        except BaseException as error:
            return os.fspath(item.path), None, error

    def walk_folder(
        self, folder: _LocalItem, root: Path, work_folder: Path, parent: EvidenceEntry | None, listings: _FolderListings,
    ) -> Iterator[EvidenceEntry]:
        children, error = listings.pop(os.fspath(folder.path))
        try:
            if error is not None:
                raise error
            _check_folder(folder)
        except OSError as exc:
            self.issue(parent, "enumerate_folder", exc, path=folder.path.relative_to(root).as_posix())
            return
        nested: list[_Archive] = []
        for child, name, destination, future in self._folder_children(children, root, work_folder):
            entry = self.local_entry(child, name, destination, parent, staged_future=future)
            entry, archive = self.prepare_archive(entry, depth=1)
            yield entry
            if entry.status == "ready" and entry.kind == "directory":
                yield from self.walk_folder(child, root, destination, entry, listings)
            if archive is not None:
                nested.append(archive)
        for archive in nested:
            yield from self.expand_archive(archive, depth=1)

    def prepare_archive(
        self, entry: EvidenceEntry, depth: int, archive_format: str | None = None,
        *, notice_only: bool = False,
    ) -> tuple[EvidenceEntry, _Archive | None]:
        if entry.status != "ready" or entry.kind != "file" or entry.work_relative_path is None:
            return entry, None
        selection = self.expand_for_recovery.get(entry.sequence)
        if self.stage_entry is not None and selection is None:
            return entry, None
        source = self.workspace / entry.work_relative_path
        try:
            if archive_format is None or (
                archive_format == "zip" and self.recover_archives and _is_cfnetwork_download(entry.original_path)
            ):
                candidate = _archive_candidate(
                    source, entry.original_path, entry.archive_header,
                    legacy_empty_tar=not self.expand_standalone_gzip, zip_package_policy=self.zip_package_policy,
                    recover_archives=self.recover_archives, prefer_archive_headers=self.prefer_archive_headers,
                    expand_cpio=self.expand_cpio, zip_end_possible=entry.zip_end_possible,
                )
                if archive_format is None:
                    if candidate.notice is not None:
                        return entry, _Archive(entry, source, None, notice=candidate.notice)
                    if notice_only and candidate.format not in {"xz", "partial_zip"}:
                        return entry, None
                    archive_format = candidate.format
                    if candidate.error is not None:
                        return entry, _Archive(entry, source, archive_format, error=candidate.error)
                elif candidate.format == "partial_zip":
                    archive_format = candidate.format
            if archive_format in (None, "file") or (archive_format == "gzip" and not self.expand_standalone_gzip):
                return entry, None
            if depth > _MAX_ARCHIVE_DEPTH:
                raise OSError(f"Nested archive depth exceeds {_MAX_ARCHIVE_DEPTH}.")
            if archive_format == "partial_zip":
                recovery = _safe_zip_recovery(scan_zip_recovery(source))
                if not recovery.members and not plausible_zip_header(entry.archive_header):
                    notice = _ArchiveNotice(
                        "ARCHIVE_SIGNATURE_UNVERIFIED", "The ZIP-like signature did not yield a verifiable member.",
                        "PARSE_INVALID_HEADER",
                    )
                    return entry, _Archive(entry, source, None, notice=notice)
                result = {
                    "kind": "partial_zip", "completeness": "incomplete", "container_sha256": entry.sha256,
                    "container_size": entry.size, "verified_member_count": len(recovery.members),
                    "unrecovered_start": recovery.boundary_offset, "unrecovered_end": entry.size,
                    "boundary_reason": recovery.boundary_reason,
                }
                entry = replace(entry, original_metadata={**entry.original_metadata, "archive_recovery_result": result})
                return entry, _Archive(entry, source, archive_format, zip_recovery=recovery)
            if archive_format == "cpio":
                members = scan_cpio(source)
                entry = replace(entry, original_metadata={**entry.original_metadata, "cpio_member_count": len(members)})
                return entry, _Archive(entry, source, archive_format, cpio_members=members)
            if archive_format != "tar.gz":
                return entry, _Archive(entry, source, archive_format)

            contents = self.claim(source.parent, f"{source.name}.contents")
            tar_copy = self.claim(contents, ".cerberus-work") / "source.tar"
            cache = selection.cached_tar if selection is not None else None
            snapshot = self.stage_cached_tar(cache, tar_copy) if cache is not None else None
            size, sha256 = snapshot if snapshot is not None else ileapp_file_seeker.stage_tar_gz(source, tar_copy, self.budget)
            locator = {
                "work_relative_path": tar_copy.relative_to(self.workspace).as_posix(),
                "size_bytes": size,
                "sha256": sha256,
            }
            entry = replace(entry, original_metadata={**entry.original_metadata, "uncompressed_tar": locator})
            return entry, _Archive(entry, source, archive_format, contents, tar_copy)
        except _FILE_ERRORS as exc:
            return entry, _Archive(entry, source, archive_format, error=exc)

    def stage_cached_tar(self, cache: RecoveryTar, destination: Path) -> tuple[int, str] | None:
        try:
            source = local_path(cache.path, must_exist=True)
            before = source.lstat()
            if _local_kind(before) != "file" or before.st_size != cache.size_bytes:
                return None
            @contextmanager
            def verified_cache() -> Iterator[BinaryIO]:
                with _open_local(source, before) as stream:
                    # Check the cache before charging the copy to the budget.
                    if hashlib.file_digest(stream, "sha256").hexdigest() != cache.sha256:
                        raise OSError("The active work TAR does not match its registered SHA-256.")
                    stream.seek(0)
                    yield stream

            snapshot = ileapp_file_seeker.stage_stream(
                verified_cache, destination, cache.size_bytes, budget=self.budget,
            )
        except (OSError, ValueError):
            return None
        if snapshot != (cache.size_bytes, cache.sha256):
            destination.unlink()
            return None
        return snapshot

    def expand_archive(self, archive: _Archive, depth: int) -> Iterator[EvidenceEntry]:
        container = archive.entry
        if archive.notice is not None:
            notice = archive.notice
            self.issue(
                container, "expand_archive", notice.detail, affects_inventory=False,
                reason=notice.reason, error_code=notice.error_code,
            )
            return
        if archive.error is not None:
            self.archive_issue(container, archive.error)
            return
        if archive.zip_recovery is not None:
            has_members = bool(archive.zip_recovery.members)
            self.issue(
                container, "recover_archive", "ZIP recovery ended at the recorded boundary.", affects_inventory=False,
                reason="ARCHIVE_PARTIAL_RECOVERY" if has_members else "ARCHIVE_INCOMPLETE_DOWNLOAD",
                error_code="PARSE_TRUNCATED_RECORD", details=container.original_metadata["archive_recovery_result"],
            )
            if not has_members:
                return
        source = archive.source
        contents_name = f"{source.name}.contents"
        if os.name == "nt" and len(str(source.parent / contents_name)) >= 190:
            digest = hashlib.sha256(source.name.encode("utf-8", errors="surrogatepass")).hexdigest()[:16]
            contents_name = f"archive-{digest}"
        contents = archive.contents or self.claim(source.parent, contents_name)
        resolve_member_path = self.member_paths(contents)
        nested: list[_Archive] = []
        try:
            contents.mkdir(exist_ok=archive.tar_copy is not None)
            if archive.format == "zip":
                members = self.walk_zip(source, container, resolve_member_path)
            elif archive.format in {"tar", "tar.gz"}:
                members = self.walk_tar(archive.tar_copy or source, container, resolve_member_path, archive.format)
            elif archive.format == "gzip":
                members = self.walk_gzip(source, container, resolve_member_path)
            elif archive.format == "xz":
                members = self.walk_xz(source, container, resolve_member_path)
            elif archive.cpio_members is not None:
                members = self.walk_cpio(source, container, resolve_member_path, archive.cpio_members)
            elif archive.zip_recovery is not None:
                members = self.walk_partial_zip(source, container, resolve_member_path, archive.zip_recovery)
            else:
                raise ValueError("Archive has no supported expansion format.")
            with closing(members):
                for entry in members:
                    entry, child_archive = self.prepare_archive(entry, depth=depth + 1)
                    yield entry
                    if child_archive is not None:
                        nested.append(child_archive)
        except _FILE_ERRORS as exc:
            self.archive_issue(container, exc)
        for child_archive in nested:
            yield from self.expand_archive(child_archive, depth=depth + 1)

    def archive_issue(self, container: EvidenceEntry, error: Exception) -> None:
        if isinstance(error, NotImplementedError):
            self.issue(container, "expand_archive", error, reason="ARCHIVE_FORMAT_UNSUPPORTED",
                       error_code="UNSUPPORTED_VERSION")
        elif isinstance(error, (zipfile.BadZipFile, tarfile.TarError, gzip.BadGzipFile, zlib.error, lzma.LZMAError,
                                CpioFormatError, EOFError)):
            error_code = "PARSE_TRUNCATED_RECORD" if isinstance(error, EOFError) else "PARSE_INVALID_HEADER"
            if isinstance(error, gzip.BadGzipFile) and str(error).startswith("CRC check failed"):
                error_code = "PARSE_CHECKSUM_MISMATCH"
            self.issue(container, "expand_archive", error, reason="ARCHIVE_CORRUPT", error_code=error_code)
        else:
            self.issue(container, "expand_archive", error)

    def member_paths(self, contents: Path) -> Callable[[str, str], Path]:
        directories: dict[tuple[str, ...], Path] = {(): contents}
        explicit_directories: set[tuple[str, ...]] = set()

        def resolve(name: str, kind: str) -> Path:
            parts = _member_parts(name)
            if not parts:
                if kind != "directory":
                    raise ValueError("Archive member path is empty.")
                return contents
            if os.name == "nt" and len(str(contents.joinpath(*parts))) >= 240:
                digest = hashlib.sha256(name.encode("utf-8", errors="surrogatepass")).hexdigest()[:24]
                suffix = Path(parts[-1]).suffix[:10] if kind == "file" else ""
                return self.claim(contents, f"member-{digest}{suffix}")
            work_dir = contents
            for index, component in enumerate(parts[:-1], start=1):
                prefix = parts[:index]
                if prefix not in directories:
                    directories[prefix] = self.claim(work_dir, component)
                work_dir = directories[prefix]
            if kind == "directory" and parts not in explicit_directories:
                explicit_directories.add(parts)
                if parts not in directories:
                    directories[parts] = self.claim(work_dir, parts[-1])
                return directories[parts]
            return self.claim(work_dir, parts[-1])

        return resolve

    def archive_entry(
        self,
        name: str,
        container: EvidenceEntry,
        kind: str,
        resolve_path: Callable[[str, str], Path],
        **metadata: Any,
    ) -> EvidenceEntry:
        try:
            destination = resolve_path(name, kind)
        except ValueError as exc:
            metadata["error"] = exc
            destination = None
        return self.entry(name, container, kind, destination, **metadata)

    def walk_gzip(
        self, source: Path, container: EvidenceEntry, resolve_path: Callable[[str, str], Path],
    ) -> Iterator[EvidenceEntry]:
        _validate_gzip_header(container.archive_header)
        entry = self.archive_entry(
            _gzip_payload_name(container.original_path), container, "file", resolve_path,
            opener=partial(gzip.open, source, "rb"), archive_member_index=0,
            original_metadata={"archive_format": "gzip"},
        )
        if entry.read_error is not None:
            raise entry.read_error
        yield entry

    def walk_xz(
        self, source: Path, container: EvidenceEntry, resolve_path: Callable[[str, str], Path],
    ) -> Iterator[EvidenceEntry]:
        entry = self.archive_entry(
            _stream_payload_name(container.original_path, ".xz"), container, "file", resolve_path,
            opener=partial(open_xz, source), archive_member_index=0,
            original_metadata={
                "archive_format": "xz", "archive_recovery": {"kind": "xz", "container_sha256": container.sha256},
            },
        )
        if entry.read_error is not None:
            raise entry.read_error
        yield entry

    def walk_partial_zip(
        self, source: Path, container: EvidenceEntry, resolve_path: Callable[[str, str], Path], recovery: ZipRecovery,
    ) -> Iterator[EvidenceEntry]:
        for index, member in enumerate(recovery.members):
            kind = "directory" if member.is_directory else "file"
            entry = self.archive_entry(
                member.name, container, kind, resolve_path,
                opener=partial(open_recovered_zip_member, source, member),
                size=member.size if kind == "file" else None, archive_member_index=index,
                original_metadata={
                    "archive_format": "zip", "archive_recovery": {
                        "kind": "partial_zip", "container_sha256": container.sha256,
                        "header_offset": member.header_offset, "data_offset": member.data_offset,
                        "end_offset": member.end_offset, "crc32": f"{member.crc32:08x}",
                        "compressed_size": member.compressed_size, "compression_method": member.compression_method,
                    },
                },
            )
            if entry.read_error is not None:
                raise entry.read_error
            yield entry

    def walk_zip(
        self, source: Path, container: EvidenceEntry, resolve_path: Callable[[str, str], Path],
    ) -> Iterator[EvidenceEntry]:
        with ileapp_file_seeker.zip_members(source) as members:
            for index, member, opener in members:
                mode = member.external_attr >> 16 if member.create_system == 3 else 0
                encrypted = bool(member.flag_bits & 1)
                name = member.orig_filename
                if member.is_dir():
                    kind = "directory"
                elif stat.S_ISLNK(mode):
                    kind = "symlink"
                elif stat.S_IFMT(mode) not in {0, stat.S_IFREG}:
                    kind = "other"
                else:
                    kind = "file"
                try:
                    modified_at = datetime(*member.date_time).isoformat()
                except ValueError:
                    modified_at = None
                link_target = None
                if self.stage_entry is None and kind == "symlink" and not encrypted and member.file_size <= 65536:
                    try:
                        with opener() as stream:
                            link_target = os.fsdecode(stream.read(65537))
                    except _FILE_ERRORS:
                        pass
                member_metadata = {
                    "archive_format": "zip", "zip_header_offset": member.header_offset,
                    "compressed_size": member.compress_size, "crc32": f"{member.CRC:08x}",
                    "compression_method": member.compress_type, "mode": mode,
                }
                if kind == "other" and member.file_size == 0 and (special_type := _SPECIAL_MODE_TYPES.get(stat.S_IFMT(mode))):
                    member_metadata["special_file_type"] = special_type
                yield self.archive_entry(
                    name, container, kind, resolve_path,
                    opener=opener,
                    size=member.file_size if kind == "file" else None,
                    archive_member_index=index, modified_at=modified_at, link_target=link_target,
                    error=NotImplementedError("ZIP member is encrypted.") if encrypted else None,
                    original_metadata=member_metadata,
                )

    def walk_cpio(
        self, source: Path, container: EvidenceEntry, resolve_path: Callable[[str, str], Path],
        members: tuple[CpioMember, ...],
    ) -> Iterator[EvidenceEntry]:
        for member in members:
            metadata = {
                "archive_format": "cpio", "cpio_format": "newc", "container_sha256": container.sha256,
                "cpio_header_offset": member.header_offset, "cpio_data_offset": member.data_offset,
                "inode": member.inode, "mode": member.mode, "uid": member.uid, "gid": member.gid,
                "nlink": member.nlink, "device_major": member.device_major, "device_minor": member.device_minor,
                "rdevice_major": member.rdevice_major, "rdevice_minor": member.rdevice_minor,
            }
            if member.link_target_index is not None:
                metadata["cpio_link_target_index"] = member.link_target_index
            if member.kind == "other" and member.size == 0:
                special_type = _SPECIAL_MODE_TYPES.get(stat.S_IFMT(member.mode))
                if special_type:
                    metadata["special_file_type"] = special_type
            yield self.archive_entry(
                member.name, container, member.kind, resolve_path,
                opener=partial(open_cpio_member, source, member) if member.kind == "file" else None,
                size=member.size if member.kind == "file" else None,
                archive_member_index=member.index, modified_at=_timestamp(member.mtime, timezone.utc),
                link_target=member.link_target, original_metadata=metadata,
            )

    def walk_tar(
        self,
        source: Path,
        container: EvidenceEntry,
        resolve_path: Callable[[str, str], Path],
        archive_format: str,
    ) -> Iterator[EvidenceEntry]:
        with ileapp_file_seeker.tar_members(source, _StrictTarInfo) as members:
            listed, scan_error = _list_readable(members)
            for index, member, opener in listed:
                if member.isdir():
                    kind = "directory"
                elif member.issym():
                    kind = "symlink"
                elif member.islnk():
                    kind = "hardlink"
                elif member.isreg():
                    kind = "file"
                else:
                    kind = "other"
                member_metadata = {
                    "archive_format": archive_format,
                    "offset_basis": "uncompressed_tar",
                    "tar_header_offset": member.offset, "tar_data_offset": member.offset_data,
                    "mode": member.mode, "uid": member.uid, "gid": member.gid,
                }
                if archive_format == "tar.gz":
                    member_metadata["uncompressed_tar"] = container.original_metadata["uncompressed_tar"]
                if kind == "other" and member.size == 0 and (special_type := _SPECIAL_TAR_TYPES.get(member.type)):
                    member_metadata["special_file_type"] = special_type
                    member_metadata["tar_type_flag"] = member.type.decode("ascii")
                yield self.archive_entry(
                    member.name, container, kind, resolve_path,
                    opener=opener,
                    size=member.size if kind == "file" else None,
                    archive_member_index=index, modified_at=_timestamp(member.mtime, timezone.utc),
                    link_target=member.linkname if member.issym() or member.islnk() else None,
                    original_metadata=member_metadata,
                )
            if scan_error is not None:
                raise scan_error

    def walk_image(
        self, source: Path, root: EvidenceEntry, *, preserve_unreadable_partitions: bool, retry_fat_by_path: bool,
    ) -> Iterator[EvidenceEntry]:
        from .image_reader import iter_image_entries, resolve_image_links

        contents = self.claim(self.workspace, f"{source.name}.contents")
        resolve_path = self.member_paths(contents)
        directories: dict[str, EvidenceEntry] = {}
        directory_instances: dict[tuple[int, int], EvidenceEntry] = {}
        nested: list[_Archive] = []
        try:
            before = source.lstat()
            if _local_kind(before) != "file" or (
                (before.st_size, before.st_mtime_ns) != (root.size, root.original_metadata["mtime_ns"])
            ):
                raise OSError("Disk image changed after hashing.")
            members, scan_error = _list_readable(
                iter_image_entries(
                    source, preserve_unreadable_partitions=preserve_unreadable_partitions,
                    retry_fat_by_path=retry_fat_by_path,
                ),
            )
            if self.recover_archives:
                members = resolve_image_links(members, scan_complete=scan_error is None)
            if _stat_signature(before) != _stat_signature(source.lstat()):
                raise OSError("Disk image changed while its filesystem was being listed.")
            contents.mkdir()
            for member in members:
                resolve_member = resolve_path
                if member.parent_directory_id is not None:
                    parent = directory_instances.get(member.parent_directory_id)
                    if parent is None:
                        raise OSError("An image entry has no enumerated parent directory.")
                    if parent.work_relative_path:
                        parent_work = self.workspace / parent.work_relative_path
                        name = member.locator.get("original_name") or member.logical_path.rsplit("/", 1)[-1]
                        resolve_member = lambda _path, _kind: self.claim(parent_work, name)
                else:
                    parent = directories.get(member.parent_logical_path or "", root)
                entry = self.archive_entry(
                    member.logical_path, parent, member.entry_type, resolve_member,
                    opener=member.open_binary, size=member.size_bytes,
                    modified_at=member.modified_at, link_target=member.link_target,
                    error=member.error, original_metadata=member.locator,
                )
                archive = None
                if not member.locator.get("raw_partition"):
                    entry, archive = self.prepare_archive(entry, depth=1)
                yield entry
                if entry.kind == "directory":
                    directories.setdefault(member.logical_path, entry)
                    if member.directory_id is not None:
                        directory_instances[member.directory_id] = entry
                if archive is not None:
                    nested.append(archive)
            if _stat_signature(before) != _stat_signature(source.lstat()):
                raise OSError("Disk image changed while its filesystem was being read.")
            if scan_error is not None:
                raise scan_error
        except _FILE_ERRORS as exc:
            self.issue(root, "read_image", exc)
        for archive in nested:
            yield from self.expand_archive(archive, depth=1)


def _list_readable[T](entries: Iterator[T]) -> tuple[list[T], Exception | None]:
    listed: list[T] = []
    try:
        for entry in entries:
            check_entry_limit(len(listed) + 1)
            listed.append(entry)
    except _FILE_ERRORS as error:
        return listed, error
    return listed, None


def _list_local(path: Path) -> _LocalItem:
    try:
        information = path.lstat()
    except OSError as error:
        return _LocalItem(path, "other", error=error)
    kind = _local_kind(information)
    link_target = None
    if kind in {"symlink", "reparse_point"}:
        try:
            link_target = os.readlink(path)
        except OSError:
            pass
    return _LocalItem(path, kind, information, link_target)


def _check_folder(folder: _LocalItem) -> None:
    if folder.error is not None:
        raise folder.error
    if folder.information is None or folder.kind != "directory":
        raise OSError("The source is not a regular directory.")
    if _signature_changed(folder.path, _stat_signature(folder.information), _stat_signature(folder.path.lstat())):
        raise OSError("The source directory changed after it was found.")


def _check_local_snapshot(item: _LocalItem) -> None:
    if _stat_signature(item.information) != _stat_signature(item.path.lstat()):
        raise OSError("Source changed before the staged entry could be registered.")


def _list_folder_tree(root: _LocalItem, pool=None) -> _FolderListings:
    listings: _FolderListings = {}
    pending = [root]
    entries_seen = 0
    while pending:
        folder = pending.pop()
        key = os.fspath(folder.path)
        try:
            _check_folder(folder)
            children = ileapp_file_seeker.directory_entries(folder.path)
            entries_seen += len(children)
            check_entry_limit(entries_seen)
            children.sort(key=lambda child: (child.name.casefold(), child.name))
            paths = (Path(child.path) for child in children)
            items = list(pool.map(_list_local, paths, buffersize=8)) if pool is not None else [_list_local(path) for path in paths]
            _check_folder(folder)
        except OSError as error:
            listings[key] = ([], error)
            continue
        listings[key] = (items, None)
        pending.extend(item for item in reversed(items) if item.kind == "directory")
    return listings


def _safe_component(name: str) -> str:
    safe = "".join(
        "_" if char in _UNSAFE_NAME_CHARS or ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF else char
        for char in name
    ).rstrip(" .")
    if not safe or safe.split(".", 1)[0].rstrip(" ").upper() in _WINDOWS_RESERVED:
        safe = f"_{safe}"
    if len(safe.encode("utf-16-le")) > 440 or len(safe.encode("utf-8")) > 220:
        digest = hashlib.sha256(name.encode("utf-8", errors="surrogatepass")).hexdigest()[:16]
        stem, suffix = os.path.splitext(safe)
        safe = f"{stem[:40]}~{digest}{suffix[:10]}"
    return safe


def _member_parts(name: str) -> tuple[str, ...]:
    if not name or "\x00" in name or name.startswith(("/", "\\")) or PureWindowsPath(name).drive:
        raise ValueError("Archive member has an invalid or absolute path.")
    parts = tuple(part for part in name.replace("\\", "/").split("/") if part and part != ".")
    if ".." in parts:
        raise ValueError("Archive member path attempts to traverse outside its parent.")
    return parts


def _archive_candidate(
    source: Path, original_name: str, header: bytes, *, probe_embedded_zip: bool = False,
    legacy_empty_tar: bool = False, recover_archives: bool = False, zip_package_policy: object = ZIP_PACKAGE_POLICY,
    prefer_archive_headers: bool = True, expand_cpio: bool = False, zip_end_possible: bool = True,
) -> _ArchiveCandidate:
    name = original_name.casefold()
    zip_suffix = name.endswith(".zip")
    # Unversioned and PR14 registrations used package suffixes for nested ZIPs.
    structure_policy = zip_package_policy in (ZIP_PACKAGE_POLICY, _ZIP_FIXED_FOOTER_POLICY)
    zip_signature = header.startswith(ZIP_RECORD_SIGNATURES)
    if zip_signature or (probe_embedded_zip and zip_end_possible and header and zipfile.is_zipfile(source)):
        if not structure_policy and name.endswith(_OPAQUE_ZIP_SUFFIXES):
            return _ArchiveCandidate("file")
        return _zip_candidate(
            source, zip_suffix=zip_suffix, plausible=not zip_signature or plausible_zip_header(header),
            cfnetwork_download=_is_cfnetwork_download(name),
            recover_download=recover_archives and header.startswith(ZIP_RECORD_SIGNATURES[0]),
            legacy_package_markers=not structure_policy,
        )
    if expand_cpio and (cpio_variant := cpio_identification(header)):
        if cpio_variant == "newc":
            return _ArchiveCandidate("cpio")
        return _ArchiveCandidate(notice=_ArchiveNotice(
            "ARCHIVE_FORMAT_UNSUPPORTED", f"CPIO variant {cpio_variant} is unsupported.", "UNSUPPORTED_FORMAT",
        ))
    tar_header = header[:tarfile.BLOCKSIZE]
    if _has_tar_header(tar_header):
        return _ArchiveCandidate("tar")
    archive_header = secondary_archive_header(header)
    if prefer_archive_headers and archive_header is not None:
        return _secondary_archive_candidate(archive_header, recover_archives)
    if name.endswith((".tar.gz", ".tgz")):
        return _ArchiveCandidate("tar.gz")
    if header.startswith(_GZIP_MAGIC):
        try:
            with gzip.open(source, "rb") as stream:
                inner = stream.read(tarfile.BLOCKSIZE)
        except (OSError, EOFError, zlib.error) as error:
            return _ArchiveCandidate("gzip", error=error)
        if _has_tar_header(inner) or (legacy_empty_tar and inner == bytes(tarfile.BLOCKSIZE)):
            return _ArchiveCandidate("tar.gz")
        return _ArchiveCandidate("gzip")
    if name.endswith(".tar"):
        return _ArchiveCandidate("tar")
    if not probe_embedded_zip and structure_policy and zip_end_possible and _zip_after_preamble(
        source, name, header, fixed_footer_only=zip_package_policy == _ZIP_FIXED_FOOTER_POLICY,
    ):
        return _zip_candidate(source, zip_suffix=zip_suffix, plausible=True)
    if name.endswith(".gz"):
        return _ArchiveCandidate(notice=_ArchiveNotice(
            "ARCHIVE_EXTENSION_MISMATCH", "The .gz suffix does not match a GZIP signature.",
            "PARSE_INVALID_HEADER",
        ))
    if zip_suffix and archive_header != "xz":
        return _zip_candidate(source, zip_suffix=True, plausible=False, legacy_package_markers=not structure_policy)
    if archive_header is not None:
        return _secondary_archive_candidate(archive_header, recover_archives)
    if expand_cpio and name.endswith(".cpio"):
        return _ArchiveCandidate(notice=_ArchiveNotice(
            "ARCHIVE_EXTENSION_MISMATCH", "The .cpio suffix does not match a recognized CPIO signature.",
            "PARSE_INVALID_HEADER",
        ))
    if name.endswith((".xz", ".bz2", ".7z", ".rar")):
        return _ArchiveCandidate(notice=_ArchiveNotice(
            "ARCHIVE_EXTENSION_MISMATCH", "The archive suffix does not match a recognized archive header.",
            "PARSE_INVALID_HEADER",
        ))
    return _ArchiveCandidate()


def _secondary_archive_candidate(archive_format: str, recover_archives: bool) -> _ArchiveCandidate:
    if archive_format == "xz" and recover_archives:
        return _ArchiveCandidate("xz")
    detail = "XZ expansion is unsupported." if archive_format == "xz" else "The identified archive format is unsupported."
    return _ArchiveCandidate(notice=_ArchiveNotice("ARCHIVE_FORMAT_UNSUPPORTED", detail, "UNSUPPORTED_FORMAT"))


def _zip_candidate(
    source: Path, *, zip_suffix: bool, plausible: bool, cfnetwork_download: bool = False,
    recover_download: bool = False, legacy_package_markers: bool = False,
) -> _ArchiveCandidate:
    try:
        if _structured_zip(source, legacy=legacy_package_markers):
            return _ArchiveCandidate("file")
    except NotImplementedError as error:
        return _ArchiveCandidate("zip", error=error)
    except zipfile.BadZipFile as error:
        if cfnetwork_download and (plausible or recover_download):
            try:
                if not _has_zip_end_record(source):
                    if recover_download:
                        return _ArchiveCandidate("partial_zip")
                    return _ArchiveCandidate(notice=_ArchiveNotice(
                        "ARCHIVE_INCOMPLETE_DOWNLOAD", "The CFNetwork download is missing a complete ZIP end record.",
                        "PARSE_TRUNCATED_RECORD",
                    ))
            except OSError as read_error:
                return _ArchiveCandidate("zip", error=read_error)
        if plausible:
            return _ArchiveCandidate("zip", error=error)
        if zip_suffix:
            return _ArchiveCandidate(notice=_ArchiveNotice(
                "ARCHIVE_EXTENSION_MISMATCH", "The .zip suffix does not match a readable ZIP structure.",
                "PARSE_INVALID_HEADER",
            ))
        return _ArchiveCandidate(notice=_ArchiveNotice(
            "ARCHIVE_SIGNATURE_UNVERIFIED", "The ZIP-like signature does not establish a readable ZIP structure.",
            "PARSE_INVALID_HEADER",
        ))
    except OSError as error:
        return _ArchiveCandidate("zip", error=error)
    return _ArchiveCandidate("zip")


def _is_cfnetwork_download(name: str) -> bool:
    basename = name.replace("\\", "/").rsplit("/", 1)[-1].casefold()
    return basename.startswith("cfnetworkdownload_") and basename.endswith(".tmp")


def _has_zip_end_record(source: Path) -> bool:
    # The fixed end record can be followed by a comment of up to 65,535 bytes.
    record_size = 22
    with source.open("rb") as stream:
        size = stream.seek(0, os.SEEK_END)
        window = min(size, record_size + 65535)
        stream.seek(size - window)
        tail = stream.read(window)
    end = len(tail)
    while (offset := tail.rfind(ZIP_END_SIGNATURE, 0, end)) != -1:
        record_end = offset + record_size
        if record_end <= len(tail):
            comment_size = int.from_bytes(tail[record_end - 2:record_end], "little")
            if record_end + comment_size <= len(tail):
                return True
        end = offset
    return False


def _gzip_payload_name(original_path: str) -> str:
    return _stream_payload_name(original_path, ".gz")


def _stream_payload_name(original_path: str, suffix: str) -> str:
    name = original_path.replace("\\", "/").rsplit("/", 1)[-1]
    payload = name[:-len(suffix)] if name.casefold().endswith(suffix) else f"{name}.decompressed"
    return "payload" if payload in {"", ".", ".."} or PureWindowsPath(payload).drive else payload


def _safe_zip_recovery(recovery: ZipRecovery) -> ZipRecovery:
    for index, member in enumerate(recovery.members):
        try:
            if not _member_parts(member.name) or (member.is_directory and member.size):
                raise ValueError("Invalid ZIP member path or directory payload.")
        except ValueError:
            return replace(
                recovery, members=recovery.members[:index], boundary_offset=member.header_offset,
                boundary_reason="unsafe_member_path",
            )
    return recovery


def _validate_gzip_header(header: bytes) -> None:
    if not header.startswith(_GZIP_MAGIC):
        raise gzip.BadGzipFile("GZIP stream signature is missing.")
    if len(header) >= 4 and header[3] & 0xE0:
        raise gzip.BadGzipFile("GZIP header contains nonzero reserved flags.")


def _zip_after_preamble(source: Path, name: str, header: bytes, *, fixed_footer_only: bool) -> bool:
    if len(header) < 22:
        return False
    if not fixed_footer_only or name.endswith(_OPAQUE_ZIP_SUFFIXES) or header.startswith(b"MZ"):
        return zipfile.is_zipfile(source)
    # Replay the fixed footer check used by older inventories.
    with source.open("rb") as stream:
        stream.seek(-22, os.SEEK_END)
        return stream.read(4) == b"PK\x05\x06" and zipfile.is_zipfile(stream)


def _has_tar_header(header: bytes) -> bool:
    if len(header) != tarfile.BLOCKSIZE or not any(header):
        return False
    try:
        tarfile.TarInfo.frombuf(header, "utf-8", "surrogateescape")
    except tarfile.HeaderError:
        return False
    return True


def _structured_zip(source: Path, *, legacy: bool = False) -> bool:
    with ileapp_file_seeker.open_zip(source) as archive:
        names = set(archive.namelist())
        if "[Content_Types].xml" in names and names.intersection(
            ("word/document.xml", "xl/workbook.xml", "xl/workbook.bin", "ppt/presentation.xml")
        ):
            return True
        if "AndroidManifest.xml" in names and names.intersection(("classes.dex", "resources.arsc")):
            return True
        if "META-INF/MANIFEST.MF" in names or any(
            name.endswith(".dist-info/WHEEL") or (name.startswith("Payload/") and name.endswith(".app/Info.plist"))
            for name in names
        ):
            return True
        if not legacy and _additional_package_markers(archive, names):
            return True
        if "mimetype" in names and archive.getinfo("mimetype").file_size <= 256:
            try:
                with archive.open("mimetype") as stream:
                    mime_type = stream.read(257)
            except _FILE_ERRORS:
                # Regular extraction records this error and keeps the other members.
                return False
            return mime_type == b"application/epub+zip" or mime_type.startswith(
                b"application/vnd.oasis.opendocument."
            )
    return False


def _additional_package_markers(archive: zipfile.ZipFile, names: set[str]) -> bool:
    if {"BundleConfig.pb", "base/manifest/AndroidManifest.xml"} <= names:
        return True
    if "[Content_Types].xml" in names and any(name.casefold() == "extension.vsixmanifest" for name in names):
        return True
    if names.intersection(("WEB-INF/web.xml", "META-INF/application.xml")):
        return True
    if "AndroidManifest.xml" in names:
        manifest = archive.getinfo("AndroidManifest.xml")
        marker = _zip_member_prefix(archive, manifest, 8)
        if (manifest.file_size > 8 and len(marker) == 8 and marker.startswith(b"\x03\x00\x08\x00")
                and int.from_bytes(marker[4:8], "little") == manifest.file_size):
            return True

    kml = [name for name in names if "/" not in name and name.casefold().endswith(".kml")]
    if len(kml) != 1:
        return False
    marker = _zip_member_prefix(archive, archive.getinfo(kml[0]), 1024)
    return re.search(rb"<(?:[A-Za-z_][\w.-]*:)?kml[\s>]", marker) is not None and any(
        namespace in marker for namespace in (b"http://www.opengis.net/kml/2.2", b"http://earth.google.com/kml/2.")
    )


def _zip_member_prefix(archive: zipfile.ZipFile, member: zipfile.ZipInfo, limit: int) -> bytes:
    try:
        with archive.open(member) as stream:
            return stream.read(limit)
    except _FILE_ERRORS:
        return b""


class _StrictTarInfo(tarfile.TarInfo):
    """Report invalid TAR headers and end blocks as read errors."""

    @classmethod
    def fromtarfile(cls, archive: tarfile.TarFile) -> tarfile.TarInfo:
        offset = archive.fileobj.tell()
        try:
            member = super().fromtarfile(archive)
        except tarfile.EOFHeaderError:
            if archive.fileobj.read(tarfile.BLOCKSIZE) != bytes(tarfile.BLOCKSIZE):
                raise tarfile.ReadError(f"Missing second TAR end block after offset {offset}.") from None
            for padding in iter(lambda: archive.fileobj.read(_BUFFER_SIZE), b""):
                if padding.strip(b"\x00"):
                    raise tarfile.ReadError(f"Nonzero data after TAR end blocks at offset {offset}.") from None
            raise
        except tarfile.HeaderError as exc:
            raise tarfile.ReadError(f"Invalid TAR header at offset {offset}: {exc}") from exc
        if member.size < 0 or archive.offset <= offset:
            raise tarfile.ReadError(f"Invalid TAR member size at offset {offset}.")
        return member


def _local_kind(information: os.stat_result) -> str:
    if stat.S_ISLNK(information.st_mode):
        return "symlink"
    if getattr(information, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return "reparse_point"
    if stat.S_ISDIR(information.st_mode):
        return "directory"
    if stat.S_ISREG(information.st_mode):
        return "file"
    return "other"


def _stat_signature(information: os.stat_result, *, compare_path_and_handle: bool = False) -> tuple[int, ...]:
    mode = information.st_mode
    if compare_path_and_handle and os.name == "nt":
        # Windows lstat can derive execute bits from the name. fstat has no filename.
        mode &= ~0o111
    # Directory allocation size is API-dependent on Windows, not content identity.
    # Keep file/link sizes and directory identity, mode and timestamps strict.
    signature = (
        information.st_dev, information.st_ino, mode,
        0 if _local_kind(information) == "directory" else information.st_size, information.st_mtime_ns,
    )
    # Path and handle APIs can report different ctime values on Windows.
    return signature if compare_path_and_handle else (*signature, information.st_ctime_ns)


def _signature_changed(path: Path, before: tuple[int, ...], after: tuple[int, ...]) -> bool:
    """Compare normalized source attributes and log a failed integrity check."""
    if before == after:
        return False
    fields = ("st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns", "st_ctime_ns")
    changes = {name: (old, new) for name, old, new in zip(fields, before, after) if old != new}
    logging.getLogger(__name__).warning(
        "Source integrity check failed: path=%s changed_attributes=%s before=%s after=%s",
        path, changes, before, after,
    )
    return True


@contextmanager
def _open_local(path: Path, before: os.stat_result) -> Iterator[BinaryIO]:
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        path_signature = _stat_signature(before)
        opened = os.fstat(stream.fileno())
        descriptor_signature = _stat_signature(opened)
        if (
            _signature_changed(path, _stat_signature(before, compare_path_and_handle=True),
                               _stat_signature(opened, compare_path_and_handle=True))
            or _signature_changed(path, path_signature, _stat_signature(path.lstat()))
        ):
            raise OSError("Source changed before it could be read.")
        yield stream
        if (
            _signature_changed(path, descriptor_signature, _stat_signature(os.fstat(stream.fileno())))
            or _signature_changed(path, path_signature, _stat_signature(path.lstat()))
        ):
            raise OSError("Source changed while it was being read.")


def _timestamp(value: float, tz: timezone) -> str | None:
    try:
        return datetime.fromtimestamp(value, tz).isoformat()
    except (ValueError, OverflowError, OSError):
        return None
