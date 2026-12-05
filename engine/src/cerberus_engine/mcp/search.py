"""search and fetch: the two tools in the shape OpenAI clients look for (ChatGPT deep research and company knowledge,
the Responses API), over every registered case.

    search(query) -> {"results": [{"id", "title", "url"}]}
    fetch(id)     -> {"id", "title", "text", "url", "metadata"}

An id is "<case>/<kind>/<key>": overview, session, action, event, identity (<id_kind>:<hash>), assessment and
record. Case names come from folder names and hold no "/". The url is the id under cerberus://, the only address a
result has; it is there so that a client can cite it. fetch answers with what the other tools answer for the same
item, as JSON text.
"""

import json
import re

from .cases import ToolError, iso
from .tools import (Analysis, Workspace, case_overview, get_action, get_session, parsed, shrink, span, tool,
                    trace_record, when)

KINDS = ("overview", "session", "action", "event", "identity", "assessment", "record")
OVERVIEW_WORDS = ("개요", "요약", "전체", "overview", "summary")
EACH = 6
MOST = 20
NUMBERED = ((r"(?i:회차|session)\s*#?\s*(\d+)", "session"), (r"(?i:동작|action)\s*#?\s*(\d+)", "action"),
            (r"(?:(?i:사건 기록|사건|event)\s*#?\s*|\bE)(\d+)\b", "event"),     # E203, but not the e2 of type2
            (r"(?:(?i:기록|record)\s*#?\s*|\bR-)(\d+)\b", "record"))

SEARCH_OUTPUT = {"type": "object", "required": ["results"], "properties": {"results": {
    "type": "array", "items": {"type": "object", "required": ["id", "title", "url"], "properties": {
        "id": {"type": "string"}, "title": {"type": "string"}, "url": {"type": "string"}}}}}}
FETCH_OUTPUT = {"type": "object", "required": ["id", "title", "text", "url", "metadata"], "properties": {
    "id": {"type": "string"}, "title": {"type": "string"}, "text": {"type": "string"}, "url": {"type": "string"},
    "metadata": {"type": "object"}}}


def _result(case: str, kind: str, key: object, title: str) -> dict:
    item = f"{case}/{kind}/{key}"
    return {"id": item, "title": title, "url": "cerberus://" + item}


def _case_hits(case_name: str, a: Analysis, query: str, terms: list[str]) -> list[dict]:
    hits: list[dict] = []
    lowered = query.lower()
    if any(word in lowered for word in OVERVIEW_WORDS) or case_name.lower() in lowered:
        hits.append(_result(case_name, "overview", "1", f"{case_name} · 사건 개요(분석 실행 {a.run})"))
    for pattern, kind in NUMBERED:
        for number in re.findall(pattern, query):
            hits.append(_result(case_name, kind, int(number), f"{case_name} · {kind} {number}"))
    sessions = "SELECT session_id FROM flight_session WHERE analysis_run_id = ?"
    for term in terms:
        for row in a.rows(f"""SELECT session_id, source_type, model, start_utc_s FROM flight_session
                              WHERE analysis_run_id = ? AND (instr(model, ?) OR source_type = ? OR instr(group_key, ?))
                              ORDER BY start_utc_s LIMIT {EACH}""", (a.run, term, term, term)):
            hits.append(_result(case_name, "session", row["session_id"],
                                f"{case_name} · 회차 {row['session_id']} · {row['source_type']} · "
                                f"{row['model'] or '기종 미기록'} · 시작 {iso(row['start_utc_s']) or 'UTC 미확인'}"))
        for row in a.rows(f"""SELECT action_id, session_id, function_name, request_verdict, execute_verdict FROM action
                              WHERE session_id IN ({sessions}) AND (instr(function_name, ?) OR request_verdict = ?
                                    OR execute_verdict = ?) ORDER BY action_id LIMIT {EACH}""",
                          (a.run, term, term, term)):
            hits.append(_result(case_name, "action", row["action_id"],
                                f"{case_name} · 동작 {row['action_id']} · 회차 {row['session_id']} · "
                                f"{shrink(row['function_name'], chars=40)} · 요청 {row['request_verdict']} / "
                                f"실행 {row['execute_verdict']}"))
        for row in a.rows(f"""SELECT e.event_id, e.event_type, e.function_name, e.state_item, e.value, n.utc_s,
                                     n.source_type FROM event e JOIN norm_record n USING (record_id)
                              WHERE n.analysis_run_id = ? AND (instr(e.function_name, ?) OR instr(e.value, ?)
                                    OR instr(e.state_item, ?) OR e.event_type = ?)
                              ORDER BY n.utc_s IS NULL, n.utc_s, e.event_id LIMIT {EACH}""",
                          (a.run, term, term, term, term)):
            what = row["function_name"] or row["state_item"] or row["value"] or ""
            hits.append(_result(case_name, "event", row["event_id"],
                                f"{case_name} · 사건 기록 {row['event_id']} · {row['event_type']} · {row['source_type']} · "
                                f"{iso(row['utc_s']) or 'UTC 미확인'} · {shrink(what, chars=60)}"))
        for row in a.rows(f"""SELECT i.id_kind, i.id_hash, min(i.id_masked) AS masked FROM identity i
                              JOIN norm_record n USING (record_id)
                              WHERE n.analysis_run_id = ? AND (instr(i.id_masked, ?) OR i.id_kind = ?)
                              GROUP BY i.id_kind, i.id_hash LIMIT {EACH}""", (a.run, term, term)):
            hits.append(_result(case_name, "identity", f"{row['id_kind']}:{row['id_hash']}",
                                f"{case_name} · 식별값 {row['id_kind']} · {row['masked']}"))
        if a.has("assessment"):
            for row in a.rows(f"""SELECT assessment_id, session_id, rule_id, status FROM assessment
                                  WHERE analysis_run_id = ? AND (instr(rule_id, ?) OR status = ?)
                                  ORDER BY assessment_id LIMIT {EACH}""", (a.run, term, term)):
                hits.append(_result(case_name, "assessment", row["assessment_id"],
                                    f"{case_name} · 평가 {row['assessment_id']} · 회차 {row['session_id']} · "
                                    f"{row['rule_id']} · {row['status']}"))
    return hits


