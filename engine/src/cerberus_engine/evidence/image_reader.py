"""Read disk images through the optional dfVFS backend."""

import json
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO

from .fat_directory import SLOT_SIZE, FatDirectory, FatLayout, tsk_entry_base
from .image_source import image_scanner


_POSIX_LINK_FILESYSTEMS = {"APFS", "EXT", "HFS", "XFS"}
_MAX_LINK_HOPS = 40


class ImageReadError(OSError):
    """The image or one of its entries could not be read."""


class ImageBackendUnavailable(ImageReadError):
    """dfVFS or one of its native dependencies could not be loaded."""


@dataclass(frozen=True, slots=True)
class ImageEntry:
    logical_path: str
    entry_type: str
    size_bytes: int | None
    locator: dict[str, Any]
    open_binary: Callable[[], AbstractContextManager[BinaryIO]] | None = None
    modified_at: str | None = None
    link_target: str | None = None
    parent_logical_path: str | None = None
    error: str | None = None
    directory_id: tuple[int, int] | None = None
    parent_directory_id: tuple[int, int] | None = None


def iter_image_entries(
    source: Path, *, preserve_unreadable_partitions: bool = False, retry_fat_by_path: bool = True,
) -> Iterator[ImageEntry]:
    """Read image entries and optionally copy unreadable partitions."""
    try:
        from dfvfs.helpers import source_scanner
        from dfvfs.lib import errors
        from dfvfs.resolver import context, resolver
        from dfvfs.serializer.json_serializer import JsonPathSpecSerializer
    except (ImportError, OSError) as exc:
        raise ImageBackendUnavailable(
            f"Disk images require a working dfVFS installation: {exc}"
        ) from exc

    backend_errors = (errors.Error, OSError, RuntimeError, ValueError)

    resolver_context = context.Context()
    scan_context = source_scanner.SourceScannerContext()
    try:
        scan_context.OpenSourcePath(str(source.absolute()))
        image_scanner(source_scanner, resolver_context, source).Scan(scan_context)
    except backend_errors as exc:
        raise ImageReadError(f"Unable to scan disk image: {exc}") from exc

    volumes = list(_volume_nodes(scan_context))
    if not volumes:
        raise ImageReadError("No supported filesystem was detected in the disk image.")

    def file_object(path_spec: Any, *, fallback_location: str | None = None, expected_size: int | None = None) -> Any:
        try:
            entry = resolver.Resolver.OpenFileEntry(path_spec, resolver_context=resolver_context)
            return entry.GetFileObject() if entry is not None else None
        except errors.BackEndError as error:
            if not retry_fat_by_path or not fallback_location or expected_size is None:
                raise
            location_spec = type(path_spec)(location=fallback_location, parent=path_spec.parent)
            entry = resolver.Resolver.OpenFileEntry(location_spec, resolver_context=resolver_context)
            if (entry is None or not entry.IsFile() or entry.GetFATFileEntry().identifier != path_spec.identifier
                    or entry.size != expected_size):
                raise ImageReadError("The FAT path resolved to a different native identifier or size.") from error
            return entry.GetFileObject()

    def children_of(directory: Any) -> Iterator[tuple[int, Any]]:
        if directory.type_indicator != "FAT":
            yield from enumerate(directory.sub_file_entries)
            return

        from dfvfs.path.fat_path_spec import FATPathSpec
        from dfvfs.vfs.fat_file_entry import FATFileEntry

        # Keep the enumerated FAT entry when a path can refer to several entries.
        file_system = directory.GetFileSystem()
        parent_spec = directory.path_spec
        parent_location = parent_spec.location
        parent_parts = [parent_location] if parent_location not in (None, file_system.PATH_SEPARATOR) else []
        for index, raw_entry in enumerate(directory.GetFATFileEntry().sub_file_entries):
            name = raw_entry.name
            location = file_system.JoinPath([*parent_parts, name]) if name is not None else None
            path_spec = FATPathSpec(identifier=raw_entry.identifier, location=location, parent=parent_spec.parent)
            yield index, FATFileEntry(resolver_context, file_system, path_spec, fsfat_file_entry=raw_entry)

    def partition_entry(path_spec: Any, volume_name: str, volume_number: int) -> ImageEntry | None:
        partition = _partition_path_spec(path_spec)
        if partition is None:
            return None
        chain = _volume_chain(partition, resolver.Resolver, resolver_context, backend_errors)
        locator = _locator(partition, JsonPathSpecSerializer, volume_number, chain)
        locator["raw_partition"] = True
        logical_path = f"{volume_name}/Partition.raw"
        opener = _entry_opener(
            lambda: resolver.Resolver.OpenFileObject(partition, resolver_context=resolver_context),
            backend_errors, rewind=True,
        )
        try:
            with opener() as stream:
                size = stream.get_size()
                if not isinstance(size, int) or size <= 0:
                    raise ImageReadError("The partition size is unavailable.")
        except ImageReadError as exc:
            return ImageEntry(
                logical_path, "file", None, locator, parent_logical_path=volume_name, error=str(exc),
                parent_directory_id=(volume_number, 0),
            )
        return ImageEntry(
            logical_path, "file", size, locator, opener, parent_logical_path=volume_name,
            parent_directory_id=(volume_number, 0),
        )

    for volume_number, (node, scan_error) in enumerate(volumes, start=1):
        volume_name = f"volume-{volume_number:04d}"
        path_spec = node.path_spec
        volume_chain = _volume_chain(path_spec, resolver.Resolver, resolver_context, backend_errors)
        locator = _locator(path_spec, JsonPathSpecSerializer, volume_number, volume_chain)
        locator["filesystem_root"] = True
        root = None
        if scan_error is None:
            try:
                root = resolver.Resolver.OpenFileEntry(path_spec, resolver_context=resolver_context)
                if root is None or not root.IsDirectory():
                    raise ImageReadError("Filesystem root is not readable as a directory.")
            except backend_errors as exc:
                scan_error = str(exc)
        if scan_error is not None:
            yield ImageEntry(volume_name, "directory", None, locator, error=scan_error, directory_id=(volume_number, 0))
            if preserve_unreadable_partitions:
                raw_entry = partition_entry(path_spec, volume_name, volume_number)
                if raw_entry is not None:
                    yield raw_entry
            continue

        fat_type = _fat_type(root, backend_errors)
        if fat_type is not None:
            locator["file_system_type"] = fat_type
        yield ImageEntry(volume_name, "directory", None, locator, directory_id=(volume_number, 0))
        with ExitStack() as stack:
            fat_volume = None
            fat_layout = None
            tsk_fat_base = None
            if fat_type is not None and path_spec.parent is not None:
                try:
                    fat_volume = stack.enter_context(_entry_opener(
                        lambda: resolver.Resolver.OpenFileObject(path_spec.parent, resolver_context=resolver_context),
                        backend_errors,
                    )())
                    fat_volume.seek(0)
                    boot = fat_volume.read(512)
                    if root.type_indicator == "TSK":
                        tsk_fat_base = tsk_entry_base(boot, fat_type)
                    fat_layout = FatLayout.from_boot(boot, fat_type)
                except backend_errors:
                    pass
            yield from _walk_entries(
                root, volume_name, volume_number, volume_chain, JsonPathSpecSerializer, backend_errors,
                file_object, children_of,
                fat_type=fat_type, fat_volume=fat_volume, tsk_fat_base=tsk_fat_base, fat_layout=fat_layout,
            )


