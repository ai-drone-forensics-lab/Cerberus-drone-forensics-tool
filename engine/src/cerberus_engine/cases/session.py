"""Case settings and workspace locking."""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from filelock import FileLock

from ..workspaces.workspace import Workspace, local_path, write_json


def _parse_opened_at(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        timestamp = datetime.fromisoformat(value)
        if timestamp.utcoffset() is not None:
            return timestamp.astimezone(UTC)
    except (OverflowError, ValueError):
        pass
    return None


class CaseSession:
    def __init__(
        self,
        case_dir: Path,
        *,
        aircraft_model: str | None = None,
        case_name: str | None = None,
        workspace_root: Path | None = None,
    ):
        self.case_dir = local_path(case_dir)
        self.evidence_dir = local_path(self.case_dir / "evidence")
        self.workspace_root = local_path(workspace_root if workspace_root is not None else self.case_dir / "work")
        self._requested_model = aircraft_model.strip() if aircraft_model else None
        self._requested_name = case_name
        self._lock = FileLock(str(local_path(self.case_dir / ".case.lock")), timeout=0)
        self._entered = False
        self._opened_at: str | None = None
        self._workspace: Workspace | None = None
        self.cleanup_issues: tuple[str, ...] = ()

    def __enter__(self) -> "CaseSession":
        if self._entered:
            raise RuntimeError("This case session is already open.")
        self._load_settings()
        self._entered = True
        return self

    def _load_settings(self) -> dict[str, object] | None:
        settings = local_path(self.case_dir / "case.json")
        if settings.exists():
            data = json.loads(settings.read_text(encoding="utf-8"))
            self.case_id = UUID(data["case_id"])
            self.case_name = data["case_name"]
            self.aircraft_model = data["aircraft_model"]
            opened_at = _parse_opened_at(data.get("opened_at"))
            self._opened_at = opened_at.isoformat() if opened_at is not None else None
            if self._requested_model and self._requested_model.casefold() != self.aircraft_model.casefold():
                raise ValueError("The selected aircraft model differs from the registered case model.")
            return data
        if not self._requested_model:
            raise ValueError("An aircraft model is required for a new case.")
        if not hasattr(self, "case_id"):
            self.case_id = uuid4()
        self.case_name = self._requested_name or self.case_dir.name
        self.aircraft_model = self._requested_model
        self._opened_at = None
        return None

    def _recover_opened_at(self) -> datetime | None:
        earliest = None
        for database_path in self.evidence_dir.glob("*.sqlite3"):
            try:
                uri = local_path(database_path, must_exist=True).as_uri()
                with closing(sqlite3.connect(f"{uri}?mode=ro", uri=True, timeout=0)) as db:
                    row = db.execute(
                        "SELECT opened_at FROM investigation_case WHERE case_id = ?", (self.case_id.bytes,),
                    ).fetchone()
            except (OSError, ValueError, sqlite3.Error):
                continue
            if row is not None:
                opened_at = _parse_opened_at(row[0])
                if opened_at is not None and (earliest is None or opened_at < earliest):
                    earliest = opened_at
        return earliest

    def activate(self) -> None:
        """Lock the case and recover abandoned workspaces."""
        self.require_open()
        if self._workspace is not None:
            return
        self.case_dir.mkdir(parents=True, exist_ok=True)
        self._lock.acquire()
        try:
            settings = self._load_settings()
            if self._opened_at is None:
                opened_at = self._recover_opened_at() if settings is not None else None
                self._opened_at = (opened_at or datetime.now(UTC)).isoformat()
            if settings is None:
                settings = {
                    "case_id": str(self.case_id), "case_name": self.case_name, "aircraft_model": self.aircraft_model,
                }
            if settings.get("opened_at") != self.opened_at:
                settings["opened_at"] = self.opened_at
                write_json(self.case_dir / "case.json", settings)
            workspace = Workspace(self.case_dir, self.case_id, self.workspace_root)
            self.cleanup_issues = workspace.recover(self._record_cleanup)
            self._workspace = workspace
        except BaseException:
            self._lock.release()
            raise

    def __exit__(self, exc_type, exc, traceback) -> None:
        try:
            if self._workspace is not None:
                error = self._workspace.close(self._record_cleanup)
                if error is not None:
                    self.cleanup_issues += (error,)
        finally:
            self._workspace = None
            self._entered = False
            self._lock.release()

    @property
    def opened_at(self) -> str:
        if self._opened_at is None:
            raise RuntimeError("Activate the case to read its opening time.")
        return self._opened_at

    @property
    def workspace_path(self) -> Path:
        self.activate()
        return self._workspace.path

    def require_open(self) -> None:
        if not self._entered:
            raise RuntimeError("Open the case with a CaseSession context before preparing evidence.")

    def _record_cleanup(self, path: Path, error: str | None) -> None:
        from ..persistence.evidence_store import record_workspace_closed

        for database_path in self.evidence_dir.glob("*.sqlite3"):
            try:
                record_workspace_closed(local_path(database_path), self.case_id, path, error)
            except (OSError, ValueError, sqlite3.Error) as exc:
                raise OSError(f"Could not record workspace cleanup for {database_path.name}: {exc}") from exc
