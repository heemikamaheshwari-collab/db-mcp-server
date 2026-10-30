"""Phase 1: the Postgres schema and data match v1 and enforce the same rules."""

import sqlite3
from contextlib import closing
from decimal import Decimal

import psycopg
import pytest
from psycopg import errors

from seed_db import create_database

TABLES = ("customers", "products", "orders", "order_items")


@pytest.fixture(scope="module")
def sqlite_twin(tmp_path_factory, seed_sizes):
    """The v1 SQLite database built with the same seed and sizes as shop_test."""
    path = create_database(tmp_path_factory.mktemp("v1") / "shop.db", **seed_sizes)
    with closing(sqlite3.connect(path)) as conn:
        yield conn


def _violation(pg: psycopg.Connection, sql: str, params=()):
    """Run sql inside a savepoint and return the error it raised (or None)."""
    try:
        with pg.transaction():
            pg.execute(sql, params)
    except psycopg.errors.IntegrityError as e:
        return e
    return None


# --------------------------------------------------------------------- data

@pytest.mark.parametrize("table", TABLES)
def test_row_counts_match_v1(pg, sqlite_twin, table):
    expected = sqlite_twin.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    assert pg.execute(f"SELECT count(*) FROM private.{table}").fetchone()[0] == expected


def test_revenue_matches_v1(pg, sqlite_twin):
    expected = sqlite_twin.execute("SELECT SUM(quantity * unit_price) FROM order_items").fetchone()[0]
    actual = pg.execute("SELECT sum(quantity * unit_price) FROM private.order_items").fetchone()[0]
    assert actual == Decimal(str(expected))


def test_customers_identical_to_v1(pg, sqlite_twin):
    v1 = sqlite_twin.execute("SELECT id, name, email, city FROM customers ORDER BY id").fetchall()
    v2 = pg.execute("SELECT id, name, email, city FROM private.customers ORDER BY id").fetchall()
    assert v2 == v1


def test_every_customer_has_a_valid_region(pg, seed_sizes):
    regions = dict(pg.execute("SELECT region, count(*) FROM private.customers GROUP BY region").fetchall())
    assert set(regions) == {"North", "South", "East", "West"}
    assert sum(regions.values()) == seed_sizes["customers"]


def test_new_rows_get_the_next_id(pg):
    max_id = pg.execute("SELECT max(id) FROM private.products").fetchone()[0]
    new_id = pg.execute(
        "INSERT INTO private.products (name, category, price) VALUES ('Test', 'Books', 10) RETURNING id"
    ).fetchone()[0]
    assert new_id == max_id + 1


def test_demo_indexes_exist(pg):
    names = {r[0] for r in pg.execute("SELECT indexname FROM pg_indexes WHERE schemaname = 'private'")}
    assert {"idx_orders_customer", "idx_order_items_order", "idx_customers_region"} <= names


# ---------------------------------------------------------------- constraints

def test_price_must_be_positive(pg):
    assert isinstance(_violation(pg, "UPDATE private.products SET price = 0 WHERE id = 1"),
                      errors.CheckViolation)


def test_stock_cannot_be_negative(pg):
    assert isinstance(_violation(pg, "UPDATE private.products SET stock = -1 WHERE id = 1"),
                      errors.CheckViolation)


def test_status_must_be_known(pg):
    assert isinstance(_violation(pg, "UPDATE private.orders SET status = 'lost' WHERE id = 1"),
                      errors.CheckViolation)


def test_region_must_be_known(pg):
    assert isinstance(_violation(pg, "UPDATE private.customers SET region = 'Central' WHERE id = 1"),
                      errors.CheckViolation)


def test_order_needs_an_existing_customer(pg):
    assert isinstance(
        _violation(pg, "INSERT INTO private.orders (customer_id, status) VALUES (999999, 'pending')"),
        errors.ForeignKeyViolation)


def test_cannot_delete_an_order_that_has_items(pg):
    assert isinstance(_violation(pg, "DELETE FROM private.orders WHERE id = 1"),
                      errors.ForeignKeyViolation)


def test_email_is_unique(pg):
    email = pg.execute("SELECT email FROM private.customers WHERE id = 1").fetchone()[0]
    assert isinstance(_violation(pg, "UPDATE private.customers SET email = %s WHERE id = 2", (email,)),
                      errors.UniqueViolation)
