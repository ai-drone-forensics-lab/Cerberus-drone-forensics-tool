"""Identify and hash physical files used by a disk image backend."""

import hashlib
import re
from pathlib import Path

from ..workspaces.workspace import local_path
from .readers import _local_kind, _open_local, _stat_signature


_FLAT_RAW_SUFFIXES = {".dd", ".img", ".raw"}
_NUMBERED_SUFFIX = re.compile(r"\.[0-9]{2,}$")


def image_scanner(scanner_module, resolver_context, source: Path):
    """Return the same storage detector for inventory and identity checks."""
    class ImageScanner(scanner_module.SourceScanner):
        def ScanForStorageMediaImage(self, source_path_spec):
            detected = super().ScanForStorageMediaImage(source_path_spec)
            if detected is None:
                return None
            if detected.type_indicator == "RAW" and source.suffix.casefold() in _FLAT_RAW_SUFFIXES:
                # libsmraw's Windows glob can reject ordinary, unsegmented names.
                return None
            if detected.type_indicator not in {"RAW", "EWF"}:
                raise OSError(f"The image's {detected.type_indicator} storage dependencies cannot be verified.")
            return detected

    return ImageScanner(resolver_context=resolver_context)


def _image_backend(source: Path) -> str:
    try:
        from dfvfs.helpers import source_scanner
        from dfvfs.lib import errors
        from dfvfs.resolver import context
    except (ImportError, OSError) as error:
        if source.suffix.casefold() not in _FLAT_RAW_SUFFIXES:
            raise OSError("The disk image backend is unavailable for source verification.") from error
        # The actual image reader reports any unavailable backend. A plain source can still be hashed.
        return "FLAT"

    resolver_context = context.Context()
    scan_context = source_scanner.SourceScannerContext()
    try:
        scan_context.OpenSourcePath(str(source))
        root_spec = scan_context.GetRootScanNode().path_spec
        detected = image_scanner(source_scanner, resolver_context, source).ScanForStorageMediaImage(root_spec)
    except (errors.Error, RuntimeError, ValueError) as error:
        raise OSError(f"Unable to identify the disk image source: {error}") from error
    finally:
        resolver_context.Empty()
    if detected is None and _NUMBERED_SUFFIX.fullmatch(source.suffix):
        raise OSError("The numbered image source could not be verified as the first segment.")
    return detected.type_indicator if detected is not None else "FLAT"


def _segment_paths(source: Path, backend: str) -> tuple[Path, ...]:
    if backend == "FLAT":
        return (source,)
    try:
        if backend == "RAW":
            from pysmraw import glob as segment_glob
        else:
            from pyewf import glob as segment_glob
        paths = tuple(Path(value) for value in segment_glob(str(source)))
    except (ImportError, OSError, RuntimeError, ValueError) as error:
        raise OSError(f"Unable to enumerate the disk image segments: {error}") from error
    if (not paths or paths[0] != source or any(path.parent != source.parent for path in paths)
            or len({path.name.casefold() for path in paths}) != len(paths)):
        raise OSError("The image segments must start at the supplied file and share its directory.")
    if backend == "RAW" and _NUMBERED_SUFFIX.fullmatch(source.suffix):
        numbered = re.compile(rf"{re.escape(source.stem)}\.[0-9]{{{len(source.suffix) - 1}}}", re.IGNORECASE)
        named = [path.name.casefold() for path in source.parent.iterdir() if numbered.fullmatch(path.name)]
        if len(named) != len(paths) or set(named) != {path.name.casefold() for path in paths}:
            raise OSError("The raw image's numbered segment set is incomplete or ambiguous.")
    return tuple(local_path(path, must_exist=True) for path in paths)


def capture_image_source(source: Path) -> dict:
    """Hash the backend's ordered physical files and preserve their individual boundaries."""
    source = local_path(source, must_exist=True)
    backend = _image_backend(source)
    paths = _segment_paths(source, backend)
    before = tuple(path.lstat() for path in paths)
    segments = []
    total_digest = hashlib.sha256()
    for path, stat in zip(paths, before, strict=True):
        if _local_kind(stat) != "file":
            raise OSError(f"The disk image segment is not a regular file: {path.name}")
        with _open_local(path, stat) as stream:
            if len(paths) == 1:
                total_digest = digest = hashlib.file_digest(stream, "sha256")
            else:
                digest = hashlib.sha256()
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    total_digest.update(chunk)
                    digest.update(chunk)
        segments.append({"name": path.name, "size_bytes": stat.st_size, "sha256": digest.hexdigest()})
    if _segment_paths(source, backend) != paths or any(
        _stat_signature(stat) != _stat_signature(path.lstat()) for path, stat in zip(paths, before, strict=True)
    ):
        raise OSError("The disk image segment set changed while it was being verified.")
    return {"version": 1, "backend": backend, "segments": segments, "sha256": total_digest.hexdigest()}


def verify_image_source(source: Path, expected: dict) -> None:
    if capture_image_source(source) != expected:
        raise OSError("The disk image segment set or contents changed since verification.")


def verify_registered_image_source(source: Path, identity: object, recorded_sha256: str | None) -> dict:
    current = capture_image_source(source)
    if identity is None:
        if current["backend"] != "FLAT":
            raise OSError("The registered image has no verified segment history. Register the complete image again.")
    elif identity != current:
        raise OSError("The registered disk image segment set or contents changed.")
    if recorded_sha256 != current["sha256"]:
        raise OSError("The disk image does not match the registered source SHA-256.")
    return current
