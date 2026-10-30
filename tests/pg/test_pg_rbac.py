"""Phase 2: the database itself enforces policy/policy.yaml.

Every test connects as svc_gateway and switches role per transaction, exactly like the
doors will. Expected results come from policy.yaml, so the database and the policy file
can never silently disagree.
"""

import re

import psycopg
import pytest
from psycopg import errors

from backend.core.policy import OPERATIONS, load_policy
from masking import mask_value   # v1 masking: v2 must mask identically

POLICY = load_policy()
ROLES = sorted(POLICY.roles.values(), key=lambda r: r.name)
DB_ROLES = [r.db_role for r in ROLES]

# A harmless column per table for zero-row write probes.
PROBE_COLUMN = {"customers": "name", "products": "stock", "orders": "status", "order_items": "quantity"}


def probe_sql(table: str, operation: str) -> str:
    """A statement that needs `operation` on app.<table> but touches no rows."""
    col = PROBE_COLUMN[table]
    return {
        "select": f"SELECT 1 FROM app.{table} WHERE false",
        "insert": f"INSERT INTO app.{table} ({col}) SELECT {col} FROM app.{table} WHERE false",
        "update": f"UPDATE app.{table} SET {col} = {col} WHERE false",
        "delete": f"DELETE FROM app.{table} WHERE false",
    }[operation]


def raises(conn: psycopg.Connection, sql: str, params=()) -> type[Exception] | None:
    """Run sql in a savepoint; return the error class it raised, or None."""
    try:
        with conn.transaction():
            conn.execute(sql, params)
    except psycopg.Error as e:
        return type(e)
    return None


# ------------------------------------------------------------ table permissions

@pytest.mark.parametrize("role", ROLES, ids=lambda r: r.name)
@pytest.mark.parametrize("table", POLICY.tables)
@pytest.mark.parametrize("operation", OPERATIONS)
def test_table_permissions_match_policy(as_role, role, table, operation):
    with as_role(role.db_role) as conn:
        error = raises(conn, probe_sql(table, operation))
    if role.allows(table, operation):
        assert error is None, f"{role.name} should be allowed to {operation} {table}"
    else:
        assert error is errors.InsufficientPrivilege, f"{role.name} must not {operation} {table}"


def test_policy_sanity():
    """Guard against a policy edit that silently weakens the demo roles."""
    viewer, editor = POLICY.roles["viewer"], POLICY.roles["editor"]
    assert not any(viewer.allows(t, op) for t in POLICY.tables for op in ("insert", "update", "delete"))
    assert not any(editor.allows(t, "delete") for t in POLICY.tables)
    assert not editor.allows("customers", "update")


@pytest.mark.parametrize("db_role", DB_ROLES)
@pytest.mark.parametrize("table", POLICY.tables)
def test_no_role_can_read_private_tables_wholesale(as_role, db_role, table):
    with as_role(db_role) as conn:
        assert raises(conn, f"SELECT * FROM private.{table}") is errors.InsufficientPrivilege


def test_gateway_alone_has_no_rights(gateway):
    assert raises(gateway, "SELECT 1 FROM app.orders") is errors.InsufficientPrivilege
    assert raises(gateway, "SELECT 1 FROM private.orders") is errors.InsufficientPrivilege


@pytest.mark.parametrize("target", ["app_view_owner", "platform_owner", "postgres"])
def test_gateway_cannot_become_a_powerful_role(gateway, target):
    assert raises(gateway, f'SET ROLE "{target}"') in (errors.InsufficientPrivilege, errors.InvalidParameterValue)


def test_unqualified_names_resolve_to_the_safe_views(as_role):
    with as_role("app_viewer") as conn:
        assert conn.execute("SELECT count(*) FROM orders").fetchone()[0] > 0


# ------------------------------------------------------------- column masking

@pytest.mark.parametrize("role", ROLES, ids=lambda r: r.name)
@pytest.mark.parametrize("table,column", [(t, c) for t, cols in POLICY.masked_columns.items() for c in sorted(cols)])
def test_masking_matches_policy_and_v1(pg, as_role, role, table, column):
    real = pg.execute(f"SELECT id, {column} FROM private.{table} ORDER BY id LIMIT 20").fetchall()
    with as_role(role.db_role, user="arjun" if role.row_scope else "tester") as conn:
        seen = dict(conn.execute(f"SELECT id, {column} FROM app.{table} ORDER BY id LIMIT 200").fetchall())
    for row_id, value in real:
        if row_id not in seen:          # outside a scoped role's regions
            continue
        expected = value if role.unmasked else mask_value(value)
        assert seen[row_id] == expected


