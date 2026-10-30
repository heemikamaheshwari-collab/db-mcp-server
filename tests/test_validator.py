import pytest

from validator import ValidationError, apply_row_limit, parse_select, referenced_tables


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
    parse_select(sql)


@pytest.mark.parametrize("sql, reason", [
    ("DROP TABLE orders", "Only SELECT"),
    ("DELETE FROM orders", "Only SELECT"),
    ("UPDATE orders SET status = 'x'", "Only SELECT"),
    ("INSERT INTO orders VALUES (1, 1, '2026-01-01', 'pending')", "Only SELECT"),
    ("PRAGMA table_info(orders)", "Only SELECT"),
    ("ATTACH DATABASE 'evil.db' AS evil", "Only SELECT"),
    ("VACUUM", "Only SELECT"),
    ("SELECT 1; DROP TABLE orders", "Exactly one statement"),
    ("SELECT * FROM orders; DELETE FROM orders", "Exactly one statement"),
    ("", "empty"),
    ("   ", "empty"),
    ("SELEC * FROM orders", None),
])
def test_unsafe_or_invalid_sql_is_rejected(sql, reason):
    with pytest.raises(ValidationError, match=reason):
        parse_select(sql)


def test_limit_added_when_missing():
    stmt, capped = apply_row_limit(parse_select("SELECT * FROM orders"), 100)
    assert capped
    assert stmt.sql().endswith("LIMIT 101")   # max_rows + 1 to detect truncation


def test_small_limit_is_kept():
    stmt, capped = apply_row_limit(parse_select("SELECT * FROM orders LIMIT 5"), 100)
    assert not capped
    assert stmt.sql().endswith("LIMIT 5")


def test_large_limit_is_capped():
    stmt, capped = apply_row_limit(parse_select("SELECT * FROM orders LIMIT 100000"), 100)
    assert capped
    assert "100000" not in stmt.sql()


def test_referenced_tables():
    stmt = parse_select("SELECT * FROM orders o JOIN customers c ON c.id = o.customer_id")
    assert referenced_tables(stmt) == {"orders", "customers"}
