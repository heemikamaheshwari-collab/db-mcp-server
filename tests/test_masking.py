import sqlite3

import pytest

from masking import MASK_FUNCTION, apply_column_policy, mask_value
from validator import parse_select


def run(adapter, sql, role):
    stmt = apply_column_policy(parse_select(sql), role, adapter)
    return adapter.run_read(stmt.sql(dialect="sqlite"), functions={MASK_FUNCTION: mask_value})


def all_values(rows):
    return [str(v) for r in rows for v in r]


def test_mask_value():
    assert mask_value("rahul.sharma@gmail.com") == "r****@gmail.com"
    assert mask_value("+919876543210") == "+9*********10"
    assert mask_value("123") == "***"
    assert mask_value(None) is None


def test_viewer_sees_masked_email(adapter):
    cols, rows = run(adapter, "SELECT email FROM customers", "viewer")
    assert all("****@" in v for v in all_values(rows))


def test_admin_sees_real_email(adapter):
    _, rows = run(adapter, "SELECT email FROM customers", "admin")
    assert not any("****" in v for v in all_values(rows))


@pytest.mark.parametrize("sql", [
    "SELECT email AS e FROM customers",                                 # alias
    "SELECT UPPER(email) FROM customers",                               # function
    "SELECT SUBSTR(email, 2, 30) FROM customers",                       # substring
    "SELECT x FROM (SELECT email AS x FROM customers)",                 # subquery
    "WITH t AS (SELECT * FROM customers) SELECT email FROM t",          # CTE
    "SELECT name FROM products UNION SELECT email FROM customers",      # union
    "SELECT * FROM customers",                                          # star
    "SELECT c.email FROM main.customers AS c",                          # schema + alias
    "SELECT email FROM CUSTOMERS",                                      # case
])
def test_masking_cannot_be_bypassed(adapter, sql):
    _, real_rows = run(adapter, "SELECT email FROM customers", "admin")
    real_emails = {r[0].lower() for r in real_rows}
    _, rows = run(adapter, sql, "viewer")
    leaked = [v for v in all_values(rows) if v.lower() in real_emails or v.lower()[1:] in
              {e[1:] for e in real_emails}]
    assert leaked == []


def test_where_on_masked_column_only_matches_masked_value(adapter):
    _, real = run(adapter, "SELECT email FROM customers LIMIT 1", "admin")
    _, rows = run(adapter, f"SELECT id FROM customers WHERE email = '{real[0][0]}'", "viewer")
    assert rows == []   # the viewer's query only sees masked emails, so guessing doesn't work


def test_masked_columns_still_usable_for_counts_and_joins(adapter):
    _, rows = run(adapter, "SELECT COUNT(*) FROM customers c JOIN orders o ON o.customer_id = c.id", "viewer")
    assert rows[0][0] > 0


@pytest.mark.parametrize("role", ["viewer", "editor", "admin"])
def test_protected_column_hidden_from_every_role(adapter, role):
    with pytest.raises(sqlite3.OperationalError, match="no such column"):
        run(adapter, "SELECT password_hash FROM customers", role)
    cols, _ = run(adapter, "SELECT * FROM customers", role)
    assert "password_hash" not in cols
