"""Door 2: the MCP server. v1 tests/test_server.py ported, plus OAuth over real HTTP.

In-process tests connect a real MCP client to the server with a fixed user. HTTP tests run
the server with uvicorn and log in through Keycloak (skipped when Keycloak is down).
"""

import os
import json
import socket
import sys
import threading
import time
from pathlib import Path

import httpx2
import pytest
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from backend.core import User, load_policy
from backend.mcp_server.server import create_http_app, create_server

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

pytestmark = pytest.mark.anyio
POLICY = load_policy()


async def call(client, tool, **args):
    result = await client.call_tool(tool, args)
    text = result.content[0].text if result.content else ""
    return result.is_error, (text if result.is_error else json.loads(text))


@pytest.fixture
def mcp_for(core):
    """mcp_for("editor", "rahul") -> MCP server on a fresh database, acting as that user."""
    def make(role="viewer", username="tester", **settings):
        db = core(role, settings=settings or None).db
        return create_server(db, POLICY, lambda: User(username, POLICY.roles[role]))
    return make


# ------------------------------------------------------------- in-process (ported)

async def test_tools_and_annotations(mcp_for):
    async with Client(mcp_for()) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert {"get_my_permissions", "list_tables", "describe_table", "run_query", "explain_query", "insert_row",
            "update_rows", "delete_rows", "confirm_write", "cancel_write", "view_audit_log",
            "view_data_changes"} == set(tools)
    assert tools["run_query"].annotations.read_only_hint is True
    assert tools["confirm_write"].annotations.destructive_hint is True


async def test_query_and_truncation(mcp_for):
    async with Client(mcp_for("viewer", max_rows=10)) as client:
        err, data = await call(client, "run_query", sql="SELECT * FROM orders")
        assert not err and data["row_count"] == 10 and data["truncated"] is True
        err, data = await call(client, "run_query", sql="SELECT * FROM orders LIMIT 3")
        assert data["row_count"] == 3 and data["truncated"] is False


async def test_describe_table_hides_protected_and_marks_masked(mcp_for):
    async with Client(mcp_for()) as client:
        _, info = await call(client, "describe_table", table="customers")
    cols = {c["name"]: c for c in info["columns"]}
    assert "password_hash" not in cols and cols["email"]["masked"] and not cols["city"]["masked"]


async def test_query_timeout(mcp_for):
    infinite = "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) SELECT count(*) FROM n"
    async with Client(mcp_for("viewer", statement_timeout_ms=300)) as client:
        err, text = await call(client, "run_query", sql=infinite)
    assert err and "time limit" in text


async def test_explain_shows_index_vs_scan(mcp_for):
    async with Client(mcp_for()) as client:
        _, indexed = await call(client, "explain_query", sql="SELECT * FROM orders WHERE customer_id = 3")
        _, scan = await call(client, "explain_query", sql="SELECT * FROM orders WHERE status = 'pending'")
    assert indexed["uses_index"] and scan["full_table_scans"]


async def test_full_write_flow_through_mcp(mcp_for):
    async with Client(mcp_for("editor", "rahul")) as client:
        err, preview = await call(client, "update_rows", table="orders", values={"status": "shipped"}, where={"id": 10})
        assert not err and preview["status"] == "pending_confirmation"
        err, done = await call(client, "confirm_write", confirm_token=preview["confirm_token"])
        assert not err and done["rows_affected"] == 1
        _, data = await call(client, "run_query", sql="SELECT status FROM orders WHERE id = 10")
        assert data["rows"] == [["shipped"]]


async def test_denied_actions_are_audited_with_door(mcp_for):
    async with Client(mcp_for("viewer", "priya")) as client:
        err, text = await call(client, "delete_rows", table="orders", where={"id": 1})
        assert err and "Permission denied" in text
        err, text = await call(client, "run_query", sql="SELECT password_hash FROM customers")
        assert err and "protected" in text
    async with Client(mcp_for("admin", "meera")) as client:
        _, log = await call(client, "view_audit_log", limit=5)
    seen = {(e["app_user"], e["door"], e["tool"], e["status"]) for e in log["entries"]}
    assert ("priya", "mcp", "delete_rows", "denied") in seen
    assert ("priya", "mcp", "run_query", "denied") in seen


async def test_regional_manager_through_mcp(mcp_for):
    async with Client(mcp_for("regional_manager", "arjun")) as client:
        _, data = await call(client, "run_query", sql="SELECT DISTINCT region FROM customers")
    assert data["rows"] == [["South"]]


async def test_schema_resource(mcp_for):
    async with Client(mcp_for()) as client:
        result = await client.read_resource("schema://database")
    text = result.contents[0].text
    assert "TABLE customers" in text and "MASKED" in text and "password_hash" not in text


# ------------------------------------------------------------- over HTTP with OAuth

@pytest.fixture
def http_server(core):
    """The real HTTP app (OAuth via Keycloak) on a free port, serving a fresh database."""
    try:
        httpx2.get("http://localhost:8080/realms/shop/.well-known/openid-configuration", timeout=3).raise_for_status()
    except httpx2.HTTPError:
        pytest.skip("Keycloak not available; run `make keycloak`")
    if os.environ.get("ALLOW_DEV_PASSWORD_LOGIN", "").lower() != "true":
        pytest.skip("Password login for tests is disabled (ALLOW_DEV_PASSWORD_LOGIN=false)")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    url = f"http://127.0.0.1:{port}/mcp"
    app = create_http_app(db=core("viewer").db, public_url=url)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield url
    server.should_exit = True
    thread.join(timeout=5)


def http_client(url: str, token: str | None) -> Client:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return Client(streamable_http_client(url, http_client=httpx2.AsyncClient(headers=headers, timeout=30)))


async def test_no_token_gets_401_with_login_pointer(http_server):
    async with httpx2.AsyncClient() as http:
        r = await http.post(http_server, json={})
        assert r.status_code == 401
        assert "resource_metadata=" in r.headers["www-authenticate"]
        meta = (await http.get(http_server.replace("/mcp", "/.well-known/oauth-protected-resource/mcp"))).json()
    assert meta["authorization_servers"] == ["http://localhost:8080/realms/shop"]
    assert meta["resource"] == http_server


async def test_forged_token_gets_401(http_server):
    from demo_token import get_token
    header, payload, signature = get_token("meera").split(".")
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {header}.{payload}.AAAA{signature[4:]}"}) as http:
        assert (await http.post(http_server, json={})).status_code == 401


@pytest.mark.parametrize("username,role", [("priya", "viewer"), ("arjun", "regional_manager"), ("meera", "admin")])
async def test_logged_in_user_gets_their_role(http_server, username, role):
    from demo_token import get_token
    async with http_client(http_server, get_token(username)) as client:
        err, perms = await call(client, "get_my_permissions")
    assert not err and (perms["user"], perms["role"]) == (username, role)


async def test_user_without_group_is_denied(http_server):
    from demo_token import get_token
    async with http_client(http_server, get_token("guest")) as client:
        err, text = await call(client, "list_tables")
    assert err and "not in any database group" in text
