"""Phase 8: the same attacks through both doors must give the same result.

Each case runs as a given user through door 1 (REST API) and door 2 (MCP server), on the
same database, and both outcomes are normalised to ok / denied / rejected. They must be
identical and match the expectation. This is what "one policy, many doors" means.
"""

import json
from dataclasses import dataclass, field

import pytest
from fastapi.testclient import TestClient
from mcp import Client

from backend.api.app import create_app, user_dependency
from backend.auth import AuthorizationError, AuthSettings, TokenVerifier
from backend.core import User, load_policy
from backend.mcp_server.server import create_server

pytestmark = pytest.mark.anyio
POLICY = load_policy()
VERIFIER = TokenVerifier(AuthSettings("http://unused", "shop-api", "http://unused"), POLICY,
                         signing_key=lambda token: None)


@dataclass
class Outcome:
    kind: str                                  # ok | denied | rejected
    data: dict = field(default_factory=dict)
    message: str = ""


# Tool -> (HTTP method, path, body builder) for the REST API.
ROUTES = {
    "list_tables":  ("GET", lambda a: "/api/tables", lambda a: None),
    "run_query":    ("POST", lambda a: "/api/query", lambda a: {"sql": a["sql"]}),
    "update_rows":  ("POST", lambda a: "/api/writes/update", lambda a: a),
    "delete_rows":  ("POST", lambda a: "/api/writes/delete", lambda a: a),
    "confirm_write": ("POST", lambda a: f"/api/writes/{a['confirm_token']}/confirm", lambda a: None),
    "view_audit_log": ("GET", lambda a: "/api/audit/events", lambda a: None),
}


class Doors:
    """Runs one action as one user through both doors on the same database."""

    def __init__(self, db):
        self.db = db

    def user(self, username: str, groups: list[str]) -> User:
        # The same group -> role mapping both doors use after verifying a token.
        return VERIFIER.user_from_claims({"preferred_username": username, "sub": username, "groups": groups})

    def via_api(self, username: str, groups: list[str], tool: str, args: dict) -> Outcome:
        app = create_app(db=self.db, verifier=VERIFIER)

        def current_user():
            return self.user(username, groups)       # AuthorizationError -> 403, as in production
        app.dependency_overrides[user_dependency(app)] = current_user
        method, path, body = ROUTES[tool]
        with TestClient(app, raise_server_exceptions=False) as client:
            r = client.request(method, path(args), json=body(args))
        kind = "ok" if r.status_code < 300 else "denied" if r.status_code == 403 else "rejected"
        payload = r.json()
        return Outcome(kind, payload if kind == "ok" else {}, payload.get("detail", ""))

    async def via_mcp(self, username: str, groups: list[str], tool: str, args: dict) -> Outcome:
        def current_user():
            try:
                return self.user(username, groups)
            except AuthorizationError as e:          # same translation as user_from_request()
                from mcp.server.mcpserver.exceptions import ToolError
                raise ToolError(f"Permission denied: {e}") from e
        async with Client(create_server(self.db, POLICY, current_user)) as client:
            result = await client.call_tool(tool, args)
        text = result.content[0].text if result.content else ""
        if not result.is_error:
            return Outcome("ok", json.loads(text))
        return Outcome("denied" if "Permission denied" in text else "rejected", {}, text)

    async def both(self, username, groups, tool, args) -> tuple[Outcome, Outcome]:
        return self.via_api(username, groups, tool, args), await self.via_mcp(username, groups, tool, args)


PRIYA = ("priya", ["db-viewers"])
RAHUL = ("rahul", ["db-editors"])
ARJUN = ("arjun", ["db-regional"])
MEERA = ("meera", ["db-admins"])
GUEST = ("guest", [])
TWO_GROUPS = ("mallory", ["db-viewers", "db-admins"])

CASES = [
    # name, user, tool, args, expected outcome
    ("viewer cannot update", PRIYA, "update_rows", {"table": "orders", "values": {"status": "shipped"}, "where": {"id": 1}}, "denied"),
    ("editor cannot delete", RAHUL, "delete_rows", {"table": "orders", "where": {"id": 1}}, "denied"),
    ("editor cannot change customers", RAHUL, "update_rows", {"table": "customers", "values": {"city": "Pune"}, "where": {"id": 1}}, "denied"),
    ("password_hash is protected", MEERA, "run_query", {"sql": "SELECT password_hash FROM customers"}, "denied"),
    ("private schema is closed", MEERA, "run_query", {"sql": "SELECT * FROM private.customers"}, "denied"),
    ("system catalogs are closed", MEERA, "run_query", {"sql": "SELECT * FROM pg_catalog.pg_authid"}, "denied"),
    ("stacked statements", PRIYA, "run_query", {"sql": "SELECT 1; DROP TABLE orders"}, "rejected"),
    ("write via run_query", MEERA, "run_query", {"sql": "DELETE FROM orders"}, "rejected"),
    ("impersonation via set_config", ARJUN, "run_query", {"sql": "SELECT set_config('app.user', 'meera', true)"}, "rejected"),
    ("sleep / denial of service", PRIYA, "run_query", {"sql": "SELECT pg_sleep(60)"}, "rejected"),
    ("row lock", RAHUL, "run_query", {"sql": "SELECT * FROM orders FOR UPDATE"}, "rejected"),
    ("mass update over the limit", MEERA, "update_rows", {"table": "orders", "values": {"status": "shipped"}, "where": {"status": "pending"}}, "rejected"),
    ("update without WHERE", MEERA, "update_rows", {"table": "orders", "values": {"status": "shipped"}, "where": {}}, "rejected"),
    ("audit log is admin only", RAHUL, "view_audit_log", {}, "denied"),
    ("no group, no access", GUEST, "list_tables", {}, "denied"),
    ("several groups are refused", TWO_GROUPS, "list_tables", {}, "denied"),
    ("viewer may read", PRIYA, "list_tables", {}, "ok"),
]


