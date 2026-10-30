"""Verify Keycloak access tokens and turn them into a User with a role.

A token is accepted only if all of these hold:
  - signed by the realm's current key (fetched from Keycloak's JWKS endpoint, cached)
    with an asymmetric algorithm (RS256): "none" and HMAC tricks are rejected
  - issued by our realm (iss), meant for us (aud contains shop-api), not expired
Then the user's Keycloak groups are mapped to exactly one role from policy.yaml.
A user with no mapped group gets no access at all, not a default role.
"""

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import jwt
from dotenv import load_dotenv

from backend.core.identity import User
from backend.core.policy import Policy

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

ALGORITHMS = ["RS256"]


class AuthenticationError(Exception):
    """The token is missing, invalid or expired (HTTP 401)."""


class AuthorizationError(Exception):
    """The token is valid but grants no role (HTTP 403)."""


@dataclass(frozen=True)
class AuthSettings:
    issuer: str           # http://localhost:8080/realms/shop
    audience: str         # shop-api
    jwks_uri: str

    @classmethod
    def from_env(cls) -> "AuthSettings":
        base = os.environ.get("KEYCLOAK_URL", "http://localhost:8080").rstrip("/")
        issuer = f"{base}/realms/{os.environ.get('KEYCLOAK_REALM', 'shop')}"
        return cls(issuer=issuer, audience=os.environ.get("TOKEN_AUDIENCE", "shop-api"),
                   jwks_uri=f"{issuer}/protocol/openid-connect/certs")


class TokenVerifier:
    def __init__(self, settings: AuthSettings, policy: Policy,
                 signing_key: Callable[[str], object] | None = None, leeway_sec: int = 30):
        """signing_key(token) -> public key; defaults to Keycloak's JWKS (tests pass their own)."""
        self.settings, self.policy, self.leeway = settings, policy, leeway_sec
        if signing_key is None:
            jwks = jwt.PyJWKClient(settings.jwks_uri, cache_keys=True, lifespan=300, timeout=5)
            signing_key = lambda token: jwks.get_signing_key_from_jwt(token).key  # noqa: E731
        self._signing_key = signing_key
        self._group_to_role = {role.group: role for role in policy.roles.values()}

    def verify(self, token: str) -> dict:
        """Return the token's claims, or raise AuthenticationError."""
        if not token:
            raise AuthenticationError("Missing access token")
        try:
            key = self._signing_key(token)
            return jwt.decode(
                token, key, algorithms=ALGORITHMS, audience=self.settings.audience,
                issuer=self.settings.issuer, leeway=self.leeway,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.ExpiredSignatureError as e:
            raise AuthenticationError("Access token has expired") from e
        except (jwt.PyJWTError, jwt.PyJWKClientError) as e:
            raise AuthenticationError(f"Invalid access token: {e}") from e

    def user_from_claims(self, claims: dict) -> User:
        """Map Keycloak groups to exactly one policy role, or raise AuthorizationError."""
        username = claims.get("preferred_username") or claims["sub"]
        groups = [g.lstrip("/") for g in claims.get("groups") or []]
        roles = {self._group_to_role[g].name: self._group_to_role[g] for g in groups if g in self._group_to_role}
        if not roles:
            raise AuthorizationError(f"User '{username}' is not in any database group; no access")
        if len(roles) > 1:
            raise AuthorizationError(f"User '{username}' is in several database groups ({', '.join(sorted(roles))}); "
                                     "ask an administrator to keep exactly one")
        return User(username=username, role=next(iter(roles.values())))

    def authenticate(self, token: str) -> User:
        """Verify the token and return the user (the one call the doors make)."""
        return self.user_from_claims(self.verify(token))
