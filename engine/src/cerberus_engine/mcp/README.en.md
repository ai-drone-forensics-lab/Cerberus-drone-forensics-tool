[한국어](README.md) | **English**

# DAFT MCP Server

![logo](../../../../docs/logo/DAFT-final-transparent.svg)

The DAFT MCP server is a read-only server that exposes a finished DAFT case, its Analysis DB and the Common DB and Evidence DB behind it, as MCP (Model Context Protocol) tools. From an AI client you can look up the case overview, sessions, action verdicts and tracks, and follow a result record back to the location in the original file.

## Supported AI

| Provider | Client | Connection |
| --- | --- | --- |
| Anthropic | ![Claude Code](https://badgen.net/badge/ai/Claude%20Code/D97757?label=) ![Claude Desktop](https://badgen.net/badge/ai/Claude%20Desktop/D97757?label=) | stdio, Streamable HTTP |
| OpenAI | ![Codex CLI](https://badgen.net/badge/ai/Codex%20CLI/111827?label=) | stdio, Streamable HTTP |
| OpenAI | ![ChatGPT](https://badgen.net/badge/ai/ChatGPT/10A37F?label=) ![OpenAI API](https://badgen.net/badge/ai/OpenAI%20Responses%20API/412991?label=) | Streamable HTTP (HTTPS tunnel) |

Claude Code, Codex CLI and ChatGPT were checked on 2026-12-05 against a Potensic ATOM 2 case: their answers matched the DB values. Claude Desktop and the OpenAI Responses API are documented here but were not run.

## Technologies

| Area | Stack |
| --- | --- |
| Protocol | ![MCP 2025-11-25](https://badgen.net/badge/tech/MCP%202025-11-25/0F766E?label=) ![JSON-RPC 2.0](https://badgen.net/badge/tech/JSON-RPC%202.0/475569?label=) |
| Transport | ![stdio](https://badgen.net/badge/tech/stdio/334155?label=) ![Streamable HTTP](https://badgen.net/badge/tech/Streamable%20HTTP/0369A1?label=) |
| Server | ![Python 3.14](https://badgen.net/badge/tech/Python%203.14/3776AB?label=) (standard library only; the engine dependencies are unchanged) |
| Data access | ![SQLite](https://badgen.net/badge/tech/SQLite/003B57?label=) (`mode=ro`, `query_only`) |
| Remote access | ![cloudflared](https://badgen.net/badge/tech/cloudflared/F38020?label=) (HTTPS tunnel for ChatGPT) |
| Verification | ![unittest](https://badgen.net/badge/tech/unittest/3776AB?label=) ![MCP Python SDK](https://badgen.net/badge/tech/MCP%20Python%20SDK%202.3.0/4B5563?label=) |

## MCP Architecture

![MCP architecture](../../../../docs/png/mcp/MCP구조도.png)

| Part | File | What it does |
| --- | --- | --- |
| ① Request and token check | `server.py`, `http_transport.py` | JSON-RPC 2.0, `initialize` version negotiation, HTTP token (Bearer header or `/mcp/<token>` path), session and Origin checks |
| ② Tool call | `tools.py`, `search.py` | 14 lookup tools and the OpenAI-style `search` and `fetch` |
| ③ Read-only access | `cases.py` | Resolves the case folder, opens DBs with `mode=ro` and `query_only`, accepts a single SELECT only |
| Source trace | engine `analysis/trace.py` | `trace_record` follows an analysis row to the Common `source_record` and the Evidence file |

## Screenshots

| 1. Claude Code answer | 2. Claude Code tool calls | 3. Codex CLI run | 4. ChatGPT question |
| :---: | :---: | :---: | :---: |
| <img width="1470" src="../../../../docs/png/mcp/ClaudeCode답화면.png" alt="Claude Code answer" /> | <img width="1470" src="../../../../docs/png/mcp/ClaudeCode도구호출화면.png" alt="Claude Code tool calls" /> | <img width="1470" src="../../../../docs/png/mcp/Codex실행화면.png" alt="Codex CLI run" /> | <img width="1470" src="../../../../docs/png/mcp/ChatGPT사건개요질문화면.jpg" alt="ChatGPT question" /> |

| 5. ChatGPT sessions per source | 6. ChatGPT summary | 7. ChatGPT search and fetch | 8. ChatGPT verdict evidence |
| :---: | :---: | :---: | :---: |
| <img width="1470" src="../../../../docs/png/mcp/ChatGPT회차화면.jpg" alt="ChatGPT sessions per source" /> | <img width="1470" src="../../../../docs/png/mcp/ChatGPT요약화면.jpg" alt="ChatGPT summary" /> | <img width="1470" src="../../../../docs/png/mcp/ChatGPT검색질문화면.jpg" alt="ChatGPT search and fetch" /> | <img width="1470" src="../../../../docs/png/mcp/ChatGPT근거화면.jpg" alt="ChatGPT verdict evidence" /> |

The screens are questions asked about a Potensic ATOM 2 case (`CERBERUS_20261201_183801_84262fc5`). The Codex screen starts at the question; the run header lines that show the working folder were left out.

## How to Run

### 1. Prepare the engine environment

Create the engine environment of spec 2.3.1 (CPython 3.14, uv). The server uses the standard library only, so nothing else is installed.

```powershell
uv sync --frozen --project engine
```

In the commands below, `<python>` is the absolute path of `engine/.venv/Scripts/python.exe` and `<case>` is an analysis folder made by DAFT (the folder with `desktop-result.json`). Pass `--cases-root <folder>` instead of `--case` to register every case under a folder.

### 2. Check that the server starts

```powershell
# stdio: it waits for input; that is the expected state (Ctrl+C to stop)
& "<python>" -m cerberus_engine.mcp --case "<case>"

# Streamable HTTP: http://127.0.0.1:8722/mcp
$env:CERBERUS_MCP_TOKEN = "<any long string>"
& "<python>" -m cerberus_engine.mcp --transport http --case "<case>"
```

Clients that connect over stdio (Claude Code, Claude Desktop, Codex CLI) start the server themselves, so the stdio run is only a check. The HTTP server is for the HTTP connections of Codex and Claude Code, and for ChatGPT.

### 3. Connect an AI client

#### Claude Code

```powershell
claude mcp add cerberus --scope user -- "<python>" -m cerberus_engine.mcp --case "<case>"
```

1. In Claude Code, type `/mcp` and check that `cerberus` is connected.
2. Ask about the case.

To use the HTTP server, register it as below. Without `--scope user` it is registered for the current folder only.

```powershell
claude mcp add --scope user --transport http cerberus-http http://127.0.0.1:8722/mcp --header "Authorization: Bearer <token>"
```

#### Claude Desktop

Add the following to `%APPDATA%\Claude\claude_desktop_config.json` and restart the app.

```json
{
  "mcpServers": {
    "cerberus": {
      "command": "<python>",
      "args": ["-m", "cerberus_engine.mcp", "--case", "<case>"]
    }
  }
}
```

#### Codex CLI

```powershell
codex login
codex mcp add cerberus -- "<python>" -m cerberus_engine.mcp --case "<case>"
codex mcp list
codex exec "Use only the cerberus MCP tools. Check the sessions per source in the case overview."
```

To use the HTTP server, register it with `codex mcp add cerberus-http --url http://127.0.0.1:8722/mcp --bearer-token-env-var CERBERUS_MCP_TOKEN`.

#### ChatGPT

ChatGPT accepts only a server at a public HTTPS address, so the local HTTP server is exposed through a tunnel.

1. Start the HTTP server with a token, as in step 2.
2. Open a tunnel: `cloudflared tunnel --url http://127.0.0.1:8722`
3. In ChatGPT, open Plugins → Add → Add custom MCP server. Set the server URL to `https://<tunnel address>/mcp/<token>`, authentication to none, accept the risk notice and create it.
4. In a new chat, pick the connector from the + menu and ask. The first use asks once to connect it.
5. Close the tunnel and the server when you are done.

While the tunnel is open, anyone with the address and token can read the case results. The results (masked identifiers and original paths included) are sent to OpenAI, so check that the case may leave your environment before using it.

#### OpenAI Responses API

Add this entry to `tools`. The `authorization` value reaches the server as an `Authorization: Bearer` header.

```json
{"type": "mcp", "server_label": "cerberus", "server_url": "https://<tunnel address>/mcp",
 "authorization": "<token>", "require_approval": "never"}
```

### 4. Example questions

| Purpose | Question |
| --- | --- |
| Case overview | Use the case overview to tell me the sessions per source and how many actions have an undetermined execute verdict. |
| Source trace | Follow one of those actions' evidence record_id with trace_record to the location in the original file. |
| Search | Search cam_msg_0x68 with the search tool, read one action with fetch, and tell me its request verdict, execute verdict and evidence record_ids. |

## Tools

| Tool | What it returns |
| --- | --- |
| `list_cases`, `open_case` | Registered cases; register a case folder |
| `case_overview` | Analysis run, sessions and time span per source, aircraft model, event counts by kind, verdict distribution, session links, Evidence inputs |
| `list_sessions`, `get_session` | Session list; one session's boundary records, link evidence, actions, track summary and assessments |
| `query_events` | Event records, filtered by session, kind, source, action, UTC range or text |
| `list_actions`, `get_action` | Request and execute verdicts of actions, with the evidence and per-step records |
| `get_track` | Track points of a session, keeping segments and break reasons |
| `list_identities` | Identifiers grouped by hash (masked values) |
| `list_assessments` | Assessments, the conditions that block a conclusion, and the observations behind them |
| `trace_record` | Follows one analysis row to the Common `source_record` and the Evidence file (original path, SHA-256, position in the file) |
| `describe_schema`, `run_sql` | Tables and columns; one SELECT statement (30 s, 1000 rows) |
| `search`, `fetch` | OpenAI-style search and the content of one result |

## Reading the Results

The server sends these rules to the AI client in the first paragraph of the `initialize` instructions.

- All times are UTC (ISO 8601). A record without UTC has only relative clock values (`rel_s`, `rel_clock`); they are not converted to UTC or subtracted from another clock.
- Sessions are counted per source (aircraft, Android, iOS), so they are not added up into a number of flights. Two sessions are the same flight only when their session link is `linked`.
- `undetermined` and `insufficient` mean the evidence is not enough, not that the event did not happen.
- The first and last track points are not takeoff and landing points.
- Identifiers are masked values and are not taken to be a person. null means not established.
- A conclusion cites its evidence record numbers (record_id).

## Tests

```powershell
engine/.venv/Scripts/python.exe -m unittest engine/tests/unit/test_mcp_server.py -v
```

All options, the HTTP response rules, how values are shown and the verification record are in [docs/mcp-server.md](../../../../docs/mcp-server.md) (Korean).