def _fat_type(root: Any, backend_errors: tuple[type[Exception], ...]) -> str | None:
    try:
        if root.type_indicator == "FAT":
            from pyfsfat import file_system_formats

            value = root.GetFileSystem().GetFATVolume().get_file_system_format()
            return {file_system_formats.FAT12: "fat12", file_system_formats.FAT16: "fat16",
                    file_system_formats.FAT32: "fat32"}.get(value)
        if root.type_indicator == "TSK":
            import pytsk3

            value = int(root.GetTSKFile().info.fs_info.ftype)
            return {pytsk3.TSK_FS_TYPE_FAT12: "fat12", pytsk3.TSK_FS_TYPE_FAT16: "fat16",
                    pytsk3.TSK_FS_TYPE_FAT32: "fat32"}.get(value)
    except (*backend_errors, AttributeError, ImportError, TypeError):
        pass
    return None


def _fat_entry_offset(entry: Any, tsk_fat_base: int | None) -> int | None:
    if entry.type_indicator == "FAT":
        return entry.GetFATFileEntry().identifier
    if tsk_fat_base is not None and entry.type_indicator == "TSK":
        inode = entry.GetTSKFile().info.meta.addr
        # TSK's first FAT directory slot is inode 3.
        if inode >= 3:
            return tsk_fat_base + (inode - 3) * SLOT_SIZE
    return None


def _fat_short_entry(volume: BinaryIO, offset: int | None) -> bytes | None:
    if offset is None or offset <= 0 or offset % SLOT_SIZE:
        return None
    volume.seek(offset)
    entry = volume.read(SLOT_SIZE)
    if len(entry) != SLOT_SIZE or entry[0] in (0, 0xE5) or entry[11] & 0x08:
        return None
    return entry


