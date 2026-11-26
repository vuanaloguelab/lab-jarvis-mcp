"""PostgREST MCP server.

Exposes the Postgres database (served by PostgREST) as MCP tools, so an agent
such as Reachy can read, insert, update and delete rows through plain HTTP.

In Gradio, every event-handler function bound to a component becomes an MCP
tool; its docstring and type hints become the tool description and schema.
That is why each function below is wired into the "MCP tools" tab.
"""

import json
import os
from urllib.parse import quote

import gradio as gr
import httpx

DEFAULT_BASE = "https://desktop-d7ungo1.tail30fcd7.ts.net"

state = {
    "base": os.environ.get("POSTGREST_URL", DEFAULT_BASE).rstrip("/"),
    "client": None,
    "spec": None,
}


def client() -> httpx.Client:
    if state["client"] is None:
        state["client"] = httpx.Client(
            base_url=state["base"],
            timeout=25.0,
            headers={"Content-Type": "application/json"},
        )
    return state["client"]


def spec() -> dict:
    """Cached OpenAPI spec of the PostgREST endpoint (fetched once)."""
    if state["spec"] is None:
        r = client().get("/")
        if r.status_code >= 400:
            raise ValueError(f"PostgREST {r.status_code}: {r.text[:200]}")
        state["spec"] = r.json()
    return state["spec"]


def _parse_json(text: str):
    if not isinstance(text, str):
        raise ValueError("payload must be a JSON string, e.g. '{\"title\": \"hi\"}'")
    try:
        val = json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(f"invalid JSON payload: {e}")
    if not isinstance(val, dict):
        raise ValueError("payload must be a JSON object (dict) of column -> value")
    return val


def _pk_column(table: str) -> str:
    tables = spec().get("definitions", {})
    if table not in tables:
        raise ValueError(f"unknown table {table!r} — available: {list_tables()}")
    props = tables[table].get("properties", {})
    for name, meta in props.items():
        if "<pk/>" in (meta.get("description") or ""):
            return name
    if "id" in props:
        return "id"
    return next(iter(props))


def _req(method: str, path: str, body=None, prefer_representation=False):
    headers = {"Prefer": "return=representation"} if prefer_representation else None
    try:
        r = client().request(method, path, json=body, headers=headers)
    except httpx.HTTPError as e:
        raise ValueError(
            f"cannot reach PostgREST at {state['base']} ({type(e).__name__}). "
            "Is this machine on the Tailscale network?"
        )
    if r.status_code >= 400:
        try:
            msg = r.json().get("message") or r.json().get("details") or r.text
        except Exception:
            msg = r.text
        raise ValueError(f"PostgREST {r.status_code}: {msg}")
    return r


# ---------------------------------------------------------------------------
# MCP tools — one function each; docstrings are the tool descriptions.
# ---------------------------------------------------------------------------

def list_tables() -> list[str]:
    """List all tables and views exposed by PostgREST (e.g. projects, todos). Returns a JSON array string."""
    defs = spec().get("definitions", {})
    return json.dumps(sorted(
        k for k, v in defs.items()
        if isinstance(v, dict) and v.get("type") == "object" and "properties" in v
    ))


def list_rows(table: str, limit: int = 50, order_by: str = "") -> list[dict]:
    """Read rows from a table or view.

    Args:
        table: table name, see list_tables()
        limit: maximum number of rows (1-1000, default 50)
        order_by: sort column and direction, e.g. "id.desc" (newest first) or "created_at.asc"
    Returns a JSON array string of row objects.
    """
    limit = max(1, min(int(limit), 1000))
    path = f"/{table}?select=*&limit={limit}"
    if order_by:
        path += f"&order={order_by}"
    return json.dumps(_req("GET", path).json(), ensure_ascii=False)


def get_row(table: str, primary_key_value: str, primary_key_column: str = "") -> dict:
    """Read a single row by its primary key value (usually the id).

    Args:
        table: table name
        primary_key_value: the id (or other key) of the row to fetch
        primary_key_column: leave empty to auto-detect (normally "id")
    """
    pk = primary_key_column or _pk_column(table)
    rows = _req("GET", f"/{table}?{pk}=eq.{quote(str(primary_key_value), safe='')}").json()
    if not rows:
        raise ValueError(f"no row in {table!r} with {pk} = {primary_key_value!r}")
    return json.dumps(rows[0], ensure_ascii=False)


def insert_row(table: str, values: str) -> dict:
    """Insert a new row into a table.

    Args:
        table: table name
        values: JSON object string of column names to values, e.g.
            '{"title": "water the plants", "project_id": 3}'
            Omitted columns get their database defaults.
    Returns the created row as a JSON object string.
    """
    r = _req("POST", f"/{table}", _parse_json(values), prefer_representation=True)
    return json.dumps((r.json() or [None])[0], ensure_ascii=False)


def update_row(
    table: str, primary_key_value: str, changes: str, primary_key_column: str = ""
) -> dict:
    """Update one existing row.

    Args:
        table: table name
        primary_key_value: the id (or other key) of the row to update
        changes: JSON object string of the columns to modify, e.g. '{"status": "done"}'
        primary_key_column: leave empty to auto-detect (normally "id")
    Returns the updated row as a JSON object string.
    """
    pk = primary_key_column or _pk_column(table)
    path = f"/{table}?{pk}=eq.{quote(str(primary_key_value), safe='')}"
    r = _req("PATCH", path, _parse_json(changes), prefer_representation=True)
    return json.dumps((r.json() or [None])[0], ensure_ascii=False)