@pytest.fixture
def doors(core):
    return Doors(core("viewer").db)


@pytest.mark.parametrize("name,who,tool,args,expected", CASES, ids=[c[0] for c in CASES])
async def test_same_result_through_both_doors(doors, name, who, tool, args, expected):
    api, mcp = await doors.both(*who, tool, args)
    assert (api.kind, mcp.kind) == (expected, expected), f"{name}: API said {api.message!r}, MCP said {mcp.message!r}"


# ---------------------------------------------------- same data through both doors

async def test_masking_is_identical(doors):
    sql = "SELECT id, email, phone FROM customers ORDER BY id LIMIT 5"
    api, mcp = await doors.both(*PRIYA, "run_query", {"sql": sql})
    assert api.data["rows"] == mcp.data["rows"]
    assert all("****" in row[1] for row in api.data["rows"])


async def test_alias_does_not_unmask_on_either_door(doors):
    api, mcp = await doors.both(*RAHUL, "run_query", {"sql": "SELECT email AS e, lower(email) AS l FROM customers LIMIT 3"})
    assert api.data["rows"] == mcp.data["rows"] and all("****" in v for row in api.data["rows"] for v in row)


async def test_row_level_security_is_identical(doors):
    sql = "SELECT region, count(*) FROM customers GROUP BY region ORDER BY region"
    api, mcp = await doors.both(*ARJUN, "run_query", {"sql": sql})
    assert api.data["rows"] == mcp.data["rows"] == [["South", api.data["rows"][0][1]]]
    sql = "SELECT count(*) FROM customers WHERE region = 'North'"
    api, mcp = await doors.both(*ARJUN, "run_query", {"sql": sql})
    assert api.data["rows"] == mcp.data["rows"] == [[0]]


async def test_admin_sees_real_values_on_both_doors(doors):
    api, mcp = await doors.both(*MEERA, "run_query", {"sql": "SELECT email FROM customers ORDER BY id LIMIT 3"})
    assert api.data["rows"] == mcp.data["rows"] and not any("****" in r[0] for r in api.data["rows"])


async def test_token_from_one_door_cannot_be_used_by_another_user(doors):
    preview = doors.via_api(*RAHUL, "update_rows", {"table": "orders", "values": {"status": "shipped"}, "where": {"id": 5}})
    token = preview.data["confirm_token"]
    stolen = await doors.via_mcp(*PRIYA, "confirm_write", {"confirm_token": token})
    assert stolen.kind in ("rejected", "denied")
    # ...but the same user can prepare in the UI and confirm through Claude: one identity, two doors.
    assert (await doors.via_mcp(*RAHUL, "confirm_write", {"confirm_token": token})).kind == "ok"


async def test_every_attempt_is_audited_with_its_door(doors):
    await doors.both(*PRIYA, "run_query", {"sql": "SELECT password_hash FROM customers"})
    log = doors.via_api(*MEERA, "view_audit_log", {})
    seen = {(e["app_user"], e["door"], e["status"]) for e in log.data["entries"]}
    assert {("priya", "api", "denied"), ("priya", "mcp", "denied")} <= seen


# ------------------------------------------------------------------ rate limit

async def test_rate_limit_on_both_doors(core):
    doors = Doors(core("viewer", settings={"requests_per_minute": 3}).db)
    for _ in range(3):
        assert doors.via_api(*PRIYA, "list_tables", {}).kind == "ok"
    app = create_app(db=doors.db, verifier=VERIFIER)
    app.dependency_overrides[user_dependency(app)] = lambda: doors.user(*PRIYA)
    with TestClient(app) as client:
        r = client.get("/api/tables")
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
    blocked = await doors.via_mcp(*PRIYA, "list_tables", {})       # same user, same process: same budget
    assert blocked.kind == "rejected" and "Too many requests" in blocked.message
    assert doors.via_api(*RAHUL, "list_tables", {}).kind == "ok"    # other users are unaffected
