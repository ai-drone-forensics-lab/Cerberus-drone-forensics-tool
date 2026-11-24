"""Build evidence inventories and manage working copies."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextlib import closing
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
import gzip
import hashlib
from itertools import count
from pathlib import Path, PureWindowsPath
import os
import stat
import tarfile
from typing import Any, BinaryIO
import zipfile
import zlib

from . import ileapp_file_seeker
from .format_probe import _PROBE_BYTES, probe_file_format
from .limits import WorkspaceBudget, check_entry_limit


_BUFFER_SIZE = 1024 * 1024
_MAX_ARCHIVE_DEPTH = 32
_FILE_ERRORS = (OSError, ValueError, RuntimeError, EOFError, tarfile.TarError, zipfile.BadZipFile, zlib.error)
_UNSAFE_NAME_CHARS = frozenset('<>:"/\\|?*')
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
    *(f"{prefix}{suffix}" for prefix in ("COM", "LPT") for suffix in "123456789¹²³"),
}
_ZIP_SIGNATURES = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
_OPAQUE_ZIP_SUFFIXES = (
    ".docx", ".docm", ".dotx", ".dotm", ".xlsx", ".xlsm", ".xlsb", ".xltx", ".xltm",
    ".pptx", ".pptm", ".ppsx", ".ppsm", ".potx", ".potm",
    ".odt", ".ods", ".odp", ".odg", ".ott", ".ots", ".otp", ".epub",
    ".apk", ".aab", ".ipa", ".jar", ".war", ".ear", ".whl", ".vsix", ".kmz",
)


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
    format_check: dict[str, Any] | None = field(default=None, repr=False, compare=False)
    path_collision: str | None = field(default=None, repr=False, compare=False)
    read_error: Exception | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class _LocalItem:
    path: Path
    kind: str
    information: os.stat_result | None = None
    link_target: str | None = None
    error: OSError | None = None


_FolderListings = dict[str, tuple[list[_LocalItem], OSError | None]]


@dataclass(frozen=True, slots=True)
class _Archive:
    entry: EvidenceEntry
    source: Path
    format: str | None
    contents: Path | None = None
    tar_copy: Path | None = None
    error: Exception | None = None


class EvidenceReadError(OSError):
    """A container or directory could not be read completely."""

    def __init__(self, sequence: int | None, operation: str, original_path: str, detail: str | Exception):
        super().__init__(str(detail))
        self.sequence = sequence
        self.operation = operation
        self.original_path = original_path
        self.detail = str(detail)
        self.read_error = detail if isinstance(detail, Exception) else None


def iter_entries(
    source: Path,
    workspace: Path,
    input_format: str,
    *,
    report_issue: Callable[[EvidenceReadError], None] | None = None,
    preserve_unreadable_partitions: bool = False,
    budget: WorkspaceBudget | None = None,
) -> Iterator[EvidenceEntry]:
    """List evidence and copy regular files into the workspace."""
    reader = _Reader(workspace, report_issue, budget or WorkspaceBudget(workspace))
    if input_format == "fs":
        if workspace.resolve().is_relative_to(source.resolve()):
            raise ValueError("The working directory must be outside the evidence folder.")
        root = _list_local(source)
        yield from reader.walk_folder(root, source, workspace, None, _list_folder_tree(root))
        return
    if input_format not in {"file", "img", "zip", "tar", "tar.gz"}:
        raise ValueError(f"Unsupported input format: {input_format}")

    if input_format == "file":
        source = ileapp_file_seeker.single_file_path(source)
    destination = reader.claim(workspace, source.name) if input_format != "img" else None
    root = reader.local_entry(_list_local(source), source.name, destination, None)
    archive = None
    if input_format not in {"file", "img"}:
        root, archive = reader.prepare_archive(root, depth=1, archive_format=input_format)
    yield root
    if root.status != "ready":
        reader.issue(root, "read_input", root.read_error or root.error or "Unable to read input.")
    elif input_format == "img":
        yield from reader.walk_image(source, root, preserve_unreadable_partitions=preserve_unreadable_partitions)
    elif archive is not None:
        yield from reader.expand_archive(archive, depth=1)


class _Reader:
    def __init__(
        self, workspace: Path, report_issue: Callable[[EvidenceReadError], None] | None, budget: WorkspaceBudget,
    ):
        self.workspace = workspace
        self.budget = budget
        self.report_issue = report_issue
        self.sequence = count()
        self.claimed: set[tuple[str, ...]] = set()
        self.collision_suffix: dict[tuple[str, ...], int] = {}
        self.path_collisions: dict[Path, str] = {}

    def issue(self, entry: EvidenceEntry | None, operation: str, detail: str | Exception, *, path: str = ".") -> None:
        issue = EvidenceReadError(
            entry.sequence if entry else None,
            operation,
            entry.original_path if entry else path,
            detail,
        )
        if self.report_issue is None:
            raise issue
        self.report_issue(issue)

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
        **metadata: Any,
    ) -> EvidenceEntry:
        sequence = next(self.sequence)
        check_entry_limit(sequence + 1)
        work_path = None
        digest = None
        read_error = error if isinstance(error, Exception) else None
        sample: tuple[bytes, int] | None = None
        if error is not None:
            status = "failed"
        elif kind in {"link", "symlink", "hardlink", "reparse_point"}:
            status = "not_followed"
        elif kind not in {"file", "directory"}:
            status = "unsupported"
            error = "This entry is neither a regular file nor a directory."
        else:
            status = "ready"
            try:
                if kind == "directory":
                    if destination is not None:
                        destination.mkdir(parents=True, exist_ok=True)
                elif opener is None:
                    raise OSError("No binary stream is available for this regular file.")
                else:
                    prefix = bytearray()
                    size, digest = ileapp_file_seeker.stage_stream(
                        opener, destination, size, budget=self.budget, sample=prefix, sample_limit=_PROBE_BYTES,
                    )
                    sample = (bytes(prefix), size)
                if destination is not None:
                    work_path = destination.relative_to(self.workspace).as_posix()
            except _FILE_ERRORS as exc:
                status = "failed"
                error = read_error = exc
        format_check = None
        archive_header = b""
        if sample is not None and status == "ready":
            format_check = probe_file_format(
                destination or format_path, entry_type=kind, access_state=status, sha256=digest, sample=sample,
            )
            archive_header = sample[0][:tarfile.BLOCKSIZE]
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
            archive_header=archive_header, format_check=format_check, path_collision=path_collision,
            read_error=read_error, **metadata,
        )

    def local_entry(
        self, item: _LocalItem, name: str, destination: Path | None, parent: EvidenceEntry | None,
    ) -> EvidenceEntry:
        information = item.information
        if information is None:
            return self.entry(name, parent, item.kind, destination, error=item.error)
        return self.entry(
            name, parent, item.kind, destination,
            opener=lambda: _open_local(item.path, information),
            format_path=item.path,
            size=information.st_size if item.kind == "file" else None,
            link_target=item.link_target, modified_at=_timestamp(information.st_mtime, timezone.utc),
            original_metadata={
                "mode": information.st_mode, "mtime_ns": information.st_mtime_ns,
                "modified_at_source": "local_filesystem",
            },
        )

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
        for child in children:
            name = child.path.relative_to(root).as_posix()
            destination = self.claim(work_folder, child.path.name)
            entry = self.local_entry(child, name, destination, parent)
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
    ) -> tuple[EvidenceEntry, _Archive | None]:
        if entry.status != "ready" or entry.kind != "file" or entry.work_relative_path is None:
            return entry, None
        source = self.workspace / entry.work_relative_path
        try:
            if archive_format is None:
                archive_format = _nested_format(source, entry.original_path, entry.archive_header)
            if archive_format is None:
                return entry, None
            if archive_format == "unsupported":
                raise OSError("Nested archive format is unsupported.")
            if depth > _MAX_ARCHIVE_DEPTH:
                raise OSError(f"Nested archive depth exceeds {_MAX_ARCHIVE_DEPTH}.")
            if archive_format != "tar.gz":
                return entry, _Archive(entry, source, archive_format)

            contents = self.claim(source.parent, f"{source.name}.contents")
            tar_copy = self.claim(contents, ".cerberus-work") / "source.tar"
            size, sha256 = ileapp_file_seeker.stage_tar_gz(source, tar_copy, self.budget)
            locator = {
                "work_relative_path": tar_copy.relative_to(self.workspace).as_posix(),
                "size_bytes": size,
                "sha256": sha256,
            }
            entry = replace(entry, original_metadata={**entry.original_metadata, "uncompressed_tar": locator})
            return entry, _Archive(entry, source, archive_format, contents, tar_copy)
        except _FILE_ERRORS as exc:
            return entry, _Archive(entry, source, archive_format, error=exc)

    def expand_archive(self, archive: _Archive, depth: int) -> Iterator[EvidenceEntry]:
        container = archive.entry
        if archive.error is not None:
            self.issue(container, "expand_archive", archive.error)
            return
        source = archive.source
        contents = archive.contents or self.claim(source.parent, f"{source.name}.contents")
        resolve_member_path = self.member_paths(contents)
        nested: list[_Archive] = []
        try:
            contents.mkdir(exist_ok=archive.tar_copy is not None)
            if archive.format == "zip":
                members = self.walk_zip(source, container, resolve_member_path)
            elif archive.format in {"tar", "tar.gz"}:
                members = self.walk_tar(archive.tar_copy or source, container, resolve_member_path, archive.format)
            else:
                raise ValueError("Archive has no supported expansion format.")
            with closing(members):
                for entry in members:
                    entry, child_archive = self.prepare_archive(entry, depth=depth + 1)
                    yield entry
                    if child_archive is not None:
                        nested.append(child_archive)
        except _FILE_ERRORS as exc:
            self.issue(container, "expand_archive", exc)
        for child_archive in nested:
            yield from self.expand_archive(child_archive, depth=depth + 1)

    def member_paths(self, contents: Path) -> Callable[[str, str], Path]:
        directories: dict[tuple[str, ...], Path] = {(): contents}
        explicit_directories: set[tuple[str, ...]] = set()

        def resolve(name: str, kind: str) -> Path:
            parts = _member_parts(name)
            if not parts:
                if kind != "directory":
                    raise ValueError("Archive member path is empty.")
                return contents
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
                if kind == "symlink" and not encrypted and member.file_size <= 65536:
                    try:
                        with opener() as stream:
                            link_target = os.fsdecode(stream.read(65537))
                    except _FILE_ERRORS:
                        pass
                yield self.archive_entry(
                    name, container, kind, resolve_path,
                    opener=opener,
                    size=member.file_size if kind == "file" else None,
                    archive_member_index=index, modified_at=modified_at, link_target=link_target,
                    error="ZIP member is encrypted." if encrypted else None,
                    original_metadata={
                        "archive_format": "zip", "zip_header_offset": member.header_offset,
                        "compressed_size": member.compress_size, "crc32": f"{member.CRC:08x}",
                        "compression_method": member.compress_type, "mode": mode,
                    },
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
        self, source: Path, root: EvidenceEntry, *, preserve_unreadable_partitions: bool,
    ) -> Iterator[EvidenceEntry]:
        from .image_reader import iter_image_entries

        contents = self.claim(self.workspace, f"{source.name}.contents")
        resolve_path = self.member_paths(contents)
        directories: dict[str, EvidenceEntry] = {}
        nested: list[_Archive] = []
        try:
            before = source.lstat()
            if _local_kind(before) != "file" or (
                (before.st_size, before.st_mtime_ns) != (root.size, root.original_metadata["mtime_ns"])
            ):
                raise OSError("Disk image changed after hashing.")
            members, scan_error = _list_readable(
                iter_image_entries(source, preserve_unreadable_partitions=preserve_unreadable_partitions),
            )
            if _stat_signature(before) != _stat_signature(source.lstat()):
                raise OSError("Disk image changed while its filesystem was being listed.")
            contents.mkdir()
            for member in members:
                parent = directories.get(member.parent_logical_path or "", root)
                entry = self.archive_entry(
                    member.logical_path, parent, member.entry_type, resolve_path,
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
    if _stat_signature(folder.information) != _stat_signature(folder.path.lstat()):
        raise OSError("The source directory changed after it was found.")


def _list_folder_tree(root: _LocalItem) -> _FolderListings:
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
            items = [_list_local(Path(child.path)) for child in children]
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


def _nested_format(source: Path, original_name: str, header: bytes) -> str | None:
    name = original_name.casefold()
    if header.startswith(_ZIP_SIGNATURES):
        if name.endswith(_OPAQUE_ZIP_SUFFIXES) or _structured_zip(source):
            return None
        return "zip"
    if _has_tar_header(header):
        return "tar"
    if name.endswith((".tar.gz", ".tgz")):
        return "tar.gz"
    if header.startswith(b"\x1f\x8b"):
        with gzip.open(source, "rb") as stream:
            inner = stream.read(tarfile.BLOCKSIZE)
        if inner == bytes(tarfile.BLOCKSIZE) or _has_tar_header(inner):
            return "tar.gz"
        return "unsupported"
    if name.endswith(".tar"):
        return "tar"
    if name.endswith(".zip"):
        return None if _structured_zip(source) else "zip"
    if (
        name.endswith((".gz", ".bz2", ".xz", ".7z", ".rar"))
        or header.startswith((b"BZh", b"\xfd7zXZ\x00", b"7z\xbc\xaf\x27\x1c", b"Rar!\x1a\x07"))
    ):
        return "unsupported"
    return None


def _has_tar_header(header: bytes) -> bool:
    if len(header) != tarfile.BLOCKSIZE or not any(header):
        return False
    try:
        tarfile.TarInfo.frombuf(header, "utf-8", "surrogateescape")
    except tarfile.HeaderError:
        return False
    return True


def _structured_zip(source: Path) -> bool:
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


def _stat_signature(information: os.stat_result) -> tuple[int, ...]:
    return (
        information.st_dev, information.st_ino, information.st_mode, information.st_size,
        information.st_mtime_ns, information.st_ctime_ns,
    )


@contextmanager
def _open_local(path: Path, before: os.stat_result) -> Iterator[BinaryIO]:
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        path_signature = _stat_signature(before)
        descriptor_signature = _stat_signature(os.fstat(stream.fileno()))
        # Windows can report different ctime values for lstat and fstat.
        if path_signature[:-1] != descriptor_signature[:-1] or path_signature != _stat_signature(path.lstat()):
            raise OSError("Source changed before it could be read.")
        yield stream
        if (
            descriptor_signature != _stat_signature(os.fstat(stream.fileno()))
            or path_signature != _stat_signature(path.lstat())
        ):
            raise OSError("Source changed while it was being read.")


def _timestamp(value: float, tz: timezone) -> str | None:
    try:
        return datetime.fromtimestamp(value, tz).isoformat()
    except (ValueError, OverflowError, OSError):
        return None
