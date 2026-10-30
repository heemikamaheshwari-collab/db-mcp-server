"""Secure database MCP server.

Exposes a SQLite database to AI assistants over the Model Context Protocol, with
read-only querying, role-based access control, column masking, two-step
confirmed writes and an audit log.

Run directly (stdio transport):   python server.py
Choose a role with DB_ROLE=viewer|editor|admin.
"""

import functools
import inspect
import logging
import sqlite3
import sys
import time

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from access import AccessDeniedError, check_audit_access, check_permission, describe_role, is_masked, is_protected
from audit import AuditLog
from config import Settings, load_settings
from db import QueryTimeoutError, RowLimitExceededError, SQLiteAdapter
from masking import MASK_FUNCTION, apply_column_policy, mask_value
from validator import ValidationError, apply_row_limit, parse_select, referenced_tables
from writes import Scalar, WriteManager, WriteRejectedError

# stdout carries the MCP protocol, so all logging must go to stderr.
logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("db-mcp")

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False)
PREVIEW = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=False)
DESTRUCTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True)

INSTRUCTIONS = """\
You are connected to a shop database (SQLite) with role '{role}'.
- Call list_tables and describe_table before writing SQL, so you use real table and column names.
- run_query accepts exactly one SQLite SELECT statement. Results are capped at {max_rows} rows.
- Values shown with **** are masked on purpose for this role. Do not try to get around masking or permissions.
- Writes are two-step: insert_row / update_rows / delete_rows only return a preview and a confirm_token.
  Show the preview to the user and call confirm_write only after the user explicitly agrees.
- Call get_my_permissions to see what this role may do.
"""

# Error type -> audit status. Messages from these are safe to show the AI.
EXPECTED_ERRORS = {
    AccessDeniedError: "denied",
    ValidationError: "rejected",
    WriteRejectedError: "rejected",
    RowLimitExceededError: "rejected",
    QueryTimeoutError: "rejected",
    sqlite3.Error: "error",
}


def _json_safe(value):
    return f"<{len(value)} bytes>" if isinstance(value, (bytes, bytearray)) else value


