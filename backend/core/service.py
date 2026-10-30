"""DatabaseService: everything a door can do, for one user, through one door.

Both doors (REST API and MCP server) call exactly these methods, so the rules are the
same everywhere. Each public method is audited in audit.events (allowed or blocked),
and database errors are translated into ServiceErrors with a short, safe message.

    service = DatabaseService(db, policy, audit, User("rahul", policy.roles["editor"]), door="api")
    service.run_query("SELECT status, count(*) FROM orders GROUP BY status")
"""

import datetime as dt
import functools
import inspect
import time
import uuid
from decimal import Decimal

import psycopg

from backend.core import catalog
from backend.core.audit import AuditLog
from backend.core.database import Database
from backend.core.errors import AccessDeniedError, ServiceError, ValidationError, translate
from backend.core.identity import User
from backend.core.policy import Policy
from backend.core.validator import apply_row_limit, parse_select, referenced_tables, to_sql
from backend.core.writes import Scalar, WriteManager

AUDIT_VIEWS = ("audit_events", "audit_changes")


def _json_safe(value):
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (dt.date, dt.datetime, dt.time)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<{len(value)} bytes>"
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


def audited(fn):
    """Record every call in audit.events and translate database errors."""
    sig = inspect.signature(fn)

    @functools.wraps(fn)
    def wrapper(self: "DatabaseService", *args, **kwargs):
        arguments = {k: v for k, v in sig.bind(self, *args, **kwargs).arguments.items() if k != "self"}
        start = time.perf_counter()
        try:
            try:
                self.db.rate_limiter.check(self.user.username)
                result = fn(self, *args, **kwargs)
            except psycopg.Error as e:
                raise translate(e) from e
        except ServiceError as e:
            self.audit.record(self.user, self.door, fn.__name__, arguments, e.status, str(e),
                              duration_ms=(time.perf_counter() - start) * 1000)
            raise
        except Exception as e:
            self.audit.record(self.user, self.door, fn.__name__, arguments, "error", repr(e),
                              duration_ms=(time.perf_counter() - start) * 1000)
            raise
        rows = result.get("row_count") if isinstance(result, dict) else None
        detail = (result.get("preview") or result.get("status")) if isinstance(result, dict) else None
        self.audit.record(self.user, self.door, fn.__name__, arguments, "ok", detail, rows,
                          duration_ms=(time.perf_counter() - start) * 1000)
        return result

    return wrapper


