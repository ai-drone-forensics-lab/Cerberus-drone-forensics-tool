"""Export a completed analysis as an observation report, without making incident verdicts.

    python -m cerberus_engine.analysis.report --analysis result.sqlite3 
        --json observations.json --markdown observations.md --timezone Asia/Seoul

The report reads schema 7 in one read-only snapshot. It preserves the run, source
records, separate clocks, reported measurements, computed track summaries and
refusals. It does not interpret vendor codes or turn observations into actions.
"""

import argparse
from contextlib import closing
from datetime import datetime
from html import escape
import json
from pathlib import Path
import sqlite3
import sys
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .errors import AnalysisError

VERSION = "cerberus.observation-report.v1"
LIMITS = (
    "구간의 끝은 마지막 관측 시각입니다. 다음 관측 사이의 전환 시점은 확정하지 않습니다.",
    "서로 다른 시계의 기록은 같은 시간순서로 합치지 않습니다. 연결의 근거와 오차는 원래 값으로 남깁니다.",
    "보고 거리·고도와 좌표로 계산한 거리·고도는 별개입니다. 미확정 기준면을 이륙점이나 해수면으로 채우지 않습니다.",
    "RC unknown은 중립이 아닙니다. 비중립 입력도 조작자의 신원이나 수동 조종의 원인을 입증하지 않습니다.",
    "모드·추적 상태의 변화만으로 물리적 대상 상실·동일 대상 재인식·충돌·촬영 시작을 판정하지 않습니다.",
    "원본 추적은 record_refs의 source_record_id와 실행의 Common 해시를 이용합니다. 이 내보내기는 원본 파일을 재검증하지 않습니다.",
)
JSON_COLUMNS = frozenset((
    "rule_versions", "bounds", "boundary", "reference", "detail", "basis", "scope",
    "source_fields", "derivation", "unknown_reasons", "matched", "mismatched", "offset_records",
    "time_relation", "confirmed_facts", "missing_links", "link_keys", "candidates", "movement",
))
RECORD_COLUMNS = frozenset((
    "record_id", "prev_record_id", "until_record_id", "first_record_id", "last_record_id",
    "min_record_id", "max_record_id", "takeoff_record_id", "landing_record_id",
))


def _rows(db, sql, parameters=()):
    result = []
    for row in db.execute(sql, parameters):
        item = dict(row)
        for name in JSON_COLUMNS & item.keys():
            if item[name] is not None:
                item[name] = json.loads(item[name])
        result.append(item)
    return result


def _record_ids(value):
    """Collect direct and nested stored record pointers, including link evidence pairs."""
    result = set()
    if isinstance(value, dict):
        for name, item in value.items():
            if (name in RECORD_COLUMNS or name.endswith("_record_id")) and type(item) is int:
                result.add(item)
            if name in ("offset_records", "basis_records", "records") and isinstance(item, list):
                for pair in item:
                    result.update(v for v in (pair if isinstance(pair, list) else [pair]) if type(v) is int)
            result.update(_record_ids(item))
    elif isinstance(value, list):
        for item in value:
            result.update(_record_ids(item))
    return result


