"""Fixtures for PostgreSQL tests.

Each test session builds a throwaway database (shop_test): migrations + a small seed.
The real 'shop' database is never touched. Every test gets a connection whose changes
are rolled back afterwards. All tests here are skipped if Postgres is not running.
"""

import os
import sys
from contextlib import contextmanager
from pathlib import Path

import psycopg
import psycopg.sql
import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from check_db import owner_conninfo  # noqa: E402
from migrate import migrate  # noqa: E402
from seed_pg import seed  # noqa: E402

TEST_DB = "shop_test"
SMALL = {"customers": 50, "orders": 200}   # same sizes as the v1 test template


def _admin_conn() -> psycopg.Connection:
    return psycopg.connect(owner_conninfo("postgres"), autocommit=True)


@pytest.fixture(scope="session")
def pg_db() -> str:
    """Create shop_test with all migrations and the small seed; drop it at the end."""
    try:
        admin = _admin_conn()
    except (psycopg.OperationalError, KeyError) as e:
        pytest.skip(f"PostgreSQL not available ({type(e).__name__}); run `make up`")
    with admin:
        admin.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {TEST_DB}")
    migrate(TEST_DB, verbose=False)
    seed(TEST_DB, **SMALL)
    yield TEST_DB
    with _admin_conn() as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")


@pytest.fixture(scope="session")
def seed_sizes() -> dict[str, int]:
    return dict(SMALL)


@pytest.fixture
def pg(pg_db) -> psycopg.Connection:
    """Owner connection to shop_test; everything a test changes is rolled back."""
    conn = psycopg.connect(owner_conninfo(pg_db))
    yield conn
    conn.rollback()
    conn.close()


def gateway_conninfo(dbname: str) -> str:
    """svc_gateway: the login both doors use."""
    return psycopg.conninfo.make_conninfo(
        host=os.environ["DB_HOST"], port=os.environ["DB_PORT"], dbname=dbname,
        user=os.environ["DB_GATEWAY_USER"], password=os.environ["DB_GATEWAY_PASSWORD"],
    )


@pytest.fixture
def gateway(pg_db) -> psycopg.Connection:
    """svc_gateway connection with no role set; rolled back afterwards."""
    conn = psycopg.connect(gateway_conninfo(pg_db))
    yield conn
    conn.rollback()
    conn.close()


@pytest.fixture
def as_role(pg_db):
    """Open a transaction exactly like a door will: SET LOCAL ROLE + app.user + app.door.

        with as_role("app_editor", "rahul") as conn: ...

    Everything is rolled back when the block ends.
    """
    @contextmanager
    def _as(db_role: str, user: str = "tester", door: str = "test"):
        conn = psycopg.connect(gateway_conninfo(pg_db))
        try:
            conn.execute(psycopg.sql.SQL("SET LOCAL ROLE {}").format(psycopg.sql.Identifier(db_role)))
            conn.execute("SELECT set_config('app.user', %s, true), set_config('app.door', %s, true)",
                         (user, door))
            yield conn
        finally:
            conn.rollback()
            conn.close()
    return _as