def create_server(settings: Settings) -> MCPServer:
    db = SQLiteAdapter(settings.db_path, settings.query_timeout_sec)
    audit = AuditLog(settings.audit_db_path)
    writes = WriteManager(db, settings)
    role = settings.role
    sql_functions = {MASK_FUNCTION: mask_value}

    mcp = MCPServer(
        name="database-server",
        version="1.0.0",
        instructions=INSTRUCTIONS.format(role=role, max_rows=settings.max_rows),
    )

    def audited(fn):
        """Log every call to the audit log and turn expected errors into readable tool errors."""
        sig = inspect.signature(fn)

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            arguments = dict(sig.bind(*args, **kwargs).arguments)
            start = time.perf_counter()
            try:
                result = fn(*args, **kwargs)
            except tuple(EXPECTED_ERRORS) as e:
                status = next(s for t, s in EXPECTED_ERRORS.items() if isinstance(e, t))
                audit.record(role, fn.__name__, arguments, status, str(e),
                             duration_ms=(time.perf_counter() - start) * 1000)
                label = {"denied": "Permission denied", "rejected": "Rejected", "error": "Database error"}[status]
                raise ToolError(f"{label}: {e}") from e
            except Exception as e:
                log.exception("Unexpected error in %s", fn.__name__)
                audit.record(role, fn.__name__, arguments, "error", repr(e),
                             duration_ms=(time.perf_counter() - start) * 1000)
                raise
            rows = result.get("row_count") if isinstance(result, dict) else None
            detail = result.get("preview") or result.get("status") if isinstance(result, dict) else None
            audit.record(role, fn.__name__, arguments, "ok", detail, rows,
                         duration_ms=(time.perf_counter() - start) * 1000)
            return result

        return wrapper

    def prepare_select(sql: str):
        """Validate, check permissions, apply masking. Returns the safe statement tree."""
        stmt = parse_select(sql, db.dialect)
        for table in referenced_tables(stmt):
            check_permission(role, table, "select")
        return apply_column_policy(stmt, role, db)

    def visible_tables() -> list[str]:
        return db.table_names()

    def table_info(table: str) -> dict:
        names = {t.lower(): t for t in visible_tables()}
        if table.lower() not in names:
            raise ValidationError(f"Unknown table '{table}'. Available: {', '.join(names.values())}")
        real = names[table.lower()]
        check_permission(role, real, "select")
        return {
            "table": real,
            "row_count": db.row_count(real),
            "columns": [
                col | {"masked": is_masked(role, real, col["name"])}
                for col in db.columns(real) if not is_protected(real, col["name"])
            ],
            "foreign_keys": db.foreign_keys(real),
            "indexes": db.indexes(real),
        }

    # ------------------------------------------------------------------ reads

    @mcp.tool(annotations=READ_ONLY)
    @audited
    def list_tables() -> dict:
        """List all tables in the database with their row counts."""
        tables = visible_tables()
        return {"tables": [{"name": t, "rows": db.row_count(t)} for t in tables]}

    @mcp.tool(annotations=READ_ONLY)
    @audited
    def describe_table(table: str) -> dict:
        """Describe a table: columns (type, primary key, nullable, masked), foreign keys, indexes and row count."""
        return table_info(table)

    @mcp.tool(annotations=READ_ONLY)
    @audited
    def run_query(sql: str) -> dict:
        """Run one read-only SQLite SELECT query and return the rows.

        Only SELECT (including WITH, JOIN, UNION) is allowed. Results are capped
        at the server's row limit; 'truncated' is true when more rows existed.
        """
        stmt = prepare_select(sql)
        stmt, capped = apply_row_limit(stmt, settings.max_rows)
        columns, rows = db.run_read(stmt.sql(dialect=db.dialect), functions=sql_functions)
        truncated = capped and len(rows) > settings.max_rows
        rows = rows[: settings.max_rows]
        return {
            "columns": columns,
            "rows": [[_json_safe(v) for v in r] for r in rows],
            "row_count": len(rows),
            "truncated": truncated,
        }

    @mcp.tool(annotations=READ_ONLY)
    @audited
    def explain_query(sql: str) -> dict:
        """Show how SQLite will execute a SELECT query (EXPLAIN QUERY PLAN).

        'SEARCH ... USING INDEX' means an index is used; 'SCAN table' means a full table scan.
        """
        stmt = prepare_select(sql)
        plan = db.explain(stmt.sql(dialect=db.dialect), functions=sql_functions)
        return {
            "plan": plan,
            "uses_index": any("USING" in step and "INDEX" in step for step in plan),
            "full_table_scans": [step for step in plan if step.startswith("SCAN") and "USING" not in step],
        }

    @mcp.tool(annotations=READ_ONLY)
    @audited
    def get_my_permissions() -> dict:
        """Show this connection's role, what it may do on each table, masked columns and safety limits."""
        return describe_role(role, visible_tables()) | {
            "limits": {
                "max_rows_per_query": settings.max_rows,
                "max_rows_per_write": settings.max_affected_rows,
                "query_timeout_seconds": settings.query_timeout_sec,
                "confirm_token_ttl_seconds": settings.token_ttl_sec,
            }
        }

    @mcp.tool(annotations=READ_ONLY)
    @audited
    def view_audit_log(limit: int = 20) -> dict:
        """Show the most recent audit log entries (admin only): every tool call, allowed or blocked."""
        check_audit_access(role)
        entries = audit.recent(max(1, min(limit, 100)))
        return {"entries": entries, "row_count": len(entries)}

    # ----------------------------------------------------------------- writes

    @mcp.tool(annotations=PREVIEW)
    @audited
    def insert_row(table: str, values: dict[str, Scalar]) -> dict:
        """Prepare inserting one row. Returns a preview and confirm_token; nothing is written yet.

        values: column -> value, e.g. {"name": "USB Cable", "category": "Electronics", "price": 199, "stock": 50}
        """
        return writes.prepare_insert(table, values)

    @mcp.tool(annotations=PREVIEW)
    @audited
    def update_rows(table: str, values: dict[str, Scalar], where: dict[str, Scalar]) -> dict:
        """Prepare an UPDATE. Returns a preview and confirm_token; nothing is written yet.

        values: columns to change, e.g. {"status": "shipped"}
        where:  equality conditions joined with AND, e.g. {"id": 42}. Required.
        """
        return writes.prepare_update(table, values, where)

    @mcp.tool(annotations=PREVIEW)
    @audited
    def delete_rows(table: str, where: dict[str, Scalar]) -> dict:
        """Prepare a DELETE. Returns a preview and confirm_token; nothing is deleted yet.

        where: equality conditions joined with AND, e.g. {"id": 42}. Required.
        """
        return writes.prepare_delete(table, where)

    @mcp.tool(annotations=DESTRUCTIVE)
    @audited
    def confirm_write(confirm_token: str) -> dict:
        """Apply a prepared insert/update/delete. Call ONLY after the user has approved the preview."""
        return writes.confirm(confirm_token)

    @mcp.tool(annotations=READ_ONLY)
    @audited
    def cancel_write(confirm_token: str) -> dict:
        """Discard a prepared write without applying it."""
        return writes.cancel(confirm_token)

    # -------------------------------------------------------------- resources

    @mcp.resource("schema://database", name="database_schema", mime_type="text/plain")
    def schema_resource() -> str:
        """Readable schema of every table, with masked columns marked."""
        lines = [f"Database schema (role: {role})", ""]
        for t in visible_tables():
            info = table_info(t)
            lines.append(f"TABLE {t}  ({info['row_count']} rows)")
            for c in info["columns"]:
                flags = [f for f, on in (("PK", c["primary_key"]), ("NOT NULL", not c["nullable"]),
                                         ("MASKED", c["masked"])) if on]
                lines.append(f"  - {c['name']} {c['type']}" + (f"  [{', '.join(flags)}]" if flags else ""))
            for fk in info["foreign_keys"]:
                lines.append(f"  FK {fk['column']} -> {fk['references_table']}.{fk['references_column']}")
            lines.append("")
        return "\n".join(lines)

    @mcp.resource("audit://recent", name="audit_log", mime_type="application/json")
    def audit_resource() -> list[dict]:
        """The 20 most recent audit log entries (admin only)."""
        check_audit_access(role)
        return audit.recent(20)

    log.info("Database MCP server ready: db=%s role=%s", settings.db_path, role)
    return mcp


def main() -> None:
    create_server(load_settings()).run()   # stdio transport


if __name__ == "__main__":
    main()
