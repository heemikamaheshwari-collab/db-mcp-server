"""Load the sample shop data into PostgreSQL.

The data is produced by v1's own seed_db.create_database() into a temporary SQLite file
and copied across, so Postgres holds exactly the same rows as v1 (same seed). The only
addition is customers.region, assigned with its own random generator so v1 is unaffected.

Usage:  .venv/bin/python scripts/seed_pg.py            # replaces all shop data
        --db NAME  --customers N  --orders N           # tests use a smaller data set
"""

import argparse
import random
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from seed_db import create_database  # noqa: E402  (v1 data generator, unchanged)

from check_db import owner_conninfo  # noqa: E402

REGIONS = ("North", "South", "East", "West")

# Regional managers and the regions they may see (row-level security, Phase 2).
DEMO_SCOPES = [("arjun", "South")]

# Copied in foreign-key order. Columns must exist in both SQLite (v1) and Postgres.
TABLES = {
    "customers":   ["id", "name", "email", "phone", "city", "password_hash", "created_at"],
    "products":    ["id", "name", "category", "price", "stock"],
    "orders":      ["id", "customer_id", "order_date", "status"],
    "order_items": ["id", "order_id", "product_id", "quantity", "unit_price"],
}


def seed(dbname: str | None = None, customers: int = 200, orders: int = 1000, seed: int = 42) -> dict[str, int]:
    """Replace all shop data. Returns row counts per table."""
    region_rng = random.Random(f"regions-{seed}")
    with tempfile.TemporaryDirectory() as tmp:
        source = create_database(Path(tmp) / "shop.db", customers=customers, orders=orders, seed=seed)
        with closing(sqlite3.connect(source)) as src:
            data = {t: src.execute(f"SELECT {', '.join(cols)} FROM {t} ORDER BY id").fetchall()
                    for t, cols in TABLES.items()}

    data["customers"] = [row + (region_rng.choice(REGIONS),) for row in data["customers"]]
    columns = dict(TABLES, customers=TABLES["customers"] + ["region"])

    with psycopg.connect(owner_conninfo(dbname)) as conn:   # one transaction: all or nothing
        # Bulk load is not an audited change: skip triggers (audit) for this transaction only.
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute("TRUNCATE " + ", ".join(f"private.{t}" for t in TABLES) + " RESTART IDENTITY CASCADE")
        for table, rows in data.items():
            with conn.cursor().copy(f"COPY private.{table} ({', '.join(columns[table])}) FROM STDIN") as copy:
                for row in rows:
                    copy.write_row(row)
            # Explicit ids were loaded, so move each identity sequence past them.
            conn.execute(
                f"SELECT setval(pg_get_serial_sequence('private.{table}', 'id'), "
                f"(SELECT coalesce(max(id), 0) + 1 FROM private.{table}), false)"
            )
        conn.execute("TRUNCATE security.user_scope")
        with conn.cursor() as cur:
            cur.executemany("INSERT INTO security.user_scope (username, region) VALUES (%s, %s)", DEMO_SCOPES)
        return {t: conn.execute(f"SELECT count(*) FROM private.{t}").fetchone()[0] for t in TABLES}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", help="database name (default: DB_NAME from .env)")
    parser.add_argument("--customers", type=int, default=200)
    parser.add_argument("--orders", type=int, default=1000)
    args = parser.parse_args()
    try:
        counts = seed(args.db, args.customers, args.orders)
    except psycopg.Error as e:
        print(f"✗ {e}".strip(), file=sys.stderr)
        print("  Did you run `make migrate` first?", file=sys.stderr)
        return 1
    for table, n in counts.items():
        print(f"  {table:12} {n:>5} rows")
    print("✓ Shop data loaded into PostgreSQL")
    return 0


if __name__ == "__main__":
    sys.exit(main())
