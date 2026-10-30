"""Apply database migrations from db/migrations.

Two kinds of files:
  NNN_name.sql   versioned: applied once, in order. Editing one after it was applied is an
                 error, so the database can never silently drift from the files.
  R__name.sql    repeatable: re-applied whenever its content changes, after all versioned
                 files (used for generated grants in Phase 2).

Each file runs in its own transaction, together with its schema_migrations record.

Usage:  .venv/bin/python scripts/migrate.py            # apply pending migrations
        .venv/bin/python scripts/migrate.py --status   # show what is applied / pending
        .venv/bin/python scripts/migrate.py --reset    # DROP everything, then apply all
        --db NAME                                      # target another database (tests)
"""

import argparse
import hashlib
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import psycopg
import psycopg.sql

from check_db import owner_conninfo

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "db" / "migrations"
APP_SCHEMAS = ("private", "app", "security", "audit")
LOCK_ID = 7_410_001   # pg_advisory_lock key: only one migrate run at a time

VERSIONED = re.compile(r"^(\d{3})_[a-z0-9_]+\.sql$")
REPEATABLE = re.compile(r"^R__[a-z0-9_]+\.sql$")


class MigrationError(RuntimeError):
    pass


@dataclass(frozen=True)
class Migration:
    name: str
    sql: str
    repeatable: bool

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.sql.encode()).hexdigest()


def load_migrations(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    versioned, repeatable = [], []
    for path in sorted(directory.glob("*.sql")):
        if VERSIONED.match(path.name):
            versioned.append(Migration(path.name, path.read_text(), False))
        elif REPEATABLE.match(path.name):
            repeatable.append(Migration(path.name, path.read_text(), True))
        else:
            raise MigrationError(f"Unrecognised migration file name: {path.name}")
    numbers = [m.name[:3] for m in versioned]
    if len(numbers) != len(set(numbers)):
        raise MigrationError("Two versioned migrations share the same number")
    return versioned + repeatable


def _ensure_table(conn: psycopg.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS public.schema_migrations (
            name       text PRIMARY KEY,
            checksum   text NOT NULL,
            applied_at timestamptz NOT NULL DEFAULT now()
        )""")


def _applied(conn: psycopg.Connection) -> dict[str, str]:
    return dict(conn.execute("SELECT name, checksum FROM public.schema_migrations").fetchall())


def migrate(dbname: str | None = None, directory: Path = MIGRATIONS_DIR, verbose: bool = True) -> list[str]:
    """Apply pending migrations. Returns the names of the files applied."""
    migrations = load_migrations(directory)
    done: list[str] = []
    with psycopg.connect(owner_conninfo(dbname), autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (LOCK_ID,))
        try:
            _ensure_table(conn)
            applied = _applied(conn)
            for m in migrations:
                previous = applied.get(m.name)
                if previous == m.checksum:
                    continue
                if previous is not None and not m.repeatable:
                    raise MigrationError(
                        f"{m.name} was already applied but its content has changed. "
                        "Never edit an applied migration; add a new numbered file instead."
                    )
                with conn.transaction():
                    conn.execute(m.sql)
                    conn.execute(
                        "INSERT INTO public.schema_migrations (name, checksum) VALUES (%s, %s) "
                        "ON CONFLICT (name) DO UPDATE SET checksum = EXCLUDED.checksum, applied_at = now()",
                        (m.name, m.checksum),
                    )
                done.append(m.name)
                if verbose:
                    print(f"  applied {m.name}")
            _set_gateway_password(conn)
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_ID,))
    return done


def _set_gateway_password(conn: psycopg.Connection) -> None:
    """Give svc_gateway its password from .env (kept out of the migration files)."""
    password = os.environ.get("DB_GATEWAY_PASSWORD")
    exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = 'svc_gateway'").fetchone()
    if password and exists:
        conn.execute(psycopg.sql.SQL("ALTER ROLE svc_gateway WITH LOGIN PASSWORD {}").format(password))


def reset(dbname: str | None = None) -> None:
    """Drop all application schemas and the migration history (data is lost)."""
    with psycopg.connect(owner_conninfo(dbname), autocommit=True) as conn, conn.transaction():
        for schema in APP_SCHEMAS:
            conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        conn.execute("DROP TABLE IF EXISTS public.schema_migrations")


def status(dbname: str | None = None) -> None:
    with psycopg.connect(owner_conninfo(dbname), autocommit=True) as conn:
        _ensure_table(conn)
        applied = _applied(conn)
    for m in load_migrations():
        state = ("applied" if applied.get(m.name) == m.checksum
                 else "CHANGED" if m.name in applied else "pending")
        print(f"  {state:8} {m.name}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", help="database name (default: DB_NAME from .env)")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--status", action="store_true", help="show migration status")
    group.add_argument("--reset", action="store_true", help="drop all schemas, then migrate")
    args = parser.parse_args()
    try:
        if args.status:
            status(args.db)
            return 0
        if args.reset:
            reset(args.db)
            print("  reset: dropped schemas", ", ".join(APP_SCHEMAS))
        applied = migrate(args.db)
        print(f"✓ {len(applied)} migration(s) applied" if applied else "✓ Database is up to date")
        return 0
    except (MigrationError, psycopg.Error) as e:
        print(f"✗ {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