def test_masked_email_looks_masked(as_role):
    with as_role("app_viewer") as conn:
        emails = [r[0] for r in conn.execute("SELECT email FROM app.customers")]
    assert all(re.fullmatch(r".\*\*\*\*@.+", e) for e in emails)


def test_filtering_on_masked_column_sees_only_masked_values(pg, as_role):
    real = pg.execute("SELECT email FROM private.customers WHERE id = 1").fetchone()[0]
    with as_role("app_viewer") as conn:
        hits = conn.execute("SELECT count(*) FROM app.customers WHERE email = %s", (real,)).fetchone()[0]
    assert hits == 0     # cannot confirm a guessed real value


# --------------------------------------------------------- protected columns

@pytest.mark.parametrize("db_role", DB_ROLES)
def test_password_hash_not_in_view(as_role, db_role):
    with as_role(db_role, user="arjun") as conn:
        assert raises(conn, "SELECT password_hash FROM app.customers") is errors.UndefinedColumn


@pytest.mark.parametrize("db_role", DB_ROLES)
def test_password_hash_not_readable_in_private_table(as_role, db_role):
    with as_role(db_role) as conn:
        assert raises(conn, "SELECT password_hash FROM private.customers") is errors.InsufficientPrivilege


# --------------------------------------------------------- row-level security

def _south_counts(pg) -> dict[str, int]:
    return {
        "customers": pg.execute("SELECT count(*) FROM private.customers WHERE region = 'South'").fetchone()[0],
        "orders": pg.execute(
            "SELECT count(*) FROM private.orders o JOIN private.customers c ON c.id = o.customer_id "
            "WHERE c.region = 'South'").fetchone()[0],
        "order_items": pg.execute(
            "SELECT count(*) FROM private.order_items i JOIN private.orders o ON o.id = i.order_id "
            "JOIN private.customers c ON c.id = o.customer_id WHERE c.region = 'South'").fetchone()[0],
    }


@pytest.mark.parametrize("table", ["customers", "orders", "order_items"])
def test_regional_manager_sees_only_own_region(pg, as_role, table):
    expected = _south_counts(pg)[table]
    with as_role("app_regional", user="arjun") as conn:
        assert conn.execute(f"SELECT count(*) FROM app.{table}").fetchone()[0] == expected
        if table == "customers":
            assert {r[0] for r in conn.execute("SELECT DISTINCT region FROM app.customers")} == {"South"}


def test_regional_manager_sees_all_products(pg, as_role):
    total = pg.execute("SELECT count(*) FROM private.products").fetchone()[0]
    with as_role("app_regional", user="arjun") as conn:
        assert conn.execute("SELECT count(*) FROM app.products").fetchone()[0] == total


def test_regional_user_without_scope_sees_nothing(as_role):
    with as_role("app_regional", user="nobody") as conn:
        assert conn.execute("SELECT count(*) FROM app.customers").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM app.orders").fetchone()[0] == 0


@pytest.mark.parametrize("db_role", ["app_viewer", "app_editor", "app_admin"])
def test_unscoped_roles_see_every_region(pg, as_role, db_role):
    total = pg.execute("SELECT count(*) FROM private.customers").fetchone()[0]
    with as_role(db_role) as conn:
        assert conn.execute("SELECT count(*) FROM app.customers").fetchone()[0] == total


def _order_in(pg, region: str) -> int:
    return pg.execute(
        "SELECT o.id FROM private.orders o JOIN private.customers c ON c.id = o.customer_id "
        "WHERE c.region = %s ORDER BY o.id LIMIT 1", (region,)).fetchone()[0]


def _customer_in(pg, region: str) -> int:
    return pg.execute("SELECT id FROM private.customers WHERE region = %s ORDER BY id LIMIT 1",
                      (region,)).fetchone()[0]


def test_regional_manager_can_update_own_region_only(pg, as_role):
    south, north = _order_in(pg, "South"), _order_in(pg, "North")
    with as_role("app_regional", user="arjun") as conn:
        assert conn.execute("UPDATE app.orders SET status = 'shipped' WHERE id = %s", (south,)).rowcount == 1
        assert conn.execute("UPDATE app.orders SET status = 'shipped' WHERE id = %s", (north,)).rowcount == 0
        assert conn.execute("SELECT count(*) FROM app.orders WHERE id = %s", (north,)).fetchone()[0] == 0


def test_regional_manager_cannot_move_an_order_out_of_region(pg, as_role):
    south_order, north_customer = _order_in(pg, "South"), _customer_in(pg, "North")
    with as_role("app_regional", user="arjun") as conn:
        error = raises(conn, "UPDATE app.orders SET customer_id = %s WHERE id = %s", (north_customer, south_order))
    assert error is errors.InsufficientPrivilege      # "new row violates row-level security policy"


