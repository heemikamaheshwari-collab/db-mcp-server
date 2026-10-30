"""Login: verify Keycloak access tokens and map the user's group to a role (policy.yaml).

    verifier = TokenVerifier(AuthSettings.from_env(), load_policy())
    user = verifier.authenticate(bearer_token)      # -> User("rahul", <editor role>)
"""

from backend.auth.tokens import (AuthenticationError, AuthorizationError, AuthSettings,
                                 TokenVerifier)

__all__ = ["AuthSettings", "AuthenticationError", "AuthorizationError", "TokenVerifier"]
