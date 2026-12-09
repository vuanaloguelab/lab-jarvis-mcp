# PostgREST MCP server

A Gradio app that exposes the Postgres database (via PostgREST) as **MCP tools**
for agents like Reachy: `list_tables`, `list_rows`, `get_row`, `insert_row`,
`update_row`, `delete_row` (+ `preview_table` and `check_connection`).

## Why it runs locally (not as an HF Space)

- HF's standard MCP endpoint only exists on **Gradio Spaces**, which this account
  can't host yet: ZeroGPU requires the account to be 30+ days old, and
  `cpu-basic` requires a paid PRO plan.
- Even hosted, HF's datacenter can't reach the Tailscale network, so the DB
  would have to be exposed to the public internet (`tailscale funnel`) — a
  security risk while the PostgREST anonymous role has write access.
- Running on a tailnet machine keeps the DB private **and** reachable.

## Run

```bash
cd ~/postgrest-mcp
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt

# bind to this machine's Tailscale IP so only tailnet devices can connect:
HOST=$(ipconfig getifaddr utun4) .venv/bin/python app.py
# (or a fixed IP, e.g. HOST=100.90.225.84)
```

The PostgREST URL comes from the `POSTGREST_URL` env var and defaults to
`https://desktop-d7ungo1.tail30fcd7.ts.net` (Tailscale Serve on the DB PC).

## Connect an MCP client (Reachy)

> ⚠️ This path is NOT what production uses. Reachy Mini's `tool-spaces` client
> hard-requires HF Gradio Space URLs (`https://*.hf.space/gradio_api/mcp/`), so
> a local MCP server cannot be added through it. The live integration is the
> native external-tools module below.

Add as a custom MCP server (not an HF Space):

- **SSE:** `http://100.90.225.84:7860/gradio_api/mcp/sse`
- **Streamable HTTP:** `http://100.90.225.84:7860/gradio_api/mcp/`

If the client requires HTTPS, run Tailscale Serve on this machine too
(`tailscale serve --bg 7860` in the Tailscale app's CLI) and use
`https://<this-machine>.<tailnet>.ts.net/gradio_api/mcp/sse`.

The web UI at `http://<host>:7860` has a status tab and a manual-test tab
for trying each tool by hand.

## Reachy native integration (the live one)

`reachy/postgrest_db.py` — 6 Tool classes loaded **in-process** by the Reachy
Mini conversation app (`AUTOLOAD_EXTERNAL_TOOLS`). Reachy calls them directly;
no MCP hop, no local server needed. Tools: `db_list_tables`, `db_list_rows`,
`db_get_row`, `db_insert_row`, `db_update_row`, `db_delete_row`.

Install (on the Reachy Mac):

```bash
cp reachy/postgrest_db.py \
  ~/Library/Application\ Support/com.pollen-robotics.reachy-mini/external_tools/
```

Append to `~/Library/Application Support/com.pollen-robotics.reachy-mini/.env`:

```
REACHY_MINI_EXTERNAL_TOOLS_DIRECTORY=/Users/<you>/Library/Application Support/com.pollen-robotics.reachy-mini/external_tools
AUTOLOAD_EXTERNAL_TOOLS=true
POSTGREST_URL=https://<db-pc>.<tailnet>.ts.net
```

Then restart the app:

```bash
curl -X POST http://127.0.0.1:8000/api/apps/restart-current-app \
  -H 'Content-Type: application/json' -d '{}'
```

Verify in `~/Library/Logs/com.pollen-robotics.reachy-mini/Reachy Mini Control.log`:
`✓ Loaded external tool: postgrest_db`.

DB conventions the tool teaches the model: projects have a 3-letter `key`
(e.g. `LAB`); todo keys like `LAB-4` are a computed field (project key +
`number`) — filterable/selectable but absent from `select=*` and inserts.
Todo `status` values: `todo`, `doing`, `done`. Updates/deletes resolve the
named value (id or key) to exactly one row, refuse ambiguous matches, then
mutate by the numeric id.

## MCP tools

| Tool | What it does |
|---|---|
| `list_tables` | Tables/views exposed by PostgREST |
| `list_rows(table, limit, order_by)` | Read rows (JSON string), newest first via `order_by="id.desc"` |
| `get_row(table, primary_key_value, primary_key_column)` | Fetch one row by id |
| `insert_row(table, values)` | Insert; `values` is a JSON string like `'{"title": "hi", "project_id": 3}'` |
| `update_row(table, primary_key_value, changes, primary_key_column)` | Patch one row |
| `delete_row(table, primary_key_value, primary_key_column)` | Delete one row |
| `preview_table(table)` | Newest 100 rows (also powers the UI preview) |
| `check_connection(url)` | Verify PostgREST reachability / switch base URL |

All tools return JSON strings so agents can parse them reliably.

## Install notes (Intel Mac)

`gradio[mcp]` pulls `pyjwt[crypto]` → `cryptography`, whose newest versions no
longer ship macOS x86_64 wheels, so pip falls back to a Rust source build that
fails. `requirements.txt` therefore pins `cryptography==44.0.3`, the last line
with Intel-Mac wheels. On Apple Silicon you can drop the pin.

## Deploying to HF later (when the account is eligible)

Once the account is 30+ days old, this same `app.py` can become a ZeroGPU
Gradio Space and get the standard HF MCP endpoint — **but** the Space would
need `tailscale funnel` on the PostgREST PC to reach the DB, so lock the
anonymous role to read-only first. ZeroGPU also requires at least one
`@spaces.GPU` decorated function (a no-op is fine).
