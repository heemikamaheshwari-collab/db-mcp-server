"""Pre-demo health check: is every part of the platform up and configured?

Checks each component the way a user would reach it and prints a fix for anything wrong.
Usage:  .venv/bin/python scripts/doctor.py      (or: make doctor)
"""

import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import httpx2 as httpx
import psycopg

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from check_db import owner_conninfo  # noqa: E402  (also loads .env)
from migrate import load_migrations  # noqa: E402

EXPECTED_ROWS = {"customers": 200, "products": 50, "orders": 1000, "order_items": 2999}
results: list[bool] = []


def check(name: str, ok: bool, detail: str = "", fix: str = "") -> bool:
    results.append(ok)
    print(f"  {'✓' if ok else '✗'} {name}" + (f"  ({detail})" if detail else ""))
    if not ok and fix:
        print(f"      → {fix}")
    return ok


def get(url: str, **kw) -> httpx.Response | None:
    try:
        return httpx.get(url, timeout=5, **kw)
    except httpx.HTTPError:
        return None


def postgres() -> None:
    print("Database (PostgreSQL)")
    try:
        with psycopg.connect(owner_conninfo()) as conn:
            applied = dict(conn.execute("SELECT name, checksum FROM public.schema_migrations").fetchall())
            counts = {t: conn.execute(f"SELECT count(*) FROM private.{t}").fetchone()[0] for t in EXPECTED_ROWS}
            changes = conn.execute("SELECT count(*) FROM audit.changes").fetchone()[0]
            events = conn.execute("SELECT count(*) FROM audit.events").fetchone()[0]
    except psycopg.Error as e:
        check("reachable", False, str(e).splitlines()[0], "make up  (and start Docker Desktop)")
        return
    check("reachable", True)
    pending = [m.name for m in load_migrations() if applied.get(m.name) != m.checksum]
    check("migrations applied", not pending, ", ".join(pending), "make migrate")
    check("shop data loaded", counts == EXPECTED_ROWS, ", ".join(f"{t} {n}" for t, n in counts.items()), "make demo-reset")
    print(f"  · audit log: {events} calls, {changes} data changes   (make demo-reset clears them)")
    try:
        with psycopg.connect(psycopg.conninfo.make_conninfo(
                host=os.environ["DB_HOST"], port=os.environ["DB_PORT"], dbname=os.environ["DB_NAME"],
                user=os.environ["DB_GATEWAY_USER"], password=os.environ["DB_GATEWAY_PASSWORD"], connect_timeout=5)):
            check("svc_gateway login (used by both doors)", True)
    except psycopg.Error as e:
        check("svc_gateway login (used by both doors)", False, str(e).splitlines()[0], "make migrate")


def keycloak() -> str | None:
    print("Login (Keycloak)")
    issuer = f"{os.environ.get('KEYCLOAK_URL', 'http://localhost:8080')}/realms/{os.environ.get('KEYCLOAK_REALM', 'shop')}"
    r = get(f"{issuer}/.well-known/openid-configuration")
    if not check("realm 'shop' reachable", bool(r and r.status_code == 200), issuer, "make keycloak"):
        return None
    if os.environ.get("ALLOW_DEV_PASSWORD_LOGIN", "").lower() != "true":
        print("  · dev password login is off; skipping the demo-user login check")
        return None
    from demo_token import get_token
    try:
        token = get_token("meera")
    except RuntimeError as e:
        check("demo user can log in", False, str(e), "make keycloak  (check DEMO_USER_PASSWORD in .env)")
        return None
    check("demo user can log in", True, "meera")
    return token


def doors(token: str | None) -> None:
    print("Door 1: REST API and web UI")
    r = get("http://localhost:8000/api/health")
    if check("API on :8000", bool(r and r.status_code == 200), "", "make api   (or make start)") and token:
        me = get("http://localhost:8000/api/me", headers={"Authorization": f"Bearer {token}"})
        check("API accepts a Keycloak token", bool(me and me.status_code == 200),
              me.json().get("role", "") if me is not None and me.status_code == 200 else "", "restart: make api")
    r = get("http://localhost:5173/")
    check("web UI on :5173", bool(r and r.status_code == 200), "", "make ui   (first time: make ui-install)")

    print("Door 2: MCP server for Claude")
    meta = get("http://localhost:8001/.well-known/oauth-protected-resource/mcp")
    if check("MCP on :8001", bool(meta and meta.status_code == 200), "", "make mcp   (or make start)"):
        check("MCP points Claude to Keycloak", bool(meta.json().get("authorization_servers")),
              ", ".join(meta.json().get("authorization_servers", [])))
        try:
            unauth = httpx.post("http://localhost:8001/mcp", json={}, timeout=5)
            check("MCP refuses calls without a login", unauth.status_code == 401, f"HTTP {unauth.status_code}")
        except httpx.HTTPError as e:
            check("MCP refuses calls without a login", False, str(e))


def v1_backup() -> None:
    print("v1 backup demo (SQLite)")
    path = ROOT / "shop.db"
    if not check("shop.db exists", path.exists(), "", ".venv/bin/python seed_db.py"):
        return
    with closing(sqlite3.connect(path)) as conn:
        status = conn.execute("SELECT status FROM orders WHERE id = 9").fetchone()
    check("v1 data is fresh (order 9 pending)", status == ("pending",), f"order 9 {status[0] if status else '?'}",
          ".venv/bin/python seed_db.py   (or make demo-reset)")
    servers = json.loads((ROOT / ".mcp.json").read_text())["mcpServers"]
    check(".mcp.json has v1 servers and shop-db", {"db-viewer", "db-editor", "db-admin", "shop-db"} <= set(servers),
          ", ".join(servers))


def main() -> int:
    postgres()
    token = keycloak()
    doors(token)
    v1_backup()
    failed = results.count(False)
    print(f"\n{'✓ All ' + str(len(results)) + ' checks passed - ready to demo' if not failed else f'✗ {failed} of {len(results)} checks failed'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
