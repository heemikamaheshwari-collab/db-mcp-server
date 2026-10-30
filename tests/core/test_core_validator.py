"""Shared-core validator (Postgres). v1 tests ported, plus the new v2 protections. No DB needed."""

import pytest

from backend.core.errors import AccessDeniedError, ValidationError
from backend.core.validator import apply_row_limit, parse_select, referenced_tables, to_sql

TABLES = {"customers", "products", "orders", "order_items"}
PROTECTED = {"password_hash"}


def check(sql: str):
    return parse_select(sql, TABLES, PROTECTED)


# ------------------------------------------------------------- ported from v1

@pytest.mark.parametrize("sql", [
    "SELECT * FROM orders",
    "select id, status from orders where customer_id = 3",
    "SELECT 1;",
    "WITH big AS (SELECT * FROM orders WHERE status = 'pending') SELECT COUNT(*) FROM big",
    "SELECT c.name, SUM(oi.quantity * oi.unit_price) AS total FROM customers c "
    "JOIN orders o ON o.customer_id = c.id JOIN order_items oi ON oi.order_id = o.id "
    "GROUP BY c.id ORDER BY total DESC LIMIT 5",
    "SELECT name FROM products UNION SELECT name FROM customers",
    "SELECT 1 -- ; DROP TABLE orders",
])
def test_valid_selects_are_accepted(sql):
    check(sql)


@pytest.mark.parametrize("sql, reason", [
    ("DROP TABLE orders", "Only SELECT"),
    ("DELETE FROM orders", "Only SELECT"),
    ("UPDATE orders SET status = 'x'", "Only SELECT"),
    ("INSERT INTO orders VALUES (1, 1, '2026-01-01', 'pending')", "Only SELECT"),
    ("VACUUM", "Only SELECT"),
    ("SELECT 1; DROP TABLE orders", "Exactly one statement"),
    ("SELECT * FROM orders; DELETE FROM orders", "Exactly one statement"),
    ("", "empty"),
    ("   ", "empty"),
    ("SELEC * FROM orders", None),
])
def test_unsafe_or_invalid_sql_is_rejected(sql, reason):
    with pytest.raises(ValidationError, match=reason):
        check(sql)


def test_limit_added_when_missing():
    stmt, capped = apply_row_limit(check("SELECT * FROM orders"), 100)
    assert capped and to_sql(stmt).endswith("LIMIT 101")


def test_small_limit_is_kept():
    stmt, capped = apply_row_limit(check("SELECT * FROM orders LIMIT 5"), 100)
    assert not capped and to_sql(stmt).endswith("LIMIT 5")


def test_large_limit_is_capped():
    stmt, capped = apply_row_limit(check("SELECT * FROM orders LIMIT 100000"), 100)
    assert capped and "100000" not in to_sql(stmt)


def test_referenced_tables_exclude_ctes():
    stmt = check("WITH x AS (SELECT * FROM orders) SELECT * FROM x JOIN customers c ON c.id = x.customer_id")
    assert referenced_tables(stmt) == {"orders", "customers"}


# ------------------------------------------------------------- new in v2

@pytest.mark.parametrize("sql", [
    "SELECT set_config('app.user', 'meera', true)",                 # pretend to be another user
    "SELECT pg_catalog.set_config('app.user', 'meera', true)",
    "SELECT \"set_config\"('app.user', 'meera', true)",
    "SELECT * FROM orders WHERE set_config('app.user', 'meera', true) IS NOT NULL",
    "SELECT current_setting('app.user')",
    "SELECT pg_sleep(30)",
    "SELECT query_to_xml('SELECT * FROM private.customers', true, true, '')",
    "SELECT dblink('host=evil', 'SELECT 1')",
    "SELECT lo_import('/etc/passwd')",
    "SELECT pg_read_file('/etc/passwd')",
    "SELECT nextval('private.orders_id_seq')",
    "SELECT security.customer_region(1)",
])
def test_dangerous_functions_are_blocked(sql):
    with pytest.raises(ValidationError, match="not allowed"):
        check(sql)


@pytest.mark.parametrize("sql", [
    "SELECT * FROM private.customers",
    "SELECT * FROM pg_catalog.pg_authid",
    "SELECT * FROM audit.changes",
    "SELECT * FROM otherdb.app.orders",
])
def test_other_schemas_are_denied(sql):
    with pytest.raises(AccessDeniedError, match="Only the app tables"):
        check(sql)


@pytest.mark.parametrize("sql", ["SELECT * FROM pg_roles", "SELECT * FROM information_schema.tables",
                                 "SELECT * FROM audit_events"])
def test_tables_outside_the_allowed_list_are_rejected(sql):
    with pytest.raises((ValidationError, AccessDeniedError)):
        check(sql)


@pytest.mark.parametrize("sql, reason", [
    ("SELECT * FROM orders FOR UPDATE", "Row locks"),
    ("SELECT * FROM orders FOR SHARE", "Row locks"),
    ("SELECT * INTO stolen FROM customers", "INTO"),
])
def test_locks_and_select_into_rejected(sql, reason):
    with pytest.raises(ValidationError, match=reason):
        check(sql)


@pytest.mark.parametrize("sql", [
    "SELECT password_hash FROM customers",
    "SELECT c.password_hash AS p FROM customers c",
    "SELECT id FROM customers WHERE password_hash LIKE 'a%'",
])
def test_protected_column_gives_a_clear_denial(sql):
    with pytest.raises(AccessDeniedError, match="protected"):
        check(sql)


@pytest.mark.parametrize("sql", [
    "SELECT date_trunc('month', order_date) AS m, count(*) FROM orders GROUP BY 1 ORDER BY 1",
    "SELECT to_char(order_date, 'YYYY-MM'), round(avg(quantity), 2) FROM orders o "
    "JOIN order_items i ON i.order_id = o.id GROUP BY 1",
    "SELECT name, rank() OVER (ORDER BY price DESC) FROM products",
    "SELECT split_part(email, '@', 2) AS domain, count(*) FROM customers GROUP BY 1",
    "SELECT string_agg(name, ', ') FROM products WHERE category = 'Books'",
    "SELECT age(now(), created_at) FROM customers",
    "SELECT extract(year FROM order_date), coalesce(status, 'x') FROM orders",
    "SELECT * FROM generate_series(1, 3)",
])
def test_everyday_analytics_still_work(sql):
    check(sql)
