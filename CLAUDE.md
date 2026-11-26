# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A Gradio 6 app that exposes a Postgres database as MCP tools. The DB lives on a
different PC and is served by PostgREST 16.6 at `https://desktop-d7ungo1.tail30fcd7.ts.net`
(Tailscale Serve; tailnet-only, CORS `*`, anonymous role has full CRUD). This Mac's
tailnet IP is `100.90.225.84` (interface `utun4`).

Built because Reachy Mini's own MCP client (`reachy-mini-conversation-app tool-spaces
add`) only accepts HF Gradio Spaces (`https://*.hf.space/gradio_api/mcp/`), which the
HF account can't host yet (<30 days old → no ZeroGPU; cpu-basic needs PRO). Reachy is
integrated through external tools instead (see "Related artifacts"); this repo is the
standalone MCP server plus its test harness.

## Commands

```bash
# venv — Python 3.12 required (system python3 is 3.9; ~/.local/bin/python3.12 is PEP-668 locked)
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
# keep cryptography==44.0.3 pinned on Intel Macs: newer versions have no macOS x86_64
# wheels, so pip falls back to a Rust source build that fails (came in via gradio[mcp] → pyjwt[crypto])

# run — bind to the tailnet interface so only tailnet devices can reach it
HOST=$(ipconfig getifaddr utun4) .venv/bin/python app.py   # or HOST=100.90.225.84
# web UI: http://<host>:7860
# MCP streamable HTTP: http://<host>:7860/gradio_api/mcp/
# MCP SSE:             http://<host>:7860/gradio_api/mcp/sse

# syntax check only — there is no test suite
python3.12 -m py_compile app.py

# smoke-test the MCP endpoint (JSON-RPC over streamable HTTP; stateless, no session needed)
curl -X POST http://100.90.225.84:7860/gradio_api/mcp/ \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'
# write-path roundtrip lives in /tmp/mcp_test.py when present (creates and deletes scratch rows)
```

## Architecture

Single file `app.py` (deps: gradio, httpx); `README.md` documents the user-facing
setup and the Reachy connection URLs.

**The one non-obvious fact: Gradio only registers *event handlers* as MCP tools.**
Top-level functions are invisible to `tools/list`. Every tool function must be wired
to a component via `.click(...)` / `.submit(...)` — that's why the "MCP tools (manual
test)" tab exists: its buttons exist mainly to register the handlers. A handler's
docstring + type hints become the MCP tool description + input schema.

Tool result conventions:

- Core tools return **JSON strings** — otherwise Gradio serializes results as Python
  reprs (single quotes), which agents parse poorly.
- `preview_table` returns `list[dict]` (it feeds a `gr.Dataframe`; repr output is
  acceptable for that one).
- Errors raise `ValueError` with the PostgREST message; MCP clients surface it as an
  error result.

State/plumbing:

- `state` dict: base URL + cached `httpx.Client` + cached OpenAPI spec.
  `set_base_url` / `check_connection` must close the client and clear the spec cache
  *before* switching the base, or the next call uses the old host.
- PK detection parses PostgREST's OpenAPI column descriptions for `<pk/>`; FK dropdowns
  parse `<fk table='...' column='...'/>`.
- Writes send `Prefer: return=representation`; DELETE without it returns 204/empty and
  breaks response parsing.

Gradio 6 endpoint paths differ from the older docs: MCP lives under `/gradio_api/mcp/`
(streamable HTTP) and `/gradio_api/mcp/sse` — not `/mcp` or `/mcp/sse`.

## Database facts (took investigation — don't re-derive)

- Tables: `projects`, `todos`, `people`, `todo_assignees`. Schema changes happen on
  the DB PC (tables appear/disappear); the tools discover dynamically from the
  OpenAPI spec.
- `projects.key` is a real column (3 letters, e.g. `LAB`, auto-generated from the
  name's first letters). Todo "key" (e.g. `LAB-4`) is a **computed field** = project
  key + `-` + `number`: selectable (`select=*,key`) and filterable (`key=eq.LAB-4`),
  but absent from `select=*` and insert representations — and tables without a key
  column (e.g. `people`) error on `select=*,key`, so code needs a fallback.
- Todo `status` values: `todo`, `doing`, `done` ("in progress" = `doing`).
- Users name rows by **key**, not id ("delete project LAB", "move LAB-4 to doing") —
  tool descriptions must keep teaching this; update/delete resolve the key first,
  then mutate by the numeric id, refusing ambiguous matches.
- DB is reachable only from the tailnet. Never expose it publicly (no
  `tailscale funnel`) without locking the anonymous role down.

## Related artifacts (same system, other directories)

- **Reachy integration** (the live one): `~/Library/Application Support/com.pollen-robotics.reachy-mini/external_tools/postgrest_db.py` —
  6 Tool classes loaded by `reachy_mini_conversation_app` via
  `REACHY_MINI_EXTERNAL_TOOLS_DIRECTORY` + `AUTOLOAD_EXTERNAL_TOOLS=true` in the
  `.env` in that same dir. Restart the app with
  `POST http://127.0.0.1:8000/api/apps/restart-current-app`; logs at
  `~/Library/Logs/com.pollen-robotics.reachy-mini/Reachy Mini Control.log`.
  Keep its tool descriptions/behavior in sync with this repo's conventions.
- **HF Space demo** (human-facing UI): `~/postgrest-crud-demo` — private static Space
  `analoguelab/postgrest-crud-demo`; browser-side CRUD against the same PostgREST.
  Remove `DEFAULT_BASE` from index.html before ever making it public.
