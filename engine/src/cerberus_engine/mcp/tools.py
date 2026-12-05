"""The tools of the MCP server: what an analysis case holds, read from its Analysis, COMMON and Evidence DBs.

A tool is a function (workspace, arguments) -> JSON value, registered with @tool under a name, a title, a
description and an input schema; the description is what the model reads before it calls the tool, so the limits
of a value are written there. Every tool only reads. A time is shown as ISO 8601 UTC only where the database holds
UTC seconds; a time on a relative clock stays seconds on that clock, with the clock's name, and is never turned
into UTC. NULL stays null. Long JSON values are cut to their first items with the number left out.
"""

import json
import logging
import sqlite3
import uuid
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit
from urllib.request import url2pathname

from ..analysis.errors import AnalysisError
from ..analysis.trace import ROW_KEYS, Tracer
from .cases import Case, ToolError, connect, discover, iso, read_query, resolve, utc_seconds

LOG = logging.getLogger(__name__)
DEFAULT_LIMIT, MAX_LIMIT = 50, 500
LIST_ITEMS, TEXT_CHARS = 20, 400
SOURCES = ["aircraft", "android", "ios"]
VERDICTS = ["user_request", "aircraft_internal", "undetermined"]


@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    description: str
    schema: dict
    handler: Callable[["Workspace", dict], object]
    output_schema: dict | None = None     # a tool with one also answers its value as structuredContent


TOOLS: dict[str, Tool] = {}


def tool(name: str, title: str, description: str, properties: dict | None = None, required: tuple = (),
         output_schema: dict | None = None):
    """Register a tool. Every schema keeps one type per value: union types are not read alike by every client."""
    def register(handler: Callable[["Workspace", dict], object]) -> Callable[["Workspace", dict], object]:
        TOOLS[name] = Tool(name, title, description,
                           {"type": "object", "properties": properties or {}, "required": list(required),
                            "additionalProperties": False}, handler, output_schema)
        return handler
    return register


CASE = {"case": {"type": "string", "description": "사건 이름(list_cases의 name). 등록된 사건이 하나면 생략한다."}}
RUN = {"run_id": {"type": "integer", "minimum": 1,
                  "description": "분석 실행 번호. 생략하면 사건이 가리키는 실행, 없으면 마지막 완료 실행."}}
PAGE = {"limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT, "description": f"최대 행 수(기본 {DEFAULT_LIMIT})."},
        "offset": {"type": "integer", "minimum": 0, "description": "건너뛸 행 수(기본 0)."}}


class Workspace:
    """The cases the server knows, and the tracers kept open for them."""

    def __init__(self, roots: list[Path] | None = None, max_chars: int = 40_000):
        self.cases: dict[str, Case] = {}
        self.roots = [Path(root).resolve() for root in roots or []]
        self.max_chars = max_chars
        self._tracers: dict[str, tuple[tuple, Tracer]] = {}

    def add(self, case: Case) -> Case:
        for known in self.cases.values():
            if known.analysis == case.analysis:
                return known
        name, number = case.name, 2
        while name in self.cases:
            name, number = f"{case.name}-{number}", number + 1
        case.name = name
        self.cases[name] = case
        return case

    def scan(self) -> None:
        for root in self.roots:
            for folder in discover(root):
                try:
                    self.add(resolve(folder))
                except (ToolError, OSError, ValueError, KeyError, sqlite3.Error) as error:
                    LOG.warning("skipped %s: %s", folder, error)

    def allowed(self, path: Path) -> bool:
        return not self.roots or any(path == root or root in path.parents for root in self.roots)

    def case(self, arguments: dict) -> Case:
        name = arguments.get("case")
        if name is None:
            if len(self.cases) == 1:
                return next(iter(self.cases.values()))
            if not self.cases:
                raise ToolError("등록된 사건이 없습니다. open_case로 사건 폴더를 여세요.")
            raise ToolError("사건이 여러 개입니다. case에 이름을 주세요: " + ", ".join(self.cases))
        if name not in self.cases:
            raise ToolError(f"없는 사건입니다: {name}. list_cases로 이름을 확인하세요.")
        return self.cases[name]

    def tracer(self, case: Case) -> Tracer:
        """A tracer for the case, kept while none of its databases changes; hashing the COMMON DB is the slow part."""
        if case.common is None:
            raise ToolError("이 사건에는 Common DB가 연결되지 않아 원본까지 추적할 수 없습니다.")
        files = [case.analysis, case.common, *case.evidence]
        stamp = tuple((path.stat().st_mtime_ns, path.stat().st_size) for path in files)
        held = self._tracers.get(case.name)
        if held is not None and held[0] == stamp:
            return held[1]
        if held is not None:
            held[1].close()
            del self._tracers[case.name]
        tracer = Tracer(case.analysis, case.common, case.evidence)
        self._tracers[case.name] = (stamp, tracer)
        return tracer

    def close(self) -> None:
        for _, tracer in self._tracers.values():
            tracer.close()
        self._tracers.clear()


