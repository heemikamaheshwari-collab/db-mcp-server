"""Finish configuring the 'shop' realm through Keycloak's admin API. Safe to re-run.

  1. Client scope 'shop-access' puts two things in every access token:
       groups: ["db-editors"]   -> the backend maps the group to a role (policy.yaml)
       aud:    "shop-api"       -> the backend only accepts tokens meant for it
     It is a realm default, so clients Claude registers itself get it too.
  2. Dynamic client registration (how MCP clients such as Claude Code sign up): anonymous
     registration is allowed only with localhost redirect URIs.
  3. Every user has the realm's default roles (needed for the account page,
     http://localhost:8080/realms/shop/account). Users from a realm import lack them.
  4. The DEV ONLY password-login client (shop-dev-cli) is enabled only when
     ALLOW_DEV_PASSWORD_LOGIN=true. Real users always log in through the browser.

Usage:  .venv/bin/python scripts/keycloak_setup.py      (or: make keycloak)
"""

import os
import sys
import time
from pathlib import Path

import httpx2 as httpx
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

BASE = os.environ.get("KEYCLOAK_URL", "http://localhost:8080")
REALM = os.environ.get("KEYCLOAK_REALM", "shop")
AUDIENCE = os.environ.get("TOKEN_AUDIENCE", "shop-api")
SCOPE = "shop-access"
CLIENTS = ("shop-ui", "shop-mcp", "shop-dev-cli")
TRUSTED_HOSTS = ["localhost", "127.0.0.1"]

MAPPERS = [
    {
        "name": "groups", "protocol": "openid-connect", "protocolMapper": "oidc-group-membership-mapper",
        "config": {"claim.name": "groups", "full.path": "false", "access.token.claim": "true",
                   "id.token.claim": "true", "userinfo.token.claim": "true", "introspection.token.claim": "true"},
    },
    {
        "name": f"audience {AUDIENCE}", "protocol": "openid-connect", "protocolMapper": "oidc-audience-mapper",
        "config": {"included.custom.audience": AUDIENCE, "access.token.claim": "true",
                   "id.token.claim": "false", "introspection.token.claim": "true"},
    },
]


def admin_client() -> httpx.Client:
    for attempt in range(30):
        try:
            r = httpx.post(f"{BASE}/realms/master/protocol/openid-connect/token", data={
                "grant_type": "password", "client_id": "admin-cli",
                "username": "admin", "password": os.environ["KC_ADMIN_PASSWORD"]}, timeout=10)
            r.raise_for_status()
            break
        except httpx.HTTPError:
            if attempt == 29:
                raise
            time.sleep(2)
    return httpx.Client(base_url=f"{BASE}/admin/realms/{REALM}", timeout=10,
                        headers={"Authorization": f"Bearer {r.json()['access_token']}"})


def ensure_scope(kc: httpx.Client) -> str:
    scopes = {s["name"]: s for s in kc.get("/client-scopes").raise_for_status().json()}
    if SCOPE not in scopes:
        kc.post("/client-scopes", json={
            "name": SCOPE, "protocol": "openid-connect",
            "description": "Groups and shop-api audience for the database platform",
            "attributes": {"include.in.token.scope": "false", "display.on.consent.screen": "false"},
        }).raise_for_status()
        scopes = {s["name"]: s for s in kc.get("/client-scopes").raise_for_status().json()}
    scope_id = scopes[SCOPE]["id"]
    existing = {m["name"] for m in kc.get(f"/client-scopes/{scope_id}/protocol-mappers/models").json()}
    for mapper in MAPPERS:
        if mapper["name"] not in existing:
            kc.post(f"/client-scopes/{scope_id}/protocol-mappers/models", json=mapper).raise_for_status()
    return scope_id


def _put_link(kc: httpx.Client, path: str) -> None:
    """PUT that links two objects; 409 means already linked, which is fine on a re-run."""
    r = kc.put(path)
    if r.status_code != 409:
        r.raise_for_status()


def attach_scope(kc: httpx.Client, scope_id: str) -> None:
    _put_link(kc, f"/default-default-client-scopes/{scope_id}")   # future (registered) clients
    for client_id in CLIENTS:
        cid = kc.get("/clients", params={"clientId": client_id}).raise_for_status().json()[0]["id"]
        _put_link(kc, f"/clients/{cid}/default-client-scopes/{scope_id}")


def configure_registration(kc: httpx.Client) -> None:
    policies = kc.get("/components", params={
        "type": "org.keycloak.services.clientregistration.policy.ClientRegistrationPolicy"}).raise_for_status().json()
    trusted = next(p for p in policies if p["providerId"] == "trusted-hosts" and p.get("subType") == "anonymous")
    trusted["config"].update({
        "trusted-hosts": TRUSTED_HOSTS,
        # Requests reach the container through Docker's network, so the sender's address
        # is not localhost; what matters is that redirect URIs point back to localhost.
        "host-sending-registration-request-must-match": ["false"],
        "client-uris-must-match": ["true"],
    })
    kc.put(f"/components/{trusted['id']}", json=trusted).raise_for_status()


def ensure_default_roles(kc: httpx.Client) -> None:
    default = kc.get(f"/roles/default-roles-{REALM}").raise_for_status().json()
    for user in kc.get("/users", params={"max": 1000}).raise_for_status().json():
        current = kc.get(f"/users/{user['id']}/role-mappings/realm").raise_for_status().json()
        if default["name"] not in {r["name"] for r in current}:
            kc.post(f"/users/{user['id']}/role-mappings/realm", json=[default]).raise_for_status()


def configure_dev_login(kc: httpx.Client) -> bool:
    enabled = os.environ.get("ALLOW_DEV_PASSWORD_LOGIN", "false").strip().lower() == "true"
    client = kc.get("/clients", params={"clientId": "shop-dev-cli"}).raise_for_status().json()[0]
    if client["enabled"] != enabled:
        client["enabled"] = enabled
        kc.put(f"/clients/{client['id']}", json=client).raise_for_status()
    return enabled


def main() -> int:
    try:
        kc = admin_client()
        scope_id = ensure_scope(kc)
        attach_scope(kc, scope_id)
        configure_registration(kc)
        ensure_default_roles(kc)
        dev_login = configure_dev_login(kc)
    except (httpx.HTTPError, KeyError, StopIteration, IndexError) as e:
        print(f"✗ Keycloak setup failed: {e!r}", file=sys.stderr)
        return 1
    print(f"✓ Keycloak realm '{REALM}' configured: tokens carry groups + aud={AUDIENCE}; "
          "localhost client registration allowed")
    print(f"  DEV password login (shop-dev-cli): {'ENABLED - dev/test only' if dev_login else 'disabled'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
