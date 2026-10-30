"""Safe write operations.

The AI never sends SQL for writes. It sends structured arguments (table, values,
where) and this module builds a parameterized statement from them, after:

  1. RBAC check for the operation on the table
  2. Table and column names checked against the real schema
  3. Protected columns and primary-key updates rejected
  4. A WHERE condition required for update/delete
  5. Affected rows counted and capped (max_affected_rows)

The write is not run yet: the caller gets a preview and a short-lived token.
Only confirm(token) runs it, in a transaction that rolls back if the number of
affected rows differs from the preview.
"""

import secrets
import time
from dataclasses import dataclass

from access import check_permission, is_masked, is_protected
from config import Settings
from db import SQLiteAdapter, quote_identifier

Scalar = str | int | float | bool | None


class WriteRejectedError(ValueError):
    pass


@dataclass
class PendingWrite:
    token: str
    operation: str
    table: str
    sql: str
    params: list
    expected_rows: int
    summary: str
    expires_at: float


class WriteManager:
    def __init__(self, db: SQLiteAdapter, settings: Settings):
        self.db = db
        self.settings = settings
        self.role = settings.role
        self.pending: dict[str, PendingWrite] = {}

    # -- prepare -------------------------------------------------------------

    def prepare_insert(self, table: str, values: dict[str, Scalar]) -> dict:
        table = self._resolve_table(table, "insert")
        if not values:
            raise WriteRejectedError("No values given to insert")
        self._check_columns(table, values)

        cols = ", ".join(quote_identifier(c) for c in values)
        marks = ", ".join(self.db.placeholder for _ in values)
        sql = f"INSERT INTO {quote_identifier(table)} ({cols}) VALUES ({marks})"
        return self._stage("insert", table, sql, list(values.values()), 1,
                           f"1 new row will be inserted into '{table}'", [])

    def prepare_update(self, table: str, values: dict[str, Scalar], where: dict[str, Scalar]) -> dict:
        table = self._resolve_table(table, "update")
        if not values:
            raise WriteRejectedError("No values given to update")
        self._check_columns(table, values)
        primary_keys = {c["name"].lower() for c in self.db.columns(table) if c["primary_key"]}
        if any(c.lower() in primary_keys for c in values):
            raise WriteRejectedError("Primary key columns cannot be updated")

        where_sql, where_params = self._build_where(table, where)
        set_sql = ", ".join(f"{quote_identifier(c)} = {self.db.placeholder}" for c in values)
        sql = f"UPDATE {quote_identifier(table)} SET {set_sql} WHERE {where_sql}"
        count, keys = self._count_matches(table, where_sql, where_params)
        return self._stage("update", table, sql, list(values.values()) + where_params, count,
                           f"{count} row(s) in '{table}' will be updated: set {values}", keys)

    def prepare_delete(self, table: str, where: dict[str, Scalar]) -> dict:
        table = self._resolve_table(table, "delete")
        where_sql, where_params = self._build_where(table, where)
        sql = f"DELETE FROM {quote_identifier(table)} WHERE {where_sql}"
        count, keys = self._count_matches(table, where_sql, where_params)
        return self._stage("delete", table, sql, where_params, count,
                           f"{count} row(s) in '{table}' will be permanently deleted", keys)

    # -- confirm / cancel ----------------------------------------------------

    def confirm(self, token: str) -> dict:
        self._purge_expired()
        write = self.pending.pop(token, None)
        if write is None:
            raise WriteRejectedError("Invalid or expired confirmation token. Prepare the write again.")
        result = self.db.run_write(write.sql, write.params, write.expected_rows)
        if write.operation != "insert":
            result.pop("last_row_id")
        return {"status": "committed", "operation": write.operation, "table": write.table, **result}

    def cancel(self, token: str) -> dict:
        if self.pending.pop(token, None) is None:
            raise WriteRejectedError("Invalid or expired confirmation token")
        return {"status": "cancelled"}

    # -- helpers -------------------------------------------------------------

    def _resolve_table(self, table: str, operation: str) -> str:
        names = {t.lower(): t for t in self.db.table_names()}
        if table.lower() not in names:
            raise WriteRejectedError(f"Unknown table '{table}'")
        real = names[table.lower()]
        check_permission(self.role, real, operation)
        return real

    def _check_columns(self, table: str, columns, *, in_where: bool = False) -> None:
        valid = {c["name"].lower() for c in self.db.columns(table)}
        for col in columns:
            if col.lower() not in valid:
                raise WriteRejectedError(f"Unknown column '{col}' in table '{table}'")
            if is_protected(table, col):
                raise WriteRejectedError(f"Column '{col}' is protected and cannot be used")
            # Filtering on a masked column would let a role test guesses of its real value.
            if in_where and is_masked(self.role, table, col):
                raise WriteRejectedError(f"Column '{col}' is masked for role '{self.role}' and cannot be filtered on")

    def _build_where(self, table: str, where: dict[str, Scalar]) -> tuple[str, list]:
        if not where:
            raise WriteRejectedError("A WHERE condition is required for update and delete")
        self._check_columns(table, where, in_where=True)
        parts, params = [], []
        for col, value in where.items():
            if value is None:
                parts.append(f"{quote_identifier(col)} IS NULL")
            else:
                parts.append(f"{quote_identifier(col)} = {self.db.placeholder}")
                params.append(value)
        return " AND ".join(parts), params

    def _count_matches(self, table: str, where_sql: str, params: list) -> tuple[int, list]:
        _, rows = self.db.run_read(f"SELECT COUNT(*) FROM {quote_identifier(table)} WHERE {where_sql}", params)
        count = rows[0][0]
        if count == 0:
            raise WriteRejectedError("No rows match the WHERE condition; nothing to change")
        if count > self.settings.max_affected_rows:
            raise WriteRejectedError(
                f"This would affect {count} rows, above the safety limit of "
                f"{self.settings.max_affected_rows}. Use a narrower WHERE condition."
            )
        pk = [c["name"] for c in self.db.columns(table) if c["primary_key"]] or ["rowid"]
        pk_sql = ", ".join(quote_identifier(c) for c in pk)
        _, key_rows = self.db.run_read(
            f"SELECT {pk_sql} FROM {quote_identifier(table)} WHERE {where_sql}", params)
        keys = [r[0] if len(r) == 1 else r for r in key_rows]
        return count, keys

    def _stage(self, operation, table, sql, params, expected_rows, summary, keys) -> dict:
        self._purge_expired()
        token = secrets.token_hex(4)
        self.pending[token] = PendingWrite(token, operation, table, sql, params, expected_rows,
                                           summary, time.monotonic() + self.settings.token_ttl_sec)
        return {
            "status": "pending_confirmation",
            "preview": summary,
            "affected_primary_keys": keys,
            "confirm_token": token,
            "expires_in_seconds": self.settings.token_ttl_sec,
            "next_step": "Show this preview to the user. Call confirm_write(token) only if they agree.",
        }

    def _purge_expired(self) -> None:
        now = time.monotonic()
        for token in [t for t, w in self.pending.items() if w.expires_at < now]:
            del self.pending[token]
