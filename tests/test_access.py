import pytest

from access import AccessDeniedError, check_audit_access, check_permission, describe_role

TABLES = ["customers", "products", "orders", "order_items"]

# Expected permission matrix: (role, table) -> allowed operations
EXPECTED = {
    ("viewer", t): {"select"} for t in TABLES
} | {
    ("editor", "customers"): {"select"},
    ("editor", "products"): {"select", "insert", "update"},
    ("editor", "orders"): {"select", "insert", "update"},
    ("editor", "order_items"): {"select", "insert", "update"},
} | {
    ("admin", t): {"select", "insert", "update", "delete"} for t in TABLES
}


@pytest.mark.parametrize("role, table", sorted(EXPECTED))
@pytest.mark.parametrize("operation", ["select", "insert", "update", "delete"])
def test_permission_matrix(role, table, operation):
    if operation in EXPECTED[(role, table)]:
        check_permission(role, table, operation)
    else:
        with pytest.raises(AccessDeniedError):
            check_permission(role, table, operation)


def test_unknown_role_has_no_access():
    with pytest.raises(AccessDeniedError):
        check_permission("hacker", "orders", "select")


def test_table_names_are_case_insensitive():
    check_permission("editor", "ORDERS", "update")


def test_only_admin_can_view_audit_log():
    check_audit_access("admin")
    for role in ("viewer", "editor"):
        with pytest.raises(AccessDeniedError):
            check_audit_access(role)


def test_describe_role_lists_masked_columns():
    assert describe_role("viewer", TABLES)["masked_columns"] == {"customers": ["email", "phone"]}
    assert describe_role("admin", TABLES)["masked_columns"] == {}