def test_only_the_gateway_can_name_the_end_user(pg):
    # Any other login is always itself, whatever it puts in app.user.
    pg.execute("SELECT set_config('app.user', 'arjun', true)")
    assert pg.execute("SELECT security.current_app_user()").fetchone()[0] == pg.info.user


# ------------------------------------------------ writes through app.customers

def test_admin_can_update_customer_through_masked_view(pg, as_role):
    real_email = pg.execute("SELECT email FROM private.customers WHERE id = 1").fetchone()[0]
    with as_role("app_admin", user="meera") as conn:
        assert conn.execute("UPDATE app.customers SET name = 'Renamed' WHERE id = 1").rowcount == 1
        name, email = conn.execute("SELECT name, email FROM app.customers WHERE id = 1").fetchone()
    assert (name, email) == ("Renamed", real_email)     # real email kept, not overwritten


def test_admin_can_insert_customer(as_role):
    with as_role("app_admin", user="meera") as conn:
        new_id = conn.execute(
            "INSERT INTO app.customers (name, email, region) VALUES ('New', 'new@example.com', 'East') RETURNING id"
        ).fetchone()[0]
        assert conn.execute("SELECT email FROM app.customers WHERE id = %s", (new_id,)).fetchone()[0] == "new@example.com"


def test_customer_primary_key_cannot_change(as_role):
    with as_role("app_admin") as conn:
        assert raises(conn, "UPDATE app.customers SET id = 999999 WHERE id = 1") is errors.InsufficientPrivilege


def test_cannot_delete_customer_with_orders(as_role):
    with as_role("app_admin") as conn:
        assert raises(conn, "DELETE FROM app.customers WHERE id IN (SELECT customer_id FROM app.orders LIMIT 1)") \
            is errors.ForeignKeyViolation


# -------------------------------------------------------------------- audit

def test_every_change_is_audited_with_user_role_and_door(as_role):
    with as_role("app_editor", user="rahul", door="api") as conn:
        conn.execute("UPDATE app.orders SET status = 'shipped' WHERE id = 9")
        conn.execute("SET LOCAL ROLE app_admin")       # read back inside the same transaction
        row = conn.execute(
            "SELECT app_user, db_role, door, table_name, operation, row_id, "
            "old_data->>'status', new_data->>'status' FROM app.audit_changes ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert row[:6] == ("rahul", "app_editor", "api", "orders", "UPDATE", 9)
    assert row[7] == "shipped"


def test_audit_never_stores_password_hash(as_role):
    with as_role("app_admin", user="meera") as conn:
        conn.execute("UPDATE app.customers SET city = 'Pune' WHERE id = 2")
        old, new = conn.execute(
            "SELECT old_data, new_data FROM app.audit_changes ORDER BY id DESC LIMIT 1").fetchone()
    assert "password_hash" not in old and "password_hash" not in new
    assert new["city"] == "Pune"


def test_seed_does_not_create_audit_rows(pg):
    assert pg.execute("SELECT count(*) FROM audit.changes").fetchone()[0] == 0


@pytest.mark.parametrize("sql", [
    "UPDATE audit.changes SET app_user = 'x'",
    "DELETE FROM audit.changes",
    "TRUNCATE audit.changes",
    "DELETE FROM audit.events",
])
def test_audit_is_append_only_even_for_the_owner(pg, sql):
    pg.execute("INSERT INTO audit.events (door, tool, status) VALUES ('test', 't', 'ok')")
    pg.execute("INSERT INTO audit.changes (db_role, table_name, operation) VALUES ('x', 't', 'UPDATE')")
    assert raises(pg, sql) is errors.InsufficientPrivilege


def test_gateway_can_only_append_events(gateway):
    gateway.execute("INSERT INTO audit.events (door, tool, status) VALUES ('mcp', 'run_query', 'ok')")
    assert raises(gateway, "UPDATE audit.events SET status = 'error'") is errors.InsufficientPrivilege
    assert raises(gateway, "SELECT * FROM audit.events") is errors.InsufficientPrivilege


@pytest.mark.parametrize("role", ROLES, ids=lambda r: r.name)
def test_audit_log_readable_only_by_audit_roles(as_role, role):
    with as_role(role.db_role) as conn:
        error = raises(conn, "SELECT 1 FROM app.audit_events WHERE false")
    assert (error is None) == role.audit


# ------------------------------------------------------------ generated grants

def test_grants_file_matches_policy():
    # Loaded by path: the name `db` is taken by v1's db.py.
    import importlib.util
    from pathlib import Path
    path = Path(__file__).resolve().parents[2] / "db" / "generate_grants.py"
    spec = importlib.util.spec_from_file_location("generate_grants", path)
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    assert gen.OUTPUT.read_text() == gen.render(POLICY), "Run `make grants` after editing policy.yaml"