class Analysis:
    """The analysis DB of a case, read for one tool call, and the run the call is about."""

    def __init__(self, case: Case, run_id: int | None = None, pick_run: bool = True):
        self.db = connect(case.analysis)
        self.version = self.db.execute("PRAGMA user_version").fetchone()[0]
        self.tables = {row[0] for row in self.db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self._columns: dict[str, set[str]] = {}
        self.run = self._run(case, run_id) if pick_run else None

    def __enter__(self) -> "Analysis":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.db.close()

    def _run(self, case: Case, run_id: int | None) -> int:
        run_id = run_id if run_id is not None else case.run_id
        if run_id is None:
            run_id = self.scalar("SELECT max(analysis_run_id) FROM analysis_run WHERE status = 'done'")
            if run_id is None:
                raise ToolError("완료된 분석 실행이 없습니다.")
        if self.scalar("SELECT 1 FROM analysis_run WHERE analysis_run_id = ?", (run_id,)) is None:
            raise ToolError(f"분석 실행 {run_id}가 이 Analysis DB에 없습니다.")
        return int(run_id)

    def columns(self, table: str) -> set[str]:
        if table not in self._columns:
            self._columns[table] = {row[1] for row in self.db.execute(f'PRAGMA table_info("{table}")')}
        return self._columns[table]

    def has(self, table: str, column: str | None = None) -> bool:
        return table in self.tables and (column is None or column in self.columns(table))

    def rows(self, sql: str, parameters: tuple | list = ()) -> list[dict]:
        return [dict(row) for row in self.db.execute(sql, parameters)]

    def one(self, sql: str, parameters: tuple | list = ()) -> dict | None:
        row = self.db.execute(sql, parameters).fetchone()
        return None if row is None else dict(row)

    def scalar(self, sql: str, parameters: tuple | list = ()) -> object:
        row = self.db.execute(sql, parameters).fetchone()
        return None if row is None else row[0]

    def optional(self, table: str, column: str, alias: str | None = None) -> str:
        """The column when this schema has it, else NULL under its name."""
        name = f"{alias}.{column}" if alias else column
        return f"{name} AS {column}" if self.has(table, column) else f"NULL AS {column}"

    def session_run(self, session_id: int) -> dict:
        found = self.one("SELECT * FROM flight_session WHERE session_id = ?", (session_id,))
        if found is None:
            raise ToolError(f"회차(session_id) {session_id}가 없습니다. list_sessions로 번호를 확인하세요.")
        return found


def shrink(value: object, items: int = LIST_ITEMS, chars: int = TEXT_CHARS) -> object:
    if isinstance(value, list):
        kept = [shrink(item, items, chars) for item in value[:items]]
        if len(value) > items:
            kept.append(f"… 외 {len(value) - items}개 (전체 {len(value)}개)")
        return kept
    if isinstance(value, dict):     # UTC seconds an engine JSON value names *utc_s are shown as ISO UTC under *utc
        return {key[:-2] if _utc_seconds(key, item) else key: iso(item) if _utc_seconds(key, item)
                else shrink(item, items, chars) for key, item in value.items()}
    if isinstance(value, str) and len(value) > chars:
        return value[:chars] + f"… (전체 {len(value)}자)"
    if isinstance(value, bytes):
        return value.hex()
    return value


def _utc_seconds(key: object, value: object) -> bool:
    return isinstance(key, str) and key.endswith("utc_s") and isinstance(value, (int, float)) \
        and not isinstance(value, bool)


def parsed(text: object, items: int = LIST_ITEMS) -> object:
    """A JSON column as a value, cut to its first items; text that is not JSON is cut as text."""
    if isinstance(text, str) and text[:1] in ("[", "{"):
        try:
            return shrink(json.loads(text), items)
        except json.JSONDecodeError:
            pass
    return shrink(text)


def when(utc_s: object, rel_s: object = None, rel_clock: object = None) -> dict:
    if utc_s is not None:
        return {"utc": iso(utc_s)}
    if rel_s is not None:
        return {"utc": None, "rel_s": rel_s, "rel_clock": rel_clock}
    return {"utc": None}


def span(row: dict) -> dict:
    """from_at/to_at of an interval: UTC only on the utc timeline, otherwise seconds on the named clock."""
    if row.get("timeline") == "utc":
        return {"from": iso(row["from_at"]), "to": iso(row["to_at"])}
    return {"timeline": row.get("timeline"), "clock": row.get("clock"), "from_s": row["from_at"], "to_s": row["to_at"]}


def page(arguments: dict) -> tuple[int, int]:
    return min(int(arguments.get("limit", DEFAULT_LIMIT)), MAX_LIMIT), int(arguments.get("offset", 0))


def uuid_text(hex_text: str | None) -> str | None:
    try:
        return str(uuid.UUID(hex=hex_text)) if hex_text else None
    except ValueError:
        return hex_text


def case_summary(case: Case) -> dict:
    return {"name": case.name, "folder": str(case.folder), "origin": case.origin, "analysis_db": str(case.analysis),
            "common_db": str(case.common) if case.common else None, "evidence_dbs": len(case.evidence),
            "run_id": case.run_id, "notes": case.notes}


def evidence_inputs(case: Case) -> list[dict]:
    inputs = []
    for path in case.evidence:
        with closing(connect(path)) as db:
            for row in db.execute("""SELECT input_source_id, source_kind, source_platform, original_uri,
                                            acquisition_source, acquired_at, source_sha256 FROM input_source"""):
                found = dict(row)
                files = dict(db.execute("SELECT access_state, count(*) FROM file_entry WHERE input_source_id = ? "
                                        "GROUP BY access_state", (found["input_source_id"],)).fetchall())
                found["input_source_id"] = uuid_text(found["input_source_id"].hex())
                if found["original_uri"].startswith("file:"):      # the URI as stored, and the path it names
                    found["original_path"] = url2pathname(urlsplit(found["original_uri"]).path)
                found.update(files_by_access_state=files, evidence_db=str(path))
                inputs.append(found)
    return inputs


@tool("list_cases", "사건 목록",
      "서버에 등록된 분석 사건과 각 사건에 연결된 DB(Analysis, Common, Evidence)를 보여 준다. "
      "다른 도구의 case 인자에는 여기의 name을 쓴다. 사건이 없으면 open_case로 사건 폴더를 연다.")
def list_cases(workspace: Workspace, arguments: dict) -> dict:
    return {"cases": [case_summary(case) for case in workspace.cases.values()],
            "cases_roots": [str(root) for root in workspace.roots]}


@tool("open_case", "사건 열기",
      "분석 결과 폴더를 사건으로 등록한다. 데스크톱 앱이 만든 사건 폴더(desktop-result.json 또는 그 안의 case 폴더), "
      "external-analysis.json, analysis.sqlite3가 있는 폴더, Analysis DB 파일을 받는다. DB는 읽기 전용으로만 연다.",
      {"path": {"type": "string", "description": "사건 폴더나 manifest·Analysis DB 파일의 절대 경로."}}, ("path",))
def open_case(workspace: Workspace, arguments: dict) -> dict:
    path = Path(arguments["path"]).expanduser().resolve()
    if not workspace.allowed(path):
        raise ToolError("서버를 띄울 때 준 --cases-root 밖의 경로는 열 수 없습니다: " + ", ".join(map(str, workspace.roots)))
    return case_summary(workspace.add(resolve(path)))


@tool("case_overview", "사건 개요",
      "분석 실행 정보(엔진·규칙 버전, 실행 시각), 원천별 회차 수와 기간, 기종, 기록·사건 종류별 건수, 동작 판정 분포, "
      "세션 연결 상태, 식별값 종류, 평가(assessment) 상태, Evidence에 등록된 입력(원본 경로·SHA-256·파일 상태)을 한 번에 "
      "돌려준다. 분석을 시작할 때 먼저 부른다. 회차 수는 원천별 합계라 같은 비행이 기체·단말 회차로 겹쳐 셀 수 있다.",
      {**CASE, **RUN})
def case_overview(workspace: Workspace, arguments: dict) -> dict:
    case = workspace.case(arguments)
    with Analysis(case, arguments.get("run_id")) as a:
        run = a.one("SELECT * FROM analysis_run WHERE analysis_run_id = ?", (a.run,))
        sessions = "SELECT session_id FROM flight_session WHERE analysis_run_id = ?"
        by_source = a.rows("""SELECT source_type, count(*) AS sessions,
                                     sum(start_utc_s IS NOT NULL AND end_utc_s IS NOT NULL) AS with_utc,
                                     min(start_utc_s) AS first_start, max(end_utc_s) AS last_end
                              FROM flight_session WHERE analysis_run_id = ? GROUP BY source_type""", (a.run,))
        result = {
            "case": case.name, "schema_version": a.version,
            "run": {"analysis_run_id": run["analysis_run_id"], "status": run["status"],
                    "engine_version": run["engine_version"], "started": iso(run["started_utc_s"]),
                    "finished": iso(run["finished_utc_s"]), "rule_versions": parsed(run["rule_versions"]),
                    "acquisition": parsed(run["acquisition"]), "scope": parsed(run["scope"]),
                    "common_db_sha256": run["common_db_sha256"]},
            "runs": a.rows("SELECT analysis_run_id, status, engine_version FROM analysis_run ORDER BY analysis_run_id"),
            "sessions_by_source": [{**row, "first_start": iso(row["first_start"]), "last_end": iso(row["last_end"])}
                                   for row in by_source],
            "models": [row[0] for row in a.db.execute(
                "SELECT DISTINCT model FROM flight_session WHERE analysis_run_id = ? AND model IS NOT NULL", (a.run,))],
            "records": a.scalar("SELECT count(*) FROM norm_record WHERE analysis_run_id = ?", (a.run,)),
            "events_by_type": dict(a.db.execute(
                """SELECT e.event_type, count(*) FROM event e JOIN norm_record n USING (record_id)
                   WHERE n.analysis_run_id = ? GROUP BY e.event_type ORDER BY e.event_type""", (a.run,)).fetchall()),
            "action_verdicts": a.rows(
                f"""SELECT request_verdict, execute_verdict, count(*) AS actions FROM action
                    WHERE session_id IN ({sessions}) GROUP BY 1, 2 ORDER BY 3 DESC""", (a.run,)),
            "session_links": dict(a.db.execute(
                f"SELECT state, count(*) FROM session_link WHERE aircraft_session_id IN ({sessions}) GROUP BY state",
                (a.run,)).fetchall()),
            "identities_by_kind": dict(a.db.execute(
                """SELECT i.id_kind, count(DISTINCT i.id_hash) FROM identity i JOIN norm_record n USING (record_id)
                   WHERE n.analysis_run_id = ? GROUP BY i.id_kind""", (a.run,)).fetchall()),
        }
        if a.has("assessment"):
            result["assessments"] = a.rows("""SELECT rule_id, status, count(*) AS assessments FROM assessment
                                              WHERE analysis_run_id = ? GROUP BY 1, 2 ORDER BY 1, 2""", (a.run,))
        if a.has("warning_interval"):
            result["warning_intervals"] = a.scalar(
                """SELECT count(*) FROM warning_interval w JOIN norm_record n USING (record_id)
                   WHERE n.analysis_run_id = ?""", (a.run,))
    result["evidence_inputs"] = evidence_inputs(case)
    result["notes"] = case.notes
    return result


@tool("list_sessions", "회차 목록",
      "분석이 나눈 비행 회차(flight_session)를 시작 시각 순으로 돌려준다. 회차는 원천(aircraft/android/ios)마다 따로 "
      "있으며, 같은 비행인지는 links(state=linked)로만 말할 수 있다. start/end는 UTC이고, UTC가 없는 회차는 rel_clock의 "
      "초로만 범위를 준다. takeoff/landing_record_id가 없으면 이륙·착륙 기록이 없는 것이지 궤적 끝점을 대신 쓰지 않는다.",
      {**CASE, **RUN, "source_type": {"type": "string", "enum": SOURCES}, **PAGE})
def list_sessions(workspace: Workspace, arguments: dict) -> dict:
    case = workspace.case(arguments)
    limit, offset = page(arguments)
    with Analysis(case, arguments.get("run_id")) as a:
        where, parameters = "s.analysis_run_id = ?", [a.run]
        if "source_type" in arguments:
            where += " AND s.source_type = ?"
            parameters.append(arguments["source_type"])
        total = a.scalar(f"SELECT count(*) FROM flight_session s WHERE {where}", parameters)
        rows = a.rows(
            f"""SELECT s.session_id, s.source_type, s.model, s.acquisition, s.start_utc_s, s.end_utc_s, s.duration_s,
                       s.time_status, s.track_pos_kind, s.takeoff_record_id, s.landing_record_id,
                       {a.optional('flight_session', 'rel_clock', 's')}, {a.optional('flight_session', 'rel_start_s', 's')},
                       {a.optional('flight_session', 'rel_end_s', 's')},
                       (SELECT count(*) FROM norm_record n WHERE n.session_id = s.session_id) AS records,
                       (SELECT count(*) FROM action x WHERE x.session_id = s.session_id) AS actions
                FROM flight_session s WHERE {where}
                ORDER BY s.start_utc_s IS NULL, s.start_utc_s, s.session_id LIMIT ? OFFSET ?""",
            [*parameters, limit, offset])
        events = dict(a.db.execute("""SELECT n.session_id, count(*) FROM event e JOIN norm_record n USING (record_id)
                                      WHERE n.analysis_run_id = ? GROUP BY n.session_id""", (a.run,)).fetchall())
        links: dict[int, list] = {}
        for link in a.rows("""SELECT link_id, aircraft_session_id, device_session_id, state FROM session_link
                              WHERE aircraft_session_id IN (SELECT session_id FROM flight_session
                                                            WHERE analysis_run_id = ?)""", (a.run,)):
            for side, other in (("aircraft_session_id", "device_session_id"), ("device_session_id", "aircraft_session_id")):
                links.setdefault(link[side], []).append(
                    {"link_id": link["link_id"], "session_id": link[other], "state": link["state"]})
    sessions = []
    for row in rows:
        found = {key: row[key] for key in ("session_id", "source_type", "model", "acquisition")}
        found.update(start=iso(row["start_utc_s"]), end=iso(row["end_utc_s"]), duration_s=row["duration_s"],
                     time_status=row["time_status"])
        if row["start_utc_s"] is None and row["rel_clock"] is not None:
            found.update(rel_clock=row["rel_clock"], rel_start_s=row["rel_start_s"], rel_end_s=row["rel_end_s"])
        found.update({key: row[key] for key in ("track_pos_kind", "takeoff_record_id", "landing_record_id",
                                                 "records", "actions")})
        found.update(events=events.get(row["session_id"], 0), links=links.get(row["session_id"], []))
        sessions.append(found)
    return {"run_id": a.run, "total": total, "offset": offset, "sessions": sessions}


@tool("get_session", "회차 상세",
      "회차 하나의 경계 기록(boundary), 범위(bounds), 연결된 회차와 연결 근거, 동작 목록, 사건 종류별 건수, 궤적 요약"
      "(점 수, 구간 수, 끊긴 곳), 평가와 측정 계열을 돌려준다. 근거 기록 번호(record_id)는 trace_record로 원본까지 따라갈 수 있다.",
      {**CASE, "session_id": {"type": "integer"}}, ("session_id",))
def get_session(workspace: Workspace, arguments: dict) -> dict:
    case = workspace.case(arguments)
    with Analysis(case, pick_run=False) as a:
        session_id = arguments["session_id"]
        row = a.session_run(session_id)
        session = {key: value for key, value in row.items()
                   if key not in ("boundary", "bounds", "start_utc_s", "end_utc_s")}
        session.update(start=iso(row["start_utc_s"]), end=iso(row["end_utc_s"]), boundary=parsed(row.get("boundary")),
                       bounds=parsed(row.get("bounds")))
        links = []
        for link in a.rows("SELECT * FROM session_link WHERE aircraft_session_id = ? OR device_session_id = ?",
                           (session_id, session_id)):
            links.append({key: parsed(value, 5) if isinstance(value, str) and value[:1] in "[{" else value
                          for key, value in link.items()})
        actions = [{**{k: v for k, v in action.items() if not k.startswith("exec_")},
                    "exec_from": iso(action["exec_from_utc_s"]), "exec_to": iso(action["exec_to_utc_s"])}
                   for action in a.rows("""SELECT action_id, function_name, link_state, request_verdict, execute_verdict,
                                                  reason, exec_from_utc_s, exec_to_utc_s, end_kind
                                           FROM action WHERE session_id = ? ORDER BY action_id LIMIT 100""",
                                        (session_id,))]
        track = a.one("""SELECT count(*) AS points, count(DISTINCT segment_no) AS segments,
                                min(utc_s) AS first_utc_s, max(utc_s) AS last_utc_s
                         FROM norm_record WHERE session_id = ? AND segment_no IS NOT NULL""", (session_id,))
        track = {"points": track["points"], "segments": track["segments"],
                 "first": iso(track["first_utc_s"]), "last": iso(track["last_utc_s"]),
                 "breaks": [{"record_id": b["record_id"], **when(b["utc_s"]), "break_before": b["break_before"]}
                            for b in a.rows("""SELECT record_id, utc_s, break_before FROM norm_record
                                               WHERE session_id = ? AND break_before IS NOT NULL
                                               ORDER BY source_order, record_id LIMIT 50""", (session_id,))],
                 "positions_by_status": a.rows("""SELECT pos_kind, pos_status, segment_no IS NOT NULL AS on_track,
                                                         count(*) AS records FROM norm_record
                                                  WHERE session_id = ? AND pos_kind IS NOT NULL
                                                  GROUP BY 1, 2, 3""", (session_id,))}
        result = {"session": session, "links": links, "actions": actions, "track": track,
                  "events_by_type": dict(a.db.execute(
                      """SELECT e.event_type, count(*) FROM event e JOIN norm_record n USING (record_id)
                         WHERE n.session_id = ? GROUP BY e.event_type""", (session_id,)).fetchall())}
        if a.has("assessment"):
            result["assessments"] = [{**{k: v for k, v in item.items() if k not in ("from_at", "to_at", "timeline", "clock")},
                                      **span(item)}
                                     for item in a.rows("""SELECT assessment_id, rule_id, status, timeline, clock, from_at,
                                                                  to_at FROM assessment WHERE session_id = ?
                                                           ORDER BY assessment_id""", (session_id,))]
        if a.has("measurement_series"):
            result["measurements"] = a.rows(
                """SELECT series_id, quantity, unit, value_kind, reference_kind, reference_status, samples,
                          min_value, max_value FROM measurement_series WHERE session_id = ? ORDER BY series_id""",
                (session_id,))
    return result


@tool("query_events", "사건 기록 조회",
      "분석이 뽑은 사건 기록(event: 요청·응답·상태 변화·경고·촬영·조종 입력 등)을 시각 순으로 조회한다. 회차, 종류, 원천, "
      "동작, 기간(UTC), 글자(기능명·값·상태 항목에 포함)로 좁힌다. 건수는 기록 수이지 실제 일어난 횟수가 아니다. "
      "UTC가 없는 기록은 rel_s와 rel_clock으로만 나오며, 기간 조건을 주면 빠진다. 서로 다른 rel_clock의 초는 빼서 비교하지 않는다.",
      {**CASE, **RUN, "session_id": {"type": "integer"},
       "event_type": {"type": "string", "enum": ["request", "response", "approve", "reject", "start", "end",
                                                  "state_change", "warning", "capture", "control_input",
                                                  "internal_reason"]},
       "source_type": {"type": "string", "enum": SOURCES}, "action_id": {"type": "integer"},
       "text": {"type": "string", "description": "기능명·값·상태 항목에 이 글자가 들어 있는 기록만."},
       "from_utc": {"type": "string", "description": "이 UTC 시각 이후. ISO 8601에 Z나 오프셋을 붙이거나 UTC 초."},
       "to_utc": {"type": "string", "description": "이 UTC 시각 이전. 형식은 from_utc와 같다."},
       "full_value": {"type": "boolean", "description": f"참이면 값을 자르지 않는다(기본은 {TEXT_CHARS}자)."}, **PAGE})
def query_events(workspace: Workspace, arguments: dict) -> dict:
    case = workspace.case(arguments)
    limit, offset = page(arguments)
    with Analysis(case, arguments.get("run_id")) as a:
        where, parameters = ["n.analysis_run_id = ?"], [a.run]
        for key, column in (("session_id", "n.session_id"), ("event_type", "e.event_type"),
                            ("source_type", "n.source_type"), ("action_id", "e.action_id")):
            if key in arguments:
                where.append(f"{column} = ?")
                parameters.append(arguments[key])
        if "text" in arguments:
            where.append("(instr(e.function_name, ?) OR instr(e.value, ?) OR instr(e.state_item, ?))")
            parameters += [arguments["text"]] * 3
        if "from_utc" in arguments:
            where.append("n.utc_s >= ?")
            parameters.append(utc_seconds(arguments["from_utc"], "from_utc"))
        if "to_utc" in arguments:
            where.append("n.utc_s <= ?")
            parameters.append(utc_seconds(arguments["to_utc"], "to_utc"))
        clause = " AND ".join(where)
        relative = a.has("norm_record", "rel_s")
        total = a.scalar(f"SELECT count(*) FROM event e JOIN norm_record n USING (record_id) WHERE {clause}", parameters)
        order = "n.utc_s IS NULL, n.utc_s, " + ("n.rel_clock, n.rel_s, " if relative else "") + "n.source_order, e.event_id"
        rows = a.rows(
            f"""SELECT e.event_id, e.record_id, n.session_id, n.source_type, n.utc_s,
                       {'n.rel_s, n.rel_clock' if relative else 'NULL AS rel_s, NULL AS rel_clock'},
                       e.event_type, e.function_name, e.state_item, e.value, e.meaning, e.action_id, e.step,
                       {a.optional('event', 'reference', 'e')}
                FROM event e JOIN norm_record n USING (record_id) WHERE {clause}
                ORDER BY {order} LIMIT ? OFFSET ?""", [*parameters, limit, offset])
    full = bool(arguments.get("full_value"))
    events = []
    for row in rows:
        found = {"event_id": row["event_id"], "record_id": row["record_id"], "session_id": row["session_id"],
                 "source_type": row["source_type"], **when(row["utc_s"], row["rel_s"], row["rel_clock"])}
        found.update({key: row[key] for key in ("event_type", "function_name", "state_item", "meaning", "action_id",
                                                "step")})
        found["value"] = row["value"] if full else shrink(row["value"])
        if row["reference"] is not None:
            found["reference"] = parsed(row["reference"], 5)
        events.append(found)
    return {"run_id": a.run, "total": total, "offset": offset, "events": events}


@tool("list_actions", "동작 판정 목록",
      "엔진이 묶은 동작(action)과 요청 주체(request_verdict)·실행 주체(execute_verdict) 판정을 돌려준다. 판정 값은 "
      "user_request(사용자 요청), aircraft_internal(기체 내부 판단), undetermined(근거 부족)이며 엔진 저장값 그대로다. "
      "undetermined는 일이 없었다는 뜻이 아니다. missing_links는 확인하지 못한 연결이다.",
      {**CASE, **RUN, "session_id": {"type": "integer"},
       "request_verdict": {"type": "string", "enum": VERDICTS}, "execute_verdict": {"type": "string", "enum": VERDICTS},
       "link_state": {"type": "string", "enum": ["linked", "pending", "unlinked"]}, **PAGE})
def list_actions(workspace: Workspace, arguments: dict) -> dict:
    case = workspace.case(arguments)
    limit, offset = page(arguments)
    with Analysis(case, arguments.get("run_id")) as a:
        where = ["x.session_id IN (SELECT session_id FROM flight_session WHERE analysis_run_id = ?)"]
        parameters: list = [a.run]
        for key in ("session_id", "request_verdict", "execute_verdict", "link_state"):
            if key in arguments:
                where.append(f"x.{key} = ?")
                parameters.append(arguments[key])
        clause = " AND ".join(where)
        total = a.scalar(f"SELECT count(*) FROM action x WHERE {clause}", parameters)
        rows = a.rows(f"""SELECT x.action_id, x.session_id, x.function_name, x.link_state, x.request_verdict,
                                 x.execute_verdict, x.reason, x.acquisition, x.rule_id, x.exec_from_utc_s,
                                 x.exec_to_utc_s, x.end_kind, x.position_gap, x.missing_links,
                                 (SELECT count(*) FROM event e WHERE e.action_id = x.action_id) AS steps
                          FROM action x WHERE {clause} ORDER BY x.action_id LIMIT ? OFFSET ?""",
                      [*parameters, limit, offset])
    actions = [{**{k: v for k, v in row.items() if k not in ("exec_from_utc_s", "exec_to_utc_s", "missing_links")},
                "exec_from": iso(row["exec_from_utc_s"]), "exec_to": iso(row["exec_to_utc_s"]),
                "missing_links": parsed(row["missing_links"], 5)} for row in rows]
    return {"run_id": a.run, "total": total, "offset": offset, "actions": actions}


@tool("get_action", "동작 상세",
      "동작 하나의 판정과 근거(연결 키, 확인된 사실, 확인하지 못한 연결, 이동량)와 단계별 기록(요청→수신→상태 변화→실행)을 "
      "돌려준다. 단계의 record_id로 trace_record를 부르면 원본 파일 위치가 나온다.",
      {**CASE, "action_id": {"type": "integer"}}, ("action_id",))
def get_action(workspace: Workspace, arguments: dict) -> dict:
    case = workspace.case(arguments)
    with Analysis(case, pick_run=False) as a:
        row = a.one("SELECT * FROM action WHERE action_id = ?", (arguments["action_id"],))
        if row is None:
            raise ToolError(f"동작 {arguments['action_id']}가 없습니다. list_actions로 번호를 확인하세요.")
        relative = a.has("norm_record", "rel_s")
        steps = a.rows(f"""SELECT e.step_no, e.step, e.matched_by, e.event_id, e.event_type, e.function_name,
                                  e.state_item, e.value, e.record_id, e.prev_record_id, n.source_type, n.utc_s,
                                  {'n.rel_s, n.rel_clock' if relative else 'NULL AS rel_s, NULL AS rel_clock'}
                           FROM event e JOIN norm_record n USING (record_id)
                           WHERE e.action_id = ? ORDER BY e.step_no, e.event_id""", (arguments["action_id"],))
    action = {key: parsed(value) if isinstance(value, str) and value[:1] in "[{" else value
              for key, value in row.items() if key not in ("exec_from_utc_s", "exec_to_utc_s")}
    action.update(exec_from=iso(row["exec_from_utc_s"]), exec_to=iso(row["exec_to_utc_s"]))
    return {"action": action,
            "steps": [{**{k: v for k, v in step.items() if k not in ("utc_s", "rel_s", "rel_clock", "value")},
                       "value": shrink(step["value"]), **when(step["utc_s"], step["rel_s"], step["rel_clock"])}
                      for step in steps]}


@tool("get_track", "궤적",
      "회차의 궤적 점(위도·경도·고도)을 시각 순으로 돌려준다. 궤적은 엔진이 고른 한 위치 흐름의 점만이며, segment_no가 "
      "바뀌는 곳(break_before: missing, gap, reset, time_reverse)에서 끊겨 있으니 이어서 그리지 않는다. 첫 점·끝 점은 "
      "관측의 처음과 끝일 뿐 이륙·착륙 지점이 아니다. 점이 많으면 구간의 처음과 끝을 남기고 고르게 솎는다.",
      {**CASE, "session_id": {"type": "integer"},
       "max_points": {"type": "integer", "minimum": 2, "maximum": 3000, "description": "돌려줄 최대 점 수(기본 300)."}},
      ("session_id",))
def get_track(workspace: Workspace, arguments: dict) -> dict:
    case = workspace.case(arguments)
    most = int(arguments.get("max_points", 300))
    with Analysis(case, pick_run=False) as a:
        session = a.session_run(arguments["session_id"])
        relative = a.has("norm_record", "rel_s")
        rows = a.rows(f"""SELECT record_id, utc_s, {'rel_s, rel_clock' if relative else 'NULL AS rel_s, NULL AS rel_clock'},
                                 lat, lon, x_m, y_m, alt_m, height_ref, {a.optional('norm_record', 'alt_record_id')},
                                 pos_kind, pos_status, segment_no, break_before
                          FROM norm_record WHERE session_id = ? AND segment_no IS NOT NULL
                          ORDER BY segment_no, coalesce(utc_s, {'rel_s' if relative else 'NULL'}), source_order, record_id""",
                      (arguments["session_id"],))
    segments: dict[int, list[dict]] = {}
    for row in rows:
        segments.setdefault(row["segment_no"], []).append(row)
    if len(rows) <= most:
        chosen = rows
    else:   # the first and last point of each segment, then points spread evenly over the rest of the room
        ends = {index for index, row in enumerate(rows)
                if index in (0, len(rows) - 1) or row["segment_no"] != rows[index - 1]["segment_no"]
                or row["segment_no"] != rows[index + 1]["segment_no"]}
        picks = ends if len(ends) < most else set()
        rest = [index for index in range(len(rows)) if index not in picks]
        room = most - len(picks)
        picks |= {rest[round(index * (len(rest) - 1) / max(room - 1, 1))] for index in range(room)}
        chosen = [rows[index] for index in sorted(picks)]
    points = []
    for row in chosen:
        found = {"record_id": row["record_id"], **when(row["utc_s"], row["rel_s"], row["rel_clock"]),
                 "segment_no": row["segment_no"]}
        found.update({key: row[key] for key in ("lat", "lon", "x_m", "y_m", "alt_m", "height_ref", "alt_record_id",
                                                "break_before") if row[key] is not None})
        points.append(found)
    return {"session_id": session["session_id"], "source_type": session["source_type"],
            "track_pos_kind": session["track_pos_kind"], "bounds": parsed(session.get("bounds"), 5),
            "points_total": len(rows), "points_returned": len(points),
            "segments": [{"segment_no": number, "points": len(items), **{f"from_{k}": v for k, v in when(
                items[0]["utc_s"], items[0]["rel_s"], items[0]["rel_clock"]).items()},
                          **{f"to_{k}": v for k, v in when(items[-1]["utc_s"], items[-1]["rel_s"], items[-1]["rel_clock"]).items()}}
                         for number, items in segments.items()],
            "points": points}


@tool("list_identities", "식별값",
      "기록에서 나온 식별값(계정, 단말, 앱, 기체 일련번호, 조종기, 배터리, 부품)을 같은 해시끼리 묶어 원천·회차·기록 수와 "
      "대표 기록 번호를 돌려준다. 값은 엔진이 가린 형태와 SHA-256 해시뿐이며, 실제 사람이나 소유자로 단정하지 않는다.",
      {**CASE, **RUN, "id_kind": {"type": "string",
                                 "enum": ["account", "device", "app", "aircraft", "controller", "battery", "part"]}})
def list_identities(workspace: Workspace, arguments: dict) -> dict:
    case = workspace.case(arguments)
    with Analysis(case, arguments.get("run_id")) as a:
        where, parameters = "n.analysis_run_id = ?", [a.run]
        if "id_kind" in arguments:
            where += " AND i.id_kind = ?"
            parameters.append(arguments["id_kind"])
        rows = a.rows(f"""SELECT i.id_kind, min(i.id_masked) AS masked, i.id_hash,
                                 group_concat(DISTINCT n.source_type) AS sources,
                                 group_concat(DISTINCT n.session_id) AS sessions, count(*) AS records,
                                 min(n.record_id) AS first_record_id
                          FROM identity i JOIN norm_record n USING (record_id) WHERE {where}
                          GROUP BY i.id_kind, i.id_hash ORDER BY i.id_kind, records DESC""", parameters)
    return {"run_id": a.run, "identities": rows}


@tool("list_assessments", "평가 목록",
      "엔진의 평가(assessment: 예 tracking.target_lost, 충격 후보 등) 결과를 돌려준다. status는 observed(관측됨), "
      "candidate(후보), insufficient(근거 부족)이고, missing_requirements와 limits는 결론을 막는 조건이다. "
      "insufficient는 일이 없었다는 뜻이 아니다. 스키마 8 이전 Analysis DB에는 없다.",
      {**CASE, **RUN, "session_id": {"type": "integer"},
       "status": {"type": "string", "enum": ["observed", "candidate", "insufficient"]},
       "rule_id": {"type": "string"}, **PAGE})
def list_assessments(workspace: Workspace, arguments: dict) -> dict:
    case = workspace.case(arguments)
    limit, offset = page(arguments)
    with Analysis(case, arguments.get("run_id")) as a:
        if not a.has("assessment"):
            raise ToolError(f"이 Analysis DB(스키마 {a.version})에는 평가(assessment)가 없습니다.")
        where, parameters = ["analysis_run_id = ?"], [a.run]
        for key in ("session_id", "status", "rule_id"):
            if key in arguments:
                where.append(f"{key} = ?")
                parameters.append(arguments[key])
        clause = " AND ".join(where)
        total = a.scalar(f"SELECT count(*) FROM assessment WHERE {clause}", parameters)
        rows = a.rows(f"SELECT * FROM assessment WHERE {clause} ORDER BY assessment_id LIMIT ? OFFSET ?",
                      [*parameters, limit, offset])
        evidence = {}
        if a.has("assessment_evidence") and rows:
            marks = ",".join("?" * len(rows))
            for item in a.rows(f"""SELECT assessment_id, role, kind, record_id, until_record_id
                                   FROM assessment_evidence WHERE assessment_id IN ({marks}) ORDER BY assessment_id, seq""",
                               [row["assessment_id"] for row in rows]):
                evidence.setdefault(item.pop("assessment_id"), []).append(item)
    assessments = []
    for row in rows:
        found = {key: parsed(value) for key, value in row.items()
                 if key not in ("from_at", "to_at", "timeline", "clock", "analysis_run_id")}
        found.update(span(row), evidence=shrink(evidence.get(row["assessment_id"], []), 10))
        assessments.append(found)
    return {"run_id": a.run, "total": total, "offset": offset, "assessments": assessments}


@tool("trace_record", "원본 추적",
      "분석 결과 행 하나가 기대는 기록을 Common DB의 source_record와 Evidence DB의 입력·파일(원본 경로, 논리 경로, "
      "SHA-256, 파일 안의 위치, 파서 실행)까지 따라간다. table과 row_id를 주며, norm_record면 row_id가 record_id다. "
      "Common DB가 분석 실행이 기록한 해시와 다르면 추적을 거부한다. 처음 부를 때 Common DB 해시 계산으로 몇 초 걸린다.",
      {**CASE, "table": {"type": "string", "enum": sorted(ROW_KEYS), "description": "분석 결과 테이블(기본 norm_record)."},
       "row_id": {"type": "integer"},
       "max_records": {"type": "integer", "minimum": 1, "maximum": 50,
                       "description": "추적할 근거 기록 수 상한(기본 10). 동작·평가는 기록이 많다."}},
      ("row_id",))
def trace_record(workspace: Workspace, arguments: dict) -> dict:
    case = workspace.case(arguments)
    table, row_id = arguments.get("table", "norm_record"), arguments["row_id"]
    most = int(arguments.get("max_records", 10))
    try:
        tracer = workspace.tracer(case)
        roles = tracer.records_of(table, row_id)
        traced = [{"role": role, **tracer.trace(record_id)} for role, record_id in roles[:most]]
    except AnalysisError as error:
        raise ToolError(f"{error.code}: {error.message}") from error
    result = {"table": table, "row_id": row_id, "records_total": len(roles), "records": shrink(traced, 10)}
    if len(roles) > most:
        result["not_traced"] = [{"role": role, "record_id": record_id} for role, record_id in roles[most:]]
    return result


DATABASES = {"type": "string", "enum": ["analysis", "common", "evidence"],
             "description": "대상 DB(기본 analysis). evidence는 입력마다 DB가 따로 있어 evidence_input이 필요할 수 있다."}
EVIDENCE_INPUT = {"type": "string", "description": "Evidence 입력 UUID(case_overview의 evidence_inputs). Evidence DB가 하나면 생략."}


def database(workspace: Workspace, arguments: dict) -> Path:
    case = workspace.case(arguments)
    which = arguments.get("db", "analysis")
    if which == "analysis":
        return case.analysis
    if which == "common":
        if case.common is None:
            raise ToolError("이 사건에는 Common DB가 연결되지 않았습니다.")
        return case.common
    if not case.evidence:
        raise ToolError("이 사건에는 Evidence DB가 연결되지 않았습니다.")
    wanted = arguments.get("evidence_input")
    if wanted is None:
        if len(case.evidence) == 1:
            return case.evidence[0]
        raise ToolError("Evidence DB가 여러 개입니다. evidence_input에 입력 UUID를 주세요: "
                        + ", ".join(item["input_source_id"] for item in evidence_inputs(case)))
    key = wanted.replace("-", "").lower()
    for path in case.evidence:
        with closing(connect(path)) as db:
            if db.execute("SELECT 1 FROM input_source WHERE lower(hex(input_source_id)) = ?", (key,)).fetchone():
                return path
    raise ToolError(f"입력 {wanted}가 든 Evidence DB가 없습니다.")


@tool("describe_schema", "DB 구조",
      "선택한 DB의 테이블과 열(이름·형식)을 돌려준다. run_sql을 쓰기 전에 본다. counts가 참이면 테이블마다 행 수를 센다"
      "(Common DB는 크므로 기본은 analysis에서만 센다).",
      {**CASE, "db": DATABASES, "evidence_input": EVIDENCE_INPUT, "counts": {"type": "boolean"}})
def describe_schema(workspace: Workspace, arguments: dict) -> dict:
    path = database(workspace, arguments)
    counts = arguments.get("counts", arguments.get("db", "analysis") == "analysis")
    with closing(connect(path)) as db:
        tables = []
        for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
                                  "ORDER BY name").fetchall():
            found = {"table": name, "columns": [f"{row[1]} {row[2]}".strip()
                                                for row in db.execute(f'PRAGMA table_info("{name}")')]}
            if counts:
                found["rows"] = db.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]
            tables.append(found)
        version = db.execute("PRAGMA user_version").fetchone()[0]
    return {"db": str(path), "schema_version": version, "tables": tables}