def _fat_modified_at(entry: bytes) -> str | None:
    # FAT records local time without a time zone.
    time = int.from_bytes(entry[22:24], "little")
    date = int.from_bytes(entry[24:26], "little")
    try:
        return datetime(1980 + (date >> 9), (date >> 5) & 15, date & 31,
                        time >> 11, (time >> 5) & 63, (time & 31) * 2).isoformat()
    except ValueError:
        return None


def _partition_path_spec(path_spec: Any) -> Any:
    while path_spec is not None:
        if (
            path_spec.type_indicator in {"TSK_PARTITION", "GPT"}
            and getattr(path_spec, "location", None) not in (None, "", "/")
        ):
            return path_spec
        path_spec = path_spec.parent
    return None


def _volume_nodes(scan_context: Any) -> Iterator[tuple[Any, str | None]]:
    root = scan_context.GetRootScanNode()
    pending = list(reversed(root.sub_nodes)) if root is not None else []
    while pending:
        node = pending.pop()
        # Unallocated TSK entries lack a location.
        if node.type_indicator == "TSK_PARTITION" and not node.path_spec.location:
            continue
        if scan_context.IsLockedScanNode(node.path_spec):
            yield node, "Encrypted volume is locked."
        elif node.IsFileSystem():
            yield node, None
        elif (
            node.parent_node.IsVolumeSystemRoot()
            and node.scanned
            and not node.sub_nodes
        ):
            yield node, "No supported filesystem was detected in this volume."
        pending.extend(reversed(node.sub_nodes))


def _volume_chain(
    path_spec: Any,
    resolver: Any,
    resolver_context: Any,
    backend_errors: tuple[type[Exception], ...],
) -> tuple[dict[str, Any], ...]:
    chain = []
    layer_path = path_spec.parent if path_spec.IsFileSystem() else path_spec
    while layer_path is not None and layer_path.type_indicator != "OS":
        layer = {"type": layer_path.type_indicator}
        for key in ("location", "part_index", "entry_index"):
            value = getattr(layer_path, key, None)
            if value is not None:
                layer[key] = value
        if layer_path.type_indicator == "TSK_PARTITION":
            layer["start_offset_bytes"] = layer_path.start_offset
        elif layer_path.type_indicator == "GPT" and layer.get("location") not in (None, "/"):
            try:
                partition_entry = resolver.OpenFileEntry(
                    layer_path, resolver_context=resolver_context
                )
                if partition_entry is not None:
                    layer["start_offset_bytes"] = partition_entry.GetGPTPartition().volume_offset
            except backend_errors as exc:
                layer["metadata_error"] = str(exc)
        chain.append(layer)
        layer_path = layer_path.parent
    return tuple(reversed(chain))


def _locator(
    path_spec: Any, serializer: Any, volume_number: int, volume_chain: tuple[dict[str, Any], ...]
) -> dict[str, Any]:
    path = json.loads(serializer.WriteSerialized(path_spec))
    return {
        "backend": "dfvfs",
        "volume_number": volume_number,
        "internal_path": path.get("location"),
        "volume_chain": volume_chain,
        "path_spec": path,
    }


