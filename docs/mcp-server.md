# MCP 서버

분석이 끝난 사건의 Analysis DB와 그 근거인 Common DB, Evidence DB를 MCP 도구로 제공한다.
Claude(Claude Code, Claude Desktop), Codex, ChatGPT와 OpenAI API에서 쓸 수 있다.
모든 DB는 읽기 전용으로 열며, 도구 중 DB에 쓰는 것은 없다. 표준 라이브러리만 쓰므로 엔진 의존성은 바뀌지 않는다.

| 클라이언트 | 전송 | 연결 방법 |
| --- | --- | --- |
| Claude Code, Claude Desktop | stdio (HTTP도 가능) | 클라이언트가 서버 프로세스를 띄운다 |
| Codex CLI | stdio 또는 Streamable HTTP | `~/.codex/config.toml`의 `[mcp_servers.<이름>]` |
| ChatGPT (개발자 모드 커넥터) | Streamable HTTP | 공개 HTTPS 주소(터널) + 토큰 경로 |
| OpenAI Responses API | Streamable HTTP | `tools`의 `type: "mcp"` |

코드는 `engine/src/cerberus_engine/mcp/`에 있다.

| 파일 | 내용 |
| --- | --- |
| `server.py` | JSON-RPC 2.0 처리, MCP 메서드(initialize, tools/list, tools/call), stdio 입출력, 인자 검사, 안내문 |
| `http_transport.py` | Streamable HTTP 전송, 토큰 인증, 세션, Origin 검사 |
| `tools.py` | 조회 도구 14개와 사건 목록(Workspace) |
| `search.py` | OpenAI 형식의 `search`·`fetch` 도구 |
| `cases.py` | 사건 폴더 해석, 읽기 전용 연결, 읽기 전용 SQL 실행 |
| `__main__.py` | 명령행 진입점 |

## 실행

엔진 환경(명세 2.3.1, `uv sync --frozen --project engine`)의 Python으로 실행한다. Windows에서는 클라이언트 설정에도
`python` 대신 이 Python의 절대 경로를 쓴다.

```powershell
# stdio
engine/.venv/Scripts/python.exe -m cerberus_engine.mcp --case "D:/cases/CERBERUS_20261201_183801_84262fc5"

# Streamable HTTP (http://127.0.0.1:8722/mcp)
$env:CERBERUS_MCP_TOKEN = "<임의의 긴 문자열>"
engine/.venv/Scripts/python.exe -m cerberus_engine.mcp --transport http --case "D:/cases/CERBERUS_20261201_183801_84262fc5"
```

| 옵션 | 기본값 | 내용 |
| --- | --- | --- |
| `--case` | 없음 | 시작할 때 등록할 사건. 여러 번 줄 수 있다 |
| `--cases-root` | 없음 | 이 폴더 아래의 사건을 시작할 때 모두 등록한다(깊이 4). 지정하면 `open_case`는 이 폴더 아래 경로만 받는다 |
| `--transport` | `stdio` | `stdio` 또는 `http` |
| `--host`, `--port` | `127.0.0.1`, `8722` | HTTP로 받을 주소와 포트 |
| `--token` | `CERBERUS_MCP_TOKEN` | HTTP 토큰. 둘 다 없으면 실행마다 새 토큰을 만들어 stderr에 출력한다 |
| `--no-auth` | 꺼짐 | HTTP를 토큰 없이 받는다. 루프백 주소에서만 허용한다 |
| `--allow-origin` | 없음 | 브라우저 Origin 중 루프백·ChatGPT 외에 받을 것 |
| `--max-result-chars` | 40000 | 도구 응답 한 번의 최대 글자 수. 넘으면 자르고 조건을 좁히라는 안내를 붙인다 |
| `--log-level` | WARNING | 로그는 stderr로만 나간다. stdio에서 stdout은 프로토콜 전용이다 |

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

## Streamable HTTP

| 요청 | 응답 |
| --- | --- |
| `POST /mcp` | JSON-RPC 요청에는 JSON으로 답한다. 클라이언트가 `text/event-stream`만 받으면 SSE 이벤트 하나로 답한다. 알림만 있으면 202 |
| `GET /mcp` | 405. 서버가 먼저 여는 스트림은 없다 |
| `DELETE /mcp` | `Mcp-Session-Id`의 세션을 끝낸다 |
| `GET /health` | 200(인증 없음) |
| 토큰 없음·틀림 | 401 |
| 모르는 `Mcp-Session-Id` | 404. 클라이언트가 initialize부터 다시 한다 |
| 지원하지 않는 `MCP-Protocol-Version` | 400. initialize 요청은 헤더와 세션을 검사하지 않고 본문의 버전으로 협상한다 |
| 허용하지 않은 브라우저 Origin | 403 |

