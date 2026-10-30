"""Door 1: the REST API. Users are injected per test; one group of tests uses real Keycloak tokens."""

import os
import sys
from pathlib import Path

import httpx2
import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app, user_dependency
from backend.core import User, load_policy

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

POLICY = load_policy()


@pytest.fixture
def api(core):
    """api("editor", "rahul") -> TestClient acting as that user, on a fresh database."""
    clients = []

    def make(role: str = "viewer", username: str = "tester") -> TestClient:
        app = create_app(db=core("viewer").db)
        app.dependency_overrides[user_dependency(app)] = lambda: User(username, POLICY.roles[role])
        client = TestClient(app, raise_server_exceptions=False)
        client.__enter__()
        clients.append(client)
        return client

    yield make
    for client in clients:
        client.__exit__(None, None, None)


# ------------------------------------------------------------------ reads

def test_health_needs_no_login(api):
    assert api().get("/api/health").json() == {"status": "ok"}


def test_me(api):
    me = api("regional_manager", "arjun").get("/api/me").json()
    assert (me["user"], me["role"], me["row_scope"]) == ("arjun", "regional_manager", "region")


def test_tables_and_describe(api):
    client = api()
    names = [t["name"] for t in client.get("/api/tables").json()["tables"]]
    assert names == ["customers", "products", "orders", "order_items"]
    cols = {c["name"]: c for c in client.get("/api/tables/customers").json()["columns"]}
    assert cols["email"]["masked"] and "password_hash" not in cols


def test_browse_paging_and_sorting(api):
    client = api()
    page1 = client.get("/api/tables/products/rows", params={"limit": 5, "order_by": "price", "desc": True}).json()
    page2 = client.get("/api/tables/products/rows", params={"limit": 5, "offset": 5, "order_by": "price", "desc": True}).json()
    price = page1["columns"].index("price")
    prices = [r[price] for r in page1["rows"] + page2["rows"]]
    assert prices == sorted(prices, reverse=True) and page1["total"] == 50 and page1["row_count"] == 5


def test_browse_respects_masking_and_row_level_security(api):
    data = api("regional_manager", "arjun").get("/api/tables/customers/rows", params={"limit": 100}).json()
    region, email = data["columns"].index("region"), data["columns"].index("email")
    assert {r[region] for r in data["rows"]} == {"South"}
    assert all("****@" in r[email] for r in data["rows"])


@pytest.mark.parametrize("params", [{"order_by": 'id"; DROP TABLE orders; --'}, {"order_by": "password_hash"}])
def test_browse_rejects_bad_sort_columns(api, params):
    assert api().get("/api/tables/customers/rows", params=params).status_code == 422


def test_browse_unknown_table(api):
    r = api().get("/api/tables/pg_roles/rows")
    assert r.status_code == 422 and "Unknown table" in r.json()["detail"]


def test_query(api):
    data = api().post("/api/query", json={"sql": "SELECT status, count(*) AS n FROM orders GROUP BY status ORDER BY 1"}).json()
    assert data["columns"] == ["status", "n"] and data["row_count"] == 4


def test_explain(api):
    plan = api().post("/api/query/explain", json={"sql": "SELECT * FROM orders WHERE customer_id = 3"}).json()
    assert plan["uses_index"]


# --------------------------------------------------------- errors -> HTTP status

@pytest.mark.parametrize("sql,status,label", [
    ("SELECT password_hash FROM customers", 403, "Permission denied"),
    ("SELECT * FROM private.customers", 403, "Permission denied"),
    ("SELECT 1; DROP TABLE orders", 422, "Rejected"),
    ("SELECT set_config('app.user', 'meera', true)", 422, "Rejected"),
    ("DELETE FROM orders", 422, "Rejected"),
])
def test_query_errors_map_to_status(api, sql, status, label):
    r = api().post("/api/query", json={"sql": sql})
    assert r.status_code == status and r.json()["error"] == label


def test_empty_query_is_a_request_error(api):
    assert api().post("/api/query", json={"sql": ""}).status_code == 422


def test_timeout_is_408(api, core):
    app = create_app(db=core("viewer", settings={"statement_timeout_ms": 300}).db)
    app.dependency_overrides[user_dependency(app)] = lambda: User("t", POLICY.roles["viewer"])
    with TestClient(app) as client:
        r = client.post("/api/query", json={"sql": "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) "
                                                   "SELECT count(*) FROM n"})
    assert r.status_code == 408


# ------------------------------------------------------------------ writes

def test_write_flow_preview_confirm(api):
    client = api("editor", "rahul")
    preview = client.post("/api/writes/update", json={"table": "orders", "values": {"status": "shipped"},
                                                      "where": {"id": 10}}).json()
    assert preview["status"] == "pending_confirmation" and preview["affected_primary_keys"] == [10]
    done = client.post(f"/api/writes/{preview['confirm_token']}/confirm").json()
    assert done == {"status": "committed", "operation": "update", "table": "orders", "rows_affected": 1}
    assert client.post("/api/query", json={"sql": "SELECT status FROM orders WHERE id = 10"}).json()["rows"] == [["shipped"]]


