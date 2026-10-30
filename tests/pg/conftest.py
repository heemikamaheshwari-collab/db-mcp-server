"""Fixtures for PostgreSQL tests.

Each test session builds a throwaway database (shop_test): migrations + a small seed.
The real 'shop' database is never touched. Every test gets a connection whose changes
are rolled back afterwards. All tests here are skipped if Postgres is not running.
"""

import sys
from pathlib import Path

import psycopg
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
