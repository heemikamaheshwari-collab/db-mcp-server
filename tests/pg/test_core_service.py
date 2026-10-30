"""Shared core: DatabaseService reads, metadata, limits and auditing against real Postgres.

Ported from v1 tests/test_server.py (MCP-level tests come back in Phase 5), plus v2 checks.
"""

import pytest

from backend.core import AccessDeniedError, QueryTimeoutError, ValidationError


# ------------------------------------------------------------------- reads

def test_query_and_truncation(core):
    svc = core("viewer", settings={"max_rows": 10})
    data = svc.run_query("SELECT * FROM orders")
    assert data["row_count"] == 10 and data["truncated"] is True
    data = svc.run_query("SELECT * FROM orders LIMIT 3")
    assert data["row_count"] == 3 and data["truncated"] is False


def test_results_are_json_safe(core):
    data = core("viewer").run_query("SELECT price, order_date FROM products, orders WHERE orders.id = 1 LIMIT 1")
    price, date = data["rows"][0]
    assert isinstance(price, float) and isinstance(date, str)


def test_masked_for_viewer_real_for_admin(core):
    viewer = core("viewer").run_query("SELECT email FROM customers WHERE id = 1")["rows"][0][0]
    admin = core("admin").run_query("SELECT email FROM customers WHERE id = 1")["rows"][0][0]
    assert "****@" in viewer and "****" not in admin and viewer.split("@")[1] == admin.split("@")[1]


def test_alias_does_not_unmask(core):
    row = core("viewer").run_query("SELECT email AS e, upper(email) AS u FROM customers LIMIT 1")["rows"][0]
    assert all("****" in v for v in row)


def test_protected_column_is_a_clear_denial(core):
    with pytest.raises(AccessDeniedError, match="protected"):
        core("admin").run_query("SELECT password_hash FROM customers")


def test_set_config_cannot_impersonate(core):
    with pytest.raises(ValidationError, match="not allowed"):
        core("regional_manager", "arjun").run_query(
            "SELECT count(*) FROM customers WHERE set_config('app.user', 'meera', true) IS NOT NULL")


def test_private_schema_denied(core):
    with pytest.raises(AccessDeniedError):
        core("admin").run_query("SELECT * FROM private.customers")


def test_regional_manager_sees_only_south(core):
    data = core("regional_manager", "arjun").run_query("SELECT DISTINCT region FROM customers")
    assert data["rows"] == [["South"]]


def test_list_tables_counts_respect_row_level_security(core):
    everyone = {t["name"]: t["rows"] for t in core("viewer").list_tables()["tables"]}
    arjun = {t["name"]: t["rows"] for t in core("regional_manager", "arjun").list_tables()["tables"]}
    assert arjun["customers"] < everyone["customers"]
    assert arjun["products"] == everyone["products"]


def test_audit_views_only_listed_for_admin(core):
    assert "audit_events" not in {t["name"] for t in core("editor").list_tables()["tables"]}
    assert "audit_events" in {t["name"] for t in core("admin").list_tables()["tables"]}


def test_query_timeout(core):
    infinite = "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) SELECT count(*) FROM n"
    with pytest.raises(QueryTimeoutError, match="time limit"):
        core("viewer", settings={"statement_timeout_ms": 300}).run_query(infinite)


def test_group_by_on_views_gets_a_helpful_hint(core):
    # SQLite (v1) accepted GROUP BY c.id alone; on views Postgres needs every column listed.
    with pytest.raises(ValidationError, match="Hint: list every non-aggregated column"):
        core("viewer").run_query("SELECT c.name, count(*) FROM customers c GROUP BY c.id")


def test_read_queries_cannot_write(core):
    # Defence in depth: even if something slipped past the validator, reads are READ ONLY.
    svc = core("editor")
    with svc.db.session(svc.user, "test", read_only=True) as conn:
        with pytest.raises(Exception, match="read-only"):
            conn.execute("UPDATE orders SET status = 'shipped' WHERE id = 1")


# --------------------------------------------------------------- metadata

def test_describe_table_hides_protected_and_marks_masked(core):
    info = core("viewer").describe_table("customers")
    cols = {c["name"]: c for c in info["columns"]}
    assert "password_hash" not in cols
    assert cols["email"]["masked"] and not cols["city"]["masked"]
    assert cols["id"]["primary_key"] and not cols["name"]["nullable"]


def test_describe_table_for_admin_is_unmasked(core):
    cols = {c["name"]: c for c in core("admin").describe_table("customers")["columns"]}
    assert not cols["email"]["masked"]


def test_describe_shows_keys_and_indexes(core):
    info = core("viewer").describe_table("orders")
    assert {"column": "customer_id", "references_table": "customers", "references_column": "id"} in info["foreign_keys"]
    assert "idx_orders_customer" in info["indexes"]


def test_describe_unknown_table(core):
    with pytest.raises(ValidationError, match="Unknown table"):
        core("viewer").describe_table("users")


def test_explain_shows_index_vs_scan(core):
    svc = core("viewer")
    indexed = svc.explain_query("SELECT * FROM orders WHERE customer_id = 3")
    scan = svc.explain_query("SELECT * FROM orders WHERE status = 'pending'")
    assert indexed["uses_index"] and not indexed["full_table_scans"]
    assert scan["full_table_scans"] and not scan["uses_index"]


def test_permissions_summary(core):
    perms = core("regional_manager", "arjun").get_my_permissions()
    assert perms["role"] == "regional_manager" and perms["row_scope"] == "region"
    assert perms["permissions"]["orders"] == ["select", "update"]
    assert perms["masked_columns"] == {"customers": ["email", "phone"]}
    assert core("admin").get_my_permissions()["masked_columns"] == {}


def test_schema_text(core):
    text = core("viewer").schema_text()
    assert "TABLE customers" in text and "MASKED" in text and "password_hash" not in text


# ------------------------------------------------------------------- audit

def test_denied_and_rejected_calls_are_audited(core):
    viewer = core("viewer", "priya", door="mcp")
    with pytest.raises(AccessDeniedError):
        viewer.delete_rows("orders", {"id": 1})
    with pytest.raises(AccessDeniedError):
        viewer.view_audit_log()
    with pytest.raises(ValidationError):
        viewer.run_query("SELECT 1; DROP TABLE orders")

    log = core("admin", "meera").view_audit_log(limit=10)["entries"]
    seen = {(e["app_user"], e["role"], e["door"], e["tool"], e["status"]) for e in log}
    assert ("priya", "viewer", "mcp", "delete_rows", "denied") in seen
    assert ("priya", "viewer", "mcp", "view_audit_log", "denied") in seen
    assert ("priya", "viewer", "mcp", "run_query", "rejected") in seen


def test_successful_calls_are_audited_with_row_count(core):
    core("editor", "rahul", door="api").run_query("SELECT * FROM orders LIMIT 7")
    entries = core("admin").view_audit_log(limit=5)["entries"]
    entry = next(e for e in entries if e["tool"] == "run_query")
    assert (entry["app_user"], entry["door"], entry["status"], entry["rows"]) == ("rahul", "api", "ok", 7)


def test_only_audit_roles_can_read_data_changes(core):
    with pytest.raises(AccessDeniedError):
        core("editor").view_data_changes()
    assert core("admin").view_data_changes()["row_count"] == 0
