"""Database adapter.

All SQLite-specific code lives in this module. The rest of the server only uses
the methods of SQLiteAdapter, so supporting another database (PostgreSQL,
MySQL) means writing another adapter with the same methods.
"""

import sqlite3
import time
from contextlib import closing
from collections.abc import Callable, Sequence
from pathlib import Path


class QueryTimeoutError(Exception):
    pass


class RowLimitExceededError(Exception):
    pass


def quote_identifier(name: str) -> str:
    """Quote a table/column name. Names must already be checked against the schema."""
    return '"' + name.replace('"', '""') + '"'


class SQLiteAdapter:
    dialect = "sqlite"      # sqlglot dialect name
    placeholder = "?"       # parameter placeholder style

    def __init__(self, path: Path, timeout_sec: float = 5.0):
        self.path = Path(path)
        self.timeout_sec = timeout_sec
        if not self.path.exists():
            raise FileNotFoundError(f"Database not found: {self.path}. Run seed_db.py first.")

    # -- connections ---------------------------------------------------------

    def read_connection(self, functions: dict[str, Callable] | None = None) -> sqlite3.Connection:
        """Open a connection that the database itself refuses to write through."""
        conn = sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True)
        conn.execute("PRAGMA query_only = ON")
        for name, fn in (functions or {}).items():
            conn.create_function(name, 1, fn, deterministic=True)

        deadline = time.monotonic() + self.timeout_sec
        # Called every 10k VM instructions; returning 1 aborts the query.
        conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 10_000)
        return conn

    def write_connection(self) -> sqlite3.Connection:
        # isolation_level=None: we control BEGIN/COMMIT/ROLLBACK explicitly.
        conn = sqlite3.connect(self.path, isolation_level=None)
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    # -- schema --------------------------------------------------------------

    def table_names(self) -> list[str]:
        with closing(self.read_connection()) as conn:
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        return [r[0] for r in rows]

    def columns(self, table: str) -> list[dict]:
        with closing(self.read_connection()) as conn:
            rows = conn.execute(f"PRAGMA table_info({quote_identifier(table)})").fetchall()
        return [
            {"name": r[1], "type": r[2], "nullable": not r[3], "default": r[4], "primary_key": bool(r[5])}
            for r in rows
        ]

    def foreign_keys(self, table: str) -> list[dict]:
        with closing(self.read_connection()) as conn:
            rows = conn.execute(f"PRAGMA foreign_key_list({quote_identifier(table)})").fetchall()
        return [{"column": r[3], "references_table": r[2], "references_column": r[4]} for r in rows]

    def indexes(self, table: str) -> list[str]:
        with closing(self.read_connection()) as conn:
            rows = conn.execute(f"PRAGMA index_list({quote_identifier(table)})").fetchall()
        return [r[1] for r in rows if not r[1].startswith("sqlite_autoindex")]

    def row_count(self, table: str) -> int:
        with closing(self.read_connection()) as conn:
            return conn.execute(f"SELECT COUNT(*) FROM {quote_identifier(table)}").fetchone()[0]

    # -- queries -------------------------------------------------------------

    def run_read(self, sql: str, params: Sequence = (),
                 functions: dict[str, Callable] | None = None) -> tuple[list[str], list[list]]:
        with closing(self.read_connection(functions)) as conn:
            try:
                cur = conn.execute(sql, params)
                columns = [d[0] for d in cur.description or []]
                rows = [list(r) for r in cur.fetchall()]
            except sqlite3.OperationalError as e:
                if "interrupted" in str(e):
                    raise QueryTimeoutError(f"Query exceeded {self.timeout_sec}s timeout") from e
                raise
        return columns, rows

    def explain(self, sql: str, functions: dict[str, Callable] | None = None) -> list[str]:
        _, rows = self.run_read(f"EXPLAIN QUERY PLAN {sql}", functions=functions)
        return [r[3] for r in rows]   # (id, parent, notused, detail)

    def run_write(self, sql: str, params: Sequence, expected_rows: int) -> dict:
        """Run one write in a transaction; roll back unless exactly expected_rows change."""
        with closing(self.write_connection()) as conn:
            conn.execute("BEGIN IMMEDIATE")   # take the write lock now
            try:
                cur = conn.execute(sql, params)
                if cur.rowcount != expected_rows:
                    raise RowLimitExceededError(
                        f"Write would change {cur.rowcount} row(s) but the preview showed "
                        f"{expected_rows}. Data changed since the preview; rolled back."
                    )
                conn.execute("COMMIT")
                return {"rows_affected": cur.rowcount, "last_row_id": cur.lastrowid}
            except Exception:
                conn.execute("ROLLBACK")
                raise

