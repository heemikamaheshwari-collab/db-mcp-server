"""Phase 0 check: can we reach PostgreSQL with the settings in .env?

Usage:  .venv/bin/python scripts/check_db.py
"""

import os
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")


def owner_conninfo(dbname: str | None = None) -> str:
    """Connection string for the owner account (migrations only). dbname overrides DB_NAME."""
    return psycopg.conninfo.make_conninfo(
        host=os.environ["DB_HOST"], port=os.environ["DB_PORT"], dbname=dbname or os.environ["DB_NAME"],
        user=os.environ["DB_OWNER_USER"], password=os.environ["DB_OWNER_PASSWORD"], connect_timeout=5,
    )


def main() -> int:
    try:
        with psycopg.connect(owner_conninfo()) as conn:
            version = conn.execute("SHOW server_version").fetchone()[0]
            db, user = conn.execute("SELECT current_database(), current_user").fetchone()
    except psycopg.OperationalError as e:
        print(f"✗ Cannot connect to PostgreSQL: {e}".strip())
        print("  Is the container running? Try: make up")
        return 1
    print(f"✓ PostgreSQL {version} reachable: database '{db}' as '{user}'")
    return 0


if __name__ == "__main__":
    sys.exit(main())