class DatabaseService:
    def __init__(self, db: Database, policy: Policy, audit: AuditLog, user: User, door: str):
        self.db, self.policy, self.audit, self.user, self.door = db, policy, audit, user, door
        self.settings = db.settings
        self.writes = WriteManager(db, policy, self.settings, user, door)

    # ------------------------------------------------------------ helpers

    @property
    def role(self):
        return self.user.role

    def _read(self, timeout_ms: int | None = None):
        return self.db.session(self.user, self.door, read_only=True, timeout_ms=timeout_ms)

    def visible_tables(self) -> list[str]:
        tables = [t for t in self.policy.tables if self.role.allows(t, "select")]
        return tables + (list(AUDIT_VIEWS) if self.role.audit else [])

    def _protected_names(self) -> set[str]:
        return {c.lower() for cols in self.policy.protected_columns.values() for c in cols}

    def _prepare_select(self, sql: str):
        stmt = parse_select(sql, set(self.visible_tables()), self._protected_names())
        for table in referenced_tables(stmt):
            if table in self.policy.tables and not self.role.allows(table, "select"):
                raise AccessDeniedError(f"Role '{self.role.name}' is not allowed to SELECT on table '{table}'")
        return stmt

    def _table_info(self, conn, table: str) -> dict:
        names = self.visible_tables()
        if table.lower() not in names:
            raise ValidationError(f"Unknown table '{table}'. Available: {', '.join(names)}")
        table = table.lower()
        base = catalog.base_columns(conn, table)
        pk = set(catalog.primary_key(conn, table))
        masked = {c.lower() for c in self.policy.masked_columns.get(table, ())}
        columns = []
        for name in catalog.view_columns(conn, table):
            info = base.get(name, {"type": "?", "nullable": True, "default": None})
            columns.append({"name": name, **info, "primary_key": name in pk,
                            "masked": name in masked and not self.role.unmasked})
        return {
            "table": table,
            "row_count": conn.execute(f'SELECT count(*) FROM app."{table}"').fetchone()[0],
            "columns": columns,
            "foreign_keys": catalog.foreign_keys(conn, table),
            "indexes": catalog.indexes(conn, table),
        }

    # -------------------------------------------------------------- reads

    @audited
    def list_tables(self) -> dict:
        """Tables this role can read, with the number of rows it can see."""
        with self._read() as conn:
            return {"tables": [{"name": t, "rows": conn.execute(f'SELECT count(*) FROM app."{t}"').fetchone()[0]}
                               for t in self.visible_tables()]}

    @audited
    def describe_table(self, table: str) -> dict:
        """Columns (type, primary key, nullable, masked), foreign keys, indexes and row count."""
        with self._read() as conn:
            return self._table_info(conn, table)

    @audited
    def run_query(self, sql: str) -> dict:
        """Run one validated, read-only SELECT. Results are capped at max_rows."""
        stmt, capped = apply_row_limit(self._prepare_select(sql), self.settings.max_rows)
        with self._read() as conn:
            cur = conn.execute(to_sql(stmt))
            columns = [d.name for d in cur.description or []]
            rows = cur.fetchall()
        truncated = capped and len(rows) > self.settings.max_rows
        rows = rows[: self.settings.max_rows]
        return {"columns": columns, "rows": [[_json_safe(v) for v in r] for r in rows],
                "row_count": len(rows), "truncated": truncated}

    @audited
    def browse_table(self, table: str, limit: int = 25, offset: int = 0,
                     order_by: str | None = None, descending: bool = False) -> dict:
        """One page of a table, for the UI's table browser. Names are checked, then the
        query goes through the same validation and role as run_query."""
        names = self.visible_tables()
        if table.lower() not in names:
            raise ValidationError(f"Unknown table '{table}'. Available: {', '.join(names)}")
        table = table.lower()
        with self._read() as conn:
            columns = catalog.view_columns(conn, table)
            total = conn.execute(f'SELECT count(*) FROM app."{table}"').fetchone()[0]
        order_by = order_by or ("id" if "id" in columns else columns[0])
        if order_by not in columns:
            raise ValidationError(f"Unknown column '{order_by}' in table '{table}'")
        limit = max(1, min(int(limit), self.settings.max_rows))
        offset = max(0, int(offset))
        sql = (f'SELECT * FROM "{table}" ORDER BY "{order_by}" {"DESC" if descending else "ASC"} '
               f"LIMIT {limit} OFFSET {offset}")
        stmt = self._prepare_select(sql)
        with self._read() as conn:
            cur = conn.execute(to_sql(stmt))
            names_out = [d.name for d in cur.description or []]
            rows = [[_json_safe(v) for v in r] for r in cur.fetchall()]
        return {"table": table, "columns": names_out, "rows": rows, "row_count": len(rows),
                "total": total, "limit": limit, "offset": offset, "order_by": order_by, "descending": descending}

    @audited
    def explain_query(self, sql: str) -> dict:
        """PostgreSQL query plan: index scans vs full table scans (Seq Scan)."""
        stmt = self._prepare_select(sql)
        with self._read() as conn:
            plan = [r[0] for r in conn.execute("EXPLAIN " + to_sql(stmt)).fetchall()]
        return {
            "plan": plan,
            "uses_index": any("Index" in step for step in plan),
            "full_table_scans": [step.strip(" ->") for step in plan if "Seq Scan" in step],
        }

    @audited
    def get_my_permissions(self) -> dict:
        """This user's role, what it may do on each table, masked columns and limits."""
        return {
            "user": self.user.username,
            "role": self.role.name,
            "permissions": {t: sorted(self.role.tables[t]) for t in self.policy.tables},
            "masked_columns": {} if self.role.unmasked else
                              {t: sorted(c) for t, c in self.policy.masked_columns.items()},
            "row_scope": self.role.row_scope,
            "can_view_audit_log": self.role.audit,
            "limits": {
                "max_rows_per_query": self.settings.max_rows,
                "max_rows_per_write": self.settings.max_affected_rows,
                "query_timeout_ms": self.settings.statement_timeout_ms,
                "confirm_token_ttl_seconds": self.settings.token_ttl_sec,
            },
        }

    @audited
    def view_audit_log(self, limit: int = 20) -> dict:
        """Most recent application events: every call through any door, allowed or blocked."""
        if not self.role.audit:
            raise AccessDeniedError(f"Role '{self.role.name}' is not allowed to view the audit log")
        with self._read() as conn:
            cur = conn.execute(
                "SELECT id, at, app_user, role, door, tool, arguments, status, detail, rows, duration_ms "
                "FROM app.audit_events ORDER BY id DESC LIMIT %s", (max(1, min(limit, 100)),))
            names = [d.name for d in cur.description]
            entries = [{k: _json_safe(v) for k, v in zip(names, r)} for r in cur.fetchall()]
        return {"entries": entries, "row_count": len(entries)}

    @audited
    def view_data_changes(self, limit: int = 20) -> dict:
        """Most recent row changes (old and new values), recorded by database triggers."""
        if not self.role.audit:
            raise AccessDeniedError(f"Role '{self.role.name}' is not allowed to view the audit log")
        with self._read() as conn:
            cur = conn.execute(
                "SELECT id, at, app_user, db_role, door, table_name, operation, row_id, old_data, new_data "
                "FROM app.audit_changes ORDER BY id DESC LIMIT %s", (max(1, min(limit, 100)),))
            names = [d.name for d in cur.description]
            entries = [{k: _json_safe(v) for k, v in zip(names, r)} for r in cur.fetchall()]
        return {"entries": entries, "row_count": len(entries)}

    def schema_text(self) -> str:
        """Readable schema of every visible table, with masked columns marked (not audited)."""
        lines = [f"Database schema (user: {self.user.username}, role: {self.role.name})", ""]
        with self._read() as conn:
            for t in self.visible_tables():
                info = self._table_info(conn, t)
                lines.append(f"TABLE {t}  ({info['row_count']} rows visible)")
                for c in info["columns"]:
                    flags = [f for f, on in (("PK", c["primary_key"]), ("NOT NULL", not c["nullable"]),
                                             ("MASKED", c["masked"])) if on]
                    lines.append(f"  - {c['name']} {c['type']}" + (f"  [{', '.join(flags)}]" if flags else ""))
                for fk in info["foreign_keys"]:
                    lines.append(f"  FK {fk['column']} -> {fk['references_table']}.{fk['references_column']}")
                lines.append("")
        return "\n".join(lines)

    # ------------------------------------------------------------- writes

    @audited
    def insert_row(self, table: str, values: dict[str, Scalar]) -> dict:
        """Prepare inserting one row. Returns a preview and confirm_token; nothing is written yet."""
        return self.writes.prepare_insert(table, values)

    @audited
    def update_rows(self, table: str, values: dict[str, Scalar], where: dict[str, Scalar]) -> dict:
        """Prepare an UPDATE (equality conditions joined with AND). Nothing is written yet."""
        return self.writes.prepare_update(table, values, where)

    @audited
    def delete_rows(self, table: str, where: dict[str, Scalar]) -> dict:
        """Prepare a DELETE (equality conditions joined with AND). Nothing is deleted yet."""
        return self.writes.prepare_delete(table, where)

    @audited
    def confirm_write(self, confirm_token: str) -> dict:
        """Apply a prepared write. Only after the user approved the preview."""
        return self.writes.confirm(confirm_token)

    @audited
    def cancel_write(self, confirm_token: str) -> dict:
        """Discard a prepared write without applying it."""
        return self.writes.cancel(confirm_token)
