"""PostgreSQL access for both doors, through one pool of svc_gateway connections.

svc_gateway has no rights of its own. Every request runs in its own transaction that
first switches into the caller's role and names the caller:

    BEGIN;
    SET TRANSACTION READ ONLY;                 -- reads only
    SET LOCAL ROLE app_editor;
    SELECT set_config('app.user', 'rahul', true), set_config('app.door', 'api', true),
           set_config('statement_timeout', '5000', true);
    ... the request ...
    COMMIT;                                    -- role, user and timeout end here

LOCAL settings vanish at the end of the transaction, and connections are reset when
they return to the pool, so one user's role can never leak into the next request.
"""

from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg import sql
from psycopg_pool import ConnectionPool

from backend.core.identity import User
from backend.core.ratelimit import RateLimiter
from backend.core.settings import Settings


def _reset(conn: psycopg.Connection) -> None:
    """Runs when a connection goes back to the pool (outside any transaction)."""
    conn.execute("RESET ROLE")
    conn.execute("RESET ALL")


class Database:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.rate_limiter = RateLimiter(settings.requests_per_minute)   # one per process, all users
        self.pool = ConnectionPool(
            settings.conninfo(),
            min_size=settings.pool_min,
            max_size=settings.pool_max,
            kwargs={"autocommit": True},      # transactions are always opened explicitly
            reset=_reset,
            name="svc_gateway",
            open=True,
        )
        self.pool.wait(timeout=10)

    def close(self) -> None:
        self.pool.close()

    @contextmanager
    def session(self, user: User, door: str, *, read_only: bool,
                timeout_ms: int | None = None) -> Iterator[psycopg.Connection]:
        """A transaction running as the user's database role. Commits on success."""
        timeout = timeout_ms if timeout_ms is not None else self.settings.statement_timeout_ms
        with self.pool.connection() as conn, conn.transaction():
            if read_only:
                conn.execute("SET TRANSACTION READ ONLY")      # must come first
            conn.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(user.role.db_role)))
            conn.execute(
                "SELECT set_config('app.user', %s, true), set_config('app.door', %s, true), "
                "set_config('statement_timeout', %s, true)",
                (user.username, door, str(timeout)),
            )
            yield conn

    @contextmanager
    def gateway(self) -> Iterator[psycopg.Connection]:
        """A transaction as svc_gateway itself: only audit.events and pending writes."""
        with self.pool.connection() as conn, conn.transaction():
            yield conn
