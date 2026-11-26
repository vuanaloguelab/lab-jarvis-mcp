# Session notes — PostgREST / Reachy integration (2026-11-25 → 26)

Chronological log of everything built, changed, tested, and fixed this session,
across three artifacts: the HF Space demo, the local MCP server, and the live
Reachy tool integration.

## 0. Kickoff

- Made `curl https://huggingface.co/new-space/agents.md` work — it returns HF's
  instructions for building Spaces (install `hf` CLI, use the `huggingface-spaces`
  skill from `github.com/huggingface/skills`).
- HF account check (`whoami-v2`): user `analoguelab`, **free tier**
  (`isPro: false`, `canPay: false`) — gates which Space types can be hosted.
- `hf` CLI install failed: system python is 3.9 (installer needs 3.10+), and
  `~/.local/bin/python3.12` is PEP-668 externally-managed → used the HF REST API
  + git directly instead.

## 1. Hugging Face Space — `analoguelab/postgrest-crud-demo`

**Built:** a browser-side CRUD demo for the Postgres DB, as a **static Space**
(single `index.html`, no build step, no framework).

**Key facts discovered:**
- PostgREST 16.6 on the DB PC: `http://100.102.90.42:3000` (tailnet IP) and
  `https://desktop-d7ungo1.tail30fcd7.ts.net` (Tailscale Serve already active,
  HTTPS, valid cert).
- CORS fully open (`Access-Control-Allow-Origin: *`, preflight allows
  GET/POST/PATCH/PUT/DELETE/OPTIONS/HEAD with `content-type` + `prefer` headers)
  → browser calls work from any tailnet device.
- Anonymous role has full CRUD (verified live with a create→edit→delete roundtrip;
  scratch rows cleaned up).

**Decisions (user-confirmed):**
- **Static SDK** — Gradio/Docker compute Spaces are gated behind paid plans on
  this account; static is free forever.
- **Private Space** — after the auto-mode classifier blocked the first public
  push (the code embeds the tailnet hostname), the user chose private.
- **Pre-filled API URL** (`DEFAULT_BASE` in index.html) — works on first open;
  user chose to keep it. Remove it if the Space is ever made public.

**Features:** auto schema discovery from PostgREST's OpenAPI (`<pk/>`/`<fk/>`
markers), sortable browse, dynamic create/edit forms, FK dropdowns, delete with
confirm, and a "last request" panel showing the exact curl for every action.

**Problems solved:**
- `git push` rejected: HF seeds new Spaces with a template commit
  (`README.md`, `index.html`, `style.css`, `.gitattributes`) → rebased onto it,
  kept my files (`git checkout --theirs` during rebase), removed template
  `style.css`, kept `.gitattributes`.
- Sort-column reset when switching tables.
- Private Space: the status API and `hf.space` subdomain need auth; anonymous
  subdomain requests return 404 (gateway hides existence).

## 2. Local MCP server — `~/postgrest-mcp/`

**Built:** Gradio 6 app (`app.py`) exposing the DB as MCP tools, bound to this
Mac's tailnet IP `100.90.225.84:7860` (utun4) so only tailnet devices can reach
it. Web UI + 8 tools: `list_tables`, `list_rows`, `get_row`, `insert_row`,
`update_row`, `delete_row`, `preview_table`, `check_connection`.

**Why local, not an HF Space:** Reachy's error "Space is not a Gradio Space and
cannot expose the standard MCP endpoint" revealed two hard blockers:
- HF's standard MCP endpoint is Gradio-only, and ZeroGPU creation was refused —
  "Your account must be at least 30 days old to host ZeroGPU Spaces for free".
- HF's datacenter can't reach the tailnet (verified via public-internet fetch:
  `r.jina.ai` can't resolve/route either URL), so a hosted app would need
  `tailscale funnel` = public DB exposure. Rejected.

**Problems solved (each verified by test):**
1. `gradio[mcp]` build failure — `pyjwt[crypto]` → `cryptography` 50.x has no
   macOS x86_64 wheels → Rust source build fails on missing OpenSSL dir.
   **Fix:** pin `cryptography==44.0.3` (last line with Intel-Mac wheels) in
   `requirements.txt`.
2. MCP endpoints 404 at `/mcp` and `/mcp/sse` — Gradio 6 moved them to
   **`/gradio_api/mcp/`** (streamable HTTP) and **`/gradio_api/mcp/sse`** (SSE).
3. `tools/list` exposed only the UI's event handlers (`_apply_base`, `_lambda_`,
   `_load_table`) — **Gradio only registers event handlers as MCP tools**, so
   every tool function had to be wired to a component (the "manual test" tab).
4. Tool results came back as Python reprs (single quotes) — core tools now
   **return JSON strings** so agents can parse them.
5. Verified with a full MCP-protocol test (`/tmp/mcp_test.py`): initialize →
   tools/list → insert project → insert todo → update → get → delete, all
   against the real DB with cleanup.

## 3. Reachy integration (the live one)

