"""External tools for the Reachy Mini conversation app: database access.

Reads and writes the Postgres database through its PostgREST API, so the
robot can check, create, update and delete rows in `projects` and `todos`.
Loaded via REACHY_MINI_EXTERNAL_TOOLS_DIRECTORY; every Tool subclass below
becomes a tool the model can call.

KEY CONVENTION taught to the model through the tool descriptions:
- every project has a short KEY column (e.g. 'LAB', 'ANA', 'DIS');
- every todo has a derived key like 'LAB-4' (project key + '-' + number).
When the user refers to a row by KEY — "delete project LAB", "move LAB-4 to
doing" — they mean the key, NOT the numeric id. Lookups, filters, updates
and deletes all accept the key through primary_key_column='key'.
"""

import json
import os
from typing import Any
from urllib.parse import quote

import httpx

from reachy_mini_conversation_app.tools.core_tools import Tool, ToolDependencies

BASE_URL = os.environ.get(
    "POSTGREST_URL", "https://desktop-d7ungo1.tail30fcd7.ts.net"
).rstrip("/")

_spec_cache: dict | None = None


# ---------------------------------------------------------------------------
# PostgREST plumbing
# ---------------------------------------------------------------------------

async def _request(method: str, path: str, body: dict | None = None):
    headers = {"Content-Type": "application/json"}
    if method in ("POST", "PATCH", "DELETE"):
        # PostgREST returns 204 (empty body) on DELETE unless asked for representation
        headers["Prefer"] = "return=representation"
    try:
        async with httpx.AsyncClient(timeout=25.0) as client:
            r = await client.request(method, f"{BASE_URL}{path}", json=body, headers=headers)
    except httpx.HTTPError as e:
        raise RuntimeError(f"cannot reach PostgREST at {BASE_URL} ({type(e).__name__})")
    if r.status_code >= 400:
        try:
            payload = r.json()
            msg = payload.get("message") or payload.get("details") or r.text
        except Exception:
            msg = r.text
        raise RuntimeError(f"PostgREST {r.status_code}: {msg}")
    return r.json()


async def _spec() -> dict:
    global _spec_cache
    if _spec_cache is None:
        _spec_cache = await _request("GET", "/")
    return _spec_cache


async def _table_names() -> list[str]:
    spec = await _spec()
    return sorted(
        k for k, v in spec.get("definitions", {}).items()
        if isinstance(v, dict) and v.get("type") == "object" and "properties" in v
    )


async def _pk_column(table: str) -> str:
    spec = await _spec()
    defs = spec.get("definitions", {})
    if table not in defs:
        raise RuntimeError(f"unknown table {table!r} — available: {await _table_names()}")
    props = defs[table].get("properties", {})
    for name, meta in props.items():
        if "<pk/>" in (meta.get("description") or ""):
            return name
    if "id" in props:
        return "id"
    return next(iter(props))


async def _rows_with_key(table: str, params: str):
    """GET rows with select=*,key (todos expose a computed key); fall back to
    select=* for tables that have no key column (e.g. people)."""
    try:
        return await _request("GET", f"/{table}?select=*,key&{params}")
    except RuntimeError as e:
        if "does not exist" in str(e):
            return await _request("GET", f"/{table}?select=*&{params}")
        raise


def _json_object(text: Any, label: str = "payload") -> dict:
    if not isinstance(text, str):
        raise RuntimeError(f"{label} must be a JSON string, e.g. '{{\"title\": \"hi\"}}'")
    try:
        value = json.loads(text)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"invalid JSON in {label}: {e}")
    if not isinstance(value, dict):
        raise RuntimeError(f"{label} must be a JSON object of column -> value")
    return value


