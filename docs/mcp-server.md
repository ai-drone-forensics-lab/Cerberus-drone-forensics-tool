# MCP 서버

분석이 끝난 사건의 Analysis DB와 그 근거인 Common DB, Evidence DB를 MCP 도구로 제공한다.
Claude Desktop, Claude Code 같은 MCP 클라이언트가 서버 프로세스를 띄우고 stdio로 주고받는다.
모든 DB는 읽기 전용으로 열며, 도구 중 DB에 쓰는 것은 없다. 표준 라이브러리만 쓰므로 엔진 의존성은 바뀌지 않는다.

코드는 `engine/src/cerberus_engine/mcp/`에 있다.

| 파일 | 내용 |
| --- | --- |
| `server.py` | JSON-RPC 2.0 처리, MCP 메서드(initialize, tools/list, tools/call), stdio 입출력, 인자 검사 |
| `tools.py` | 도구 14개와 사건 목록(Workspace) |
| `cases.py` | 사건 폴더 해석, 읽기 전용 연결, 읽기 전용 SQL 실행 |
| `__main__.py` | 명령행 진입점 |

## 실행

엔진 환경(명세 2.3.1, `uv sync --frozen --project engine`)의 Python으로 실행한다.

```powershell
engine/.venv/Scripts/python.exe -m cerberus_engine.mcp --case "D:/cases/CERBERUS_20261201_183801_84262fc5"
```

| 옵션 | 기본값 | 내용 |
| --- | --- | --- |
| `--case` | 없음 | 시작할 때 등록할 사건. 여러 번 줄 수 있다 |
| `--cases-root` | 없음 | 이 폴더 아래의 사건을 시작할 때 모두 등록한다(깊이 4). 지정하면 `open_case`는 이 폴더 아래 경로만 받는다 |
| `--max-result-chars` | 40000 | 도구 응답 한 번의 최대 글자 수. 넘으면 자르고 조건을 좁히라는 안내를 붙인다 |
| `--log-level` | WARNING | 로그는 stderr로만 나간다. stdout은 프로토콜 전용이다 |

사건으로 받는 경로는 데스크톱 앱이 결과를 여는 방식과 같다.

| 경로 | 읽는 것 |
| --- | --- |
| 앱이 만든 작업 폴더 또는 그 안의 `case` 폴더 | `desktop-result.json`의 Analysis·Common·Evidence DB와 분석 실행 번호 |
| `external-analysis.json`이 있는 폴더 | manifest의 `analysisDatabase`, `commonDatabase`, `evidenceLinks` |
| `analysis.sqlite3`가 있는 폴더 | 같은 폴더의 `common.sqlite3`, `evidence/*.sqlite3` |
| Analysis DB 파일 | 그 파일만 |

`desktop-result.json`에 기록된 절대 경로가 사건 폴더 안을 가리키면 지금 사건 폴더 기준으로 다시 잡는다.
사건 폴더를 다른 위치로 옮겨도 열린다. Common DB가 없으면 원본 추적(`trace_record`)만 쓸 수 없다.
지원하는 스키마는 Analysis 2~8, Evidence 1이며 `analysis/trace.py`의 목록을 그대로 쓴다.

## 클라이언트 연결

Windows에서는 `python` 대신 엔진 환경 Python의 절대 경로를 쓴다.

Claude Code:

```powershell
claude mcp add cerberus -- "C:/<저장소>/engine/.venv/Scripts/python.exe" -m cerberus_engine.mcp --cases-root "D:/cases"
```

Claude Desktop(`claude_desktop_config.json`), 저장소에 둘 때는 `.mcp.json`도 같은 형식이다.

```json
{
  "mcpServers": {
    "cerberus": {
      "command": "C:/<저장소>/engine/.venv/Scripts/python.exe",
      "args": ["-m", "cerberus_engine.mcp", "--cases-root", "D:/cases"]
    }
  }
}
```

## 도구

