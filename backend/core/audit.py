"""Application audit log: every call through a door, allowed or blocked (audit.events).

Row changes are logged separately by database triggers (audit.changes, Phase 2).
"""

import json
import logging

import psycopg

from backend.core.database import Database
from backend.core.identity import User

log = logging.getLogger(__name__)


class AuditLog:
    def __init__(self, db: Database):
        self.db = db

    def record(self, user: User, door: str, tool: str, arguments: dict, status: str,
               detail: str | None = None, rows: int | None = None, duration_ms: float | None = None) -> None:
        try:
            with self.db.gateway() as conn:
                conn.execute(
                    "INSERT INTO audit.events (app_user, role, door, tool, arguments, status, detail, rows, duration_ms) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (user.username, user.role.name, door, tool, json.dumps(arguments, default=str),
                     status, detail, rows, round(duration_ms, 2) if duration_ms is not None else None),
                )
        except psycopg.Error:
            # A broken audit log must be visible, but must not crash the request.
            log.exception("Failed to write audit event")
