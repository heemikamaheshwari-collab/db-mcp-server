"""Shared core: two-step writes against real Postgres. v1 tests/test_writes.py ported, plus v2 checks."""

import pytest

from backend.core import AccessDeniedError, DatabaseError, StaleWriteError, WriteRejectedError


def status_of(owner, order_id: int) -> str:
    return owner.execute("SELECT status FROM private.orders WHERE id = %s", (order_id,)).fetchone()[0]


# ---------------------------------------------------------------- ported from v1

def test_update_is_not_applied_until_confirmed(core, owner):
    editor = core("editor", "rahul")
    before = status_of(owner, 1)
    new = "cancelled" if before != "cancelled" else "pending"
    preview = editor.update_rows("orders", {"status": new}, {"id": 1})
    assert preview["status"] == "pending_confirmation" and preview["affected_primary_keys"] == [1]
    assert status_of(owner, 1) == before

    result = editor.confirm_write(preview["confirm_token"])
    assert result["rows_affected"] == 1
    assert status_of(owner, 1) == new


def test_token_cannot_be_reused(core):
    editor = core("editor", "rahul")
    token = editor.update_rows("orders", {"status": "shipped"}, {"id": 2})["confirm_token"]
    editor.confirm_write(token)
    with pytest.raises(WriteRejectedError, match="Invalid or expired"):
        editor.confirm_write(token)


def test_invalid_token_rejected(core):
    with pytest.raises(WriteRejectedError, match="Invalid or expired"):
        core("editor").confirm_write("deadbeef")


def test_expired_token_rejected(core, owner):
    editor = core("editor", "rahul")
    token = editor.update_rows("orders", {"status": "shipped"}, {"id": 3})["confirm_token"]
    owner.execute("UPDATE security.pending_writes SET expires_at = now() - interval '1 second' WHERE token = %s",
                  (token,))
    with pytest.raises(WriteRejectedError, match="Invalid or expired"):
        editor.confirm_write(token)


def test_cancel_discards_write(core, owner):
    editor = core("editor", "rahul")
    before = status_of(owner, 4)
    token = editor.update_rows("orders", {"status": "shipped"}, {"id": 4})["confirm_token"]
    assert editor.cancel_write(token) == {"status": "cancelled"}
    with pytest.raises(WriteRejectedError):
        editor.confirm_write(token)
    assert status_of(owner, 4) == before


def test_where_is_required(core):
    with pytest.raises(WriteRejectedError, match="WHERE condition is required"):
        core("editor").update_rows("orders", {"status": "shipped"}, {})


def test_row_limit_enforced(core):
    with pytest.raises(WriteRejectedError, match="safety limit"):
        core("admin").update_rows("orders", {"status": "shipped"}, {"status": "pending"})


def test_no_matching_rows_rejected(core):
    with pytest.raises(WriteRejectedError, match="No rows match"):
        core("editor").update_rows("orders", {"status": "shipped"}, {"id": 999999})


def test_unknown_table_and_column_rejected(core):
    editor = core("editor")
    with pytest.raises(WriteRejectedError, match="Unknown table"):
        editor.update_rows("orderz", {"status": "shipped"}, {"id": 1})
    with pytest.raises(WriteRejectedError, match="Unknown column"):
        editor.update_rows("orders", {"statuz": "shipped"}, {"id": 1})
    with pytest.raises(WriteRejectedError, match="Unknown column"):
        editor.update_rows("orders", {'status" = 1; --': "x"}, {"id": 1})


def test_protected_column_cannot_be_written(core):
    with pytest.raises(WriteRejectedError, match="protected"):
        core("admin").update_rows("customers", {"password_hash": "x"}, {"id": 1})


def test_primary_key_cannot_be_updated(core):
    with pytest.raises(WriteRejectedError, match="Primary key"):
        core("editor").update_rows("orders", {"id": 5000}, {"id": 1})


def test_rbac_enforced_for_writes(core):
    with pytest.raises(AccessDeniedError):
        core("viewer").update_rows("orders", {"status": "shipped"}, {"id": 1})
    with pytest.raises(AccessDeniedError):
        core("editor").delete_rows("orders", {"id": 1})
    with pytest.raises(AccessDeniedError):
        core("editor").update_rows("customers", {"city": "Pune"}, {"id": 1})


def test_injection_in_value_is_stored_as_plain_text(core, owner):
    editor = core("editor", "rahul")
    evil = "Robert'); DROP TABLE orders; --"
    token = editor.insert_row("products", {"name": evil, "category": "Books", "price": 10, "stock": 1})
    result = editor.confirm_write(token["confirm_token"])
    assert owner.execute("SELECT name FROM private.products WHERE id = %s",
                         (result["last_row_id"],)).fetchone()[0] == evil
    assert owner.execute("SELECT to_regclass('private.orders')").fetchone()[0] is not None


def test_database_constraints_still_apply(core):
    editor = core("editor")
    token = editor.insert_row("products", {"name": "Bad", "category": "Books", "price": -5})["confirm_token"]
    with pytest.raises(DatabaseError, match="check constraint"):
        editor.confirm_write(token)


def test_foreign_keys_block_orphaning_delete(core, owner):
    admin = core("admin", "meera")
    token = admin.delete_rows("orders", {"id": 1})["confirm_token"]
    with pytest.raises(DatabaseError, match="foreign key"):
        admin.confirm_write(token)
    assert owner.execute("SELECT count(*) FROM private.orders WHERE id = 1").fetchone()[0] == 1   # rolled back