ChatGPT는 먼저 `server/discover`를 `MCP-Protocol-Version: 2026-07-28`로 보낸다. 서버가 그 버전을 지원하지 않아 400으로
답하면 ChatGPT는 initialize로 내려와 2025-11-25로 연결한다(2026-12-05 확인). 서버 기록에 남는 이 400 한 건은 정상이다.

인증은 `Authorization: Bearer <토큰>` 헤더나 `/mcp/<토큰>` 경로 중 하나로 한다. 경로 방식은 헤더를 보낼 수 없는
클라이언트(OAuth 없이 붙이는 ChatGPT 커넥터)를 위한 것이다. 경로에 든 토큰은 중계 서버 로그에 남을 수 있으므로
헤더를 보낼 수 있는 클라이언트는 헤더를 쓴다. OAuth는 구현하지 않았다.

## 클라이언트 연결

### Claude Code

```powershell
claude mcp add cerberus --scope user -- "C:/<저장소>/engine/.venv/Scripts/python.exe" -m cerberus_engine.mcp --cases-root "D:/cases"
```

HTTP 서버에 붙일 때:

```powershell
claude mcp add --scope user --transport http cerberus-http http://127.0.0.1:8722/mcp --header "Authorization: Bearer <토큰>"
```

`--scope user`를 빼면 명령을 실행한 폴더에서만 쓰는 local 범위로 등록된다. 연결 상태는 Claude Code 안에서 `/mcp`로 본다.
`claude mcp list`는 신뢰한 폴더(Claude Code를 한 번 열어 신뢰를 승인한 폴더)에서만 연결을 확인하고, 그 밖에서는
"Not checked (folder not trusted)"로 표시한다.

### Claude Desktop

`%APPDATA%\Claude\claude_desktop_config.json`(저장소에 둘 때는 `.mcp.json`도 같은 형식):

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

### Codex CLI

명령으로 등록한다(`~/.codex/config.toml`에 아래 표가 써진다).

```powershell
codex login
codex mcp add cerberus -- "C:/<저장소>/engine/.venv/Scripts/python.exe" -m cerberus_engine.mcp --cases-root "D:/cases"
codex mcp add cerberus-http --url http://127.0.0.1:8722/mcp --bearer-token-env-var CERBERUS_MCP_TOKEN
codex mcp list
```

설정 파일로 직접 쓸 때는 `~/.codex/config.toml`(신뢰한 프로젝트라면 `.codex/config.toml`):

```toml
[mcp_servers.cerberus]
command = "C:/<저장소>/engine/.venv/Scripts/python.exe"
args = ["-m", "cerberus_engine.mcp", "--cases-root", "D:/cases"]
startup_timeout_sec = 30
tool_timeout_sec = 120
```

HTTP 서버에 붙일 때:

```toml
[mcp_servers.cerberus]
url = "http://127.0.0.1:8722/mcp"
bearer_token_env_var = "CERBERUS_MCP_TOKEN"
```

Codex는 initialize의 `instructions`에서 앞 512자를 읽는다. 결과 해석 규칙은 첫 문단(356자)에 모아 두었다.
`--cases-root`로 큰 폴더를 훑으면 시작이 기본 10초를 넘을 수 있어 `startup_timeout_sec`를 늘려 둔다.

### ChatGPT

ChatGPT 커넥터는 공개 HTTPS 주소의 Streamable HTTP 서버만 받는다. 로컬에서는 HTTP 서버를 띄우고 HTTPS 터널로 내보낸다.

1. 토큰을 정하고 HTTP 서버를 띄운다(위 실행 예).
2. 터널을 연다. 예: `cloudflared tunnel --url http://127.0.0.1:8722` 또는 `ngrok http 8722`.
3. ChatGPT의 플러그인 화면에서 추가 → 사용자 지정 MCP 서버 추가를 연다. 연결은 서버 URL
   `https://<터널 주소>/mcp/<토큰>`, 인증은 인증 없음으로 두고, 위험 안내에 동의한 뒤 플러그인으로 생성한다.
4. 새 채팅의 + 메뉴에서 커넥터를 고르고 사건을 묻는다. 처음 쓸 때 연결 권한을 한 번 묻는다.
5. 서버 코드를 바꾸면 플러그인 설정의 도구 새로 고침으로 도구 목록을 다시 받는다.

`search`·`fetch`는 OpenAI가 딥 리서치와 회사 지식 기능에 요구하는 형식(입력 `query`/`id`, 결과 `results[{id,title,url}]`/
`{id,title,text,url,metadata}`, `structuredContent`와 같은 JSON 글)을 따른다. id는 `<사건>/<종류>/<번호>`이고 url은
`cerberus://<id>`다.

터널을 여는 동안에는 그 주소와 토큰을 아는 누구나 사건 결과를 읽을 수 있다. 분석 결과(가린 식별값, 원본 경로 포함)는
OpenAI 쪽으로 전달된다. 사건 반출 기준에 맞는지 확인한 뒤 쓰고, 끝나면 터널과 서버를 닫는다.