def build_report(analysis: Path, *, run_id: int | None = None, include_values: bool = False) -> dict:
    """Read one completed run. Multiple runs require an explicit selection."""
    path = Path(analysis).resolve(strict=True)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if db.execute("PRAGMA user_version").fetchone()[0] != 7:
            raise AnalysisError("UNSUPPORTED_VERSION", "Observation reports require Analysis schema 7.")
        runs = _rows(db, "SELECT * FROM analysis_run ORDER BY analysis_run_id")
        if run_id is None:
            if len(runs) != 1:
                raise AnalysisError("INPUT_AMBIGUOUS", "Select --run when the database does not have exactly one run.")
            run = runs[0]
        else:
            run = next((row for row in runs if row["analysis_run_id"] == run_id), None)
            if run is None:
                raise AnalysisError("INPUT_NOT_FOUND", "The selected analysis run does not exist.")
        if run["status"] != "done":
            raise AnalysisError("INPUT_INCOMPLETE", "Only a completed analysis run can be exported.")
        run_id = run["analysis_run_id"]
        report = {"schema_version": VERSION, "analysis_run": run, "limits": list(LIMITS)}
        queries = {
            "sessions": "SELECT * FROM flight_session WHERE analysis_run_id=? ORDER BY session_id",
            "states": """SELECT s.*,e.record_id,e.state_item,e.value,e.meaning,e.reference,n.session_id,
                CASE WHEN e.meaning='confirmed' THEN 'confirmed'
                     WHEN e.reference IS NOT NULL THEN 'reference' ELSE 'unknown' END AS reading
                FROM state_interval s JOIN event e USING(event_id) JOIN norm_record n USING(record_id)
                WHERE n.analysis_run_id=? ORDER BY s.event_id""",
            "measurements": "SELECT * FROM measurement_series WHERE analysis_run_id=? ORDER BY series_id",
            "control_parts": """SELECT p.*,n.session_id FROM control_input_part p JOIN norm_record n USING(record_id)
                WHERE n.analysis_run_id=? ORDER BY p.part_id""",
            "control_axes": """SELECT a.*,n.session_id FROM control_input_axis a JOIN event e USING(event_id)
                JOIN norm_record n USING(record_id) WHERE n.analysis_run_id=? ORDER BY a.event_id,a.axis""",
            "control_definitions": "SELECT * FROM control_axis_definition WHERE analysis_run_id=? ORDER BY definition_ref",
            "diagnostics": "SELECT * FROM observation_diagnostic WHERE analysis_run_id=? ORDER BY diagnostic_id",
            "flows": """SELECT f.* FROM session_flow f JOIN flight_session s USING(session_id)
                WHERE s.analysis_run_id=? ORDER BY f.session_id,f.timeline,f.seq""",
            "warnings": """SELECT w.*,n.session_id FROM warning_interval w JOIN norm_record n USING(record_id)
                WHERE n.analysis_run_id=? ORDER BY w.interval_id""",
            "overlaps": """SELECT o.*,e.record_id,n.session_id FROM event_overlap o JOIN event e USING(event_id)
                JOIN norm_record n USING(record_id) WHERE n.analysis_run_id=?
                ORDER BY o.event_id,o.other_kind,o.other_id""",
            "links": """SELECT l.* FROM session_link l JOIN flight_session s ON s.session_id=l.aircraft_session_id
                WHERE s.analysis_run_id=? ORDER BY l.link_id""",
            "actions": """SELECT a.* FROM action a JOIN flight_session s USING(session_id)
                WHERE s.analysis_run_id=? ORDER BY a.action_id""",
            "action_events": """SELECT e.*,a.session_id FROM event e JOIN action a USING(action_id)
                JOIN flight_session s ON s.session_id=a.session_id WHERE s.analysis_run_id=?
                ORDER BY e.action_id,e.step_no,e.event_id""",
            "identities": """SELECT i.*,n.session_id FROM identity i JOIN norm_record n USING(record_id)
                WHERE n.analysis_run_id=? ORDER BY i.identity_id""",
        }
        if include_values:
            queries["measurement_values"] = """SELECT v.* FROM measurement_value v
                JOIN measurement_series s USING(series_id) WHERE s.analysis_run_id=?
                ORDER BY v.record_id,v.source_table,v.occurrence,v.item"""
        for name, query in queries.items():
            report[name] = _rows(db, query, (run_id,))
        report["control_part_axes"] = _rows(db, """SELECT a.* FROM control_input_part_axis a
            JOIN control_input_part p USING(part_id) JOIN norm_record n ON n.record_id=p.record_id
            WHERE n.analysis_run_id=? ORDER BY a.part_id,a.axis""", (run_id,))
        references = _record_ids(report)
        report["record_refs"] = {}
        # Only cited records are exported; full measurements are optional and no raw identities are exposed.
        for row in db.execute("""SELECT record_id,source_record_id,source_type,session_id,source_order,
                utc_s,rel_s,rel_clock FROM norm_record WHERE analysis_run_id=? ORDER BY record_id""", (run_id,)):
            if row["record_id"] in references:
                report["record_refs"][str(row["record_id"])] = dict(row)
        counts = db.execute("""SELECT count(*),sum(session_id IS NULL),sum(utc_s IS NULL AND rel_s IS NULL)
            FROM norm_record WHERE analysis_run_id=?""", (run_id,)).fetchone()
        report["coverage"] = {"records": counts[0], "outside_sessions": counts[1] or 0,
                              "without_time": counts[2] or 0, "measurement_values_included": include_values}
        report["coverage"]["measurement_samples"] = sum(row["samples"] for row in report["measurements"])
        report["coverage"]["unresolved_analysis_record_ids"] = sorted(
            references - {int(key) for key in report["record_refs"]})
        return report


