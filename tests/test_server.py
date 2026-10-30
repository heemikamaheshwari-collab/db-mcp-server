"""End-to-end tests through a real MCP client (in-process transport)."""

import json

import pytest
from mcp import Client

from server import create_server

pytestmark = pytest.mark.anyio


async def call(client, tool, **args):
    result = await client.call_tool(tool, args)
    text = result.content[0].text if result.content else ""
    return result.is_error, (text if result.is_error else json.loads(text))


async def test_tools_and_annotations(make_settings):
    async with Client(create_server(make_settings("viewer"))) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert {"list_tables", "describe_table", "run_query", "explain_query", "insert_row",
            "update_rows", "delete_rows", "confirm_write", "view_audit_log"} <= set(tools)
    assert tools["run_query"].annotations.read_only_hint is True
    assert tools["confirm_write"].annotations.destructive_hint is True


async def test_query_and_truncation(make_settings):
    async with Client(create_server(make_settings("viewer", max_rows=10))) as client:
        err, data = await call(client, "run_query", sql="SELECT * FROM orders")
        assert not err and data["row_count"] == 10 and data["truncated"] is True
        err, data = await call(client, "run_query", sql="SELECT * FROM orders LIMIT 3")
        assert data["row_count"] == 3 and data["truncated"] is False


async def test_describe_table_hides_protected_and_marks_masked(make_settings):
    async with Client(create_server(make_settings("viewer"))) as client:
        _, info = await call(client, "describe_table", table="customers")
    cols = {c["name"]: c for c in info["columns"]}
    assert "password_hash" not in cols
    assert cols["email"]["masked"] and not cols["city"]["masked"]


async def test_query_timeout(make_settings):
    infinite = "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) SELECT COUNT(*) FROM n"
    async with Client(create_server(make_settings("viewer", query_timeout_sec=0.3))) as client:
        err, text = await call(client, "run_query", sql=infinite)
    assert err and "timeout" in text


async def test_explain_shows_index_vs_scan(make_settings):
    async with Client(create_server(make_settings("viewer"))) as client:
        _, indexed = await call(client, "explain_query", sql="SELECT * FROM orders WHERE customer_id = 3")
        _, scan = await call(client, "explain_query", sql="SELECT * FROM orders WHERE status = 'pending'")
    assert indexed["uses_index"] and not indexed["full_table_scans"]
    assert scan["full_table_scans"]


async def test_full_write_flow_through_mcp(make_settings):
    async with Client(create_server(make_settings("editor"))) as client:
        err, preview = await call(client, "update_rows", table="orders",
                                  values={"status": "shipped"}, where={"id": 10})
        assert not err and preview["status"] == "pending_confirmation"
        err, done = await call(client, "confirm_write", confirm_token=preview["confirm_token"])
        assert not err and done["rows_affected"] == 1
        _, data = await call(client, "run_query", sql="SELECT status FROM orders WHERE id = 10")
        assert data["rows"] == [["shipped"]]


async def test_denied_actions_are_audited(make_settings):
    async with Client(create_server(make_settings("viewer"))) as client:
        err, text = await call(client, "delete_rows", table="orders", where={"id": 1})
        assert err and "Permission denied" in text
        err, text = await call(client, "view_audit_log")
        assert err and "Permission denied" in text

    async with Client(create_server(make_settings("admin"))) as client:
        _, log = await call(client, "view_audit_log", limit=5)
    statuses = [(e["role"], e["tool"], e["status"]) for e in log["entries"]]
    assert ("viewer", "delete_rows", "denied") in statuses
    assert ("viewer", "view_audit_log", "denied") in statuses


async def test_schema_resource(make_settings):
    async with Client(create_server(make_settings("viewer"))) as client:
        result = await client.read_resource("schema://database")
    text = result.contents[0].text
    assert "TABLE customers" in text and "MASKED" in text and "password_hash" not in text
