"""Compare a local folder with the immutable entries in its Evidence inventory."""

from dataclasses import dataclass
import hashlib
import json
import logging
import os
import stat
from pathlib import Path

from ..persistence.evidence_store import registered_folder_entries
from ..workspaces.workspace import local_path
from .errors import InputRegistrationCancelled
from .limits import check_entry_limit
from .readers import _local_kind, _open_local, _stat_signature, _signature_changed, _SPECIAL_MODE_TYPES


def check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise InputRegistrationCancelled("Evidence registration was cancelled.")


def _row(name, kind, status, sha256, size, target, mode, mtime_ns):
    return (name, kind, status, sha256, size, target, mode, mtime_ns)


@dataclass(frozen=True)
class FolderSnapshot:
    entries: dict[str, tuple]
    signatures: dict[str, tuple[int, ...]]

    def verify(self, source, cancel=None):
        current = snapshot_folder(source, cancel)
        if current != self:
            for name in sorted(self.entries.keys() | current.entries.keys()):
                before, after = self.entries.get(name), current.entries.get(name)
                if before != after:
                    logging.getLogger(__name__).warning(
                        "Source inventory changed: path=%s before=%s after=%s", source / name, before, after,
                    )
            for name in sorted(self.signatures.keys() & current.signatures.keys()):
                _signature_changed(source / name, self.signatures[name], current.signatures[name])
            raise OSError("The source folder changed during registration or restoration.")

    def read_entries(self, entries, cancel=None):
        seen = set()
        try:
            for entry in entries:
                check_cancel(cancel)
                metadata = entry.original_metadata
                if metadata.get("modified_at_source") == "local_filesystem":
                    actual = _row(entry.original_path, entry.kind, entry.status, entry.sha256, entry.size,
                                  entry.link_target, metadata.get("mode"), metadata.get("mtime_ns"))
                    if entry.original_path in seen or self.entries.get(entry.original_path) != actual:
                        raise OSError("A staged folder entry differs from the verified original.")
                    seen.add(entry.original_path)
                yield entry
            if seen != self.entries.keys():
                raise OSError("The folder inventory was not read completely.")
        finally:
            entries.close()


def snapshot_folder(source: Path, cancel=None) -> FolderSnapshot:
    entries, signatures = {}, {}
    pending = [source]
    while pending:
        check_cancel(cancel)
        folder = local_path(pending.pop(), must_exist=True)
        before = folder.lstat()
        if _local_kind(before) != "directory":
            raise OSError("The source folder is no longer a regular directory.")
        relative = folder.relative_to(source).as_posix()
        signatures[relative] = _stat_signature(before)
        with os.scandir(folder) as listing:
            children = sorted(listing, key=lambda child: (child.name.casefold(), child.name))
        for child in children:
            check_cancel(cancel)
            check_entry_limit(len(entries) + 1)
            path = Path(child.path)
            info = path.lstat()
            kind = _local_kind(info)
            name = path.relative_to(source).as_posix()
            sha256 = size = target = None
            if kind == "file":
                digest = hashlib.sha256()
                with _open_local(local_path(path, must_exist=True), info) as stream:
                    while chunk := stream.read(1024 * 1024):
                        check_cancel(cancel)
                        digest.update(chunk)
                sha256, size, status = digest.hexdigest(), info.st_size, "ready"
            elif kind == "directory":
                pending.append(path)
                status = "ready"
            elif kind in {"symlink", "reparse_point"}:
                target, status = os.readlink(path), "not_followed"
            elif stat.S_IFMT(info.st_mode) in _SPECIAL_MODE_TYPES:
                status = "metadata_only"
            else:
                raise OSError("The folder contains an entry whose identity cannot be verified.")
            entries[name] = _row(name, kind, status, sha256, size, target, info.st_mode, info.st_mtime_ns)
            signatures[name] = _stat_signature(info)
        if _signature_changed(folder, signatures[relative], _stat_signature(folder.lstat())):
            raise OSError("The source folder changed while its entries were listed.")
    for name, signature in signatures.items():
        check_cancel(cancel)
        path = source if name == "." else source.joinpath(*name.split("/"))
        if _signature_changed(path, signature, _stat_signature(path.lstat())):
            raise OSError("A source entry changed while the folder was checked.")
    return FolderSnapshot(entries, signatures)


def recorded_folder(path, case_id, input_id):
    rows = registered_folder_entries(path, case_id, input_id)
    if rows is None:
        return None
    entries = {}
    for row in rows:
        locator = json.loads(row["vfs_path_spec"])
        metadata = locator.get("metadata", {})
        if metadata.get("modified_at_source") != "local_filesystem":
            continue
        name = locator["original_path"]
        if name in entries:
            return None
        entries[name] = _row(name, row["entry_type"], row["access_state"].lower(), row["sha256"],
                             row["size_bytes"], locator.get("link_target"), metadata.get("mode"),
                             metadata.get("mtime_ns"))
    return entries
