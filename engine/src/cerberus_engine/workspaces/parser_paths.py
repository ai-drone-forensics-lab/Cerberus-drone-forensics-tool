"""Resolve registered parser files inside a caller-selected workspace."""

from collections.abc import Mapping
from pathlib import Path, PureWindowsPath
import stat
from uuid import UUID

from cerberus_engine.parsing.errors import fail
from cerberus_engine.parsing.models import ParsingTarget, validate_link_metadata


MODULE = "workspaces.parser_paths"
_RESERVED = {"con", "prn", "aux", "nul"} | {
    prefix + str(index) for prefix in ("com", "lpt") for index in range(1, 10)
}


def _linked(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return (stat.S_ISLNK(info.st_mode) or
            bool(getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)))


def _check_links(path: Path, file_ref: UUID | None = None) -> None:
    if any(_linked(part) for part in (path, *path.parents)):
        raise fail("WORK_PATH_UNSAFE", "Linked workspace paths are not supported.", MODULE,
                   file_ref=file_ref)


def _relative(value, file_ref: UUID, *, logical: bool = False) -> Path:
    if not isinstance(value, (str, Path)):
        raise fail("WORK_PATH_MAPPING_INVALID", "A work path must be a relative string or Path.", MODULE,
                   file_ref=file_ref)
    raw = str(value)
    if logical:
        if raw.startswith(("//", "\\")):
            raise fail("WORK_PATH_UNSAFE", "Logical paths cannot identify a host or drive root.", MODULE,
                       file_ref=file_ref)
        raw = raw.lstrip("/")
    windows = PureWindowsPath(raw)
    if (not raw or windows.anchor or windows.drive or ":" in raw or
            any(ord(character) < 32 or character in '<>"|?*' for character in raw)):
        raise fail("WORK_PATH_UNSAFE", "Work paths must stay relative to the selected workspace.", MODULE,
                   file_ref=file_ref)
    parts = raw.replace("\\", "/").split("/")
    if any(part in {".", ".."} or part.endswith((" ", ".")) or
           part.split(".", 1)[0].casefold() in _RESERVED for part in parts):
        raise fail("WORK_PATH_UNSAFE", "The work path contains an unsafe component.", MODULE,
                   file_ref=file_ref)
    parts = [part for part in parts if part]
    if not parts:
        raise fail("WORK_PATH_UNSAFE", "A work path must identify a file below the workspace.", MODULE,
                   file_ref=file_ref)
    return Path(*parts)


def resolve_target_paths(
    target: ParsingTarget,
    work_dir: Path,
    file_map: Mapping[UUID, str | Path] | None = None,
    path_mode: str = "explicit",
) -> dict[UUID, Path]:
    """Use explicit references, never basename searches or recursive discovery."""
    if not isinstance(path_mode, str) or path_mode not in {"explicit", "logical"}:
        raise fail("WORK_PATH_MAPPING_INVALID", "Path mode must be explicit or logical.", MODULE)
    if file_map is not None and not isinstance(file_map, Mapping):
        raise fail("WORK_PATH_MAPPING_INVALID", "The work mapping must be keyed by file UUIDs.", MODULE)
    file_map = file_map if file_map is not None else {}
    identities = {item.file_entry_id for item in target.files}
    if any(not isinstance(key, UUID) or key not in identities for key in file_map):
        raise fail("WORK_PATH_MAPPING_INVALID", "The work mapping contains an unknown file UUID.", MODULE)
    try:
        root = Path(work_dir).absolute()
        _check_links(root)
        if not root.is_dir():
            raise fail("WORK_DIRECTORY_INVALID", "The selected workspace directory does not exist.", MODULE)
        root = root.resolve(strict=True)
        result = {}
        occupied = {}
        for item in target.files:
            if item.entry_type == "symlink":
                validate_link_metadata(item)
                if item.file_entry_id in file_map:
                    raise fail("WORK_PATH_MAPPING_INVALID", "Link metadata cannot map to a work file.", MODULE,
                               file_ref=item.file_entry_id)
                continue
            identity = item.file_entry_id
            logical = False
            if identity in file_map:
                supplied = file_map[identity]
            elif getattr(item, "work_relative_path", None) is not None:
                supplied = item.work_relative_path
            elif path_mode == "logical":
                supplied = item.logical_path
                logical = True
            else:
                raise fail("WORK_PATH_MAPPING_REQUIRED", "The file needs an explicit workspace mapping.", MODULE,
                           file_ref=identity)
            relative = _relative(supplied, identity, logical=logical)
            candidate = root / relative
            _check_links(candidate, identity)
            resolved = candidate.resolve(strict=False)
            if not resolved.is_relative_to(root):
                raise fail("WORK_PATH_UNSAFE", "The work path escapes the selected workspace.", MODULE,
                           file_ref=identity)
            normalized = str(resolved).casefold()
            if ((normalized in occupied and occupied[normalized] != identity) or
                    (identity in result and str(result[identity]).casefold() != normalized)):
                raise fail("WORK_PATH_COLLISION", "Different file mappings resolve to a conflicting path.", MODULE,
                           file_ref=identity)
            occupied[normalized] = identity
            result[identity] = resolved
        return result
    except (OSError, TypeError, ValueError, RuntimeError) as error:
        raise fail("WORK_DIRECTORY_INVALID", "The workspace paths could not be resolved.", MODULE) from error