@tool("search", "사건 검색",
      "등록된 모든 사건에서 글자로 찾는다: 기능명·값·상태 항목이 든 사건 기록, 기능명이나 판정 값(user_request, "
      "undetermined 등)이 맞는 동작, 기종·원천이 맞는 회차, 가린 식별값, 평가 규칙, '회차 12'·'동작 3'·'기록 41190' 같은 "
      "번호, '개요'. 결과의 id를 fetch에 주면 내용이 나온다. 시각은 UTC다.",
      {"query": {"type": "string", "description": "찾을 글자. 공백으로 나눈 낱말은 전체로 못 찾을 때 하나씩 찾는다."}},
      ("query",), SEARCH_OUTPUT)
def search(workspace: Workspace, arguments: dict) -> dict:
    query = arguments["query"].strip()
    if not query:
        raise ToolError("query가 비어 있습니다.")
    if not workspace.cases:
        raise ToolError("등록된 사건이 없습니다. open_case로 사건 폴더를 여세요.")
    results: list[dict] = []
    for case in workspace.cases.values():
        with Analysis(case) as a:
            found = _case_hits(case.name, a, query, [query])
            if not found:
                words = [word for word in query.split() if len(word) >= 2]
                if len(words) > 1:
                    found = _case_hits(case.name, a, query, words)
        results += found
    unique, seen = [], set()
    for item in results:
        if item["id"] not in seen:
            seen.add(item["id"])
            unique.append(item)
    return {"results": unique[:MOST]}


def _event(workspace: Workspace, case_name: str, event_id: int) -> tuple[str, dict]:
    case = workspace.case({"case": case_name})
    with Analysis(case, pick_run=False) as a:
        relative = a.has("norm_record", "rel_s")
        row = a.one(f"""SELECT e.*, n.source_type, n.session_id, n.utc_s,
                               {'n.rel_s, n.rel_clock' if relative else 'NULL AS rel_s, NULL AS rel_clock'}
                        FROM event e JOIN norm_record n USING (record_id) WHERE e.event_id = ?""", (event_id,))
        if row is None:
            raise ToolError(f"사건 기록 {event_id}가 없습니다.")
        action = None
        if row["action_id"] is not None:
            action = a.one("""SELECT action_id, function_name, request_verdict, execute_verdict, link_state
                              FROM action WHERE action_id = ?""", (row["action_id"],))
        interval = a.one("SELECT * FROM state_interval WHERE event_id = ?", (event_id,)) \
            if a.has("state_interval") else None
    found = {key: parsed(value) for key, value in row.items() if key not in ("utc_s", "rel_s", "rel_clock")}
    found.update(when(row["utc_s"], row["rel_s"], row["rel_clock"]))
    detail = {"event": found, "action": action}
    if interval is not None:
        detail["state_interval"] = {**{k: v for k, v in interval.items() if k not in ("from_at", "to_at", "next_at")},
                                    **span(interval)}
    return f"사건 기록 {event_id} · {row['event_type']} · {found.get('utc') or 'UTC 미확인'}", detail