### OpenAI Responses API

```json
{"type": "mcp", "server_label": "cerberus", "server_url": "https://<터널 주소>/mcp",
 "authorization": "<토큰>", "require_approval": "never"}
```

`authorization` 값은 `Authorization: Bearer` 헤더로 서버에 전달된다.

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
| `search` | 모든 사건에서 글자·번호로 찾음(사건 기록, 동작, 회차, 식별값, 평가, 개요) |
| `fetch` | `search` 결과 하나의 내용 |

조회 도구는 기본 50행, 최대 500행을 돌려주고 조건에 맞는 전체 건수를 `total`로 따로 준다.
입력 스키마는 값마다 형식 하나만 쓴다(`["string", "number"]` 같은 다중 형식 없음). 시각 인자는 글자로 받고,
`run_sql`의 `parameters`도 글자로 받는다. 정수·실수 열과 비교하면 SQLite가 숫자로 바꿔 비교한다.

## 값 표시

- UTC 초는 ISO 8601 UTC(`2026-10-14T04:51:20.671Z`)로 바꿔 보여 준다. 엔진 JSON 값 안의 `*utc_s`도 `*utc`로 바꾼다.
  다른 시간대는 적용하지 않는다. `run_sql`은 DB 값을 그대로 돌려준다.
- UTC가 없는 기록은 `rel_s`와 `rel_clock`만 준다. 기간 조건(`from_utc`, `to_utc`)을 주면 이 기록은 빠진다.
- 구간 값(`from_at`, `to_at`)은 `timeline`이 `utc`일 때만 UTC로 바꾸고, 아니면 시계 이름과 초로 준다.
- 시간대 없는 시각 인자(`2026-10-14 04:50:00`)와 `nan`·`inf`는 거부한다.
- JSON 값의 긴 목록은 앞 20개와 전체 개수만, 긴 글자는 앞 400자만 보여 준다.
- Evidence의 `file:` 원본 URI에는 디코딩한 경로를 `original_path`로 덧붙인다.

`initialize` 응답의 `instructions` 첫 문단에 결과 해석 규칙을 넣어 두었다. 회차를 비행 횟수로 더하지 않을 것,
`undetermined`와 `insufficient`를 일이 없었다는 뜻으로 읽지 않을 것, 궤적 끝점을 이륙·착륙으로 보지 않을 것,
식별값을 사람으로 단정하지 않을 것, 결론에 근거 기록 번호를 붙일 것 등이다.

## 범위 밖

- 새 증거의 등록·파싱·적재·분석 실행은 하지 않는다. 완료된 사건만 읽는다.
- 보고서(DOCX·CSV 패키지) 저장은 데스크톱 앱 기능이며 MCP 도구로 두지 않았다.
- HTTP 인증은 토큰만 있다. OAuth와 서버가 먼저 여는 SSE 스트림, 예전 HTTP+SSE 전송(`/sse`)은 없다.

## 확인

```powershell
engine/.venv/Scripts/python.exe -m unittest engine/tests/unit/test_mcp_server.py -v
```

12-01 Atom2 사건(분석 실행 1, 엔진 0.10.0, 기록 60,570개, 회차 26개)으로 확인한 것:

- 공식 MCP Python SDK 2.3.0 클라이언트로 stdio와 Streamable HTTP 각각 initialize(2025-11-25 협상), 도구 16개 목록,
  도구 호출 10종, `search`→`fetch`의 `structuredContent` 출력 스키마 검사, 오류 응답, 세션 종료(DELETE)
- Claude Code에서 stdio와 HTTP 각각 실제 질문으로 도구 호출, 답이 DB 값과 같음
- Codex CLI 0.174.0(`codex exec`, 설정은 `-c mcp_servers.…`로만 줌)에서 stdio(`list_cases`·`case_overview`·`list_actions`)와
  HTTP(`url` + `bearer_token_env_var`, `search`→`fetch`) 모두 답이 DB 값과 같음. 읽기 전용 도구라 승인 없이 실행됨
- ChatGPT(무료 계정, 사용자 지정 MCP 서버 추가)에서 cloudflared 임시 터널과 토큰 경로로 연결. 사건 개요 질문(원천별 회차
  15·7·4, undetermined 15건)과 `search`→`fetch` 질문(동작 3: user_request/undetermined, 근거 43760·43764)의 답이 DB 값과 같고,
  회차 합계를 비행 횟수로 보지 않는 등 안내문의 해석 규칙을 따름. 서버를 다시 띄운 뒤에도 세션 없이 호출되어 그대로 처리됨
- 터널 너머에서 토큰 없음 401, 틀린 경로 404, 토큰 경로 initialize 200
- `trace_record` 첫 호출은 Common DB(430MB) 해시 계산으로 0.56초, 이후 0.01초. 호출 전후 Analysis DB의 SHA-256 같음
