"""Audit log: every tool call, allowed or blocked, is recorded in a separate SQLite file.

It is kept apart from the main database so the main database can stay read-only
for queries while logging still works.
"""

import json
import logging
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger(__name__)


class AuditLog:
    def __init__(self, path: Path):
        self.path = Path(path)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS audit_log (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp   TEXT NOT NULL,
                    role        TEXT NOT NULL,
                    tool        TEXT NOT NULL,
                    arguments   TEXT NOT NULL,
                    status      TEXT NOT NULL,   -- ok | denied | rejected | error
                    detail      TEXT,
                    rows        INTEGER,
                    duration_ms REAL
                )""")

    def record(self, role: str, tool: str, arguments: dict, status: str,
               detail: str | None = None, rows: int | None = None, duration_ms: float | None = None) -> None:
        try:
            with closing(sqlite3.connect(self.path)) as conn, conn:
                conn.execute(
                    "INSERT INTO audit_log (timestamp, role, tool, arguments, status, detail, rows, duration_ms) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (datetime.now(timezone.utc).isoformat(timespec="seconds"), role, tool,
                     json.dumps(arguments, default=str), status, detail, rows,
                     round(duration_ms, 2) if duration_ms is not None else None),
                )
        except sqlite3.Error:
            # A broken audit log should be visible, but must not crash the tool call.
            log.exception("Failed to write audit log entry")

    def recent(self, limit: int = 20) -> list[dict]:
        with closing(sqlite3.connect(self.path)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) | {"arguments": json.loads(r["arguments"])} for r in rows]
