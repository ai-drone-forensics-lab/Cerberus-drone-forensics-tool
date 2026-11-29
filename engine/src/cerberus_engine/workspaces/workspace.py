"""Manage temporary case workspaces."""

import json
import os
import shutil
import stat
from contextlib import contextmanager
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile, TemporaryDirectory
from uuid import UUID


def local_path(path: Path, *, must_exist: bool = False) -> Path:
    absolute = Path(os.path.abspath(path))
    for component in (*reversed(absolute.parents), absolute):
        try:
            info = component.lstat()
        except FileNotFoundError:
            if must_exist:
                raise
            continue
        attributes = getattr(info, "st_file_attributes", 0)
        if stat.S_ISLNK(info.st_mode) or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"Symbolic links and reparse points cannot be opened: {component}")
    return absolute


def workspace_member_path(workspace: Path, relative_path: str) -> Path:
    relative = PurePosixPath(relative_path)
    if not relative.parts or relative.is_absolute() or ".." in relative.parts or "\\" in relative_path or ":" in relative_path:
        raise ValueError("The working path leaves the input workspace.")
    return local_path(workspace.joinpath(*relative.parts))


def publish_missing_workspace_file(staged: Path, destination: Path) -> bool:
    staged = local_path(staged, must_exist=True)
    if not staged.is_file():
        raise OSError("The recovered copy is not a regular file.")
    destination = local_path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination = local_path(destination)
    try:
        # POSIX rename can replace the destination. A hard link cannot.
        if os.name == "nt":
            staged.rename(destination)
        else:
            os.link(staged, destination, follow_symlinks=False)
    except FileExistsError:
        return False
    return True


def write_json(path: Path, value: object) -> None:
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as output:
        temporary_path = Path(output.name)
        try:
            json.dump(value, output, ensure_ascii=False, indent=2)
            output.write("\n")
        except BaseException:
            output.close()
            temporary_path.unlink(missing_ok=True)
            raise
    try:
        temporary_path.replace(path)
    finally:
        temporary_path.unlink(missing_ok=True)


def _remove_readonly(function, path, error):
    if not isinstance(error, PermissionError):
        raise error
    verified = local_path(Path(path), must_exist=True)
    if not stat.S_ISREG(verified.lstat().st_mode):
        raise error
    verified.chmod(verified.stat().st_mode | stat.S_IWUSR)
    function(verified)


class Workspace:
    def __init__(self, case_dir: Path, case_id: UUID, root: Path):
        self.root = root
        self.case_id = case_id
        self.registry = case_dir / ".workspaces.json"
        self.pending: list[dict[str, str]] = []
        self.temporary: TemporaryDirectory | None = None
        self.extra_records = []

    @contextmanager
    def temporary_at(self, root, record_cleanup):
        local_path(root).mkdir(parents=True, exist_ok=True)
        temporary = TemporaryDirectory(prefix="cerberus-", dir=root, delete=False)
        path = Path(temporary.name)
        record = {"root": str(root), "name": path.name}
        try:
            write_json(path / ".owner.json", {"case_id": str(self.case_id), **record})
            self.extra_records.append(record)
            self._write_registry()
            yield path
        finally:
            error = self._settle(record, record_cleanup)
            if record in self.extra_records:
                self.extra_records.remove(record)
            if error is not None:
                self.pending.append(record)
            self._write_registry()
            if error is not None:
                raise OSError(error)

    def recover(self, record_cleanup: Callable[[Path, str | None], None]) -> tuple[str, ...]:
        local_path(self.registry)
        if not self.registry.exists():
            return ()
        issues = []
        for record in json.loads(self.registry.read_text(encoding="utf-8")):
            error = self._settle(record, record_cleanup)
            if error is not None:
                self.pending.append(record)
                issues.append(error)
        self._write_registry()
        return tuple(issues)

    @property
    def path(self) -> Path:
        if self.temporary is None:
            local_path(self.root).mkdir(parents=True, exist_ok=True)
            temporary = TemporaryDirectory(prefix="cerberus-", dir=self.root, delete=False)
            path = Path(temporary.name)
            record = {"root": str(self.root), "name": path.name}
            try:
                write_json(path / ".owner.json", {"case_id": str(self.case_id), **record})
                self._write_registry(record)
            except BaseException:
                temporary.cleanup()
                raise
            self.temporary = temporary
        return Path(self.temporary.name)

    def close(self, record_cleanup: Callable[[Path, str | None], None]) -> str | None:
        if self.temporary is None:
            return None
        record = {"root": str(self.root), "name": Path(self.temporary.name).name}
        error = self._settle(record, record_cleanup)
        if error is None:
            self._write_registry()
        return error

    def _settle(self, record: dict[str, str], record_cleanup: Callable[[Path, str | None], None]) -> str | None:
        try:
            path = self._registered_path(record)
        except ValueError as error:
            return str(error)
        failure = None
        try:
            if self._owns_path(path, record):
                self._clear_contents(path)
                self._remove_root(path, record)
        except (OSError, ValueError) as error:
            failure = str(error)
        try:
            record_cleanup(path, failure)
        except OSError as error:
            return f"{failure}; {error}" if failure else str(error)
        return failure

    def _registered_path(self, record: dict[str, str]) -> Path:
        root = Path(record["root"])
        name = record["name"]
        if not root.is_absolute() or Path(name).name != name or not name.startswith("cerberus-"):
            raise ValueError("Invalid registered workspace path.")
        return root / name

    def _owns_path(self, path: Path, record: dict[str, str]) -> bool:
        local_path(path)
        if not path.exists():
            return False
        marker = local_path(path / ".owner.json", must_exist=True)
        if json.loads(marker.read_text(encoding="utf-8")) != {"case_id": str(self.case_id), **record}:
            raise ValueError(f"Unable to verify workspace ownership: {path}")
        return True

    def _clear_contents(self, path: Path) -> None:
        # Keep the marker so an interrupted cleanup can resume.
        for child in path.iterdir():
            if child.name == ".owner.json":
                continue
            info = child.lstat()
            if stat.S_ISDIR(info.st_mode):
                if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    child.rmdir()
                else:
                    verified = local_path(child, must_exist=True)
                    if not verified.is_relative_to(local_path(path, must_exist=True)):
                        raise ValueError('The cleanup target leaves its owned workspace.')
                    shutil.rmtree(verified, onexc=_remove_readonly)
            else:
                try:
                    child.unlink()
                except PermissionError as error:
                    _remove_readonly(Path.unlink, child, error)

    def _remove_root(self, path: Path, record: dict[str, str]) -> None:
        marker = path / ".owner.json"
        marker.unlink()
        try:
            path.rmdir()
        except OSError:
            write_json(marker, {"case_id": str(self.case_id), **record})
            raise

    def _write_registry(self, active: dict[str, str] | None = None) -> None:
        if active is None and self.temporary is not None:
            path = Path(self.temporary.name)
            if path.exists():
                active = {"root": str(self.root), "name": path.name}
        records = [*self.pending, *self.extra_records, *([active] if active is not None else [])]
        if records:
            write_json(self.registry, records)
        else:
            self.registry.unlink(missing_ok=True)
