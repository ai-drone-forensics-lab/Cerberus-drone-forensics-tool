"""Case settings and workspace locking."""

import json
import os
import sqlite3
from contextlib import closing, contextmanager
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
        self.session_id = str(uuid4())
        self._owner_token = None

    def __enter__(self) -> "CaseSession":
        if self._entered:
            raise RuntimeError("This case session is already open.")
        self._load_settings()
        self._entered = True
        from ..workspaces.parse_owner import CURRENT, process_token
        self.session_id = str(uuid4())
        self.parse_owner = {"case_id":str(self.case_id), "session_id":self.session_id,
                            "pid":os.getpid(), "process_token":process_token(os.getpid()), "registered":False}
        self._owner_token = CURRENT.set(self.parse_owner)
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
            self._recover_attempts()
            self.cleanup_issues = workspace.recover(self._record_cleanup)
            self._workspace = workspace
        except BaseException:
            self.parse_owner['registered'] = False
            self._lock.release()
            raise

    def __exit__(self, exc_type, exc, traceback) -> None:
        try:
            if self._workspace is not None:
                error = self._workspace.close(self._record_cleanup)
                if error is not None:
                    self.cleanup_issues += (error,)
        finally:
            if self._owner_token is not None:
                from ..workspaces.parse_owner import CURRENT
                CURRENT.reset(self._owner_token)
                self._owner_token = None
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

    def temporary_directory(self, root: Path):
        """Create a staging directory tracked by case workspace recovery."""
        self.activate()
        return self._workspace.temporary_at(local_path(root), self._record_cleanup)

    @contextmanager
    def execution_context(self):
        """Set this case as the owner for the current call, including worker threads."""
        from ..workspaces.parse_owner import CURRENT
        self.activate()
        token = CURRENT.set(self.parse_owner)
        try:
            yield
        finally:
            CURRENT.reset(token)

    def _recover_attempts(self):
        from ..workspaces.parse_owner import dead, process_token
        from ..persistence.evidence import EvidenceStore
        from ..parsing.errors import Diagnostic
        owner_path = local_path(self.case_dir / ".execution-owners.json")
        owners = json.loads(owner_path.read_text(encoding="utf8")) if owner_path.exists() else []
        terminated = {o["session_id"] for o in owners if o["case_id"] == str(self.case_id) and dead(o)}
        for database in self.evidence_dir.glob("*.sqlite3"):
            database = local_path(database, must_exist=True)
            # Open read/write so SQLite can roll back a journal left by a killed process.
            with closing(sqlite3.connect(database.as_uri() + "?mode=rw", uri=True)) as db:
                tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not {"parse_run", "parsing_target", "audit_event"} <= tables:
                    continue
                rows = db.execute("""SELECT r.parse_run_id,r.parsed_record_count,a.event_detail
                    FROM parse_run r JOIN parsing_target t USING(target_id)
                    JOIN audit_event a ON a.parse_run_id=r.parse_run_id AND a.event_type='parse_started'
                    WHERE t.case_id=? AND r.parse_status='RUNNING'""", (self.case_id.bytes,)).fetchall()
            for run_id, count, detail in rows:
                owner = json.loads(detail).get("case_owner") or {}
                if owner.get("session_id") in terminated and owner.get("case_id") == str(self.case_id):
                    EvidenceStore(database).finish_run(UUID(bytes=run_id), "INTERRUPTED", count,
                        (Diagnostic("CASE_OWNER_TERMINATED", "The owning case process terminated.",
                                    "cases.session", scope="run", details={"owner": owner}),))
        common = local_path(self.case_dir / "common.sqlite3")
        if common.exists():
            with closing(sqlite3.connect(common)) as db, db:
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='fimi_processing_history'").fetchone():
                    for attempt_id, job_key, detail in db.execute(
                            "SELECT attempt_id,job_key,detail_json FROM fimi_processing_history WHERE state='RUNNING'").fetchall():
                        owner = json.loads(detail).get('case_owner') or {}
                        finished = db.execute("""SELECT 1 FROM fimi_processing_history WHERE state<>'RUNNING'
                            AND json_extract(detail_json,'$.execution_id')=? LIMIT 1""", (attempt_id,)).fetchone()
                        if not finished and owner.get('session_id') in terminated and owner.get('case_id')==str(self.case_id):
                            db.execute("INSERT INTO fimi_processing_history VALUES (?,?,?,?,?)", (str(uuid4()),job_key,
                                'INTERRUPTED',json.dumps({'execution_id':attempt_id,'reason_code':'CASE_OWNER_TERMINATED','case_owner':owner}),datetime.now(UTC).isoformat()))
        owner = {"case_id": str(self.case_id), "session_id": self.session_id,
                 "pid": os.getpid(), "process_token": process_token(os.getpid()), "registered":True}
        self.parse_owner.update(owner)
        write_json(owner_path, [o for o in owners if o["session_id"] not in terminated] + [owner])

    def _record_cleanup(self, path: Path, error: str | None) -> None:
        from ..persistence.evidence_store import record_workspace_closed

        for database_path in self.evidence_dir.glob("*.sqlite3"):
            try:
                record_workspace_closed(local_path(database_path), self.case_id, path, error)
            except (OSError, ValueError, sqlite3.Error) as exc:
                raise OSError(f"Could not record workspace cleanup for {database_path.name}: {exc}") from exc