def delete_row(table: str, primary_key_value: str, primary_key_column: str = "") -> dict:
    """Delete one row, identified by its primary key value (usually the id).

    Returns the deleted row as a JSON object string. This cannot be undone.
    """
    pk = primary_key_column or _pk_column(table)
    path = f"/{table}?{pk}=eq.{quote(str(primary_key_value), safe='')}"
    r = _req("DELETE", path, prefer_representation=True)
    return json.dumps((r.json() or [None])[0], ensure_ascii=False)


def set_base_url(url: str) -> str:
    """Change the PostgREST base URL the other tools talk to.

    Args:
        url: full PostgREST URL, e.g. https://desktop-d7ungo1.tail30fcd7.ts.net
    Normally not needed — the default already points at the database PC.
    """
    state["base"] = (url or "").rstrip("/")
    if state["client"] is not None:
        state["client"].close()
        state["client"] = None
    state["spec"] = None
    return f"connected to {state['base']} — tables: {', '.join(list_tables())}"


def preview_table(table: str) -> list[dict]:
    """Preview the newest 100 rows of a table (same data as list_rows, newest first)."""
    return list_rows(table, limit=100, order_by=_pk_column(table) + ".desc")


# ---------------------------------------------------------------------------
# Web UI: status tab + a manual test tab that wires every function above as an
# event handler (which is what registers them as MCP tools).
# ---------------------------------------------------------------------------

def check_connection(url: str = "") -> str:
    """Check that PostgREST is reachable and list its tables.

    Args:
        url: optional PostgREST base URL to test (empty = current one)
    """
    target = (url or "").rstrip("/") or state["base"]
    prev = state["base"]
    if state["client"] is not None:
        state["client"].close()
        state["client"] = None
    state["spec"] = None
    state["base"] = target
    try:
        return f"connected to {target} — tables: {', '.join(list_tables())}"
    except Exception as e:
        state["base"] = prev
        state["spec"] = None
        return f"connection failed: {e}"


with gr.Blocks(title="PostgREST MCP server") as demo:
    gr.Markdown(
        "# 🐘 PostgREST MCP server\n"
        "Read/write the Postgres DB via PostgREST. Reachy consumes this app through "
        "its MCP endpoint; this page is a status check and a manual test panel."
    )

    with gr.Tab("Status"):
        base = gr.Textbox(label="PostgREST base URL", value=state["base"])
        status = gr.Markdown(check_connection())
        base.submit(check_connection, base, status)
        with gr.Row():
            tsel = gr.Dropdown(label="Table", choices=list_tables(), interactive=True)
            load_btn = gr.Button("Load rows")
        out = gr.Dataframe(label="Rows (read-only preview)", interactive=False)
        load_btn.click(preview_table, tsel, out)

    with gr.Tab("MCP tools (manual test)"):
        gr.Markdown("Each button calls one MCP tool — useful for trying them by hand.")
        with gr.Row():
            b1 = gr.Button("list_tables")
            o1 = gr.Code(label="output", language="json")
        b1.click(list_tables, None, o1)

        with gr.Row():
            b2 = gr.Button("list_rows")
            i2t = gr.Textbox(label="table", value="todos")
            i2l = gr.Number(label="limit", value=5)
            i2o = gr.Textbox(label="order_by", value="id.desc")
            o2 = gr.Code(label="output", language="json")
        b2.click(list_rows, [i2t, i2l, i2o], o2)

        with gr.Row():
            b3 = gr.Button("get_row")
            i3t = gr.Textbox(label="table", value="todos")
            i3v = gr.Textbox(label="primary_key_value", value="1")
            i3c = gr.Textbox(label="primary_key_column", value="")
            o3 = gr.Code(label="output", language="json")
        b3.click(get_row, [i3t, i3v, i3c], o3)

        with gr.Row():
            b4 = gr.Button("insert_row")
            i4t = gr.Textbox(label="table", value="todos")
            i4v = gr.Textbox(label="values (JSON)", value='{"title": "test row", "project_id": 1}')
            o4 = gr.Code(label="output", language="json")
        b4.click(insert_row, [i4t, i4v], o4)

        with gr.Row():
            b5 = gr.Button("update_row")
            i5t = gr.Textbox(label="table", value="todos")
            i5v = gr.Textbox(label="primary_key_value", value="1")
            i5c = gr.Textbox(label="changes (JSON)", value='{"status": "done"}')
            i5k = gr.Textbox(label="primary_key_column", value="")
            o5 = gr.Code(label="output", language="json")
        b5.click(update_row, [i5t, i5v, i5c, i5k], o5)

        with gr.Row():
            b6 = gr.Button("delete_row")
            i6t = gr.Textbox(label="table", value="todos")
            i6v = gr.Textbox(label="primary_key_value", value="1")
            i6c = gr.Textbox(label="primary_key_column", value="")
            o6 = gr.Code(label="output", language="json")
        b6.click(delete_row, [i6t, i6v, i6c], o6)


if __name__ == "__main__":
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "7860"))
    print(f"PostgREST base: {state['base']}")
    print(f"Listening on {host}:{port}")
    print(f"MCP endpoints: http://{host}:{port}/gradio_api/mcp (streamable HTTP)")
    print(f"               http://{host}:{port}/gradio_api/mcp/sse (SSE)")
    demo.launch(mcp_server=True, server_name=host, server_port=port, quiet=True)