async def _resolve_row(table: str, column: str, value: str) -> dict:
    """Fetch the single row where column=value; fail loudly on 0 or several matches.

    Guards update/delete against non-unique columns (e.g. matching by key when
    two rows happen to share it): better to refuse and ask for the numeric id
    than to overwrite or delete the wrong rows.
    """
    rows = await _rows_with_key(table, f"{column}=eq.{quote(value, safe='')}")
    if not rows:
        raise RuntimeError(f"no row in {table!r} with {column} = {value!r}")
    if len(rows) > 1:
        ids = ", ".join(
            f"id={r.get('id')}" + (f" key={r['key']!r}" if r.get("key") else "")
            for r in rows[:5]
        )
        raise RuntimeError(
            f"{len(rows)} rows in {table!r} match {column} = {value!r} ({ids}, ...). "
            "That value is ambiguous — identify the exact row by its numeric id instead."
        )
    return rows[0]


async def _call_tool(method: str, table: str, path: str, body: dict | None):
    """Shared try/except so tools return {"error": ...} instead of raising."""
    try:
        return await _request(method, path, body)
    except Exception as e:
        return {"error": str(e), "table": table}


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

class DbListTables(Tool):
    """List the database tables the robot can read and write."""

    name = "db_list_tables"
    description = (
        "List the tables and views available in the database (currently 'projects', 'todos', "
        "'people' and 'todo_assignees'). Call this first when the user asks anything about their "
        "data, tasks or projects. IMPORTANT: every project has a short KEY column (e.g. 'LAB', "
        "'ANA', 'DIS') and every todo has a key like 'LAB-4' (project key + '-' + number). When "
        "the user refers to a project or todo by KEY, they mean the key, NOT the numeric id — "
        "match it with primary_key_column='key' in the other tools."
    )
    parameters_schema = {"type": "object", "properties": {}}

    async def __call__(self, deps: ToolDependencies, **kwargs: Any) -> dict[str, Any]:
        try:
            return {"tables": await _table_names()}
        except Exception as e:
            return {"error": str(e)}


class DbListRows(Tool):
    """Read rows from a database table."""

    name = "db_list_rows"
    description = (
        "Read rows from a database table. Use 'filter' to narrow the result, e.g. "
        "'key=eq.LAB' (all todos of project LAB), 'key=eq.LAB-4' (one todo by its key), "
        "'status=eq.todo', 'project_id=eq.4' or 'title=ilike.*milk*'. Use 'order_by' like "
        "'id.desc' (newest first). Rows include their key when the table has one. Returns up "
        "to 'limit' rows (default 20, max 200)."
    )
    parameters_schema = {
        "type": "object",
        "properties": {
            "table": {
                "type": "string",
                "description": "Table name, e.g. 'projects' or 'todos'. See db_list_tables.",
            },
            "filter": {
                "type": "string",
                "description": (
                    "Optional filter to narrow rows, e.g. 'key=eq.LAB-4', 'key=eq.LAB', "
                    "'status=eq.todo', 'title=ilike.*milk*'. Empty = no filter."
                ),
            },
            "limit": {
                "type": "integer",
                "description": "Maximum number of rows to return. Default 20, max 200.",
            },
            "order_by": {
                "type": "string",
                "description": "Sort order, e.g. 'id.desc' or 'created_at.asc'. Empty = database order.",
            },
        },
        "required": ["table"],
    }

    async def __call__(self, deps: ToolDependencies, **kwargs: Any) -> dict[str, Any]:
        table = str(kwargs.get("table", "")).strip()
        if not table:
            return {"error": "table is required"}
        try:
            limit = max(1, min(int(kwargs.get("limit") or 20), 200))
        except (TypeError, ValueError):
            return {"error": "limit must be an integer"}
        filt = str(kwargs.get("filter") or "").strip()
        order_by = str(kwargs.get("order_by") or "").strip()
        parts = []
        if filt:
            parts.append(filt)
        parts.append(f"limit={limit}")
        if order_by:
            parts.append(f"order={order_by}")
        try:
            result = await _rows_with_key(table, "&".join(parts))
        except Exception as e:
            return {"error": str(e)}
        return {"table": table, "count": len(result), "rows": result}


