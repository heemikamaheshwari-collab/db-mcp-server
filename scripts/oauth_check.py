"""End-to-end check of the OAuth flow an MCP client (Claude Code) will use against Keycloak.

Does what the client does, step by step, and drives the login page itself:
  1. discovery    find the authorization server's endpoints
  2. register     dynamic client registration (RFC 7591), as a public client on localhost
  3. authorize    authorization code + PKCE (S256), with a resource indicator (RFC 8707)
  4. log in       fill in Keycloak's login form (and the consent screen, if shown)
  5. token        exchange the code for an access token
  6. verify       our backend's TokenVerifier turns the token into User + role
The registered test client is deleted at the end.

Usage:  .venv/bin/python scripts/oauth_check.py [username]      (default: rahul)
"""

import base64
import hashlib
import html
import os
import re
import secrets
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urljoin, urlparse

import httpx2 as httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.auth import AuthorizationError, AuthSettings, TokenVerifier  # noqa: E402
from backend.core.policy import load_policy  # noqa: E402

REDIRECT_URI = "http://localhost:53682/callback"   # never contacted: we read the redirect ourselves
RESOURCE = "http://localhost:8001/mcp"             # the MCP server (Phase 5)


def step(n: int, text: str) -> None:
    print(f"  {n}. {text}")


def browser_cookies(http: httpx.Client) -> dict:
    """Keycloak marks its login cookies Secure. Browsers still send them to http://localhost
    (a secure context); a plain HTTP client does not, so send them explicitly like a browser."""
    return {"Cookie": "; ".join(f"{name}={value}" for name, value in http.cookies.items())}


def form_action(page: str) -> str:
    match = re.search(r'<form[^>]*action="([^"]+)"', page)
    if not match:
        raise RuntimeError("No form found on the Keycloak page")
    return html.unescape(match.group(1))


def main(username: str) -> int:
    settings = AuthSettings.from_env()
    base = urlparse(settings.issuer)
    http = httpx.Client(timeout=10, follow_redirects=False)

    # 1. discovery: RFC 8414 (path-inserted and appended) and OpenID Connect
    candidates = {
        "RFC 8414 (path insertion)": f"{base.scheme}://{base.netloc}/.well-known/oauth-authorization-server{base.path}",
        "RFC 8414 (appended)": f"{settings.issuer}/.well-known/oauth-authorization-server",
        "OpenID Connect": f"{settings.issuer}/.well-known/openid-configuration",
    }
    found = {name: http.get(url) for name, url in candidates.items()}
    for name, r in found.items():
        step(1, f"discovery {name:26} -> HTTP {r.status_code}")
    meta = next(r.json() for r in found.values() if r.status_code == 200)
    pkce_ok = "S256" in meta.get("code_challenge_methods_supported", [])
    step(1, f"PKCE S256 advertised: {pkce_ok}; registration endpoint: {bool(meta.get('registration_endpoint'))}")

    # 2. dynamic client registration
    r = http.post(meta["registration_endpoint"], json={
        "client_name": "oauth_check (MCP client simulation)",
        "redirect_uris": [REDIRECT_URI],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    })
    if r.status_code != 201:
        print(f"✗ Dynamic client registration refused: HTTP {r.status_code} {r.text[:300]}")
        return 1
    client = r.json()
    step(2, f"registered client {client['client_id'][:8]}… (public, PKCE)")

    try:
        # 3. authorization request with PKCE
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        state = secrets.token_urlsafe(16)
        auth_url = meta["authorization_endpoint"] + "?" + urlencode({
            "response_type": "code", "client_id": client["client_id"], "redirect_uri": REDIRECT_URI,
            "scope": "openid", "state": state, "code_challenge": challenge,
            "code_challenge_method": "S256", "resource": RESOURCE,
        })
        page = http.get(auth_url)
        step(3, f"authorization request -> HTTP {page.status_code} (login page)")

        # 4. log in, then accept consent if Keycloak asks
        r = http.post(form_action(page.text), headers=browser_cookies(http), data={
            "username": username, "password": os.environ["DEMO_USER_PASSWORD"], "credentialId": ""})
        location = r.headers.get("location", "")
        if r.status_code == 302 and "required-action" in location and "OAUTH_GRANT" in location:
            consent = http.get(location, headers=browser_cookies(http))
            step(4, "consent screen shown (self-registered apps must ask the user) -> accepting")
            r = http.post(urljoin(location, form_action(consent.text)), headers=browser_cookies(http),
                          data={"accept": "Yes"})
        location = r.headers.get("location", "")
        if r.status_code != 302 or not location.startswith(REDIRECT_URI):
            print(f"✗ Login did not redirect back: HTTP {r.status_code} {location or r.text[:300]}")
            return 1
        query = parse_qs(urlparse(location).query)
        assert query["state"] == [state], "state mismatch"
        step(4, f"logged in as {username}; redirected back with an authorization code")

        # 5. token exchange
        r = http.post(meta["token_endpoint"], data={
            "grant_type": "authorization_code", "code": query["code"][0], "redirect_uri": REDIRECT_URI,
            "client_id": client["client_id"], "code_verifier": verifier, "resource": RESOURCE})
        if r.status_code != 200:
            print(f"✗ Token exchange failed: HTTP {r.status_code} {r.text[:300]}")
            return 1
        tokens = r.json()
        step(5, f"access token received (expires in {tokens['expires_in']}s, refresh token: {'refresh_token' in tokens})")

        # 6. our verifier
        try:
            user = TokenVerifier(settings, load_policy()).authenticate(tokens["access_token"])
            step(6, f"backend verified the token -> user '{user.username}', role '{user.role.name}'")
        except AuthorizationError as e:
            step(6, f"backend verified the token but grants no role -> {e}")
    finally:
        http.delete(client["registration_client_uri"],
                    headers={"Authorization": f"Bearer {client['registration_access_token']}"})

    print("✓ The MCP OAuth flow works end to end against Keycloak")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "rahul"))
