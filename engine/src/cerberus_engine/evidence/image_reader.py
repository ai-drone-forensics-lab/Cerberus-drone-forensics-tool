"""Read disk images through the optional dfVFS backend."""

import json
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, BinaryIO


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


def iter_image_entries(
    source: Path, *, preserve_unreadable_partitions: bool = False,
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

    class ImageScanner(source_scanner.SourceScanner):
        def ScanForStorageMediaImage(self, source_path_spec):
            detected = super().ScanForStorageMediaImage(source_path_spec)
            if (
                detected is not None
                and detected.type_indicator == "RAW"
                and source.suffix.lower() in {".dd", ".img", ".raw"}
            ):
                # libsmraw's Windows segment glob can reject short raw image names.
                return None
            return detected

    resolver_context = context.Context()
    scan_context = source_scanner.SourceScannerContext()
    try:
        scan_context.OpenSourcePath(str(source.absolute()))
        ImageScanner(resolver_context=resolver_context).Scan(scan_context)
    except backend_errors as exc:
        raise ImageReadError(f"Unable to scan disk image: {exc}") from exc

    volumes = list(_volume_nodes(scan_context))
    if not volumes:
        raise ImageReadError("No supported filesystem was detected in the disk image.")

    def file_object(path_spec: Any) -> Any:
        entry = resolver.Resolver.OpenFileEntry(path_spec, resolver_context=resolver_context)
        return entry.GetFileObject() if entry is not None else None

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
            )
        return ImageEntry(logical_path, "file", size, locator, opener, parent_logical_path=volume_name)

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
            yield ImageEntry(volume_name, "directory", None, locator, error=scan_error)
            if preserve_unreadable_partitions:
                raw_entry = partition_entry(path_spec, volume_name, volume_number)
                if raw_entry is not None:
                    yield raw_entry
            continue

        yield ImageEntry(volume_name, "directory", None, locator)
        yield from _walk_entries(
            root, volume_name, volume_number, volume_chain, JsonPathSpecSerializer, backend_errors, file_object,
        )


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
    open_file: Callable[[Any], Any],
) -> Iterator[ImageEntry]:
    # Keep one iterator per ancestor to bound memory use.
    stack = [(root, volume_name, _children(root))]
    while stack:
        directory, directory_path, children = stack[-1]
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
            )
            continue

        locator = _locator(child.path_spec, serializer, volume_number, volume_chain)
        locator["child_index"] = child_index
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

            modified_at = None
            try:
                modified = child.modification_time
                if modified is not None:
                    locator["modified_time_local"] = modified.is_local_time
                    modified_at = modified.CopyToDateTimeStringISO8601()
            except backend_errors as exc:
                locator["modified_time_error"] = str(exc)
            entry = ImageEntry(
                logical_path,
                entry_type,
                child.size if entry_type == "file" else None,
                locator,
                open_binary=(
                    _entry_opener(partial(open_file, child.path_spec), backend_errors) if entry_type == "file" else None
                ),
                modified_at=modified_at,
                link_target=_link_target(child) if entry_type == "link" else None,
                parent_logical_path=directory_path,
            )
            if entry_type == "directory":
                stack.append((child, logical_path, _children(child)))
        except backend_errors as exc:
            yield ImageEntry(
                logical_path,
                "other",
                None,
                locator,
                parent_logical_path=directory_path,
                error=str(exc),
            )
        else:
            yield entry


def _children(directory: Any) -> Iterator[tuple[int, Any]]:
    yield from enumerate(directory.sub_file_entries)


def _link_target(entry: Any) -> str | None:
    if entry.type_indicator == "TSK":
        # TSKFileEntry.link adds a leading separator to relative targets.
        raw_target = entry.GetTSKFile().info.meta.link
        if isinstance(raw_target, bytes):
            return raw_target.decode("utf-8", errors="surrogateescape")
    if entry.type_indicator == "NTFS":
        return entry.GetNTFSFileEntry().symbolic_link_target
    return entry.link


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