class DbGetRow(Tool):
    """Read one database row by its id or key."""

    name = "db_get_row"
    description = (
        "Read a single row from a database table. Identify it by numeric id, OR by its key when "
        "the user says so: projects have keys like 'LAB', todos like 'LAB-4'. Example: to read "
        "the todo the user calls 'LAB-4', call with primary_key_value='LAB-4' and "
        "primary_key_column='key'."
    )
    parameters_schema = {
        "type": "object",
        "properties": {
            "table": {"type": "string", "description": "Table name, e.g. 'todos'."},
            "primary_key_value": {
                "type": "string",
                "description": (
                    "The row's id (e.g. '42'), or its key (e.g. 'LAB', 'LAB-4') when the user "
                    "names the row by key."
                ),
            },
            "primary_key_column": {
                "type": "string",
                "description": (
                    "Column the value matches. Leave empty to use the numeric id. Pass 'key' when "
                    "the value is a human key like 'LAB' or 'LAB-4'."
                ),
            },
        },
        "required": ["table", "primary_key_value"],
    }

    async def __call__(self, deps: ToolDependencies, **kwargs: Any) -> dict[str, Any]:
        table = str(kwargs.get("table", "")).strip()
        pkv = str(kwargs.get("primary_key_value", "")).strip()
        if not table or not pkv:
            return {"error": "table and primary_key_value are required"}
        try:
            pk = (str(kwargs.get("primary_key_column") or "").strip()) or await _pk_column(table)
            row = await _resolve_row(table, pk, pkv)
        except Exception as e:
            return {"error": str(e)}
        return {"table": table, "row": row}


class DbInsertRow(Tool):
    """Create a new row in a database table."""

    name = "db_insert_row"
    description = (
        "Insert a new row into a database table. 'values' is a JSON string of column names to "
        "values, e.g. '{\"title\": \"water the plants\", \"project_id\": 3}'. Columns you omit get "
        "their database defaults: id and the project key are generated automatically, and a new "
        "todo gets the next number in its project, giving it a key like 'LAB-5'. Required "
        "columns: todos needs 'title' and 'project_id'; projects needs 'name'. Todo status is "
        "one of 'todo', 'doing', 'done' (default 'todo'). Returns the created row, including "
        "its id and key."
    )
    parameters_schema = {
        "type": "object",
        "properties": {
            "table": {"type": "string", "description": "Table name, e.g. 'todos'."},
            "values": {
                "type": "string",
                "description": "JSON object string of column -> value, e.g. '{\"title\": \"buy milk\", \"project_id\": 3}'.",
            },
        },
        "required": ["table", "values"],
    }

    async def __call__(self, deps: ToolDependencies, **kwargs: Any) -> dict[str, Any]:
        table = str(kwargs.get("table", "")).strip()
        if not table:
            return {"error": "table is required"}
        try:
            body = _json_object(kwargs.get("values"), "values")
        except Exception as e:
            return {"error": str(e)}
        result = await _call_tool("POST", table, f"/{table}", body)
        if "error" in result:
            return result
        created = (result or [None])[0]
        # Todos expose their key only as a computed field; compute it so the
        # model can tell the user "created LAB-5".
        if (
            isinstance(created, dict)
            and table == "todos"
            and created.get("number") is not None
            and created.get("project_id") is not None
        ):
            try:
                proj = await _request(
                    "GET", f"/projects?id=eq.{created['project_id']}&select=key"
                )
                if proj and proj[0].get("key"):
                    created["key"] = f"{proj[0]['key']}-{created['number']}"
            except Exception:
                pass
        return {"created": created, "table": table}


