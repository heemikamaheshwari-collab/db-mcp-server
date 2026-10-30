import sqlite3

import pytest

from access import AccessDeniedError
from db import RowLimitExceededError
from writes import WriteManager, WriteRejectedError


@pytest.fixture
def editor(adapter, make_settings):
    return WriteManager(adapter, make_settings("editor"))


@pytest.fixture
def admin(adapter, make_settings):
    return WriteManager(adapter, make_settings("admin"))


def status_of(adapter, order_id):
    return adapter.run_read("SELECT status FROM orders WHERE id = ?", [order_id])[1][0][0]


def test_update_is_not_applied_until_confirmed(editor, adapter):
    before = status_of(adapter, 1)
    new = "cancelled" if before != "cancelled" else "pending"
    preview = editor.prepare_update("orders", {"status": new}, {"id": 1})
    assert preview["status"] == "pending_confirmation"
    assert preview["affected_primary_keys"] == [1]
    assert status_of(adapter, 1) == before

    result = editor.confirm(preview["confirm_token"])
    assert result["rows_affected"] == 1
    assert status_of(adapter, 1) == new


def test_token_cannot_be_reused(editor):
    token = editor.prepare_update("orders", {"status": "shipped"}, {"id": 2})["confirm_token"]
    editor.confirm(token)
    with pytest.raises(WriteRejectedError, match="Invalid or expired"):
        editor.confirm(token)


def test_invalid_token_rejected(editor):
    with pytest.raises(WriteRejectedError, match="Invalid or expired"):
        editor.confirm("deadbeef")


def test_expired_token_rejected(editor):
    token = editor.prepare_update("orders", {"status": "shipped"}, {"id": 3})["confirm_token"]
    editor.pending[token].expires_at = 0
    with pytest.raises(WriteRejectedError, match="Invalid or expired"):
        editor.confirm(token)


def test_cancel_discards_write(editor, adapter):
    before = status_of(adapter, 4)
    token = editor.prepare_update("orders", {"status": "shipped"}, {"id": 4})["confirm_token"]
    editor.cancel(token)
    with pytest.raises(WriteRejectedError):
        editor.confirm(token)
    assert status_of(adapter, 4) == before


def test_where_is_required(editor):
    with pytest.raises(WriteRejectedError, match="WHERE condition is required"):
        editor.prepare_update("orders", {"status": "shipped"}, {})


def test_row_limit_enforced(admin):
    with pytest.raises(WriteRejectedError, match="safety limit"):
        admin.prepare_update("orders", {"status": "shipped"}, {"status": "pending"})


def test_no_matching_rows_rejected(editor):
    with pytest.raises(WriteRejectedError, match="No rows match"):
        editor.prepare_update("orders", {"status": "shipped"}, {"id": 999999})


def test_unknown_table_and_column_rejected(editor):
    with pytest.raises(WriteRejectedError, match="Unknown table"):
        editor.prepare_update("orderz", {"status": "shipped"}, {"id": 1})
    with pytest.raises(WriteRejectedError, match="Unknown column"):
        editor.prepare_update("orders", {"statuz": "shipped"}, {"id": 1})
    with pytest.raises(WriteRejectedError, match="Unknown column"):
        editor.prepare_update("orders", {'status" = 1; --': "x"}, {"id": 1})


def test_protected_column_cannot_be_written(admin):
    with pytest.raises(WriteRejectedError, match="protected"):
        admin.prepare_update("customers", {"password_hash": "x"}, {"id": 1})


def test_primary_key_cannot_be_updated(editor):
    with pytest.raises(WriteRejectedError, match="Primary key"):
        editor.prepare_update("orders", {"id": 5000}, {"id": 1})


def test_rbac_enforced_for_writes(adapter, make_settings, editor):
    viewer = WriteManager(adapter, make_settings("viewer"))
    with pytest.raises(AccessDeniedError):
        viewer.prepare_update("orders", {"status": "shipped"}, {"id": 1})
    with pytest.raises(AccessDeniedError):
        editor.prepare_delete("orders", {"id": 1})
    with pytest.raises(AccessDeniedError):
        editor.prepare_update("customers", {"city": "Pune"}, {"id": 1})


def test_injection_in_value_is_stored_as_plain_text(editor, adapter):
    evil = "Robert'); DROP TABLE orders; --"
    token = editor.prepare_insert("products", {"name": evil, "category": "Books", "price": 10, "stock": 1})
    result = editor.confirm(token["confirm_token"])
    _, rows = adapter.run_read("SELECT name FROM products WHERE id = ?", [result["last_row_id"]])
    assert rows[0][0] == evil
    assert "orders" in adapter.table_names()


def test_database_constraints_still_apply(editor):
    token = editor.prepare_insert("products", {"name": "Bad", "category": "Books", "price": -5})["confirm_token"]
    with pytest.raises(sqlite3.IntegrityError):
        editor.confirm(token)


def test_foreign_keys_block_orphaning_delete(admin, adapter):
    token = admin.prepare_delete("orders", {"id": 1})["confirm_token"]
    with pytest.raises(sqlite3.IntegrityError):
        admin.confirm(token)
    assert adapter.run_read("SELECT COUNT(*) FROM orders WHERE id = 1")[1][0][0] == 1  # rolled back


def test_rollback_when_data_changed_after_preview(admin, adapter):
    # Preview matches 1 row, then another row starts matching before confirm.
    target = adapter.run_read("SELECT id FROM orders WHERE status = 'shipped' LIMIT 1")[1][0][0]
    others = adapter.run_read("SELECT id FROM orders WHERE status != 'shipped' LIMIT 1")[1][0][0]
    token = admin.prepare_update("orders", {"order_date": "2026-01-01"},
                                 {"id": target})["confirm_token"]
    admin.pending[token].params[-1] = others   # simulate a different match set
    admin.pending[token].expected_rows = 2
    with pytest.raises(RowLimitExceededError, match="rolled back"):
        admin.confirm(token)
    assert adapter.run_read("SELECT order_date FROM orders WHERE id = ?", [others])[1][0][0] != "2026-01-01"


def test_delete_by_admin(admin, adapter):
    item = adapter.run_read("SELECT id FROM order_items LIMIT 1")[1][0][0]
    token = admin.prepare_delete("order_items", {"id": item})["confirm_token"]
    assert admin.confirm(token)["rows_affected"] == 1
    assert adapter.run_read("SELECT COUNT(*) FROM order_items WHERE id = ?", [item])[1][0][0] == 0