def _identity(workspace: Workspace, case_name: str, key: str) -> tuple[str, dict]:
    kind, _, digest = key.partition(":")
    case = workspace.case({"case": case_name})
    with Analysis(case) as a:
        rows = a.rows("""SELECT i.identity_id, i.id_kind, i.id_masked, i.id_hash, i.record_id, n.source_type, n.session_id,
                                n.utc_s FROM identity i JOIN norm_record n USING (record_id)
                         WHERE n.analysis_run_id = ? AND i.id_kind = ? AND i.id_hash = ? ORDER BY i.record_id LIMIT 100""",
                      (a.run, kind, digest))
    if not rows:
        raise ToolError(f"식별값 {key}가 없습니다.")
    return f"식별값 {kind} · {rows[0]['id_masked']}", {"identity": {"id_kind": kind, "id_hash": digest},
                                                       "records": shrink(rows, 50)}


def _assessment(workspace: Workspace, case_name: str, assessment_id: int) -> tuple[str, dict]:
    case = workspace.case({"case": case_name})
    with Analysis(case, pick_run=False) as a:
        if not a.has("assessment"):
            raise ToolError("이 Analysis DB에는 평가(assessment)가 없습니다.")
        row = a.one("SELECT * FROM assessment WHERE assessment_id = ?", (assessment_id,))
        if row is None:
            raise ToolError(f"평가 {assessment_id}가 없습니다.")
        evidence = a.rows("SELECT * FROM assessment_evidence WHERE assessment_id = ? ORDER BY seq", (assessment_id,)) \
            if a.has("assessment_evidence") else []
    found = {key: parsed(value) for key, value in row.items() if key not in ("from_at", "to_at")}
    found.update(span(row))
    return (f"평가 {assessment_id} · {row['rule_id']} · {row['status']}",
            {"assessment": found, "evidence": [{key: parsed(value) for key, value in item.items()
                                                 if key not in ("from_at", "to_at")} | span(item) for item in evidence]})


def _record(workspace: Workspace, case_name: str, record_id: int) -> tuple[str, dict]:
    case = workspace.case({"case": case_name})
    if case.common is not None:
        return f"기록 {record_id}의 원본 추적", trace_record(workspace, {"case": case_name, "row_id": record_id})
    with Analysis(case, pick_run=False) as a:
        row = a.one("SELECT * FROM norm_record WHERE record_id = ?", (record_id,))
    if row is None:
        raise ToolError(f"기록 {record_id}가 없습니다.")
    return f"기록 {record_id}", {"record": {key: parsed(value) for key, value in row.items()},
                                 "note": "Common DB가 연결되지 않아 원본 파일까지 추적하지 못했습니다."}


@tool("fetch", "검색 결과 내용",
      "search 결과의 id 하나에 대한 내용을 JSON 글로 돌려준다(사건 개요, 회차, 동작과 단계, 사건 기록, 식별값, 평가, "
      "기록의 원본 추적). 시각은 UTC이고 null은 미확인이다.",
      {"id": {"type": "string", "description": "search 결과의 id(<사건>/<종류>/<번호>)."}}, ("id",), FETCH_OUTPUT)
def fetch(workspace: Workspace, arguments: dict) -> dict:
    item = arguments["id"].strip()
    if item.startswith("cerberus://"):
        item = item[len("cerberus://"):]
    case_name, kind, key = (item.split("/", 2) + ["", ""])[:3]
    if case_name not in workspace.cases or kind not in KINDS or not key:
        raise ToolError(f"알 수 없는 id입니다: {arguments['id']}. search가 준 id를 그대로 쓰세요.")
    if kind not in ("identity",) and not key.isdigit():
        raise ToolError(f"{kind}의 번호가 숫자가 아닙니다: {key}")
    if kind == "overview":
        title, detail = "사건 개요", case_overview(workspace, {"case": case_name})
    elif kind == "session":
        title, detail = f"회차 {key}", get_session(workspace, {"case": case_name, "session_id": int(key)})
    elif kind == "action":
        title, detail = f"동작 {key}", get_action(workspace, {"case": case_name, "action_id": int(key)})
    elif kind == "event":
        title, detail = _event(workspace, case_name, int(key))
    elif kind == "identity":
        title, detail = _identity(workspace, case_name, key)
    elif kind == "assessment":
        title, detail = _assessment(workspace, case_name, int(key))
    else:
        title, detail = _record(workspace, case_name, int(key))
    text = json.dumps(detail, ensure_ascii=False, separators=(",", ":"), default=str)
    limit = workspace.max_chars - 2000      # room for the rest of the answer
    if len(text) > limit:
        text = text[:limit] + f"…(전체 {len(text):,}자 중 앞부분. 다른 도구로 범위를 좁혀 보세요)"
    return {"id": item, "title": f"{case_name} · {title}", "text": text, "url": "cerberus://" + item,
            "metadata": {"case": case_name, "kind": kind, "key": key}}