class DbUpdateRow(Tool):
    """Update one row in a database table."""

    name = "db_update_row"
    description = (
        "Update one existing row in a database table. Identify the row by its numeric id, or by "
        "its key when the user names it that way — e.g. 'move LAB-4 to doing' means "
        "primary_key_value='LAB-4', primary_key_column='key', changes='{\"status\": \"doing\"}'. "
        "Todo status values are 'todo', 'doing', 'done'. Returns the updated row."
    )
    parameters_schema = {
        "type": "object",
        "properties": {
            "table": {"type": "string", "description": "Table name, e.g. 'todos'."},
            "primary_key_value": {
                "type": "string",
                "description": (
                    "The row's id (e.g. '42'), or its key (e.g. 'LAB', 'LAB-4') when the user "
                    "names the row by key."
                ),
            },
            "changes": {
                "type": "string",
                "description": "JSON object string of columns to modify, e.g. '{\"status\": \"doing\"}'.",
            },
            "primary_key_column": {
                "type": "string",
                "description": (
                    "Column the value matches. Leave empty to use the numeric id. Pass 'key' when "
                    "the value is a human key like 'LAB' or 'LAB-4'."
                ),
            },
        },
        "required": ["table", "primary_key_value", "changes"],
    }

    async def __call__(self, deps: ToolDependencies, **kwargs: Any) -> dict[str, Any]:
        table = str(kwargs.get("table", "")).strip()
        pkv = str(kwargs.get("primary_key_value", "")).strip()
        if not table or not pkv:
            return {"error": "table and primary_key_value are required"}
        try:
            body = _json_object(kwargs.get("changes"), "changes")
            pk = (str(kwargs.get("primary_key_column") or "").strip()) or await _pk_column(table)
            row = await _resolve_row(table, pk, pkv)  # refuse ambiguous matches
            # Always mutate by the real primary key, whatever column the user named.
            true_pk = await _pk_column(table)
            target = str(row[true_pk])
        except Exception as e:
            return {"error": str(e)}
        result = await _call_tool(
            "PATCH", table, f"/{table}?{true_pk}=eq.{quote(target, safe='')}", body
        )
        if "error" in result:
            return result
        return {"updated": (result or [None])[0], "table": table}


class DbDeleteRow(Tool):
    """Delete one row from a database table."""

    name = "db_delete_row"
    description = (
        "Delete one row from a database table. Identify the row by its numeric id, or by its "
        "key when the user names it that way — e.g. 'delete project LAB' means "
        "primary_key_value='LAB', primary_key_column='key'. Returns the deleted row. This cannot "
        "be undone — only call it when the user explicitly asks to delete something."
    )
    parameters_schema = {
        "type": "object",
        "properties": {
            "table": {"type": "string", "description": "Table name, e.g. 'todos'."},
            "primary_key_value": {
                "type": "string",
                "description": (
                    "The row's id (e.g. '42'), or its key (e.g. 'LAB', 'LAB-4') when the user "
                    "names the row by key."
                ),
            },
            "primary_key_column": {
                "type": "string",
                "description": (
                    "Column the value matches. Leave empty to use the numeric id. Pass 'key' when "
                    "the value is a human key like 'LAB' or 'LAB-4'."
                ),
            },
        },
        "required": ["table", "primary_key_value"],
    }

    async def __call__(self, deps: ToolDependencies, **kwargs: Any) -> dict[str, Any]:
        table = str(kwargs.get("table", "")).strip()
        pkv = str(kwargs.get("primary_key_value", "")).strip()
        if not table or not pkv:
            return {"error": "table and primary_key_value are required"}
        try:
            pk = (str(kwargs.get("primary_key_column") or "").strip()) or await _pk_column(table)
            row = await _resolve_row(table, pk, pkv)  # refuse ambiguous matches
            true_pk = await _pk_column(table)
            target = str(row[true_pk])
        except Exception as e:
            return {"error": str(e)}
        result = await _call_tool(
            "DELETE", table, f"/{table}?{true_pk}=eq.{quote(target, safe='')}", None
        )
        if "error" in result:
            return result
        return {"deleted": (result or [None])[0], "table": table}
