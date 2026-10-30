import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import Settings  # noqa: E402
from db import SQLiteAdapter  # noqa: E402
from seed_db import create_database  # noqa: E402


@pytest.fixture(scope="session")
def template_db(tmp_path_factory) -> Path:
    """Seed one database per test session; each test gets a fresh copy of it."""
    return create_database(tmp_path_factory.mktemp("template") / "shop.db", customers=50, orders=200)


@pytest.fixture
def db_path(template_db, tmp_path) -> Path:
    path = tmp_path / "shop.db"
    path.write_bytes(template_db.read_bytes())
    return path


@pytest.fixture
def adapter(db_path) -> SQLiteAdapter:
    return SQLiteAdapter(db_path, timeout_sec=2)


@pytest.fixture
def make_settings(db_path, tmp_path):
    def _make(role: str = "viewer", **overrides) -> Settings:
        return Settings(db_path=db_path, audit_db_path=tmp_path / "audit.db", role=role, **overrides)
    return _make


@pytest.fixture
def anyio_backend():
    return "asyncio"