| 도구 | 내용 |
| --- | --- |
| `list_cases` | 등록된 사건과 연결된 DB |
| `open_case` | 사건 폴더 등록 |
| `case_overview` | 분석 실행(엔진·규칙 버전), 원천별 회차 수와 기간, 기종, 사건 종류별 건수, 판정 분포, 세션 연결, 식별값 종류, 평가 상태, Evidence 입력(원본 경로·SHA-256·파일 상태) |
| `list_sessions` | 회차 목록. 시작·종료 UTC, 기록·사건·동작 수, 연결된 회차 |
| `get_session` | 회차 하나의 경계 기록, 범위, 연결 근거, 동작, 궤적 요약(점·구간·끊긴 곳), 평가, 측정 계열 |
| `query_events` | 사건 기록 조회. 회차, 종류, 원천, 동작, UTC 기간, 글자로 좁힘 |
| `list_actions` | 동작과 요청·실행 판정, 확인하지 못한 연결 |
| `get_action` | 동작 하나의 판정 근거와 단계별 기록 |
| `get_track` | 회차 궤적 점. 구간(segment_no)과 끊긴 사유 유지, 많으면 구간 끝점을 남기고 솎음 |
| `list_identities` | 같은 해시끼리 묶은 식별값(가린 값) |
| `list_assessments` | 평가(assessment)와 결론을 막는 조건, 근거 관측 |
| `trace_record` | 분석 결과 행 하나를 Common source_record와 Evidence 파일(원본 경로, 논리 경로, SHA-256, 파일 안 위치, 파서 실행)까지 추적. `analysis/trace.py`의 Tracer를 쓴다 |
| `describe_schema` | DB의 테이블·열 |
| `run_sql` | SELECT 한 문장. 쓰기·ATTACH·값을 바꾸는 PRAGMA는 SQLite authorizer가 거부, 30초·1000행 제한 |

조회 도구는 기본 50행, 최대 500행을 돌려주고 조건에 맞는 전체 건수를 `total`로 따로 준다.

## 값 표시

- UTC 초는 ISO 8601 UTC(`2026-10-14T04:51:20.671Z`)로 바꿔 보여 준다. 엔진 JSON 값 안의 `*utc_s`도 `*utc`로 바꾼다.
  다른 시간대는 적용하지 않는다. `run_sql`은 DB 값을 그대로 돌려준다.
- UTC가 없는 기록은 `rel_s`와 `rel_clock`만 준다. 기간 조건(`from_utc`, `to_utc`)을 주면 이 기록은 빠진다.
- 구간 값(`from_at`, `to_at`)은 `timeline`이 `utc`일 때만 UTC로 바꾸고, 아니면 시계 이름과 초로 준다.
- 시간대 없는 시각 인자(`2026-10-14 04:50:00`)는 거부한다.
- JSON 값의 긴 목록은 앞 20개와 전체 개수만, 긴 글자는 앞 400자만 보여 준다.
- Evidence의 `file:` 원본 URI에는 디코딩한 경로를 `original_path`로 덧붙인다.

`initialize` 응답의 `instructions`에 결과 해석 기준을 넣어 두었다. 회차를 비행 횟수로 더하지 않을 것,
`undetermined`와 `insufficient`를 일이 없었다는 뜻으로 읽지 않을 것, 궤적 끝점을 이륙·착륙으로 보지 않을 것,
식별값을 사람으로 단정하지 않을 것, 결론에 근거 기록 번호를 붙일 것 등이다.

## 범위 밖

- 새 증거의 등록·파싱·적재·분석 실행은 하지 않는다. 완료된 사건만 읽는다.
- 보고서(DOCX·CSV 패키지) 저장은 데스크톱 앱 기능이며 MCP 도구로 두지 않았다.
- 전송은 stdio만 있다.

## 확인

```powershell
engine/.venv/Scripts/python.exe -m unittest engine/tests/unit/test_mcp_server.py -v
```

Atom2 사건(분석 실행 1, 엔진 0.10.0, 기록 60,570개, 회차 26개)에서 도구 14개를 모두 호출했다.
`trace_record` 첫 호출은 Common DB(430MB) 해시 계산으로 0.56초, 이후 호출은 0.01초였다.
호출 전후 Analysis DB의 SHA-256은 같았다.