def _walk_entries(
    root: Any,
    volume_name: str,
    volume_number: int,
    volume_chain: tuple[dict[str, Any], ...],
    serializer: Any,
    backend_errors: tuple[type[Exception], ...],
    open_file: Callable[..., Any],
    children_of: Callable[[Any], Iterator[tuple[int, Any]]],
    *, fat_type: str | None = None, fat_volume: BinaryIO | None = None, tsk_fat_base: int | None = None,
    fat_layout: FatLayout | None = None,
) -> Iterator[ImageEntry]:
    # Keep one iterator per ancestor to bound memory use.
    root_slots = (
        FatDirectory(fat_layout, fat_layout.root_cluster, fixed_root=fat_layout.bits != 32) if fat_layout else None
    )
    stack = [(root, volume_name, (volume_number, 0), children_of(root), root_slots)]
    next_directory_index = 1
    while stack:
        directory, directory_path, parent_directory_id, children, directory_slots = stack[-1]
        try:
            child_index, child = next(children)
        except StopIteration:
            stack.pop()
            continue
        except backend_errors as exc:
            stack.pop()
            locator = _locator(directory.path_spec, serializer, volume_number, volume_chain)
            locator["scope"] = "directory_listing"
            yield ImageEntry(
                f"{directory_path}/.listing-error",
                "other",
                None,
                locator,
                parent_logical_path=directory_path,
                error=str(exc),
                parent_directory_id=parent_directory_id,
            )
            continue

        data_path_spec = child.path_spec
        locator = _locator(data_path_spec, serializer, volume_number, volume_chain)
        fallback_location = None
        if child.type_indicator == "FAT" and data_path_spec.identifier is not None:
            # Use the FAT identifier to distinguish entries with the same name.
            fallback_location = data_path_spec.location
            locator["path_spec"].pop("location", None)
            data_path_spec = type(data_path_spec)(identifier=data_path_spec.identifier, parent=data_path_spec.parent)
        locator["child_index"] = child_index
        if fat_type is not None:
            locator["file_system_type"] = fat_type
        logical_path = f"{directory_path}/.unreadable-entry-{child_index}"
        try:
            name = child.name
            if name is None:
                raise ImageReadError("The filesystem entry has no available name.")
            locator["original_name"] = name
            if name in {".", ".."} or not child.IsAllocated() or child.IsVirtual():
                continue
            logical_path = f"{directory_path}/{name}"
            if child.IsLink():
                entry_type = "link"
            elif child.IsDirectory():
                entry_type = "directory"
            else:
                entry_type = "file" if child.IsFile() else "other"

            size = child.size if entry_type == "file" else None
            modified_at = None
            try:
                modified = child.modification_time
                if modified is not None:
                    locator["modified_time_local"] = modified.is_local_time
                    modified_at = modified.CopyToDateTimeStringISO8601()
            except (*backend_errors, AttributeError, TypeError) as exc:
                locator["modified_time_error"] = str(exc)
            child_slots = None
            if fat_volume is not None and (size is not None or entry_type == "directory" and fat_layout is not None):
                try:
                    offset = _fat_entry_offset(child, tsk_fat_base)
                    slot = _fat_short_entry(fat_volume, offset)
                    if slot is not None and fat_layout is not None and entry_type == "directory" and slot[11] & 0x10:
                        child_slots = FatDirectory(fat_layout, fat_layout.first_cluster(slot))
                    if (slot is not None and size is not None and not slot[11] & 0x10
                            and int.from_bytes(slot[28:32], "little") == size):
                        if (fat_time := _fat_modified_at(slot)) is not None:
                            locator.update(fat_modified_at=fat_time, fat_directory_entry_offset=offset)
                        path = locator.get("internal_path")
                        parent = (
                            str(PurePosixPath("/" + path.replace("\\", "/").lstrip("/")).parent)
                            if isinstance(path, str) else "/" + directory_path.partition("/")[2]
                        )
                        provenance = {"directory": parent, "partition_byte_offset": offset,
                                      "entry_hex": slot.hex(), "lfn_entries": []}
                        locator["fat_directory_entry"] = provenance
                        if directory_slots is not None:
                            provenance["lfn_entries"] = directory_slots.long_name_entries(fat_volume, offset, slot)
                except (*backend_errors, AttributeError, TypeError, OverflowError) as exc:
                    locator["fat_modified_time_error"] = str(exc)
            directory_id = None
            if entry_type == "directory":
                directory_id = (volume_number, next_directory_index)
                next_directory_index += 1
                stack.append((child, logical_path, directory_id, children_of(child), child_slots))
            get_stream = partial(open_file, data_path_spec, fallback_location=fallback_location, expected_size=size)
            entry = ImageEntry(
                logical_path,
                entry_type,
                size,
                locator,
                open_binary=_entry_opener(get_stream, backend_errors) if entry_type == "file" else None,
                modified_at=modified_at,
                link_target=_link_target(child) if entry_type == "link" else None,
                parent_logical_path=directory_path,
                directory_id=directory_id,
                parent_directory_id=parent_directory_id,
            )
        except backend_errors as exc:
            yield ImageEntry(
                logical_path,
                "other",
                None,
                locator,
                parent_logical_path=directory_path,
                error=str(exc),
                parent_directory_id=parent_directory_id,
            )
        else:
            yield entry


def _link_target(entry: Any) -> str | None:
    if entry.type_indicator == "TSK":
        # TSKFileEntry.link adds a leading separator to relative targets.
        raw_target = entry.GetTSKFile().info.meta.link
        if isinstance(raw_target, bytes):
            return raw_target.decode("utf-8", errors="surrogateescape")
    if entry.type_indicator == "NTFS":
        return entry.GetNTFSFileEntry().symbolic_link_target
    return entry.link