def test_insert_returns_new_id(api):
    client = api("editor", "rahul")
    token = client.post("/api/writes/insert", json={"table": "products", "values": {
        "name": "USB Hub", "category": "Electronics", "price": 799, "stock": 5}}).json()["confirm_token"]
    assert client.post(f"/api/writes/{token}/confirm").json()["last_row_id"] > 50


def test_cancel(api):
    client = api("editor", "rahul")
    token = client.post("/api/writes/update", json={"table": "orders", "values": {"status": "shipped"},
                                                    "where": {"id": 11}}).json()["confirm_token"]
    assert client.delete(f"/api/writes/{token}").json() == {"status": "cancelled"}
    assert client.post(f"/api/writes/{token}/confirm").status_code == 422


def test_write_permission_errors(api):
    r = api("editor").post("/api/writes/delete", json={"table": "orders", "where": {"id": 1}})
    assert r.status_code == 403
    r = api("viewer").post("/api/writes/update", json={"table": "orders", "values": {"status": "x"}, "where": {"id": 1}})
    assert r.status_code == 403


def test_constraint_violation_is_400(api):
    client = api("editor", "rahul")
    token = client.post("/api/writes/insert", json={"table": "products", "values": {
        "name": "Bad", "category": "Books", "price": -1}}).json()["confirm_token"]
    r = client.post(f"/api/writes/{token}/confirm")
    assert r.status_code == 400 and "check constraint" in r.json()["detail"]


def test_another_users_token_cannot_be_confirmed(api):
    token = api("editor", "rahul").post("/api/writes/update", json={
        "table": "orders", "values": {"status": "shipped"}, "where": {"id": 12}}).json()["confirm_token"]
    assert api("editor", "mallory").post(f"/api/writes/{token}/confirm").status_code == 422


def test_bad_body_types_rejected(api):
    r = api("editor").post("/api/writes/update", json={"table": "orders", "values": {"status": {"nested": 1}},
                                                       "where": {"id": 1}})
    assert r.status_code == 422


# ------------------------------------------------------------------ audit

def test_audit_admin_only_and_records_api_door(api):
    api("viewer", "priya").post("/api/query", json={"sql": "SELECT password_hash FROM customers"})
    assert api("editor").get("/api/audit/events").status_code == 403
    entries = api("admin", "meera").get("/api/audit/events", params={"limit": 10}).json()["entries"]
    assert any((e["app_user"], e["door"], e["status"]) == ("priya", "api", "denied") for e in entries)


def test_data_changes_endpoint(api):
    client = api("editor", "rahul")
    token = client.post("/api/writes/update", json={"table": "orders", "values": {"status": "delivered"},
                                                    "where": {"id": 13}}).json()["confirm_token"]
    client.post(f"/api/writes/{token}/confirm")
    change = api("admin").get("/api/audit/changes", params={"limit": 1}).json()["entries"][0]
    assert (change["app_user"], change["door"], change["row_id"]) == ("rahul", "api", 13)


# ------------------------------------------------------------------ headers

def test_security_headers_and_cors(api):
    client = api()
    r = client.get("/api/health")
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["cache-control"] == "no-store"
    ok = client.options("/api/me", headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"})
    bad = client.options("/api/me", headers={"Origin": "http://evil.example", "Access-Control-Request-Method": "GET"})
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:5173"
    assert "access-control-allow-origin" not in bad.headers


# --------------------------------------------------------- real Keycloak tokens

@pytest.fixture
def real_api(core):
    try:
        httpx2.get("http://localhost:8080/realms/shop/.well-known/openid-configuration", timeout=3).raise_for_status()
    except httpx2.HTTPError:
        pytest.skip("Keycloak not available; run `make keycloak`")
    if os.environ.get("ALLOW_DEV_PASSWORD_LOGIN", "").lower() != "true":
        pytest.skip("Password login for tests is disabled (ALLOW_DEV_PASSWORD_LOGIN=false)")
    with TestClient(create_app(db=core("viewer").db), raise_server_exceptions=False) as client:
        yield client


def test_no_token_is_401(real_api):
    r = real_api.get("/api/me")
    assert r.status_code == 401 and r.headers["www-authenticate"].startswith("Bearer")


def test_tampered_token_is_401(real_api):
    from demo_token import get_token
    header, payload, signature = get_token("meera").split(".")
    assert real_api.get("/api/me", headers={"Authorization": f"Bearer {header}.{payload}.AAAA{signature[4:]}"}).status_code == 401


@pytest.mark.parametrize("username,role", [("priya", "viewer"), ("rahul", "editor"),
                                           ("arjun", "regional_manager"), ("meera", "admin")])
def test_real_login_gets_role(real_api, username, role):
    from demo_token import get_token
    me = real_api.get("/api/me", headers={"Authorization": f"Bearer {get_token(username)}"}).json()
    assert (me["user"], me["role"]) == (username, role)


def test_guest_is_403(real_api):
    from demo_token import get_token
    assert real_api.get("/api/me", headers={"Authorization": f"Bearer {get_token('guest')}"}).status_code == 403
