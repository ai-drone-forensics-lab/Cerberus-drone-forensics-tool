"""The analysis cases the MCP server reads, and read-only access to their databases.

A case is found the way the desktop app finds it:

    <folder>/desktop-result.json (or <folder>/case/desktop-result.json)   a case the app processed
    <folder>/external-analysis.json                                        an analysis result opened from outside
    <folder>/analysis.sqlite3 [common.sqlite3] [evidence/*.sqlite3]        a bare result folder
    <file>.sqlite3                                                         an analysis DB alone

The paths a saved case records are resolved in the folder the case is in now, as the app does when a case folder
was moved (SavedCaseReader). Every database is opened read-only and with query_only set; nothing here writes.
"""

import json
import math
import os
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from ..analysis.trace import ANALYSIS_SCHEMA_VERSIONS, EVIDENCE_SCHEMA_VERSIONS

SKIPPED_FOLDERS = {"work", "evidence", "desktop-evidence", "results", "node_modules", ".git", ".venv", "__pycache__"}
TABLE_PRAGMAS = {"table_info", "table_xinfo", "index_list", "index_info", "index_xinfo", "foreign_key_list"}
READ_PRAGMAS = {"user_version", "schema_version", "page_count", "page_size", "journal_mode", "table_list"}
SQL_SECONDS = 30.0


class ToolError(Exception):
    """An error shown to the client as the tool result (isError), so that the model can change its call."""


@dataclass
class Case:
    name: str
    folder: Path
    analysis: Path
    common: Path | None
    evidence: list[Path]
    run_id: int | None              # the run the case manifest names; None: the last finished run
    origin: str
    notes: list[str] = field(default_factory=list)


def connect(path: Path) -> sqlite3.Connection:
    """A read-only connection; rows come back as sqlite3.Row."""
    path = Path(path).resolve()
    if not path.is_file():
        raise ToolError(f"DB 파일이 없습니다: {path}")
    db = sqlite3.connect("file:" + quote(path.as_posix(), safe="/:") + "?mode=ro", uri=True, check_same_thread=False)
    db.execute("PRAGMA query_only = ON")
    db.row_factory = sqlite3.Row
    return db