def test_rollback_when_data_changed_after_preview(core, owner):
    admin = core("admin", "meera")
    target, other = [r[0] for r in owner.execute("SELECT id FROM private.orders ORDER BY id LIMIT 2")]
    token = admin.update_rows("orders", {"order_date": "2026-01-01"}, {"id": target})["confirm_token"]
    # Simulate the data changing: the stored statement now matches 2 rows, preview said 1.
    statement = owner.execute("SELECT statement FROM security.pending_writes WHERE token = %s", (token,)).fetchone()[0]
    widened = statement.replace('"id" = %s', f'"id" IN (%s, {int(other)})')
    owner.execute("UPDATE security.pending_writes SET statement = %s WHERE token = %s", (widened, token))
    with pytest.raises(StaleWriteError, match="rolled back"):
        admin.confirm_write(token)
    dates = owner.execute("SELECT order_date::text FROM private.orders WHERE id IN (%s, %s)", (target, other)).fetchall()
    assert ("2026-01-01",) not in dates


def test_delete_by_admin(core, owner):
    admin = core("admin", "meera")
    item = owner.execute("SELECT id FROM private.order_items LIMIT 1").fetchone()[0]
    token = admin.delete_rows("order_items", {"id": item})["confirm_token"]
    assert admin.confirm_write(token)["rows_affected"] == 1
    assert owner.execute("SELECT count(*) FROM private.order_items WHERE id = %s", (item,)).fetchone()[0] == 0


# ---------------------------------------------------------------- new in v2

def test_only_the_user_who_prepared_can_confirm(core):
    token = core("editor", "rahul").update_rows("orders", {"status": "shipped"}, {"id": 5})["confirm_token"]
    with pytest.raises(WriteRejectedError, match="Invalid or expired"):
        core("editor", "someone_else").confirm_write(token)
    with pytest.raises(WriteRejectedError, match="Invalid or expired"):
        core("admin", "rahul").confirm_write(token)         # same name, different role
    assert core("editor", "rahul").confirm_write(token)["rows_affected"] == 1   # still valid for rahul


def test_pending_writes_survive_a_new_service_instance(core):
    # Stored in the database, not in memory: a restarted server can still confirm.
    token = core("editor", "rahul").update_rows("orders", {"status": "shipped"}, {"id": 6})["confirm_token"]
    assert core("editor", "rahul").confirm_write(token)["status"] == "committed"


def test_regional_manager_preview_only_counts_own_region(core, owner):
    north = owner.execute(
        "SELECT o.id FROM private.orders o JOIN private.customers c ON c.id = o.customer_id "
        "WHERE c.region = 'North' LIMIT 1").fetchone()[0]
    with pytest.raises(WriteRejectedError, match="No rows match"):
        core("regional_manager", "arjun").update_rows("orders", {"status": "shipped"}, {"id": north})


def test_regional_manager_updates_own_region(core, owner):
    south = owner.execute(
        "SELECT o.id FROM private.orders o JOIN private.customers c ON c.id = o.customer_id "
        "WHERE c.region = 'South' AND o.status <> 'shipped' LIMIT 1").fetchone()[0]
    arjun = core("regional_manager", "arjun")
    token = arjun.update_rows("orders", {"status": "shipped"}, {"id": south})["confirm_token"]
    assert arjun.confirm_write(token)["rows_affected"] == 1
    assert status_of(owner, south) == "shipped"


def test_masked_column_cannot_be_a_filter(core):
    # No current role both writes customers and sees masked values, so use a hypothetical one:
    # filtering on a masked column would let it test guesses of the real value.
    import dataclasses
    from backend.core import User
    svc = core("editor", "rahul")
    tables = dict(svc.user.role.tables, customers=frozenset({"select", "update"}))
    svc.writes.user = User("rahul", dataclasses.replace(svc.user.role, tables=tables))
    with pytest.raises(WriteRejectedError, match="masked"):
        svc.writes.prepare_update("customers", {"city": "Pune"}, {"email": "x@example.com"})


def test_admin_customer_insert_through_masked_view(core, owner):
    admin = core("admin", "meera")
    token = admin.insert_row("customers", {"name": "Asha", "email": "asha@example.com", "region": "East"})
    new_id = admin.confirm_write(token["confirm_token"])["last_row_id"]
    email, pw = owner.execute("SELECT email, password_hash FROM private.customers WHERE id = %s", (new_id,)).fetchone()
    assert (email, pw) == ("asha@example.com", "!locked")


def test_confirmed_write_is_in_both_audit_logs(core):
    editor = core("editor", "rahul", door="api")
    token = editor.update_rows("orders", {"status": "delivered"}, {"id": 7})["confirm_token"]
    editor.confirm_write(token)
    admin = core("admin", "meera")
    change = admin.view_data_changes(limit=1)["entries"][0]
    assert (change["app_user"], change["db_role"], change["door"], change["row_id"]) == ("rahul", "app_editor", "api", 7)
    assert change["new_data"]["status"] == "delivered"
    tools = [e["tool"] for e in admin.view_audit_log(limit=10)["entries"] if e["app_user"] == "rahul"]
    assert {"update_rows", "confirm_write"} <= set(tools)
