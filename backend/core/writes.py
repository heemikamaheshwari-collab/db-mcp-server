"""Two-step writes. Ported from v1 writes.py.

The caller never sends SQL for writes. It sends structured arguments (table, values,
where) and this module builds a parameterized statement after:

  1. an early permission check from policy.yaml (clear message; the DB re-checks)
  2. table and column names checked against the app.* view
  3. protected columns, primary-key changes and filters on masked columns rejected
  4. a WHERE condition required for update/delete
  5. matching rows counted *as the user* (so row-level security applies) and capped

Nothing is written yet: the preview is stored in security.pending_writes with a token.
confirm(token) runs it as the user's role, in a transaction that rolls back if the
number of affected rows differs from the preview. Only the user who prepared a write
can confirm it, once, before it expires.
"""

import json
import secrets

import psycopg
from psycopg import sql

from backend.core import catalog
from backend.core.database import Database
from backend.core.errors import AccessDeniedError, StaleWriteError, WriteRejectedError
from backend.core.identity import User
from backend.core.policy import Policy
from backend.core.settings import Settings

Scalar = str | int | float | bool | None


class WriteManager:
    def __init__(self, db: Database, policy: Policy, settings: Settings, user: User, door: str):
        self.db, self.policy, self.settings, self.user, self.door = db, policy, settings, user, door

    # -- prepare -------------------------------------------------------------

    def prepare_insert(self, table: str, values: dict[str, Scalar]) -> dict:
        table = self._resolve_table(table, "insert")
        if not values:
            raise WriteRejectedError("No values given to insert")
        with self._read() as conn:
            self._check_columns(conn, table, values)
            statement = sql.SQL("INSERT INTO app.{} ({}) VALUES ({}) RETURNING id").format(
                sql.Identifier(table),
                sql.SQL(", ").join(map(sql.Identifier, values)),
                sql.SQL(", ").join(sql.Placeholder() * len(values)),
            ).as_string(conn)
        return self._stage("insert", table, statement, list(values.values()), 1,
                           f"1 new row will be inserted into '{table}'", [])

    def prepare_update(self, table: str, values: dict[str, Scalar], where: dict[str, Scalar]) -> dict:
        table = self._resolve_table(table, "update")
        if not values:
            raise WriteRejectedError("No values given to update")
        with self._read() as conn:
            self._check_columns(conn, table, values)
            if any(c.lower() in {k.lower() for k in catalog.primary_key(conn, table)} for c in values):
                raise WriteRejectedError("Primary key columns cannot be updated")
            where_sql, where_params = self._build_where(conn, table, where)
            count, keys = self._count_matches(conn, table, where_sql, where_params)
            statement = sql.SQL("UPDATE app.{} SET {} WHERE {}").format(
                sql.Identifier(table),
                sql.SQL(", ").join(sql.SQL("{} = {}").format(sql.Identifier(c), sql.Placeholder()) for c in values),
                where_sql,
            ).as_string(conn)
        return self._stage("update", table, statement, list(values.values()) + where_params, count,
                           f"{count} row(s) in '{table}' will be updated: set {values}", keys)

    def prepare_delete(self, table: str, where: dict[str, Scalar]) -> dict:
        table = self._resolve_table(table, "delete")
        with self._read() as conn:
            where_sql, where_params = self._build_where(conn, table, where)
            count, keys = self._count_matches(conn, table, where_sql, where_params)
            statement = sql.SQL("DELETE FROM app.{} WHERE {}").format(sql.Identifier(table), where_sql).as_string(conn)
        return self._stage("delete", table, statement, where_params, count,
                           f"{count} row(s) in '{table}' will be permanently deleted", keys)

    # -- confirm / cancel ----------------------------------------------------

    def confirm(self, token: str) -> dict:
        with self.db.gateway() as conn:            # take the token: single use, owner only
            row = conn.execute(
                "DELETE FROM security.pending_writes WHERE token = %s AND username = %s AND db_role = %s "
                "RETURNING operation, table_name, statement, params, expected_rows, expires_at > now()",
                (token, self.user.username, self.user.role.db_role),
            ).fetchone()
        if row is None or not row[5]:
            raise WriteRejectedError("Invalid or expired confirmation token. Prepare the write again.")
        operation, table, statement, params, expected_rows, _ = row

        with self.db.session(self.user, self.door, read_only=False) as conn:
            cur = conn.execute(statement, params)
            if cur.rowcount != expected_rows:
                raise StaleWriteError(           # raising inside the session rolls it back
                    f"Write would change {cur.rowcount} row(s) but the preview showed {expected_rows}. "
                    "Data changed since the preview; rolled back."
                )
            new_id = cur.fetchone()[0] if operation == "insert" else None
        result = {"status": "committed", "operation": operation, "table": table, "rows_affected": expected_rows}
        if new_id is not None:
            result["last_row_id"] = new_id
        return result

    def cancel(self, token: str) -> dict:
        with self.db.gateway() as conn:
            gone = conn.execute(
                "DELETE FROM security.pending_writes WHERE token = %s AND username = %s RETURNING 1",
                (token, self.user.username),
            ).fetchone()
        if gone is None:
            raise WriteRejectedError("Invalid or expired confirmation token")
        return {"status": "cancelled"}

    # -- helpers -------------------------------------------------------------

    def _read(self):
        return self.db.session(self.user, self.door, read_only=True)

    def _resolve_table(self, table: str, operation: str) -> str:
        name = table.lower()
        if name not in self.policy.tables:
            raise WriteRejectedError(f"Unknown table '{table}'")
        if not self.user.role.allows(name, operation):
            raise AccessDeniedError(f"Role '{self.user.role.name}' is not allowed to {operation.upper()} on table '{name}'")
        return name

    def _check_columns(self, conn: psycopg.Connection, table: str, columns, *, in_where: bool = False) -> None:
        visible = {c.lower() for c in catalog.view_columns(conn, table)}
        protected = {c.lower() for c in self.policy.protected_columns.get(table, ())}
        masked = {c.lower() for c in self.policy.masked_columns.get(table, ())}
        for col in columns:
            if col.lower() in protected:
                raise WriteRejectedError(f"Column '{col}' is protected and cannot be used")
            if col not in visible:       # exact match: names are used as quoted identifiers
                raise WriteRejectedError(f"Unknown column '{col}' in table '{table}'")
            # Filtering on a masked column would let a role test guesses of its real value.
            if in_where and col.lower() in masked and not self.user.role.unmasked:
                raise WriteRejectedError(
                    f"Column '{col}' is masked for role '{self.user.role.name}' and cannot be filtered on")

    def _build_where(self, conn, table: str, where: dict[str, Scalar]) -> tuple[sql.Composed, list]:
        if not where:
            raise WriteRejectedError("A WHERE condition is required for update and delete")
        self._check_columns(conn, table, where, in_where=True)
        parts, params = [], []
        for col, value in where.items():
            if value is None:
                parts.append(sql.SQL("{} IS NULL").format(sql.Identifier(col)))
            else:
                parts.append(sql.SQL("{} = {}").format(sql.Identifier(col), sql.Placeholder()))
                params.append(value)
        return sql.SQL(" AND ").join(parts), params

    def _count_matches(self, conn, table: str, where_sql: sql.Composed, params: list) -> tuple[int, list]:
        # Runs as the user: rows hidden by row-level security are neither counted nor changed.
        count, keys = conn.execute(
            sql.SQL("SELECT count(*), array_agg(id ORDER BY id) FROM app.{} WHERE {}").format(
                sql.Identifier(table), where_sql), params,
        ).fetchone()
        if count == 0:
            raise WriteRejectedError("No rows match the WHERE condition; nothing to change")
        if count > self.settings.max_affected_rows:
            raise WriteRejectedError(
                f"This would affect {count} rows, above the safety limit of "
                f"{self.settings.max_affected_rows}. Use a narrower WHERE condition."
            )
        return count, list(keys)

    def _stage(self, operation, table, statement, params, expected_rows, summary, keys) -> dict:
        token = secrets.token_urlsafe(16)
        with self.db.gateway() as conn:
            conn.execute("DELETE FROM security.pending_writes WHERE expires_at < now()")
            conn.execute(
                "INSERT INTO security.pending_writes (token, username, db_role, door, operation, table_name, "
                "statement, params, expected_rows, summary, expires_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now() + make_interval(secs => %s))",
                (token, self.user.username, self.user.role.db_role, self.door, operation, table,
                 statement, json.dumps(params), expected_rows, summary, self.settings.token_ttl_sec),
            )
        return {
            "status": "pending_confirmation",
            "preview": summary,
            "affected_primary_keys": keys,
            "confirm_token": token,
            "expires_in_seconds": self.settings.token_ttl_sec,
            "next_step": "Show this preview to the user. Call confirm_write(token) only if they agree.",
        }