def iso(utc_s: object) -> str | None:
    """UTC seconds as an ISO 8601 UTC time; None stays None. No other zone is ever applied."""
    if utc_s is None or isinstance(utc_s, (bytes, str)):
        return None
    try:
        return datetime.fromtimestamp(float(utc_s), UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    except (OverflowError, OSError, ValueError):
        return None


def utc_seconds(value: object, name: str) -> float:
    """A time argument: UTC seconds, or an ISO 8601 time with Z or an offset. A time without a zone is refused
    rather than read in some zone."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    if isinstance(value, str):
        try:
            seconds = float(value)
        except ValueError:
            seconds = None
        if seconds is not None and math.isfinite(seconds):
            return seconds
        text = value.strip().replace("z", "Z")
        try:
            stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            stamp = None
        if stamp is not None and stamp.tzinfo is not None:
            return stamp.timestamp()
    raise ToolError(f"{name}은 UTC 초(숫자)나 Z·오프셋이 붙은 ISO 8601 시각이어야 합니다: {value!r}")


def _manifest_path(base: Path, value: str | None, recorded: Path | None = None) -> Path | None:
    """A path a manifest records, placed in the folder the manifest is in now. A path inside the recorded case
    folder is moved with the case; any other path is taken as it is written, relative to the manifest."""
    if not value:
        return None
    path = Path(value)
    if recorded is not None and path.is_absolute():
        try:
            return base / path.relative_to(recorded)
        except ValueError:
            pass
    return path if path.is_absolute() else base / path


def _case_name(folder: Path) -> str:
    return folder.parent.name if folder.name == "case" and folder.parent.name else folder.name


def resolve(path: str | Path) -> Case:
    """The case at a path; ToolError when the path holds no analysis result."""
    target = Path(path).expanduser()
    if not target.exists():
        raise ToolError(f"경로가 없습니다: {target}")
    target = target.resolve()
    if target.is_dir():
        for candidate in ("desktop-result.json", "case/desktop-result.json", "external-analysis.json",
                          "analysis.sqlite3", "case/analysis.sqlite3"):
            if (target / candidate).is_file():
                target = target / candidate
                break
        else:
            raise ToolError(f"분석 결과가 없는 폴더입니다(desktop-result.json, external-analysis.json, "
                            f"analysis.sqlite3 중 하나가 필요): {target}")
    base = target.parent
    notes: list[str] = []
    if target.name == "desktop-result.json":
        manifest = json.loads(target.read_text(encoding="utf-8"))
        recorded = Path(manifest["caseDirectory"]) if manifest.get("caseDirectory") else None
        analysis = _manifest_path(base, manifest.get("analysisDatabase"), recorded)
        common = _manifest_path(base, manifest.get("commonDatabase"), recorded)
        evidence = [_manifest_path(base, source.get("database"), recorded) for source in manifest.get("sources") or []]
        run_id, origin = manifest.get("analysisRunId"), "desktop-result"
    elif target.suffix.lower() == ".json":
        manifest = json.loads(target.read_text(encoding="utf-8"))
        analysis = _manifest_path(base, manifest.get("analysisDatabase"))
        common = _manifest_path(base, manifest.get("commonDatabase"))
        evidence = [_manifest_path(base, link.get("evidenceDatabase")) for link in manifest.get("evidenceLinks") or []]
        run_id, origin = manifest.get("analysisRunId"), "external-analysis"
    else:
        analysis = target
        common = base / "common.sqlite3"
        evidence = sorted((base / "evidence").glob("*.sqlite3")) if (base / "evidence").is_dir() else []
        run_id, origin = None, "folder"
    if analysis is None or not analysis.is_file():
        raise ToolError(f"Analysis DB가 없습니다: {analysis}")
    if common is not None and not common.is_file():
        notes.append(f"Common DB를 찾지 못해 원본 추적(trace_record)을 할 수 없습니다: {common}")
        common = None
    elif common is None:
        notes.append("Common DB가 연결되지 않아 원본 추적(trace_record)을 할 수 없습니다.")
    found = [p for p in evidence if p is not None and p.is_file()]
    if len(found) < len([p for p in evidence if p is not None]):
        notes.append("기록된 Evidence DB 중 찾지 못한 것이 있습니다. 해당 입력의 원본 파일 정보는 나오지 않습니다.")
    case = Case(_case_name(base), base, analysis, common, found, run_id, origin, notes)
    check_schema(case.analysis, "Analysis DB", ANALYSIS_SCHEMA_VERSIONS)
    for path in case.evidence:
        check_schema(path, "Evidence DB", EVIDENCE_SCHEMA_VERSIONS)
    return case


def check_schema(path: Path, label: str, versions: tuple[int, ...]) -> int:
    with closing(connect(path)) as db:
        found = db.execute("PRAGMA user_version").fetchone()[0]
    if found not in versions:
        raise ToolError(f"{label} 스키마 {found}는 지원하지 않습니다(지원: {', '.join(map(str, versions))}): {path}")
    return found


def discover(root: Path, depth: int = 4) -> list[Path]:
    """Case folders under root, without descending into a case or into the folders a case keeps its work in."""
    found: list[Path] = []
    root = Path(root).resolve()
    for folder, subfolders, files in os.walk(root):
        here = Path(folder)
        level = len(here.relative_to(root).parts)
        names = set(files)
        if {"desktop-result.json", "external-analysis.json", "analysis.sqlite3"} & names:
            found.append(here)
            subfolders.clear()
            continue
        subfolders[:] = sorted(d for d in subfolders
                               if level < depth and (d == "case" or (d not in SKIPPED_FOLDERS and not d.startswith("."))))
    return found


def _authorize(action: int, first: str | None, second: str | None, _db: str | None, _source: str | None) -> int:
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_PRAGMA and first is not None:
        name = first.lower()
        # table_info(x) names a table in its argument; any other pragma with an argument would set a value
        if name in TABLE_PRAGMAS or (name in READ_PRAGMAS and second is None):
            return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def read_query(path: Path, sql: str, parameters: list | None, limit: int) -> dict:
    """One SELECT on a read-only connection that also refuses, statement by statement, anything but reading."""
    db = connect(path)
    deadline = time.monotonic() + SQL_SECONDS
    try:
        db.set_authorizer(_authorize)
        db.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10_000)
        try:
            cursor = db.execute(sql, parameters or [])
        except sqlite3.DatabaseError as error:
            raise ToolError(f"SQL을 실행할 수 없습니다(읽기 전용 SELECT 한 문장만 허용): {error}") from error
        if cursor.description is None:
            raise ToolError("결과 행을 돌려주는 SELECT 문만 실행할 수 있습니다.")
        columns = [column[0] for column in cursor.description]
        try:
            rows = cursor.fetchmany(limit + 1)
        except sqlite3.OperationalError as error:
            raise ToolError(f"SQL이 {SQL_SECONDS:.0f}초 안에 끝나지 않았거나 실패했습니다: {error}") from error
        return {"columns": columns, "rows": [[cell(v) for v in row] for row in rows[:limit]],
                "row_count": min(len(rows), limit), "more_rows": len(rows) > limit}
    finally:
        db.close()


def cell(value: object) -> object:
    return value.hex() if isinstance(value, bytes) else value
