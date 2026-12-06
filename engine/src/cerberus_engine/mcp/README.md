**한국어** | [English](README.en.md)

# DAFT MCP 서버

![logo](../../../../docs/logo/DAFT-final-transparent.svg)

DAFT MCP 서버는 DAFT로 분석을 마친 사건의 Analysis DB와 그 근거인 Common DB, Evidence DB를 MCP(Model Context Protocol) 도구로 제공하는 읽기 전용 서버이다. AI 클라이언트에서 사건 개요, 회차, 동작 판정, 궤적을 조회하고 결과 기록을 원본 파일 위치까지 추적할 수 있다.

## 지원 AI

| 제공사 | 클라이언트 | 연결 방식 |
| --- | --- | --- |
| Anthropic | ![Claude Code](https://badgen.net/badge/ai/Claude%20Code/D97757?label=) ![Claude Desktop](https://badgen.net/badge/ai/Claude%20Desktop/D97757?label=) | stdio, Streamable HTTP |
| OpenAI | ![Codex CLI](https://badgen.net/badge/ai/Codex%20CLI/111827?label=) | stdio, Streamable HTTP |
| OpenAI | ![ChatGPT](https://badgen.net/badge/ai/ChatGPT/10A37F?label=) ![OpenAI API](https://badgen.net/badge/ai/OpenAI%20Responses%20API/412991?label=) | Streamable HTTP (HTTPS 터널) |

Claude Code, Codex CLI, ChatGPT는 2026-12-05 Potensic ATOM 2 사건으로 질의해 답이 DB 값과 같은 것을 확인했다. Claude Desktop과 OpenAI Responses API는 설정 방법만 정리했고 실행해 보지 않았다.

## 사용한 기술

| 구분 | 기술 스택 |
| --- | --- |
| 프로토콜 | ![MCP 2025-11-25](https://badgen.net/badge/tech/MCP%202025-11-25/0F766E?label=) ![JSON-RPC 2.0](https://badgen.net/badge/tech/JSON-RPC%202.0/475569?label=) |
| 전송 | ![stdio](https://badgen.net/badge/tech/stdio/334155?label=) ![Streamable HTTP](https://badgen.net/badge/tech/Streamable%20HTTP/0369A1?label=) |
| 서버 | ![Python 3.14](https://badgen.net/badge/tech/Python%203.14/3776AB?label=) (표준 라이브러리만 사용, 엔진 의존성 변경 없음) |
| 데이터 조회 | ![SQLite](https://badgen.net/badge/tech/SQLite/003B57?label=) (`mode=ro`, `query_only`) |
| 원격 연결 | ![cloudflared](https://badgen.net/badge/tech/cloudflared/F38020?label=) (ChatGPT용 HTTPS 터널) |
| 검증 | ![unittest](https://badgen.net/badge/tech/unittest/3776AB?label=) ![MCP Python SDK](https://badgen.net/badge/tech/MCP%20Python%20SDK%202.3.0/4B5563?label=) |

## MCP 구조

![MCP 구조](../../../../docs/png/mcp/MCP구조도.png)

| 구성 | 파일 | 내용 |
| --- | --- | --- |
| ① 요청 · 토큰 확인 | `server.py`, `http_transport.py` | JSON-RPC 2.0 처리, `initialize` 버전 협상, HTTP 토큰(Bearer 헤더 또는 `/mcp/<토큰>` 경로)·세션·Origin 검사 |
| ② 도구 실행 | `tools.py`, `search.py` | 조회 도구 14개와 OpenAI 형식 `search` · `fetch` |
| ③ 읽기 전용 조회 | `cases.py` | 사건 폴더 해석, `mode=ro` · `query_only` 연결, SELECT 한 문장만 허용 |
| 원본 추적 | 엔진 `analysis/trace.py` | `trace_record`가 분석 결과 행을 Common `source_record`와 Evidence 파일까지 따라간다 |

## 실행 화면

| 1. Claude Code 답변 | 2. Claude Code 도구 호출 | 3. Codex CLI 실행 | 4. ChatGPT 질문 |
| :---: | :---: | :---: | :---: |
| <img width="1470" src="../../../../docs/png/mcp/ClaudeCode답화면.png" alt="Claude Code 답변 화면" /> | <img width="1470" src="../../../../docs/png/mcp/ClaudeCode도구호출화면.png" alt="Claude Code 도구 호출 화면" /> | <img width="1470" src="../../../../docs/png/mcp/Codex실행화면.png" alt="Codex CLI 실행 화면" /> | <img width="1470" src="../../../../docs/png/mcp/ChatGPT사건개요질문화면.jpg" alt="ChatGPT 질문 화면" /> |

| 5. ChatGPT 원천별 회차 | 6. ChatGPT 요약 | 7. ChatGPT search · fetch | 8. ChatGPT 판정 근거 |
| :---: | :---: | :---: | :---: |
| <img width="1470" src="../../../../docs/png/mcp/ChatGPT회차화면.jpg" alt="ChatGPT 원천별 회차 화면" /> | <img width="1470" src="../../../../docs/png/mcp/ChatGPT요약화면.jpg" alt="ChatGPT 요약 화면" /> | <img width="1470" src="../../../../docs/png/mcp/ChatGPT검색질문화면.jpg" alt="ChatGPT search fetch 화면" /> | <img width="1470" src="../../../../docs/png/mcp/ChatGPT근거화면.jpg" alt="ChatGPT 판정 근거 화면" /> |

화면은 Potensic ATOM 2 사건(`CERBERUS_20261201_183801_84262fc5`)에 질의한 결과이다. Codex 화면은 작업 폴더 경로가 찍힌 실행 정보 줄을 빼고 질문부터 실었다.

## 실행 방법

### 1. 엔진 환경 준비

명세 2.3.1의 엔진 환경(CPython 3.14, uv)을 만든다. 서버는 표준 라이브러리만 쓰므로 따로 설치할 패키지는 없다.

```powershell
uv sync --frozen --project engine
```

아래 명령에서 `<python>`은 `engine/.venv/Scripts/python.exe`의 절대 경로, `<사건>`은 DAFT가 만든 분석 폴더(`desktop-result.json`이 있는 폴더)이다. `--case` 대신 `--cases-root <폴더>`를 주면 그 폴더 아래의 사건을 모두 등록한다.

### 2. 서버 실행 확인

```powershell
# stdio: 입력을 기다리며 멈춰 있으면 정상(Ctrl+C로 끝냄)
& "<python>" -m cerberus_engine.mcp --case "<사건>"

# Streamable HTTP: http://127.0.0.1:8722/mcp
$env:CERBERUS_MCP_TOKEN = "<임의의 긴 문자열>"
& "<python>" -m cerberus_engine.mcp --transport http --case "<사건>"
```

stdio로 붙는 클라이언트(Claude Code, Claude Desktop, Codex CLI)는 서버를 직접 띄우므로 stdio 실행은 확인용이다. HTTP 서버는 Codex·Claude Code의 HTTP 연결과 ChatGPT 연결에 쓴다.

### 3. AI 클라이언트 연결

#### Claude Code

```powershell
claude mcp add cerberus --scope user -- "<python>" -m cerberus_engine.mcp --case "<사건>"
```

1. Claude Code에서 `/mcp`를 입력해 `cerberus`가 연결됐는지 확인한다.
2. 사건에 대해 질문한다.

HTTP 서버에 붙일 때는 다음과 같이 등록한다. `--scope user`를 빼면 명령을 실행한 폴더에서만 쓰인다.

```powershell
claude mcp add --scope user --transport http cerberus-http http://127.0.0.1:8722/mcp --header "Authorization: Bearer <토큰>"
```

#### Claude Desktop

`%APPDATA%\Claude\claude_desktop_config.json`에 아래 내용을 넣고 앱을 다시 시작한다.

```json
{
  "mcpServers": {
    "cerberus": {
      "command": "<python>",
      "args": ["-m", "cerberus_engine.mcp", "--case", "<사건>"]
    }
  }
}
```

#### Codex CLI

```powershell
codex login
codex mcp add cerberus -- "<python>" -m cerberus_engine.mcp --case "<사건>"
codex mcp list
codex exec "cerberus MCP 도구만 써. 사건 개요로 원천별 회차 수를 확인해."
```

HTTP 서버에 붙일 때는 `codex mcp add cerberus-http --url http://127.0.0.1:8722/mcp --bearer-token-env-var CERBERUS_MCP_TOKEN`으로 등록한다.

#### ChatGPT

ChatGPT는 공개 HTTPS 주소의 서버만 받으므로 로컬 HTTP 서버를 터널로 내보낸다.

1. 2단계처럼 토큰을 정해 HTTP 서버를 띄운다.
2. 터널을 연다: `cloudflared tunnel --url http://127.0.0.1:8722`
3. ChatGPT의 플러그인 화면에서 추가 → 사용자 지정 MCP 서버 추가를 연다. 서버 URL은 `https://<터널 주소>/mcp/<토큰>`, 인증은 인증 없음으로 두고 위험 안내에 동의한 뒤 생성한다.
4. 새 채팅의 + 메뉴에서 커넥터를 고르고 질문한다. 처음 쓸 때 연결 권한을 한 번 묻는다.
5. 다 쓰면 터널과 서버를 닫는다.

터널이 열려 있는 동안에는 주소와 토큰을 아는 누구나 사건 결과를 읽을 수 있다. 분석 결과(가린 식별값, 원본 경로 포함)는 OpenAI로 전달되므로 사건 반출 기준에 맞는지 확인한 뒤 쓴다.

#### OpenAI Responses API

`tools`에 아래 항목을 넣는다. `authorization` 값은 `Authorization: Bearer` 헤더로 서버에 전달된다.

```json
{"type": "mcp", "server_label": "cerberus", "server_url": "https://<터널 주소>/mcp",
 "authorization": "<토큰>", "require_approval": "never"}
```

### 4. 질문 예시

| 목적 | 질문 |
| --- | --- |
| 사건 개요 | 사건 개요로 원천별 회차 수와 실행 판정이 undetermined인 동작 수를 알려 줘. |
| 원본 추적 | 그 동작 하나의 근거 record_id를 trace_record로 원본 파일 위치까지 확인해 줘. |
| 검색 | search 도구로 cam_msg_0x68을 검색하고, 동작 하나를 fetch로 읽어 요청 판정, 실행 판정, 근거 record_id를 알려 줘. |

## 제공 도구

| 도구 | 내용 |
| --- | --- |
| `list_cases`, `open_case` | 등록된 사건 목록, 사건 폴더 등록 |
| `case_overview` | 분석 실행, 원천별 회차 수와 기간, 기종, 사건 종류별 건수, 판정 분포, 세션 연결, Evidence 입력 |
| `list_sessions`, `get_session` | 회차 목록과 회차 하나의 경계 기록, 연결 근거, 동작, 궤적 요약, 평가 |
| `query_events` | 사건 기록 조회(회차, 종류, 원천, 동작, UTC 기간, 글자로 좁힘) |
| `list_actions`, `get_action` | 동작의 요청·실행 판정과 판정 근거, 단계별 기록 |
| `get_track` | 회차 궤적 점(구간과 끊긴 사유 유지) |
| `list_identities` | 같은 해시끼리 묶은 식별값(가린 값) |
| `list_assessments` | 평가와 결론을 막는 조건, 근거 관측 |
| `trace_record` | 분석 결과 행 하나를 Common `source_record`와 Evidence 파일(원본 경로, SHA-256, 파일 안 위치)까지 추적 |
| `describe_schema`, `run_sql` | DB 테이블·열 확인, SELECT 한 문장 실행(30초, 1000행 제한) |
| `search`, `fetch` | OpenAI 형식 검색과 결과 하나의 내용 |

## 결과 읽는 규칙

서버는 `initialize` 응답의 안내문 첫 문단에 아래 규칙을 넣어 AI 클라이언트에 전달한다.

- 시각은 모두 UTC(ISO 8601)이다. UTC가 없는 기록은 상대 시계 값(`rel_s`, `rel_clock`)만 있으며 UTC로 바꾸거나 다른 시계와 빼지 않는다.
- 회차는 원천(기체, Android, iOS)마다 따로 세므로 합쳐서 비행 횟수로 보지 않는다. 같은 비행인지는 세션 연결이 `linked`인 경우만 말한다.
- `undetermined`, `insufficient`는 근거가 부족하다는 뜻이며 그 일이 없었다는 뜻이 아니다.
- 궤적의 처음과 끝 점은 이륙·착륙 지점으로 보지 않는다.
- 식별값은 가린 값이며 사람으로 단정하지 않는다. null은 확인하지 못했다는 뜻이다.
- 결론에는 근거 기록 번호(record_id)를 붙인다.

## 테스트

```powershell
engine/.venv/Scripts/python.exe -m unittest engine/tests/unit/test_mcp_server.py -v
```

옵션 전체, HTTP 응답 규칙, 값 표시 방식, 확인 내역은 [docs/mcp-server.md](../../../../docs/mcp-server.md)에 있다.