def _cell(value):
    if value is None:
        return "미확정"
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return escape(str(value)).replace("|", "\\|").replace("`", "\\`").replace("\r", " ").replace("\n", " ")


def render_markdown(report: dict, *, timezone: str = "UTC") -> str:
    """Render stored observations; clocks are labelled and never globally sorted."""
    zone = ZoneInfo(timezone)

    def time(value, timeline="utc"):
        if value is None:
            return "미확정"
        if timeline != "utc":
            return f"{value:.6f} s (상대시간)"
        return datetime.fromtimestamp(value, zone).isoformat(timespec="microseconds")

    lines = ["# 관측 기반 시나리오 분석", "", f"분석 실행: {report['analysis_run']['analysis_run_id']}; 표시 시간대: {_cell(timezone)}.", "",
             f"원본 레코드 {report['coverage']['records']}개; 측정값 {report['coverage']['measurement_samples']}개. "
             f"세션 밖 레코드 {report['coverage']['outside_sessions']}개; 시각 없는 레코드 {report['coverage']['without_time']}개.", "",
             "## 해석 범위", "", *[f"- {item}" for item in report["limits"]], ""]

    def table(headers, rows):
        lines.extend(["| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"])
        count = 0
        for row in rows:
            lines.append("| " + " | ".join(_cell(value) for value in row) + " |")
            count += 1
        if not count:
            lines.append("| " + " | ".join("관측 없음" if i == 0 else "—" for i in range(len(headers))) + " |")
        lines.append("")

    lines.extend(["## 세션별 요약", "", "각 세션의 선택된 궤적과 측정 기준을 유지한 요약입니다.", ""])
    overview = []
    for session in report["sessions"]:
        sid = session["session_id"]
        parts = [row for row in report["control_parts"] if row["session_id"] == sid]
        heights = [f"{', '.join(row['source_fields'])} · {row['reference_kind']}/{row['reference_status']}: "
                   f"{row['min_value']:.6g} ~ {row['max_value']:.6g} m"
                   for row in report["measurements"] if row["session_id"] == sid and row["quantity"] == "height"]
        overview.append((sid, session["source_type"], time(session["start_utc_s"]), time(session["end_utc_s"]),
                         ((session["bounds"] or {}).get("summary") or {}).get("path_m"), "; ".join(heights) or None,
                         sum(row["unknown"] for row in parts) if parts else None))
    table(["세션", "출처", "UTC 시작", "UTC 끝", "계산 수평 이동거리 (m)", "기준별 보고 고도", "RC 미확정 표본"], overview)

    for session in [*report["sessions"], {"session_id": None, "source_type": "세션 밖 관측"}]:
        sid = session["session_id"]
        lines.extend([f"## 세션 {_cell(sid) if sid is not None else '밖'} · {_cell(session['source_type'])}", ""])
        if sid is not None:
            lines.extend([f"UTC 관측 범위: {time(session['start_utc_s'])} ~ {time(session['end_utc_s'])}.", "",
                          f"관측 기종: {_cell(session['model'])}.", "",
                          "### 계산 궤적", "", "저장된 궤적 범위·계산값이며 보고 측정값과 구분합니다.", ""])
            bounds = session["bounds"] or {}
            summary = bounds.get("summary", {})
            table(["계산 항목", "저장된 값"], (
                (label, summary.get(key)) for key, label in (
                    ("fixes", "위치 표본 수"), ("path_m", "구간 내 수평 이동거리 (m)"),
                    ("segments", "분리된 궤적 구간 수"), ("max_from_home", "계산 홈 거리 최대"),
                    ("max_from_takeoff", "계산 이륙점 거리 최대"), ("missing", "누락·제외 사유"))))
            table(["위치·고도 항목", "저장된 값"], (
                (label, bounds.get(key)) for key, label in (
                    ("lat", "위도 범위"), ("lon", "경도 범위"), ("alt_m", "고도 범위 (m)"),
                    ("height_ref", "고도 기준"), ("height_basis", "고도 기준 근거"),
                    ("heights_left_out", "제외된 고도 수"), ("other_streams", "선택되지 않은 위치 스트림"))))
        lines.extend(["### 상태 구간", ""])
        table(["항목", "값 / 검증된 의미", "첫 관측", "마지막 관측", "다음 관측", "표본", "종료 / 시계", "원본 참조"], (
            (r["state_item"], f"{r['value']} / {(r['reference'] or {}).get('label') or r['semantic_key'] or r['reading']}",
             time(r["from_at"], r["timeline"]), time(r["to_at"], r["timeline"]), time(r["next_at"], r["timeline"]),
             r["records"], f"{r['ended_by']} / {r['clock'] or r['timeline']}", f"{r['record_id']} → {r['until_record_id']}")
            for r in report["states"] if r["session_id"] == sid))
        lines.extend(["### 보고 측정값・파생 측정값", ""])
        table(["수량 / 단위", "원본 필드", "종류", "최소 ~ 최대", "기준 / 상태", "시간 / 시계", "표본", "최소·최대 원본 참조"], (
            (f"{r['quantity']} / {r['unit']}", ", ".join(r["source_fields"]), r["value_kind"],
             f"{r['min_value']:.6g} ~ {r['max_value']:.6g}",
             f"{r['reference_kind']} / {r['reference_key']} / {r['reference_status']}",
             f"{r['time_kind']} / {r['time_status']} / {r['timeline']} / {r['clock']}", r["samples"],
             f"{r['min_record_id']} / {r['max_record_id']}") for r in report["measurements"] if r["session_id"] == sid))
        lines.extend(["### RC 관측", ""])
        table(["부분", "표본", "중립", "비중립", "미확정", "미확정 사유", "원본 참조"], (
            (r["part_id"], r["records"], r["neutral"], r["non_neutral"], r["unknown"], r["unknown_reasons"],
             f"{r['record_id']} → {r['until_record_id']}") for r in report["control_parts"] if r["session_id"] == sid))
        table(["이벤트 / 축", "최소 ~ 최대 원시값", "활동 판정", "값이 있는 표본"], (
            (f"{r['event_id']} / {r['axis']}", f"{r['min_value']} ~ {r['max_value']}", r["activity"], r["records"])
            for r in report["control_axes"] if r["session_id"] == sid))
        lines.extend(["### 경고 관측", ""])
        table(["코드", "표본", "종료 근거", "원본 참조"], (
            (r["code"], r["records"], r["ended_by"], f"{r['record_id']} → {r['until_record_id']}")
            for r in report["warnings"] if r["session_id"] == sid))
        lines.extend(["### 상태 구간과 RC·경고의 시간 겹침", "", "같은 시간대의 관측이며 원인이나 명령의 증거로 바꾸지 않습니다.", ""])
        states = {row["event_id"]: row for row in report["states"]}
        table(["상태 이벤트", "겹친 관측", "처음", "마지막", "시계"], (
            (r["event_id"], f"{r['other_kind']} / {r['other_id']}", time(r["from_at"], r["timeline"]),
             time(r["to_at"], r["timeline"]), states[r["event_id"]]["clock"])
            for r in report["overlaps"] if r["session_id"] == sid))
        if sid is not None:
            lines.extend(["### 기존 행동 판정", "", "아래는 엔진이 이미 저장한 판정이며, 보고서에서 새 행동을 만들지 않습니다.", ""])
            table(["행동", "기능", "요청 / 실행 판정", "근거"], (
                (r["action_id"], r["function_name"], f"{r['request_verdict']} / {r['execute_verdict']}", r["reason"])
                for r in report["actions"] if r["session_id"] == sid))
            table(["행동 / 이벤트", "단계", "종류", "원본 참조"], (
                (f"{r['action_id']} / {r['event_id']}", r["step"], r["event_type"], r["record_id"])
                for r in report["action_events"] if r["session_id"] == sid))
            lines.extend(["### 시간 흐름", "", "시계별로 구분된 저장 순서입니다. 시간순서만으로 인과를 추론하지 않습니다.", ""])
            table(["시계 / 순서", "관측", "처음", "마지막", "읽기 / 배치 근거", "원본 참조"], (
                (f"{r['timeline']} / {r['clock']} / {r['seq']}", f"{r['kind']} / {r['item']}",
                 time(r["from_at"], r["timeline"]), time(r["to_at"], r["timeline"]),
                 f"{r['reading']} / {r['placed_by']} / 오차 {r['time_error_s']}",
                 f"{r['record_id']} → {r['until_record_id']}") for r in report["flows"] if r["session_id"] == sid))
    lines.extend(["## 입력·해석 진단", ""])
    table(["출처", "대상", "코드", "사유", "건수", "첫·마지막 원본 참조"], (
        (r["origin"], f"{r['source_table']} / {r['subject']}", r["code"], r["reason"], r["records"],
         f"{r['first_record_id']} / {r['last_record_id']}") for r in report["diagnostics"]))
    lines.extend(["## 단말·기체 연결", "", "관측의 연결 상태이며 사람의 신원을 의미하지 않습니다.", ""])
    table(["연결", "기체 / 단말 세션", "상태", "시계 오프셋", "시간 근거"], (
        (r["link_id"], f"{r['aircraft_session_id']} / {r['device_session_id']}", r["state"], r["offset_s"],
         r.get("time_relation")) for r in report["links"]))
    lines.extend(["## 관측 식별정보", "", "분석 DB에 저장된 마스킹·해시 값입니다. 자연인의 신원이나 조종 사실로 승격하지 않습니다.", ""])
    table(["종류", "마스킹 값", "해시", "원본 참조"], (
        (r["id_kind"], r["id_masked"], r["id_hash"], r["record_id"]) for r in report["identities"]))
    lines.extend(["## 원본 레코드 참조", "", f"Common SHA-256: {_cell(report['analysis_run']['common_db_sha256'])}.", "",
                  "Analysis ID는 이 실행 안의 참조입니다. Common의 source_record_id를 통해 원본 위치를 추적합니다.", ""])
    # The readable appendix cites summary evidence only, even when JSON includes every measurement.
    summary_ids = _record_ids({key: value for key, value in report.items()
                              if key not in ("record_refs", "measurement_values")})
    table(["Analysis ID", "Common source_record_id", "출처 / 원본 순서", "UTC", "상대시간 / 시계"], (
        (r["record_id"], r["source_record_id"], f"{r['source_type']} / {r['source_order']}", time(r["utc_s"]),
         f"{r['rel_s']} / {r['rel_clock']}") for r in report["record_refs"].values() if r["record_id"] in summary_ids))
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--analysis", type=Path, required=True)
    parser.add_argument("--run", type=int)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--markdown", type=Path)
    parser.add_argument("--timezone", default="UTC")
    parser.add_argument("--include-values", action="store_true")
    args = parser.parse_args(argv)
    outputs = [p for p in (args.json, args.markdown) if p is not None]
    if not outputs:
        parser.error("Choose --json and/or --markdown.")
    try:
        resolved = [p.resolve() for p in outputs]
        if len(set(resolved)) != len(resolved) or any(p.exists() for p in outputs):
            raise AnalysisError("ARTIFACT_ALREADY_EXISTS", "Choose distinct new report paths; existing files are never replaced.")
        report = build_report(args.analysis, run_id=args.run, include_values=args.include_values)
        payloads = []
        if args.json:
            payloads.append((args.json, json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"))
        if args.markdown:
            payloads.append((args.markdown, render_markdown(report, timezone=args.timezone)))
        for path, text in payloads:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("x", encoding="utf-8") as stream:
                stream.write(text)
        print(json.dumps({"schema_version": VERSION, "analysis_run_id": report["analysis_run"]["analysis_run_id"],
                          "outputs": [str(path) for path in outputs]}, ensure_ascii=False))
        return 0
    except (AnalysisError, OSError, ValueError, OverflowError, sqlite3.Error, ZoneInfoNotFoundError) as error:
        print(json.dumps({"code": getattr(error, "code", "REPORT_EXPORT_FAILED"), "message": str(error)},
                         ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
