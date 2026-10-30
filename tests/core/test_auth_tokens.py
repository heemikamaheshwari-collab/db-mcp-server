"""Phase 4: token verification and group -> role mapping, with locally signed tokens (no Keycloak)."""

import time

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from backend.auth import AuthenticationError, AuthorizationError, AuthSettings, TokenVerifier
from backend.core.policy import load_policy

SETTINGS = AuthSettings(issuer="http://localhost:8080/realms/shop", audience="shop-api",
                        jwks_uri="http://unused")
REALM_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="module")
def verifier():
    return TokenVerifier(SETTINGS, load_policy(), signing_key=lambda token: REALM_KEY.public_key())


def make_token(key=REALM_KEY, algorithm="RS256", **overrides) -> str:
    now = int(time.time())
    claims = {"iss": SETTINGS.issuer, "aud": "shop-api", "sub": "user-1", "iat": now, "exp": now + 300,
              "preferred_username": "rahul", "groups": ["db-editors"]}
    claims.update(overrides)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, algorithm=algorithm)


# ---------------------------------------------------------------- happy path

@pytest.mark.parametrize("group,role", [("db-viewers", "viewer"), ("db-editors", "editor"),
                                        ("db-regional", "regional_manager"), ("db-admins", "admin")])
def test_group_maps_to_role(verifier, group, role):
    user = verifier.authenticate(make_token(groups=[group], preferred_username="x"))
    assert (user.username, user.role.name) == ("x", role)


def test_full_path_groups_and_audience_lists_are_accepted(verifier):
    user = verifier.authenticate(make_token(groups=["/db-admins"], aud=["account", "shop-api"]))
    assert user.role.name == "admin"


def test_unrelated_groups_are_ignored(verifier):
    assert verifier.authenticate(make_token(groups=["marketing", "db-viewers"])).role.name == "viewer"


# ------------------------------------------------------------ not authenticated (401)

@pytest.mark.parametrize("token", [
    "",
    "not-a-jwt",
    make_token(exp=int(time.time()) - 3600),                 # expired
    make_token(iss="http://evil.example/realms/shop"),        # another issuer
    make_token(aud="some-other-api"),                         # token meant for someone else
    make_token(key=OTHER_KEY),                                # forged signature
    make_token(exp=None),                                     # no expiry
    make_token(aud=None),                                     # no audience
])
def test_bad_tokens_are_rejected(verifier, token):
    with pytest.raises(AuthenticationError):
        verifier.authenticate(token)


def test_alg_none_is_rejected(verifier):
    unsigned = jwt.encode({"iss": SETTINGS.issuer, "aud": "shop-api", "sub": "x", "iat": int(time.time()),
                           "exp": int(time.time()) + 300, "groups": ["db-admins"]}, None, algorithm="none")
    with pytest.raises(AuthenticationError):
        verifier.authenticate(unsigned)


def test_hmac_with_public_key_is_rejected(verifier):
    # Classic attack: sign with HS256 using the (public) RSA key as the shared secret.
    # PyJWT refuses to create such a token, so build it by hand.
    import base64, hashlib, hmac, json
    public_pem = REALM_KEY.public_key().public_bytes(serialization.Encoding.PEM,
                                                     serialization.PublicFormat.SubjectPublicKeyInfo)
    b64 = lambda data: base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=")  # noqa: E731
    now = int(time.time())
    signing_input = b64({"alg": "HS256", "typ": "JWT"}) + b"." + b64(
        {"iss": SETTINGS.issuer, "aud": "shop-api", "sub": "x", "iat": now, "exp": now + 300, "groups": ["db-admins"]})
    signature = base64.urlsafe_b64encode(hmac.new(public_pem, signing_input, hashlib.sha256).digest()).rstrip(b"=")
    with pytest.raises(AuthenticationError):
        verifier.authenticate((signing_input + b"." + signature).decode())


# --------------------------------------------------------------- no role (403)

def test_user_without_group_gets_no_access(verifier):
    with pytest.raises(AuthorizationError, match="not in any database group"):
        verifier.authenticate(make_token(groups=None, preferred_username="guest"))


def test_user_in_two_groups_is_refused(verifier):
    with pytest.raises(AuthorizationError, match="several database groups"):
        verifier.authenticate(make_token(groups=["db-viewers", "db-admins"]))