def resolve_image_links(entries: list[ImageEntry], *, scan_complete: bool = True) -> list[ImageEntry]:
    """Record link targets using the image's enumerated filesystem entries."""
    by_path: dict[str, ImageEntry | None] = {}
    incomplete_directories: set[str] = set()
    for entry in entries:
        if entry.locator.get("raw_partition"):
            continue
        if entry.error and entry.parent_logical_path and (
            entry.locator.get("scope") == "directory_listing" or "original_name" not in entry.locator
        ):
            incomplete_directories.add(entry.parent_logical_path)
            continue
        # An ambiguous path cannot be used as evidence of a particular target.
        by_path[entry.logical_path] = None if entry.logical_path in by_path else entry

    for entry in entries:
        if entry.entry_type == "link":
            entry.locator["image_link_resolution"] = _resolve_image_link(
                entry, by_path, incomplete_directories, scan_complete=scan_complete,
            )
    return entries


def _resolve_image_link(
    link: ImageEntry,
    by_path: dict[str, ImageEntry | None],
    incomplete_directories: set[str],
    *,
    scan_complete: bool,
) -> dict[str, Any]:
    method = "dfvfs_filesystem_metadata"
    path_spec = link.locator.get("path_spec") or {}
    filesystem = path_spec.get("type_indicator")
    if filesystem not in _POSIX_LINK_FILESYSTEMS:
        return {"status": "unverified", "method": method, "reason": "unsupported_path_convention"}
    if not link.link_target or "\0" in link.link_target:
        return {"status": "unverified", "method": method, "reason": "unavailable_link_target"}

    volume, *components = link.logical_path.split("/")
    absolute_target = link.link_target.startswith("/")
    resolved = [] if absolute_target else components[:-1]
    pending = deque(link.link_target.split("/"))
    # Include the original symbolic link in the limit.
    link_hops = 1
    while pending:
        component = pending.popleft()
        if component in {"", "."}:
            continue
        if component == "..":
            if not resolved:
                return {"status": "unverified", "method": method, "reason": "target_crosses_volume_root"}
            resolved.pop()
            continue

        directory = "/".join((volume, *resolved))
        path = f"{directory}/{component}"
        if path not in by_path:
            if not scan_complete or directory in incomplete_directories:
                return {"status": "unverified", "method": method, "reason": "incomplete_listing", "target_path": path}
            if absolute_target:
                # An image does not necessarily retain the original system's mount table.
                return {"status": "unverified", "method": method, "reason": "unknown_mount_context", "target_path": path}
            return {"status": "dangling", "method": method, "reason": "target_missing", "target_path": path}
        candidate = by_path[path]
        if candidate is None or candidate.error:
            return {"status": "unverified", "method": method, "reason": "target_unreadable", "target_path": path}

        if candidate.entry_type == "link":
            target = candidate.link_target
            if not target or "\0" in target:
                return {"status": "unverified", "method": method, "reason": "unavailable_link_target", "target_path": path}
            link_hops += 1
            if link_hops > _MAX_LINK_HOPS:
                return {"status": "unverified", "method": method, "reason": "link_hop_limit", "target_path": path}
            if target.startswith("/"):
                absolute_target = True
                resolved.clear()
            pending.extendleft(reversed(target.split("/")))
            continue
        if pending and candidate.entry_type != "directory":
            return {"status": "dangling", "method": method, "reason": "target_not_directory", "target_path": path}
        resolved.append(component)

    path = "/".join((volume, *resolved))
    target_entry = by_path.get(path)
    if target_entry is None or target_entry.error:
        return {"status": "unverified", "method": method, "reason": "target_unreadable", "target_path": path}
    return {
        "status": "resolved", "method": method, "target_path": path,
        "target_path_spec": target_entry.locator.get("path_spec"), "link_hops": link_hops, "scope": "same_volume",
    }


def _entry_opener(
    get_stream: Callable[[], Any], backend_errors: tuple[type[Exception], ...], *, rewind: bool = False,
) -> Callable[[], AbstractContextManager[BinaryIO]]:
    @contextmanager
    def open_binary() -> Iterator[BinaryIO]:
        try:
            stream = get_stream()
            if stream is None:
                raise ImageReadError("The image entry has no readable data stream.")
        except backend_errors as exc:
            raise ImageReadError(f"Unable to open the image entry: {exc}") from exc

        try:
            if rewind:
                stream.seek(0)
            yield stream
        except backend_errors as exc:
            raise ImageReadError(f"Unable to read the image entry: {exc}") from exc
        finally:
            stream.close()

    return open_binary