**Investigation:** Reachy Mini Control + `reachy_mini_conversation_app` run on
this Mac (app support dir
`~/Library/Application Support/com.pollen-robotics.reachy-mini/`). Its MCP
client (`tool-spaces add`) is **hard-locked to HF Gradio Spaces** —
`validate_space_mcp_url` requires `https://*.hf.space/gradio_api/mcp/` — so
neither the static Space nor a local MCP URL can be added. The 4 MCPs the user
sees (search/time/weather/knowledge) are `PREINSTALLED_TOOL_SPACE_SPECS`
bundled into the app, not a config file on disk.

**Solution — the app's supported external-tools mechanism:**
- Created `external_tools/postgrest_db.py` (6 `Tool` subclasses:
  `db_list_tables`, `db_list_rows`, `db_get_row`, `db_insert_row`,
  `db_update_row`, `db_delete_row`) following the builtin tool interface
  (`name`, `description`, `parameters_schema`, `async __call__`).
- Created `.env` in the app support dir:
  `REACHY_MINI_EXTERNAL_TOOLS_DIRECTORY=…/external_tools`,
  `AUTOLOAD_EXTERNAL_TOOLS=true`, `POSTGREST_URL=https://desktop-d7ungo1.tail30fcd7.ts.net`
  — config.py finds it via `find_dotenv(usecwd=True)` at import (app cwd =
  app support dir), and these two vars are **not** refreshed later, so the
  `.env` location matters.
- Restarted the app via the daemon API:
  `POST http://127.0.0.1:8000/api/apps/restart-current-app`.
- Verified in `~/Library/Logs/com.pollen-robotics.reachy-mini/Reachy Mini Control.log`:
  `AUTOLOAD_EXTERNAL_TOOLS enabled: added 1 external tool(s): ['postgrest_db']`
  → `✓ Loaded external tool: postgrest_db` (tool count 21 → 22).

**Problems solved:**
- DELETE returned empty body → `_request` now always sends
  `Prefer: return=representation` for POST/PATCH/DELETE.
- `ps eww` on macOS shows only the launch-time environment, not `load_dotenv`
  mutations — a misleading verification method; the app log is authoritative.

## 4. Key-vs-id convention (user-reported confusion)

**Goal:** when the user says "delete project KEY" or "move KEY-1 to in progress",
the model must match the `key`, not the numeric id.

**Facts discovered (tested live):**
- `projects.key` is a real column (3 letters: `LAB`, `ANA`, `DIS`, `KIO`),
  auto-generated from the name's first letters.
- Todo "key" (`LAB-4`) is a **computed field** = project key + `-` + `number`:
  selectable (`select=*,key`) and filterable (`key=eq.LAB-4`), but absent from
  `select=*` and insert representations; tables without a key column (e.g.
  `people`) error on `select=*,key`.
- Todo `status` values: `todo`, `doing`, `done` → "in progress" = **`doing`**.

**Changes to `postgrest_db.py`:**
- All descriptions now teach the key convention with concrete examples.
- `db_list_rows` gained a `filter` parameter (`key=eq.LAB-4`, `status=eq.todo`…)
  and rows include their key where available (with `select=*` fallback).
- `db_insert_row` returns the computed key for new todos (project key + number).
- `db_update_row`/`db_delete_row` resolve the named value (id or key) to exactly
  one row first — refusing ambiguous matches — then **mutate by the numeric id**.
- Restarted the app; verified with a full key-flow test against the real DB
  (create project → todo gets computed key → move by key to `doing` → filter by
  key → delete by key; scratch rows cleaned).

## 5. Cross-cutting test log

All tests were run against the **real database**; every scratch row was deleted
afterward (verified with follow-up GETs).

| Test | Result |
|---|---|
| PostgREST CRUD roundtrip (projects+todos) over HTTP | ✅ |
| CORS preflight (PATCH, content-type, prefer) | ✅ |
| HTTPS Tailscale Serve serving PostgREST | ✅ |
| Public-internet reachability (r.jina.ai) | ❌ by design (tailnet-only) |
| Static Space deploy (stage RUNNING, files served) | ✅ |
| MCP protocol roundtrip (8 tools, all verbs) | ✅ |
| MCP write roundtrip via JSON-RPC | ✅ |
| Reachy external-tool load (daemon log) | ✅ |
| Key-convention flow (computed key, filter, fallback) | ✅ |
| DB cleanliness after all tests | ✅ (rows 10–17, 33–40 range spot-checked) |

## 6. Security decisions (all user-confirmed)

- Space is **private**; DB stays **tailnet-only** — no funnel, no public
  exposure (anon role has unauthenticated read/write).
- HF token used only in-memory (askpass helper for git push, Bearer headers
  for API calls) — never written to disk, git config, or committed files.
- MCP server binds the tailnet IP only; Reachy tools run in-process on the
  tailnet — nothing listens on LAN/public interfaces.

## 7. Documentation created

- `~/postgrest-mcp/README.md` — run instructions, Reachy URLs, install notes.
- `~/postgrest-mcp/CLAUDE.md` — architecture gotchas, commands, DB facts for
  future Claude Code sessions.
- This file.
