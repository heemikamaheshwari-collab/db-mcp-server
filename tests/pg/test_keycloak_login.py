"""Phase 4 integration: real Keycloak login -> verified token -> role -> database rules.

Skipped when Keycloak is not running (`make keycloak`).
"""

import os
import sys
from pathlib import Path

import httpx2 as httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from backend.auth import AuthenticationError, AuthorizationError, AuthSettings, TokenVerifier  # noqa: E402
from backend.core import AccessDeniedError  # noqa: E402
from backend.core.policy import load_policy  # noqa: E402
from demo_token import get_token  # noqa: E402

SETTINGS = AuthSettings.from_env()


@pytest.fixture(scope="module")
def verifier():
    try:
        httpx.get(f"{SETTINGS.issuer}/.well-known/openid-configuration", timeout=3).raise_for_status()
    except httpx.HTTPError:
        pytest.skip("Keycloak not available; run `make keycloak`")
    if os.environ.get("ALLOW_DEV_PASSWORD_LOGIN", "").lower() != "true":
        pytest.skip("Password login for tests is disabled (ALLOW_DEV_PASSWORD_LOGIN=false)")
    return TokenVerifier(SETTINGS, load_policy())


@pytest.mark.parametrize("username,role", [("priya", "viewer"), ("rahul", "editor"),
                                           ("arjun", "regional_manager"), ("meera", "admin")])
def test_demo_users_get_their_role(verifier, username, role):
    user = verifier.authenticate(get_token(username))
    assert (user.username, user.role.name) == (username, role)


def test_user_without_group_has_no_access(verifier):
    with pytest.raises(AuthorizationError, match="not in any database group"):
        verifier.authenticate(get_token("guest"))


def test_wrong_password_gets_no_token(verifier):
    with pytest.raises(RuntimeError, match="Login failed"):
        get_token("meera", password="wrong-password")


def test_tampered_token_is_rejected(verifier):
    header, payload, signature = get_token("priya").split(".")
    tampered = f"{header}.{payload}.{signature[:-4]}AAAA"
    with pytest.raises(AuthenticationError):
        verifier.authenticate(tampered)


def test_token_drives_database_rules(verifier, core):
    """The whole chain: Keycloak login -> role -> Postgres enforces it."""
    from backend.core import DatabaseService
    arjun = verifier.authenticate(get_token("arjun"))
    rahul = verifier.authenticate(get_token("rahul"))
    base = core("viewer")                       # borrow the fresh test database and pool
    as_arjun = DatabaseService(base.db, base.policy, base.audit, arjun, door="test")
    as_rahul = DatabaseService(base.db, base.policy, base.audit, rahul, door="test")

    assert as_arjun.run_query("SELECT DISTINCT region FROM customers")["rows"] == [["South"]]
    with pytest.raises(AccessDeniedError):
        as_rahul.delete_rows("orders", {"id": 1})


def test_mcp_style_oauth_flow(verifier):
    """Dynamic registration + PKCE + login + consent, exactly as an MCP client does it."""
    from oauth_check import main
    assert main("meera") == 0