@tool("run_sql", "읽기 전용 SQL",
      "선택한 DB에 SELECT 문 하나를 실행해 결과를 돌려준다. 쓰기, ATTACH, 값을 바꾸는 PRAGMA는 거부되고 DB는 읽기 전용으로 "
      "열린다. 30초를 넘기면 중단한다. 다른 도구로 안 되는 집계에 쓰고, 시각 열(utc_s 등)은 UTC 초다. "
      "?에 넣을 값은 parameters로 준다.",
      {**CASE, "db": DATABASES, "evidence_input": EVIDENCE_INPUT, "sql": {"type": "string"},
       "parameters": {"type": "array", "items": {"type": "string"},
                      "description": "?에 차례로 넣을 값. 글자로 주며, 정수·실수 열과 비교하면 SQLite가 숫자로 바꿔 비교한다."},
       "limit": {"type": "integer", "minimum": 1, "maximum": 1000, "description": "최대 행 수(기본 200)."}},
      ("sql",))
def run_sql(workspace: Workspace, arguments: dict) -> dict:
    path = database(workspace, arguments)
    result = read_query(path, arguments["sql"], arguments.get("parameters"), int(arguments.get("limit", 200)))
    result["rows"] = [[shrink(value) for value in row] for row in result["rows"]]
    return {"db": str(path), **result}
