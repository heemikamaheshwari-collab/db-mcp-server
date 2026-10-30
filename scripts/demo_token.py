"""DEV ONLY: print an access token for a demo user (password login via shop-dev-cli).

Used by tests, curl experiments and the MCP fallback (a fixed Authorization header).
Usage:  .venv/bin/python scripts/demo_token.py rahul
"""

import os
import sys
from pathlib import Path

import httpx2 as httpx
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")


def get_token(username: str, password: str | None = None) -> str:
    base = os.environ.get("KEYCLOAK_URL", "http://localhost:8080").rstrip("/")
    realm = os.environ.get("KEYCLOAK_REALM", "shop")
    r = httpx.post(f"{base}/realms/{realm}/protocol/openid-connect/token", timeout=10, data={
        "grant_type": "password", "client_id": "shop-dev-cli", "username": username,
        "password": password if password is not None else os.environ["DEMO_USER_PASSWORD"]})
    if r.status_code in (400, 401) and r.json().get("error") in ("unauthorized_client", "invalid_client"):
        raise RuntimeError("Password login is disabled (ALLOW_DEV_PASSWORD_LOGIN=false); log in through the browser")
    if r.status_code != 200:
        raise RuntimeError(f"Login failed for '{username}': HTTP {r.status_code} {r.json().get('error_description', '')}")
    return r.json()["access_token"]


if __name__ == "__main__":
    print(get_token(sys.argv[1] if len(sys.argv) > 1 else "rahul"))
