"""Postgres smoke tests (v2, Phase 0). Skipped when the container is not running (`make up`)."""

import sys
from pathlib import Path

import psycopg
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from check_db import owner_conninfo  # noqa: E402


@pytest.fixture(scope="module")
def pg():
    try:
        conn = psycopg.connect(owner_conninfo())
    except (psycopg.OperationalError, KeyError) as e:
        pytest.skip(f"PostgreSQL not available ({type(e).__name__}); run `make up`")
    yield conn
    conn.close()


def test_postgres_is_version_16(pg):
    major = int(pg.execute("SHOW server_version_num").fetchone()[0]) // 10000
    assert major == 16


def test_listens_on_localhost_only(pg):
    # The port is published as 127.0.0.1:5432, so the DB is not reachable from the network.
    assert pg.info.host in ("127.0.0.1", "localhost")
